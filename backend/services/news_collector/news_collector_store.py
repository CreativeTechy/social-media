"""Postgres access for News Collector briefings (migrations/0077).

news_collector_runs (one per collection run that asked for a briefing),
news_collector_steps, news_collector_candidates and news_collector_items.
strata-scraper's briefing_runs/briefing_items, keyed to collection_runs.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

import db

logger = logging.getLogger(__name__)

RUN_COLUMNS = (
    "id, collection_run_id, project_id, target_date, language, timezone, requested_count, status, stage, "
    "reason, note, error, force, reused_run_id, screening_mode, discovery_provider, topics, "
    "candidates_found, candidates_discovered, candidates_screened, candidates_excluded, candidates_dropped, "
    "events_selected, items_written, items_rejected, items_saved, articles_new, articles_existing, "
    "llm_calls, search_calls, attempt, started_at, finished_at, updated_at"
)
_COUNTERS = (
    "candidates_found", "candidates_discovered", "candidates_screened", "candidates_excluded",
    "candidates_dropped", "events_selected", "items_written", "items_rejected", "items_saved",
    "articles_new", "articles_existing", "llm_calls", "search_calls",
)
_UPDATABLE = {
    "status", "stage", "reason", "note", "error", "target_date", "language", "timezone", "requested_count",
    "force", "reused_run_id", "screening_mode", "discovery_provider", "topics", "finished_at", *_COUNTERS,
}
FINAL_STATUSES = ("success", "empty", "failed", "cancelled", "skipped")


def _value(key, value):
    return Jsonb(value) if key == "topics" else value


def get_by_collection_run(collection_run_id: str) -> dict | None:
    return db.fetch_one(
        f"select {RUN_COLUMNS} from news_collector_runs where collection_run_id = %s",
        (str(collection_run_id),),
    )


def start_attempt(collection_run_id: str, project_id: int | None) -> dict:
    """The briefing row for this collection run, (re)set to a fresh running
    attempt: counters zeroed, its steps and candidate list cleared. Saved
    items are kept - re-saving them is idempotent through ingestion."""
    zero = ", ".join(f"{name} = 0" for name in _COUNTERS)
    with db.transaction() as cur:
        cur.execute(
            f"""
            insert into news_collector_runs (collection_run_id, project_id, status, stage)
            values (%s, %s, 'running', 'start')
            on conflict (collection_run_id) do update set
                status = 'running', stage = 'start', reason = null, note = null, error = null,
                reused_run_id = null, finished_at = null, started_at = now(),
                attempt = news_collector_runs.attempt + 1, {zero}
            returning {RUN_COLUMNS}
            """,
            (str(collection_run_id), project_id),
        )
        row = cur.fetchone()
        cur.execute("delete from news_collector_steps where news_collector_run_id = %s", (row["id"],))
        cur.execute("delete from news_collector_candidates where news_collector_run_id = %s", (row["id"],))
    return row


def update_run(run_id: int | None, **fields) -> dict | None:
    if not run_id:
        return None
    keys = [key for key in fields if key in _UPDATABLE]
    if not keys:
        return None
    try:
        return db.fetch_one(
            f"update news_collector_runs set {', '.join(f'{k} = %s' for k in keys)} where id = %s "
            f"returning {RUN_COLUMNS}",
            [_value(k, fields[k]) for k in keys] + [int(run_id)],
        )
    except Exception:
        logger.warning("news collector: could not update briefing %s", run_id, exc_info=True)
        return None


def start_step(run_id: int, step: str, position: int) -> None:
    db.execute(
        """
        insert into news_collector_steps (news_collector_run_id, step, position, status)
        values (%s, %s, %s, 'running')
        on conflict (news_collector_run_id, step) do update set
            status = 'running', position = excluded.position, detail = '{}'::jsonb, error = null,
            started_at = now(), finished_at = null
        """,
        (int(run_id), step, int(position)),
    )


def finish_step(run_id: int, step: str, status: str, detail: dict | None = None, error: str | None = None) -> None:
    try:
        db.execute(
            """
            update news_collector_steps set status = %s, detail = %s, error = %s, finished_at = now()
            where news_collector_run_id = %s and step = %s
            """,
            (status, Jsonb(detail or {}), (error or None) and str(error)[:2000], int(run_id), step),
        )
    except Exception:
        logger.warning("news collector: could not record step %s of briefing %s", step, run_id, exc_info=True)


def skip_step(run_id: int, step: str, position: int, detail: dict | None = None) -> None:
    db.execute(
        """
        insert into news_collector_steps (news_collector_run_id, step, position, status, detail, finished_at)
        values (%s, %s, %s, 'skipped', %s, now())
        on conflict (news_collector_run_id, step) do update set
            status = 'skipped', detail = excluded.detail, finished_at = now()
        """,
        (int(run_id), step, int(position), Jsonb(detail or {})),
    )


def save_candidates(run_id: int, candidates: list) -> None:
    if not candidates:
        return
    with db.transaction() as cur:
        cur.executemany(
            """
            insert into news_collector_candidates
                (news_collector_run_id, candidate_id, topic, origin, query, url, title, publisher,
                 published_at, date_precision)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (news_collector_run_id, candidate_id) do nothing
            """,
            [
                (int(run_id), c.id, c.topic, c.origin, (c.query or "")[:500] or None, c.url,
                 (c.title or "")[:500] or None, (c.publisher or "")[:200] or None, c.published_at,
                 c.date_precision)
                for c in candidates
            ],
        )


def mark_screening(run_id: int, decisions: dict[int, tuple[str, bool]]) -> None:
    if not decisions:
        return
    with db.transaction() as cur:
        cur.executemany(
            """
            update news_collector_candidates set screening_decision = %s, included = %s
            where news_collector_run_id = %s and candidate_id = %s
            """,
            [(decision, included, int(run_id), int(cid)) for cid, (decision, included) in decisions.items()],
        )


def mark_events(run_id: int, events: list, selected_ids: set[int]) -> None:
    rows = [
        (event.id, event.id in selected_ids, int(run_id), int(cid))
        for event in events for cid in event.candidate_ids
    ]
    if not rows:
        return
    with db.transaction() as cur:
        cur.executemany(
            """
            update news_collector_candidates set event_id = %s, selected = %s
            where news_collector_run_id = %s and candidate_id = %s
            """,
            rows,
        )


def add_item(run_id: int, *, article_id: int, rank: int, topic, kind, origin, source_url, outcome) -> None:
    """Record one saved item. On a re-run the first outcome (new/existing)
    is kept - the second save of the same item is a duplicate by definition."""
    db.execute(
        """
        insert into news_collector_items
            (news_collector_run_id, article_id, rank, topic, kind, origin, source_url, outcome)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (news_collector_run_id, article_id) do update set
            rank = excluded.rank, topic = excluded.topic, kind = excluded.kind, origin = excluded.origin,
            source_url = excluded.source_url
        """,
        (int(run_id), int(article_id), int(rank), topic, kind or "news", origin, source_url, outcome),
    )


def item_counts(run_id: int) -> dict:
    row = db.fetch_one(
        """
        select count(*)::int as saved,
               count(*) filter (where outcome = 'new')::int as articles_new,
               count(*) filter (where outcome = 'existing')::int as articles_existing
        from news_collector_items where news_collector_run_id = %s
        """,
        (int(run_id),),
    ) or {}
    return {"saved": row.get("saved", 0), "articles_new": row.get("articles_new", 0),
            "articles_existing": row.get("articles_existing", 0)}


def find_recent_success(project_id: int, target_date: date, language: str, *, hours: int,
                        exclude_id: int | None = None) -> dict | None:
    """The newest successful briefing for this day/language within `hours`."""
    if hours <= 0:
        return None
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    return db.fetch_one(
        f"""
        select {RUN_COLUMNS} from news_collector_runs
        where project_id = %s and target_date = %s and language = %s
          and status = 'success' and items_saved > 0 and started_at >= %s and id <> %s
        order by started_at desc
        limit 1
        """,
        (int(project_id), target_date, language, since, int(exclude_id or 0)),
    )


# --- reads (API) -----------------------------------------------------------------

def list_runs(project_id: int, *, limit: int = 20, offset: int = 0) -> list[dict]:
    return db.fetch_all(
        f"""
        select {', '.join('r.' + c.strip() for c in RUN_COLUMNS.split(','))},
               cr.status as collection_status, cr.trigger as collection_trigger
        from news_collector_runs r
        left join collection_runs cr on cr.id = r.collection_run_id
        where r.project_id = %s
        order by r.started_at desc, r.id desc
        limit %s offset %s
        """,
        (int(project_id), max(1, min(int(limit), 200)), max(0, int(offset))),
    ) or []


def latest_run_for_day(project_id: int, target_date: date, language: str) -> dict | None:
    """The newest briefing for this day and language that saved anything -
    what the day view shows. A later empty or failed briefing for the same
    day doesn't hide an earlier one that saved articles."""
    return db.fetch_one(
        f"""
        select {RUN_COLUMNS} from news_collector_runs
        where project_id = %s and target_date = %s and language = %s and items_saved > 0
        order by started_at desc, id desc
        limit 1
        """,
        (int(project_id), target_date, language),
    )


def days_with_items(project_id: int, *, limit: int = 30) -> list[dict]:
    """The most recent days (with their language) that have a briefing which
    saved anything, newest first: the day view's quick picks."""
    return db.fetch_all(
        """
        select target_date, language, max(items_saved)::int as items_saved
        from news_collector_runs
        where project_id = %s and items_saved > 0 and target_date is not null
        group by target_date, language
        order by target_date desc, language
        limit %s
        """,
        (int(project_id), max(1, min(int(limit), 200))),
    ) or []


def count_runs(project_id: int) -> int:
    row = db.fetch_one("select count(*)::int as n from news_collector_runs where project_id = %s", (int(project_id),))
    return int((row or {}).get("n") or 0)


def get_run(run_id: int) -> dict | None:
    return db.fetch_one(f"select {RUN_COLUMNS} from news_collector_runs where id = %s", (int(run_id),))


def list_steps(run_id: int) -> list[dict]:
    return db.fetch_all(
        """
        select step, position, status, detail, error, started_at, finished_at
        from news_collector_steps where news_collector_run_id = %s order by position, id
        """,
        (int(run_id),),
    ) or []


def list_candidates(run_id: int, limit: int = 1000) -> list[dict]:
    return db.fetch_all(
        """
        select candidate_id, topic, origin, query, url, title, publisher, published_at, date_precision,
               screening_decision, included, event_id, selected
        from news_collector_candidates where news_collector_run_id = %s
        order by topic, candidate_id
        limit %s
        """,
        (int(run_id), max(1, min(int(limit), 5000))),
    ) or []


def list_screenings(collection_run_id: str, limit: int = 1000) -> list[dict]:
    return db.fetch_all(
        """
        select id, url, title, topic, decision, included, action, similarity_score, decision_source,
               explanation, created_at
        from collection_run_screenings
        where run_id = %s and subject = 'briefing_candidate'
        order by included asc, decision, similarity_score asc nulls first, id
        limit %s
        """,
        (str(collection_run_id), max(1, min(int(limit), 5000))),
    ) or []


def list_items(run_id: int) -> list[dict]:
    return db.fetch_all(
        """
        select i.rank, i.topic, i.kind, i.origin, i.source_url, i.outcome,
               a.id as article_id, a.url, a.title, a.text, a.published, a.published_at,
               a.published_precision, a.analysis_status
        from news_collector_items i
        join articles a on a.id = i.article_id
        where i.news_collector_run_id = %s
        order by i.rank
        """,
        (int(run_id),),
    ) or []
