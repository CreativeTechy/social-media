"""Per-project collection scheduling, owned by the collector worker.

strata-scraper ran a scheduler coroutine inside the API process that claimed a
due project (atomically clearing `projects.next_run_at`) and then ran the
whole pipeline in that same process. Here the claim is the same atomic
update, but on `project_collection_settings` and in the *same transaction*
as the queued `collection_runs` row it produces: a worker that dies between
"claimed" and "queued" rolls both back, so a due project is never lost and
never started twice. Any worker may claim; the claim and the one-active-run
index decide which one wins. Execution then follows the ordinary queued-run
path (claim_next_run in collector/worker.py), so manual, scheduled and
retried runs share one execution path, one cancellation path and one
recovery path.

The analysis schedule (`projects.last_run_at`) and report scheduling
(`report_schedules`, services/reports/scheduled_reports.py) are separate and
untouched by anything here.

Repeat rules are strata-scraper's: an interval in minutes/hours/days, an
optional weekday filter that only rolls a time forward, and an optional
first run time.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import psycopg

import db

logger = logging.getLogger(__name__)

REPEAT_INTERVAL_UNITS = ("minutes", "hours", "days")
REPEAT_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_INDEX = {day: index for index, day in enumerate(REPEAT_WEEKDAYS)}

SETTINGS_COLUMNS = (
    "project_id, repeat_enabled, repeat_interval_value, repeat_interval_unit, repeat_weekdays, "
    "first_run_at, next_run_at, last_collection_at, last_collection_status, uses_default_sources, "
    "news_collector_enabled, news_collector_language, news_collector_count, news_collector_date, "
    "news_collector_timezone, news_collector_topics, updated_at"
)

DEFAULT_SETTINGS = {
    "repeat_enabled": False,
    "repeat_interval_value": None,
    "repeat_interval_unit": None,
    "repeat_weekdays": [],
    "first_run_at": None,
    "next_run_at": None,
    "last_collection_at": None,
    "last_collection_status": None,
    "uses_default_sources": None,
    "news_collector_enabled": False,
    "news_collector_language": "ar",
    "news_collector_count": 30,
    "news_collector_date": None,
    "news_collector_timezone": "Asia/Beirut",
    "news_collector_topics": None,
}


# --- Repeat rules (ported from strata-scraper projects_store) -----------------

def coerce_datetime(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def validate_weekdays(values) -> list[str]:
    cleaned, seen = [], set()
    for value in values or []:
        text = str(value or "").strip().lower()
        if text in WEEKDAY_INDEX and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return cleaned


def apply_weekday_filter(base_time, weekdays):
    """Roll `base_time` forward (never backward) to the next allowed weekday."""
    if not isinstance(base_time, datetime):
        return base_time
    allowed = {WEEKDAY_INDEX[day] for day in weekdays or [] if day in WEEKDAY_INDEX}
    if not allowed:
        return base_time
    candidate = base_time
    for _ in range(7):
        if candidate.weekday() in allowed:
            return candidate
        candidate += timedelta(days=1)
    return base_time


def validate_repeat_fields(repeat_enabled, interval_value, interval_unit):
    """ValueError on bad input for an enabled schedule; (value, unit) to store."""
    unit = str(interval_unit or "").strip().lower()
    if not repeat_enabled:
        # Keep a previously configured cadence so re-enabling restores it,
        # without failing on garbage for a disabled schedule.
        try:
            value = int(interval_value) if interval_value not in (None, "") else None
        except (TypeError, ValueError):
            value = None
        if value is not None and value <= 0:
            value = None
        return value, (unit if unit in REPEAT_INTERVAL_UNITS else None)
    try:
        value = int(interval_value)
    except (TypeError, ValueError):
        raise ValueError("repeat_interval_value_invalid") from None
    if value <= 0:
        raise ValueError("repeat_interval_value_invalid")
    if unit not in REPEAT_INTERVAL_UNITS:
        raise ValueError("repeat_interval_unit_invalid")
    return value, unit


def compute_next_run_at(base_time, value, unit, weekdays=None):
    if not value or unit not in REPEAT_INTERVAL_UNITS:
        return None
    base_time = coerce_datetime(base_time) or datetime.now(timezone.utc)
    delta = {"minutes": timedelta(minutes=value), "hours": timedelta(hours=value)}.get(unit, timedelta(days=value))
    return apply_weekday_filter(base_time + delta, weekdays)


# --- Settings -----------------------------------------------------------------

def get_settings(project_id: int) -> dict:
    row = db.fetch_one(
        f"select {SETTINGS_COLUMNS} from project_collection_settings where project_id = %s",
        (int(project_id),),
    )
    if row:
        return row
    return {"project_id": int(project_id), **DEFAULT_SETTINGS, "updated_at": None}


def update_schedule(project_id: int, payload: dict) -> dict:
    """Save the repeat schedule. next_run_at is recomputed only when the
    cadence actually changed (strata-scraper's rule), so saving unrelated
    fields never postpones or advances a pending run."""
    payload = payload or {}
    previous = get_settings(project_id)
    repeat_enabled = bool(payload.get("repeat_enabled"))
    value, unit = validate_repeat_fields(
        repeat_enabled, payload.get("repeat_interval_value"), payload.get("repeat_interval_unit"))
    weekdays = validate_weekdays(payload.get("repeat_weekdays"))
    first_run_at = coerce_datetime(payload.get("first_run_at"))
    if payload.get("first_run_at") not in (None, "") and first_run_at is None:
        raise ValueError("first_run_at_invalid")

    next_run_at = previous.get("next_run_at")
    if not repeat_enabled:
        next_run_at = None
    else:
        changed = (
            not previous.get("repeat_enabled")
            or previous.get("repeat_interval_value") != value
            or (previous.get("repeat_interval_unit") or None) != unit
            or list(previous.get("repeat_weekdays") or []) != weekdays
            or previous.get("next_run_at") is None
            or coerce_datetime(previous.get("first_run_at")) != first_run_at
        )
        if changed:
            if first_run_at:
                next_run_at = apply_weekday_filter(first_run_at, weekdays)
            else:
                next_run_at = compute_next_run_at(
                    previous.get("last_collection_at") or datetime.now(timezone.utc), value, unit, weekdays)
    import json

    return db.fetch_one(
        f"""
        insert into project_collection_settings
            (project_id, repeat_enabled, repeat_interval_value, repeat_interval_unit, repeat_weekdays,
             first_run_at, next_run_at)
        values (%s, %s, %s, %s, %s::jsonb, %s, %s)
        on conflict (project_id) do update set
            repeat_enabled = excluded.repeat_enabled,
            repeat_interval_value = excluded.repeat_interval_value,
            repeat_interval_unit = excluded.repeat_interval_unit,
            repeat_weekdays = excluded.repeat_weekdays,
            first_run_at = excluded.first_run_at,
            next_run_at = excluded.next_run_at
        returning {SETTINGS_COLUMNS}
        """,
        (int(project_id), repeat_enabled, value, unit, json.dumps(weekdays), first_run_at, next_run_at),
    )


# --- Worker side --------------------------------------------------------------

def _wants_news_collector(settings: dict) -> bool:
    import config

    return bool(settings.get("news_collector_enabled")) and bool(getattr(config, "COLLECTION_ENABLED", False))


def _release(cur, project_id: int, restore_to, settings: dict) -> None:
    """Give back a claim that did not queue a run: the claimed time when
    another run is in flight (a later tick retries), else one interval on."""
    next_run_at = restore_to or compute_next_run_at(
        datetime.now(timezone.utc), settings.get("repeat_interval_value"),
        settings.get("repeat_interval_unit"), settings.get("repeat_weekdays"))
    cur.execute(
        "update project_collection_settings set next_run_at = %s "
        "where project_id = %s and next_run_at is null and repeat_enabled",
        (next_run_at, int(project_id)),
    )


def claim_due_project(project_id: int) -> dict | None:
    """Claim one due project and queue its run in one transaction.

    Returns the queued run, or None when another worker won the claim, the
    project already has an active run (claim released, retried next tick), or
    there is nothing to collect (rescheduled one interval on)."""
    from services.collection import runs_store

    with db.transaction() as cur:
        # Lock-or-skip, then clear: a competing worker either skips the
        # locked row or, after this commits, no longer finds it due.
        returning = ", ".join(f"pcs.{c.strip()}" for c in SETTINGS_COLUMNS.split(","))
        cur.execute(
            f"""
            with due as (
                select project_id, next_run_at as claimed_from
                from project_collection_settings
                where project_id = %s and repeat_enabled
                  and next_run_at is not null and next_run_at <= now()
                for update skip locked
            )
            update project_collection_settings pcs set next_run_at = null
            from due where pcs.project_id = due.project_id
            returning {returning}, due.claimed_from
            """,
            (int(project_id),),
        )
        settings = cur.fetchone()
        if not settings:
            return None  # another worker claimed it, or it is no longer due
        cur.execute(
            "select count(*) as n from project_sources ps join sources s on s.id = ps.source_id "
            "where ps.project_id = %s and s.enabled",
            (int(project_id),),
        )
        has_sources = bool(cur.fetchone()["n"])
        news_collector = _wants_news_collector(settings)
        if not has_sources and not news_collector:
            _release(cur, project_id, None, settings)
            return None
        try:
            # Savepoint: a lost race on the one-active-run index must only
            # undo the insert, not the claim's release below.
            with cur.connection.transaction():
                return runs_store.create_run(
                    project_id, trigger="schedule", cur=cur,
                    options={"crawl": has_sources, "news_collector": news_collector,
                             "analyze": True, "analysis_scope": "pending"},
                )
        except psycopg.errors.UniqueViolation:
            _release(cur, project_id, settings.get("claimed_from"), settings)
            return None


def queue_due_runs(limit: int = 20) -> list[dict]:
    """Every due project this tick, each claimed independently."""
    due = db.fetch_all(
        "select project_id from project_collection_settings "
        "where repeat_enabled and next_run_at is not null and next_run_at <= now() "
        "order by next_run_at limit %s",
        (int(limit),),
    ) or []
    queued = []
    for row in due:
        try:
            run = claim_due_project(int(row["project_id"]))
        except Exception:
            logger.warning("Could not queue scheduled collection for project %s", row["project_id"], exc_info=True)
            continue
        if run:
            queued.append(run)
    return queued


def record_completion(run: dict) -> None:
    """After a run ends: remember its outcome, and for a repeating project
    whose claim is still outstanding (next_run_at null) schedule the next
    run one interval after now. A manual run does not move the schedule."""
    if not run or run.get("project_id") is None:
        return
    settings = get_settings(run["project_id"])
    if not settings.get("updated_at"):
        return  # no settings row: nothing scheduled, nothing to record
    next_run_at = None
    if settings.get("repeat_enabled") and settings.get("next_run_at") is None:
        next_run_at = compute_next_run_at(
            datetime.now(timezone.utc), settings.get("repeat_interval_value"),
            settings.get("repeat_interval_unit"), settings.get("repeat_weekdays"))
    db.execute(
        """
        update project_collection_settings set
            last_collection_at = coalesce(%s, now()), last_collection_status = %s,
            next_run_at = case when repeat_enabled and next_run_at is null then %s else next_run_at end
        where project_id = %s
        """,
        (run.get("finished_at"), run.get("status"), next_run_at, int(run["project_id"])),
    )
