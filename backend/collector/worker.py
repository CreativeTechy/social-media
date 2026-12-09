"""The collection worker: `python -m collector.worker [--once]`.

The single execution path for online collection. The API, the scheduler and
a retry only ever *queue* a run (a `collection_runs` row in `queued`); this
process owns everything after that:

* **recovers** runs whose worker died (`running` with a heartbeat older than
  COLLECTION_STALE_MINUTES) as failed/interrupted - on start and every tick,
  so a restart after a crash frees the project at once;
* **schedules**: queues due scheduled runs (services/collection/schedule.py),
  claiming each due project atomically in the same transaction that queues
  its run, so competing workers never double-start one;
* **claims** a queued run with `update ... where id = (select ... for update
  skip locked)` - any number of workers can poll one database and each run
  executes exactly once;
* **executes** it: the crawl in a `collector.crawl` subprocess (when the run
  has sources), then the AI News Collector step in-process (when the run asks
  for it), then collection-time relevance screening - heart-beating the run
  row throughout and re-reading it: a run the API cancelled has its crawl
  subprocess tree killed within ~COLLECTOR_CANCEL_CHECK_SECONDS, and the News
  Collector stops at its next step boundary. Ingestion itself refuses writes
  for a run that is no longer `running`, so nothing lands after a stop;
* **finalizes**: success / partial (some sources failed) / failed (all
  failed, or the crawl crashed) / cancelled, with per-source outcomes, then
  records the outcome on the project's schedule;
* **reports health** in `collection_workers` (GET /api/collection/health).

Analysis is never started from here: collected articles land `pending` and
are analyzed by an explicit analysis run (POST /api/analysis-runs). Report
scheduling (services/reports/scheduled_reports.py) runs in the backend
process and is independent of this worker.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
import db
from core.logging import configure_logging
from services.collection import runs_store, schedule

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[1]
EXIT_DISABLED = 2
CANCEL_CHECK_SECONDS = 1.0
NEWS_COLLECTOR_KEY = "news_collector"


def worker_id() -> str:
    return config.COLLECTOR_WORKER_ID or f"{socket.gethostname()}:{os.getpid()}"


# --- Worker registry (health) -------------------------------------------------

def register_worker(owner: str) -> None:
    db.execute(
        """
        insert into collection_workers (worker_id, hostname, pid, started_at, heartbeat_at, state)
        values (%s, %s, %s, now(), now(), 'idle')
        on conflict (worker_id) do update set hostname = excluded.hostname, pid = excluded.pid,
            started_at = now(), heartbeat_at = now(), state = 'idle', current_run_id = null
        """,
        (owner, socket.gethostname(), os.getpid()),
    )


def worker_beat(owner: str, *, state: str | None = None, run_id: str | None = None,
                completed: bool = False, error: str | None = None) -> None:
    try:
        db.execute(
            """
            update collection_workers set heartbeat_at = now(),
                state = coalesce(%s, state),
                current_run_id = case when %s::text is null and %s then null else coalesce(%s, current_run_id) end,
                runs_completed = runs_completed + %s,
                last_error = coalesce(%s, last_error)
            where worker_id = %s
            """,
            (state, run_id, state == "idle", run_id, 1 if completed else 0, error, owner),
        )
    except Exception:
        logger.debug("worker heartbeat failed", exc_info=True)


# --- Run claim / heartbeat ----------------------------------------------------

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
    """Prove liveness; the run's current row, or None if this worker no longer
    owns it (reclaimed as stale by someone else)."""
    return db.fetch_one(
        f"update collection_runs set heartbeat_at = now() where id = %s and claimed_by = %s "
        f"returning {runs_store.RUN_COLUMNS}",
        (run_id, owner),
    )


def reclaim_stale_runs(stale_minutes: int | None = None) -> list[str]:
    ids = runs_store.reclaim_stale_runs(stale_minutes)
    if ids:
        logger.warning("Reclaimed stale collection runs: %s", ", ".join(ids))
    return ids


def _is_cancelled(row: dict | None) -> bool:
    return bool(row) and (row.get("status") == "cancelled" or bool(row.get("cancel_requested_at")))


class _RunGuard:
    """Background heartbeat for in-process steps (News Collector, screening):
    keeps the run alive while a long LLM call blocks, and exposes the
    cancellation/lost-ownership state as `should_cancel()`."""

    def __init__(self, run_id: str, owner: str):
        self.run_id, self.owner = run_id, owner
        self.cancelled = False
        self.lost = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self._stop.wait(min(CANCEL_CHECK_SECONDS * 2, config.COLLECTOR_HEARTBEAT_SECONDS)):
            self.check()

    def check(self) -> bool:
        try:
            row = heartbeat(self.run_id, self.owner)
        except Exception:
            return self.cancelled or self.lost
        if row is None:
            self.lost = True
        elif _is_cancelled(row):
            self.cancelled = True
        return self.cancelled or self.lost

    def should_cancel(self) -> bool:
        return self.cancelled or self.lost or self.check()

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)


# --- Execution ----------------------------------------------------------------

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
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        logger.warning("Crawl process %s did not exit after kill", proc.pid)


def _crawl(run: dict, owner: str) -> tuple[str, int | None]:
    """Run the crawl subprocess. ('done'|'cancelled'|'lost', exit code)."""
    run_id = run["id"]
    env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR) + os.pathsep + os.environ.get("PYTHONPATH", "")}
    kwargs = {"cwd": str(BACKEND_DIR), "env": env}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([sys.executable, "-m", "collector.crawl", run_id], **kwargs)
    last_beat = time.monotonic()
    while True:
        try:
            proc.wait(timeout=CANCEL_CHECK_SECONDS)
            break
        except subprocess.TimeoutExpired:
            pass
        # Re-read every second (cheap) so a Stop lands quickly; the row's
        # heartbeat_at is only written every COLLECTOR_HEARTBEAT_SECONDS.
        if time.monotonic() - last_beat >= config.COLLECTOR_HEARTBEAT_SECONDS:
            current = heartbeat(run_id, owner)
            last_beat = time.monotonic()
            if current is None:
                logger.warning("Lost ownership of run %s; stopping its crawl.", run_id)
                _kill_tree(proc)
                return "lost", proc.returncode
        else:
            current = runs_store.get_run(run_id)
        if _is_cancelled(current):
            _kill_tree(proc)
            return "cancelled", proc.returncode
    code = proc.returncode
    if code == 3:
        return "cancelled", code
    return "done", code


def _record_news_collector(run_id: str, result: dict) -> None:
    """Fallback only: the News Collector step owns its run-source row
    (services/news_collector/collection_step.py) and closes it itself. This
    records the outcome when the step could not be imported or raised, and
    never overwrites a row the step already closed."""
    status = result.get("status") or "failed"
    if status not in ("success", "empty", "failed", "cancelled", "skipped"):
        status = "failed"
    db.execute(
        """
        insert into collection_run_sources (run_id, source_key, source_name, source_type, status,
            items_seen, articles_new, articles_existing, observations, fetch_note, error, started_at, finished_at)
        values (%s, %s, 'AI News Collector', 'news_collector', %s, %s, %s, %s, %s, %s, %s, now(), now())
        on conflict (run_id, source_key) do update set
            status = excluded.status, fetch_note = excluded.fetch_note, error = excluded.error, finished_at = now()
        where collection_run_sources.status in ('pending', 'running')
        """,
        (run_id, NEWS_COLLECTOR_KEY, status, int(result.get("candidates") or 0),
         int(result.get("articles_new") or 0), int(result.get("articles_existing") or 0),
         int(result.get("saved") or 0), result.get("reason"), result.get("error")),
    )


def _news_collector(run: dict, guard: _RunGuard) -> dict:
    try:
        from services.news_collector.collection_step import run_news_collector_step
    except ImportError:
        return {"status": "skipped", "reason": "news_collector_unavailable"}
    try:
        return run_news_collector_step(run, should_cancel=guard.should_cancel) or {"status": "failed"}
    except Exception as exc:
        logger.warning("News Collector step failed for run %s", run["id"], exc_info=True)
        return {"status": "failed", "error": type(exc).__name__, "error_from_worker": True}


def _finalize(run_id: str, *, crashed: bool, cancelled: bool, error: str | None = None) -> dict | None:
    sources = runs_store.get_run_sources(run_id)
    counted = [s for s in sources if s["status"] != "skipped"]
    succeeded = sum(1 for s in sources if s["status"] in ("success", "empty"))
    failed = sum(1 for s in sources if s["status"] == "failed")
    if cancelled:
        status, message = "cancelled", "Cancelled."
    elif crashed:
        status, message = "failed", "The crawl stopped unexpectedly."
    elif counted and failed == len(counted):
        status, message = "failed", "Every source failed."
    elif failed:
        status, message = "partial", f"{failed} of {len(counted)} sources failed."
    elif not counted:
        status, message = "failed", "Nothing to collect: every source was skipped."
    else:
        status, message = "success", "Collection finished."
    # A cancelled run's status was already set by the API; keep its message
    # and finished_at and only fill in the tallies.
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


def _close_open_sources(run_id: str) -> None:
    db.execute(
        "update collection_run_sources set status = 'cancelled', finished_at = now() "
        "where run_id = %s and status in ('pending', 'running')",
        (run_id,),
    )


def execute_run(run: dict, owner: str) -> dict | None:
    """Execute one claimed run to completion (or cancellation)."""
    run_id = run["id"]
    options = run.get("options") or {}
    crawl = bool(options.get("crawl", (run.get("sources_total") or 0) > 0)) and (run.get("sources_total") or 0) > 0
    cancelled = crashed = False
    error = None

    if crawl:
        outcome, code = _crawl(run, owner)
        if outcome == "lost":
            return runs_store.get_run(run_id)
        cancelled = outcome == "cancelled" or _is_cancelled(runs_store.get_run(run_id))
        crashed = not cancelled and code not in (0,)
        if crashed:
            error = f"crawl_exit_{code}"

    with _RunGuard(run_id, owner) as guard:
        if options.get("news_collector") and not cancelled:
            runs_store.update_run(run_id, stage="news_collector", message="Running the AI News Collector")
            result = _news_collector(run, guard)
            if result.get("reason") == "news_collector_unavailable" or result.get("error_from_worker"):
                _record_news_collector(run_id, result)
            cancelled = cancelled or result.get("status") == "cancelled" or guard.cancelled
        if guard.lost:
            return runs_store.get_run(run_id)
        if not cancelled and not crashed:
            from services.collection.screening import screen_collection_run

            runs_store.update_run(run_id, stage="screening", message="Screening relevance")
            summary = screen_collection_run(runs_store.get_run(run_id) or run, should_cancel=guard.should_cancel)
            cancelled = cancelled or summary.get("status") == "cancelled" or guard.cancelled

    if cancelled:
        _close_open_sources(run_id)
    final = _finalize(run_id, crashed=crashed, cancelled=cancelled, error=error)
    try:
        schedule.record_completion(final)
    except Exception:
        logger.warning("Could not record run %s on its schedule", run_id, exc_info=True)
    _disable_failing_competitor_accounts(final)
    return final


def _disable_failing_competitor_accounts(run: dict | None) -> None:
    """After a competitor study's run: reject valid owned social accounts
    whose recent runs all came back empty (competitors_store.
    disable_failing_accounts). Never fails the run."""
    if not run or run.get("project_id") is None or run.get("status") == "cancelled":
        return
    try:
        project = db.fetch_one("select mode from projects where id = %s", (int(run["project_id"]),))
        if not project or project.get("mode") != "competitor":
            return
        from services.competitors import competitors_store

        disabled = competitors_store.disable_failing_accounts(int(run["project_id"]))
        if disabled:
            logger.info("Switched off %s competitor account(s) after empty runs (run %s)", disabled, run.get("id"))
    except Exception:
        logger.warning("Could not check competitor accounts after run %s", run.get("id"), exc_info=True)


def run_once(owner: str | None = None, *, schedule_due: bool = True) -> dict | None:
    """One worker tick: recover stale runs, queue due scheduled runs, then
    claim and execute at most one queued run."""
    owner = owner or worker_id()
    reclaim_stale_runs()
    if schedule_due and config.COLLECTOR_SCHEDULER_ENABLED:
        try:
            for queued in schedule.queue_due_runs():
                logger.info("Queued scheduled collection run %s for project %s", queued["id"], queued["project_id"])
        except Exception:
            logger.warning("Scheduler tick failed", exc_info=True)
    run = claim_next_run(owner)
    if not run:
        return None
    logger.info("Claimed collection run %s for project %s", run["id"], run["project_id"])
    worker_beat(owner, state="running", run_id=run["id"])
    try:
        final = execute_run(run, owner)
    except Exception as exc:
        logger.exception("Collection run %s failed", run["id"])
        final = _finalize(run["id"], crashed=True, cancelled=False, error="worker_error")
        worker_beat(owner, error=type(exc).__name__)
    worker_beat(owner, state="idle", completed=True)
    return final


def health() -> dict:
    return {"worker_id": worker_id(), "collection_enabled": config.COLLECTION_ENABLED}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="process at most one queued run, then exit")
    args = parser.parse_args(argv)
    configure_logging()
    if not config.COLLECTION_ENABLED:
        logger.error("COLLECTION_ENABLED is false; the collector worker will not start.")
        return EXIT_DISABLED
    owner = worker_id()
    register_worker(owner)
    logger.info("Collector worker %s started.", owner)
    try:
        if args.once:
            run_once(owner)
            return 0
        while True:
            try:
                if run_once(owner) is None:
                    worker_beat(owner, state="idle")
                    time.sleep(config.COLLECTOR_POLL_SECONDS)
            except KeyboardInterrupt:
                return 0
            except Exception:
                logger.exception("Collector loop error")
                time.sleep(config.COLLECTOR_POLL_SECONDS)
    finally:
        worker_beat(owner, state="stopped")


if __name__ == "__main__":
    sys.exit(main())
