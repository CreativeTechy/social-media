"""Competitor discovery / channel discovery jobs, one row each.

strata-scraper tracked these in an in-process `JobRegistry`. Here a job is a
`competitor_discovery_runs` row (migration 0082) so it survives a page reload
on another backend worker and a restart: the job thread heartbeats the row on
every progress line, a row whose heartbeat is older than
COMPETITOR_DISCOVERY_STALE_MINUTES is marked `abandoned` the next time
anyone looks, and the partial unique index allows one queued/running job per
study - a second "Discover" attaches to the first instead of starting a
parallel one. The work itself still runs as a FastAPI BackgroundTask in the
API process (nothing to resume after a restart: the person just retries).
"""

from __future__ import annotations

import logging
import uuid

import psycopg
from psycopg.types.json import Jsonb

import config
import db

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = ("queued", "running")
KINDS = ("competitors", "accounts")
MAX_LOG_LINES = 400

RUN_COLUMNS = """
    id, project_id, kind, status, stage, message, error, logs, discovered, rejected,
    output_language, options, created_by, heartbeat_at, finished_at, created_at, updated_at
"""


def _expire_stale(project_id: int | None = None) -> None:
    where = "status in ('queued', 'running') and heartbeat_at < now() - make_interval(mins => %s)"
    params: list = [int(config.COMPETITOR_DISCOVERY_STALE_MINUTES)]
    if project_id is not None:
        where += " and project_id = %s"
        params.append(int(project_id))
    db.execute(
        f"""
        update competitor_discovery_runs
           set status = 'abandoned', stage = 'error', error = 'abandoned',
               message = 'The job stopped reporting progress.', finished_at = now()
         where {where}
        """,
        tuple(params),
    )


def get_run(run_id: str) -> dict | None:
    run = db.fetch_one(f"select {RUN_COLUMNS} from competitor_discovery_runs where id = %s", (str(run_id),))
    if run and run["status"] in ACTIVE_STATUSES:
        _expire_stale(run["project_id"])
        run = db.fetch_one(f"select {RUN_COLUMNS} from competitor_discovery_runs where id = %s", (str(run_id),))
    return run


def get_active_run(project_id: int) -> dict | None:
    _expire_stale(project_id)
    return db.fetch_one(
        f"""
        select {RUN_COLUMNS} from competitor_discovery_runs
        where project_id = %s and status in ('queued', 'running')
        order by created_at desc limit 1
        """,
        (int(project_id),),
    )


def latest_run(project_id: int) -> dict | None:
    _expire_stale(project_id)
    return db.fetch_one(
        f"select {RUN_COLUMNS} from competitor_discovery_runs where project_id = %s order by created_at desc limit 1",
        (int(project_id),),
    )


def create_run(project_id: int, kind: str, *, output_language: str, options: dict | None = None,
               created_by: int | None = None) -> tuple[dict, bool]:
    """(run, created). When a job is already queued/running for the study it
    is returned with created=False instead of starting a second one."""
    if kind not in KINDS:
        raise ValueError("discovery_kind_invalid")
    active = get_active_run(project_id)
    if active:
        return active, False
    try:
        run = db.fetch_one(
            f"""
            insert into competitor_discovery_runs
                (id, project_id, kind, status, stage, message, output_language, options, created_by)
            values (%s, %s, %s, 'queued', 'queued', 'Queued.', %s, %s, %s)
            returning {RUN_COLUMNS}
            """,
            (uuid.uuid4().hex, int(project_id), kind, output_language, Jsonb(options or {}), created_by),
        )
    except psycopg.errors.UniqueViolation:  # a concurrent request won the slot
        active = get_active_run(project_id)
        if active:
            return active, False
        raise
    return run, True


def update_run(run_id: str, **fields) -> None:
    """Set status/stage/message/error/discovered/rejected and beat the heartbeat."""
    allowed = {"status", "stage", "message", "error", "discovered", "rejected"}
    sets, params = ["heartbeat_at = now()"], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = %s")
        params.append(Jsonb(value) if key == "rejected" else value)
    if fields.get("status") in ("success", "failed"):
        sets.append("finished_at = now()")
    db.execute(
        f"update competitor_discovery_runs set {', '.join(sets)} where id = %s",
        (*params, str(run_id)),
    )


def append_log(run_id: str, message: str) -> None:
    """One progress line (also the heartbeat). Never raises - a log line that
    can't be written must not fail the discovery itself."""
    try:
        db.execute(
            f"""
            update competitor_discovery_runs
               set logs = case when jsonb_array_length(logs) >= {MAX_LOG_LINES} then logs
                               else logs || jsonb_build_array(
                                   jsonb_build_object('ts', now(), 'message', %s::text)) end,
                   heartbeat_at = now()
             where id = %s
            """,
            (str(message)[:500], str(run_id)),
        )
    except Exception:
        logger.warning("could not record a discovery log line", exc_info=True)


def logger_for(run_id: str):
    return lambda message: append_log(run_id, message)
