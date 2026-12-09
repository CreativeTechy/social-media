"""Container healthcheck for the collection worker (compose `collector`).

`python -m collector.healthcheck` exits 0 when a worker registered from this
container's hostname has beaten recently, else 1. The worker registers itself
in `collection_workers` (worker.register_worker) and beats there between
polls; while it is crawling, the run's own `collection_runs.heartbeat_at` is
what moves, so either one counts. Its default worker id is
"<hostname>:<pid>" and the healthcheck runs as a different process, so it
matches on hostname, not on the id.

Nothing here reaches past the database: a healthy worker means one that is
alive and polling, not one whose last crawl succeeded (that is the run's own
status, shown on the Runs page and GET /api/collection/health).
"""

from __future__ import annotations

import socket
import sys

import config
import db


def stale_after_seconds() -> float:
    """How quiet a worker may be before it counts as unhealthy: a few polls
    or heartbeats, never under a minute (a slow DB round trip is not death)."""
    return max(60.0, 4 * config.COLLECTOR_POLL_SECONDS, 4 * config.COLLECTOR_HEARTBEAT_SECONDS)


def check(hostname: str | None = None) -> tuple[bool, str]:
    hostname = hostname or socket.gethostname()
    if not config.COLLECTION_ENABLED:
        return False, "COLLECTION_ENABLED is false; the worker does not run."
    row = db.fetch_one(
        """
        select w.worker_id, w.state,
               extract(epoch from now() - greatest(w.heartbeat_at, r.heartbeat_at)) as quiet_seconds
          from collection_workers w
          left join collection_runs r on r.id = w.current_run_id
         where w.hostname = %s and w.state <> 'stopped'
         order by greatest(w.heartbeat_at, r.heartbeat_at) desc nulls last
         limit 1
        """,
        (hostname,),
    )
    if not row:
        return False, f"no running worker registered from {hostname}"
    quiet = float(row["quiet_seconds"] or 0)
    limit = stale_after_seconds()
    if quiet > limit:
        return False, f"worker {row['worker_id']} quiet for {quiet:.0f}s (limit {limit:.0f}s)"
    return True, f"worker {row['worker_id']} {row['state']}, last beat {quiet:.0f}s ago"


def main() -> int:
    try:
        ok, message = check()
    except Exception as exc:  # unreachable DB, missing table: unhealthy, say why
        ok, message = False, f"healthcheck failed: {exc.__class__.__name__}"
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
