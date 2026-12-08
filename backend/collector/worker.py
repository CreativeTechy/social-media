"""The collection worker: `python -m collector.worker [--once]`.

Owns execution of collection runs. The API only queues a run (a
`collection_runs` row in `queued`); this process:

* **claims** it atomically - one `update ... where id = (select ... for
  update skip locked)` - so any number of workers can poll the same database
  and each run is executed exactly once;
* crawls it in a `collector.crawl` subprocess, **heartbeating** the run row
  while it does, and re-reading the row each beat: a run the API marked
  cancelled has its subprocess tree killed;
* **finalizes** it: success / partial (some sources failed) / failed (all
  failed, or the crawl crashed) / cancelled, with per-source outcomes;
* reclaims runs whose worker died (`running` with a heartbeat older than
  COLLECTION_STALE_MINUTES) as failed/interrupted.

Analysis is never started from here: collected articles land `pending` and
are analyzed by an explicit analysis run (POST /api/analysis-runs).
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import config
import db
from core.logging import configure_logging
from services.collection import runs_store

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[1]


def worker_id() -> str:
    return config.COLLECTOR_WORKER_ID or f"{socket.gethostname()}:{os.getpid()}"


def claim_next_run(owner: str) -> dict | None:
    """Atomically move the oldest queued run to running, owned by `owner`."""
    return db.fetch_one(
        f"""
        update collection_runs set
            status = 'running', stage = 'collect', claimed_by = %s, claimed_at = now(),
            heartbeat_at = now(), started_at = coalesce(started_at, now()),
            message = 'Collecting'
        where id = (
            select id from collection_runs
            where status = 'queued'
            order by created_at, id
            for update skip locked
            limit 1
        )
        returning {runs_store.RUN_COLUMNS}
        """,
        (owner,),
    )


def heartbeat(run_id: str, owner: str) -> dict | None:
    """Prove liveness; returns the run's current row, or None if this worker
    no longer owns it (reclaimed as stale by someone else)."""
    return db.fetch_one(
        f"update collection_runs set heartbeat_at = now() where id = %s and claimed_by = %s "
        f"returning {runs_store.RUN_COLUMNS}",
        (run_id, owner),
    )


def reclaim_stale_runs(stale_minutes: int | None = None) -> list[str]:
    """Runs a dead worker left `running`: fail them as interrupted, and close
    their still-open source rows, so the project can collect again."""
    minutes = int(stale_minutes if stale_minutes is not None else config.COLLECTION_STALE_MINUTES)
    rows = db.fetch_all(
        """
        update collection_runs set status = 'failed', stage = 'interrupted', error = 'interrupted',
            message = 'The collector stopped responding; the run was interrupted.', finished_at = now()
        where status = 'running' and coalesce(heartbeat_at, claimed_at, started_at, created_at)
              < now() - make_interval(mins => %s)
        returning id
        """,
        (minutes,),
    )
    ids = [row["id"] for row in rows]
    if ids:
        db.execute(
            "update collection_run_sources set status = 'cancelled', finished_at = now() "
            "where run_id = any(%s) and status in ('pending', 'running')",
            (ids,),
        )
        logger.warning("Reclaimed stale collection runs: %s", ", ".join(ids))
    return ids


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        logger.warning("Could not kill crawl process %s", proc.pid, exc_info=True)
    proc.wait(timeout=30)


def _finalize(run_id: str, *, crashed: bool, cancelled: bool, error: str | None = None) -> dict | None:
    sources = runs_store.get_run_sources(run_id)
    succeeded = sum(1 for s in sources if s["status"] in ("success", "empty"))
    failed = sum(1 for s in sources if s["status"] == "failed")
    if cancelled:
        status, message = "cancelled", "Cancelled."
    elif crashed:
        status, message = "failed", "The crawl stopped unexpectedly."
    elif sources and failed == len([s for s in sources if s["status"] != "skipped"]) and failed:
        status, message = "failed", "Every source failed."
    elif failed:
        status, message = "partial", f"{failed} of {len(sources)} sources failed."
    else:
        status, message = "success", "Collection finished."
    # A cancelled run's status was already set by the API; keep its
    # cancelled_at/finished_at and only fill in the tallies.
    return db.fetch_one(
        f"""
        update collection_runs set
            status = case when status = 'cancelled' then status else %s end,
            stage = 'done', message = coalesce(case when status = 'cancelled' then message end, %s),
            error = coalesce(%s, error), sources_succeeded = %s, sources_failed = %s,
            finished_at = coalesce(finished_at, now())
        where id = %s
        returning {runs_store.RUN_COLUMNS}
        """,
        (status, message, error, succeeded, failed, run_id),
    )


def execute_run(run: dict, owner: str) -> dict | None:
    """Crawl one claimed run to completion (or cancellation)."""
    run_id = run["id"]
    env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    kwargs = {"cwd": str(BACKEND_DIR), "env": env}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([sys.executable, "-m", "collector.crawl", run_id], **kwargs)
    cancelled = False
    lost = False
    while True:
        try:
            proc.wait(timeout=config.COLLECTOR_HEARTBEAT_SECONDS)
            break
        except subprocess.TimeoutExpired:
            pass
        current = heartbeat(run_id, owner)
        if current is None:
            lost = True
            logger.warning("Lost ownership of run %s; stopping its crawl.", run_id)
            _kill_tree(proc)
            break
        if current["status"] == "cancelled" or current.get("cancel_requested_at"):
            cancelled = True
            _kill_tree(proc)
            break
    if lost:
        return runs_store.get_run(run_id)
    code = proc.returncode
    current = runs_store.get_run(run_id) or {}
    cancelled = cancelled or code == 3 or current.get("status") == "cancelled"
    if cancelled:
        db.execute(
            "update collection_run_sources set status = 'cancelled', finished_at = now() "
            "where run_id = %s and status in ('pending', 'running')",
            (run_id,),
        )
    crashed = code not in (0, 3) and not cancelled
    return _finalize(run_id, crashed=crashed, cancelled=cancelled,
                     error=f"crawl_exit_{code}" if crashed else None)


def run_once(owner: str | None = None) -> dict | None:
    """Reclaim stale runs, then claim and execute at most one run."""
    owner = owner or worker_id()
    reclaim_stale_runs()
    run = claim_next_run(owner)
    if not run:
        return None
    logger.info("Claimed collection run %s for project %s", run["id"], run["project_id"])
    try:
        return execute_run(run, owner)
    except Exception:
        logger.exception("Collection run %s failed", run["id"])
        return _finalize(run["id"], crashed=True, cancelled=False, error="worker_error")


def health() -> dict:
    return {"worker_id": worker_id(), "collection_enabled": config.COLLECTION_ENABLED}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="process at most one queued run, then exit")
    args = parser.parse_args(argv)
    configure_logging()
    if not config.COLLECTION_ENABLED:
        logger.error("COLLECTION_ENABLED is false; the collector worker will not start.")
        return 2
    owner = worker_id()
    logger.info("Collector worker %s started.", owner)
    if args.once:
        run_once(owner)
        return 0
    while True:
        try:
            if run_once(owner) is None:
                time.sleep(config.COLLECTOR_POLL_SECONDS)
        except KeyboardInterrupt:
            return 0
        except Exception:
            logger.exception("Collector loop error")
            time.sleep(config.COLLECTOR_POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
