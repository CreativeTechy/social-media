"""Collection runs: creation, lookup and per-source outcomes.

A collection run is its own record (`collection_runs`), never a
`pipeline_runs` row: analysis runs keep that table. Ids are uuid4 hex like
analysis run ids, but the two kinds are looked up through different tables
and routes, so an equal id string never resolves to the wrong kind.
"""

from __future__ import annotations

import uuid

import db

TERMINAL_STATUSES = ("success", "partial", "failed", "cancelled")
ACTIVE_STATUSES = ("queued", "running")

RUN_COLUMNS = (
    "id, project_id, project_name, trigger, status, stage, message, error, requested_by, "
    "claimed_by, claimed_at, heartbeat_at, source_ids, sources_total, sources_succeeded, "
    "sources_failed, items_seen, articles_new, articles_existing, articles_linked, observations, "
    "cancel_requested_at, started_at, finished_at, created_at, updated_at, options, retry_of, "
    "articles_screened, articles_included, articles_excluded, articles_needs_review"
)


class RunAlreadyActive(Exception):
    """The project already has a queued/running run (one-active-run index)."""

    def __init__(self, run: dict | None):
        super().__init__("run_already_active")
        self.run = run


def create_run(project_id: int, *, source_ids: list[int] | None = None, trigger: str = "manual",
               requested_by: int | None = None, run_id: str | None = None,
               options: dict | None = None, retry_of: str | None = None, cur=None) -> dict:
    """Queue a run for `project_id`. `source_ids` None = every enabled source
    linked to the project at creation time (frozen into the run, so a later
    link/unlink doesn't change what this run was asked to collect).

    `options` records what the run does (`{"crawl": bool, "news_collector":
    bool, ...}`); `crawl` defaults to "there are sources". Raises
    RunAlreadyActive when the project already has a queued/running run.
    `cur`, when given, runs inside the caller's transaction (the scheduler
    claims a due project and queues its run atomically)."""
    import psycopg

    run_id = run_id or uuid.uuid4().hex
    if cur is not None:
        return _create_run(cur, project_id, source_ids, trigger, requested_by, run_id, options, retry_of)
    try:
        with db.transaction() as tx:
            return _create_run(tx, project_id, source_ids, trigger, requested_by, run_id, options, retry_of)
    except psycopg.errors.UniqueViolation:
        raise RunAlreadyActive(active_run_for_project(project_id, include_stale=True)) from None


def _create_run(cur, project_id, source_ids, trigger, requested_by, run_id, options, retry_of) -> dict:
    import json

    cur.execute("select id, name from projects where id = %s", (int(project_id),))
    project = cur.fetchone()
    if not project:
        raise LookupError("project_not_found")
    cur.execute(
        """
        select s.id, s.url, s.name, s.source_type
        from project_sources ps join sources s on s.id = ps.source_id
        where ps.project_id = %s and s.enabled
        order by s.id
        """,
        (int(project_id),),
    )
    linked = {int(row["id"]): row for row in cur.fetchall()}
    if source_ids is None:
        chosen = list(linked.values())
    else:
        missing = [sid for sid in source_ids if int(sid) not in linked]
        if missing:
            raise ValueError(f"source_not_linked:{','.join(str(m) for m in missing)}")
        chosen = [linked[int(sid)] for sid in source_ids]
    options = dict(options or {})
    options.setdefault("crawl", bool(chosen))
    options.setdefault("news_collector", False)
    cur.execute(
        f"""
        insert into collection_runs (id, project_id, project_name, trigger, requested_by, source_ids,
                                     sources_total, options, retry_of)
        values (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        returning {RUN_COLUMNS}
        """,
        (run_id, project["id"], project["name"], trigger, requested_by,
         [int(row["id"]) for row in chosen], len(chosen), json.dumps(options), retry_of),
    )
    run = cur.fetchone()
    for source in chosen:
        cur.execute(
            """
            insert into collection_run_sources (run_id, source_key, source_id, source_url, source_name, source_type)
            values (%s, %s, %s, %s, %s, %s)
            """,
            (run_id, f"source:{int(source['id'])}", source["id"], source["url"], source["name"], source["source_type"]),
        )
    return run


def get_run(run_id: str) -> dict | None:
    return db.fetch_one(f"select {RUN_COLUMNS} from collection_runs where id = %s", (str(run_id),))


def list_runs(*, project_ids: list[int] | None = None, project_id: int | None = None, limit: int = 20) -> list[dict]:
    """`project_ids` None = no visibility restriction (full access); an empty
    list = nothing visible."""
    where, params = [], []
    if project_id is not None:
        where.append("project_id = %s")
        params.append(int(project_id))
    if project_ids is not None:
        where.append("project_id = any(%s)")
        params.append([int(p) for p in project_ids])
    sql = f"select {RUN_COLUMNS} from collection_runs"
    if where:
        sql += " where " + " and ".join(where)
    sql += " order by created_at desc limit %s"
    params.append(max(1, min(int(limit), 500)))
    return db.fetch_all(sql, tuple(params))


def active_run_for_project(project_id: int, include_stale: bool = False) -> dict | None:
    """The project's queued/running run, if any. A `running` run whose
    heartbeat went stale is not active (reclaim_stale_runs() fails it) unless
    `include_stale`."""
    import config

    stale_clause = "true" if include_stale else (
        "coalesce(heartbeat_at, claimed_at, created_at) >= now() - make_interval(mins => %s)")
    params: list = [int(project_id)]
    if not include_stale:
        params.append(int(config.COLLECTION_STALE_MINUTES))
    return db.fetch_one(
        f"""
        select {RUN_COLUMNS} from collection_runs
        where project_id = %s and (status = 'queued' or (status = 'running' and {stale_clause}))
        order by created_at desc limit 1
        """,
        tuple(params),
    )


def reclaim_stale_runs(stale_minutes: int | None = None) -> list[str]:
    """Runs a dead worker left `running`: fail them as interrupted and close
    their still-open source rows, so the project can collect again. Safe to
    call from any process (the API before queueing, every worker tick)."""
    import config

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
            "update collection_run_sources set status = 'cancelled', finished_at = now(), "
            "error = coalesce(error, 'interrupted') "
            "where run_id = any(%s) and status in ('pending', 'running')",
            (ids,),
        )
    return ids


def cancel_run(run_id: str) -> dict | None:
    """queued/running -> cancelled, atomically; None if already terminal."""
    with db.transaction() as cur:
        cur.execute(
            f"""
            update collection_runs set status = 'cancelled', stage = 'cancelled', message = 'Cancelled by user.',
                cancel_requested_at = now(), finished_at = case when status = 'queued' then now() else finished_at end
            where id = %s and status in ('queued', 'running')
            returning {RUN_COLUMNS}
            """,
            (str(run_id),),
        )
        run = cur.fetchone()
        if run and run.get("claimed_by") is None:
            cur.execute(
                "update collection_run_sources set status = 'cancelled' where run_id = %s and status = 'pending'",
                (str(run_id),),
            )
    return run


def get_run_sources(run_id: str) -> list[dict]:
    return db.fetch_all(
        """
        select run_id, source_key, source_id, source_url, source_name, source_type, status,
               items_seen, duplicate, content_filtered, date_filtered, articles_new, articles_existing,
               articles_linked, link_skipped_removed, observations, http_status, network_blocked,
               fetch_note, error, item_errors, rejected, started_at, finished_at
        from collection_run_sources where run_id = %s order by source_key
        """,
        (str(run_id),),
    )


def update_run(run_id: str, **fields) -> dict | None:
    allowed = {
        "status", "stage", "message", "error", "claimed_by", "claimed_at", "heartbeat_at",
        "sources_succeeded", "sources_failed", "cancel_requested_at", "started_at", "finished_at",
    }
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return get_run(run_id)
    sets = ", ".join(f"{name} = %s" for name in fields)
    return db.fetch_one(
        f"update collection_runs set {sets} where id = %s returning {RUN_COLUMNS}",
        (*fields.values(), str(run_id)),
    )


def update_run_source(run_id: str, key: str, **fields) -> None:
    allowed = {
        "status", "http_status", "network_blocked", "fetch_note", "error", "started_at", "finished_at",
        "duplicate", "content_filtered", "date_filtered", "item_errors", "rejected",
    }
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    sets = ", ".join(f"{name} = %s" for name in fields)
    db.execute(
        f"update collection_run_sources set {sets} where run_id = %s and source_key = %s",
        (*fields.values(), str(run_id), key),
    )


def list_article_observations(article_id: int, project_ids: list[int] | None = None) -> list[dict]:
    """Observations of one article, limited to visible projects."""
    sql = """
        select o.id, o.article_id, o.project_id, o.collection_run_id, o.source_key, o.source_id,
               o.source_url, o.source_type, o.observed_url, o.title, o.publisher, o.author,
               o.published_raw, o.published_at, o.published_precision, o.published_timezone,
               o.content_hash, o.content_changed, o.origin_metadata, o.observed_at,
               r.status as run_status, r.started_at as run_started_at
        from collection_observations o
        left join collection_runs r on r.id = o.collection_run_id
        where o.article_id = %s
    """
    params: list = [int(article_id)]
    if project_ids is not None:
        sql += " and o.project_id = any(%s)"
        params.append([int(p) for p in project_ids])
    sql += " order by o.observed_at, o.id"
    return db.fetch_all(sql, tuple(params))


def get_article_origin(article_id: int) -> dict | None:
    return db.fetch_one(
        """
        select article_id, first_seen_kind, first_seen_at, first_seen_project_id,
               first_seen_collection_run_id, first_seen_source_url, first_seen_source_type
        from article_origins where article_id = %s
        """,
        (int(article_id),),
    )
