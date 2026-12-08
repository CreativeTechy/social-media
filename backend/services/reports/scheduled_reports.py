"""Scheduled PDF reports: the Incidents, Events, Newspaper and Sunday Report
pages' exports generated on a timetable (migrations/0070_report_schedules.sql,
newspaper kind from 0071 - its edition is written first when the day has
none - and sunday_report from 0073, Monday 18:00 over the previous week, its
missing daily editions written first) and saved under
storage/scheduled_reports/, listed on Admin > Scheduled reports.

Times and the days a report covers are wall-clock in REPORT_TIMEZONE. A
schedule runs once per project in its `project_ids`, in that schedule's
`locale`. Nothing leaves the machine: the PDFs stay on disk and are
downloaded from the admin page.

The scheduler is a daemon thread in the backend process (start_scheduler(),
from main.py's startup) that wakes every TICK_SECONDS. For each enabled
schedule it takes the most recent occurrence at or before now - so a backend
that was down at 08:00 still produces that morning's report when it comes
back, but never a backlog of older ones - and, for every project that has no
run for it yet, claims the occurrence by inserting its run row. The partial
unique index on (schedule, project, scheduled_for) makes that claim
idempotent, so a restart or a second process never generates it twice.
Occurrences before `active_since` (when the schedule was last enabled) are
skipped, so switching a schedule on at 10:00 doesn't fire the 08:00 it was
off for. Reports are generated one at a time (_generate_lock): each one can
hold the local model for minutes translating titles."""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import config
import db
from core.logging import reset_job_id, set_job_id
from services.events.builtin_labels import event_type_labels
from services.projects.projects_store import get_project, list_projects
from services.reports import page_exports
from services.reports.report_data import report_timezone

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
STORAGE_DIR = BASE_DIR.parent / "storage"
REPORTS_DIR = STORAGE_DIR / "scheduled_reports"

TICK_SECONDS = 30
# A run still "running" after this long died with its process.
STALE_RUN_MINUTES = 180
LOCALES = ("en", "ar")
RUN_PAGE_MAX = 100
# A failed run's `error` is one of these codes (the admin page words them):
# generation_failed, project_missing, interrupted (stale), restarted.

# How many of a schedule's latest runs the admin page's status strip shows.
RECENT_RUNS = 8

_SCHEDULE_COLUMNS = ("id, key, kind, cadence, weekday, run_time, period, event_type, locale, project_ids, "
                     "enabled, active_since, updated_at")
_RUN_COLUMNS = ("r.id, r.schedule_id, r.project_id, p.name as project_name, r.period_start, r.period_end, "
                "r.scheduled_for, r.trigger, r.status, r.item_count, r.filename, r.file_size, r.error, "
                "r.started_at, r.finished_at")

_generate_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None


class ScheduleNotFound(LookupError):
    pass


class ScheduleBusy(RuntimeError):
    pass


# Project visibility: the readers/writers below take `visible_ids`, the
# caller's services/auth/authz.visible_project_ids_or_none() - None for a
# full-access user (no restriction), else the ids of the projects they are
# linked to. Schedules themselves are global, but their projects, runs and
# PDFs are project data, so a settings.view/update user only ever sees, picks,
# runs or downloads the projects they can see.

def _visible(project_id, visible_ids) -> bool:
    if visible_ids is None:
        return True
    return project_id is not None and int(project_id) in {int(pid) for pid in visible_ids}


def _run_scope(visible_ids, alias: str = "r") -> tuple[str, tuple]:
    """A SQL condition limiting runs to visible projects (always true when
    unrestricted; a run whose project was deleted is visible only then)."""
    if visible_ids is None:
        return "true", ()
    return f"{alias}.project_id = any(%s)", ([int(pid) for pid in visible_ids],)


# --- Timing -------------------------------------------------------------------

def _run_time(schedule: dict) -> dtime:
    value = schedule["run_time"]
    if isinstance(value, dtime):
        return value
    return dtime.fromisoformat(str(value))


def _matches_day(schedule: dict, day: date) -> bool:
    return schedule["cadence"] != "weekly" or day.isoweekday() == int(schedule["weekday"])


def latest_occurrence(schedule: dict, now: datetime) -> datetime | None:
    """The most recent time at or before `now` (aware, in REPORT_TIMEZONE)
    the schedule was due."""
    run_time = _run_time(schedule)
    for back in range(8):
        day = now.date() - timedelta(days=back)
        if not _matches_day(schedule, day):
            continue
        candidate = datetime.combine(day, run_time, tzinfo=now.tzinfo)
        if candidate <= now:
            return candidate
    return None


def next_occurrence(schedule: dict, now: datetime) -> datetime:
    """The first time after `now` the schedule is due."""
    run_time = _run_time(schedule)
    for ahead in range(9):
        day = now.date() + timedelta(days=ahead)
        if not _matches_day(schedule, day):
            continue
        candidate = datetime.combine(day, run_time, tzinfo=now.tzinfo)
        if candidate > now:
            return candidate
    raise ValueError("schedule has no next occurrence")


def period_for(schedule: dict, occurrence: datetime) -> tuple[date, date]:
    """The inclusive days the report due at `occurrence` covers: that day,
    the day before, or the whole Monday..Sunday week before its own."""
    day = occurrence.date()
    period = schedule["period"]
    if period == "same_day":
        return day, day
    if period == "previous_day":
        previous = day - timedelta(days=1)
        return previous, previous
    if period == "previous_week":
        this_monday = day - timedelta(days=day.isoweekday() - 1)
        return this_monday - timedelta(days=7), this_monday - timedelta(days=1)
    raise ValueError(f"unknown period {period!r}")


def _now() -> datetime:
    return datetime.now(report_timezone())


# --- Reading ------------------------------------------------------------------

def _schedules() -> list[dict]:
    return db.fetch_all(f"select {_SCHEDULE_COLUMNS} from report_schedules order by id")


def _schedule(schedule_id: int) -> dict:
    row = db.fetch_one(f"select {_SCHEDULE_COLUMNS} from report_schedules where id = %s", (int(schedule_id),))
    if not row:
        raise ScheduleNotFound(schedule_id)
    return row


def eligible_projects(visible_ids=None) -> list[dict]:
    """Projects a schedule can target: opinion-monitor ones (a competitor
    study has no incidents, events or newspaper), limited to `visible_ids` when given."""
    return [project for project in list_projects()
            if (project.get("mode") or "sentiment") != "competitor" and _visible(project.get("id"), visible_ids)]


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _shape_run(row: dict) -> dict:
    return {
        "id": row["id"],
        "schedule_id": row["schedule_id"],
        "project_id": row["project_id"],
        "project_name": row.get("project_name"),
        "period_start": _iso(row["period_start"]),
        "period_end": _iso(row["period_end"]),
        "scheduled_for": _iso(row["scheduled_for"]),
        "trigger": row["trigger"],
        "status": row["status"],
        "item_count": row["item_count"],
        "filename": row["filename"],
        "file_size": row["file_size"],
        "error": row["error"],
        "started_at": _iso(row["started_at"]),
        "finished_at": _iso(row["finished_at"]),
    }


def _shape_schedule(schedule: dict, *, now: datetime, project_ids: set[int], recent: list[dict],
                    running: int) -> dict:
    targets = [int(pid) for pid in (schedule["project_ids"] or []) if int(pid) in project_ids]
    upcoming = None
    if schedule["enabled"] and targets:
        occurrence = next_occurrence(schedule, now)
        start, end = period_for(schedule, occurrence)
        upcoming = {"at": occurrence.isoformat(), "period_start": start.isoformat(), "period_end": end.isoformat()}
    return {
        "id": schedule["id"],
        "key": schedule["key"],
        "kind": schedule["kind"],
        "cadence": schedule["cadence"],
        "weekday": schedule["weekday"],
        "run_time": _run_time(schedule).strftime("%H:%M"),
        "period": schedule["period"],
        "event_type": schedule["event_type"],
        "locale": schedule["locale"],
        "project_ids": targets,
        "enabled": bool(schedule["enabled"]),
        "next_run": upcoming,
        "last_run": _shape_run(recent[0]) if recent else None,
        "recent_runs": [_shape_run(row) for row in recent],
        "running": running,
        "updated_at": _iso(schedule.get("updated_at")),
    }


def list_schedules(now: datetime | None = None, *, visible_ids=None) -> dict:
    """Every schedule with its next due time and its RECENT_RUNS latest runs
    (newest first), the projects a schedule can target, and how many reports
    were generated or failed over the last 7 days - projects and runs limited
    to `visible_ids` (None = no restriction)."""
    now = now or _now()
    _expire_stale_runs()
    projects = eligible_projects(visible_ids)
    project_ids = {int(project["id"]) for project in projects}
    scope_sql, scope_params = _run_scope(visible_ids)
    recent: dict[int, list[dict]] = {}
    for row in db.fetch_all(
        f"""
        select * from (
            select {_RUN_COLUMNS},
                   row_number() over (partition by r.schedule_id order by r.started_at desc, r.id desc) as position
            from report_schedule_runs r left join projects p on p.id = r.project_id
            where {scope_sql}
        ) ranked
        where position <= %s
        order by schedule_id, position
        """,
        (*scope_params, RECENT_RUNS),
    ):
        recent.setdefault(row["schedule_id"], []).append(row)
    running = {
        row["schedule_id"]: int(row["running"]) for row in db.fetch_all(
            "select schedule_id, count(*) as running from report_schedule_runs r "
            f"where status = 'running' and {scope_sql} group by schedule_id",
            scope_params,
        )
    }
    week = {
        row["status"]: int(row["total"]) for row in db.fetch_all(
            "select status, count(*) as total from report_schedule_runs r "
            f"where started_at > now() - interval '7 days' and {scope_sql} group by status",
            scope_params,
        )
    }
    return {
        "timezone": config.REPORT_TIMEZONE,
        "now": now.isoformat(),
        "projects": [{"id": int(project["id"]), "name": project.get("name") or ""} for project in projects],
        "last_7_days": {"done": week.get("done", 0), "failed": week.get("failed", 0)},
        "schedules": [
            _shape_schedule(schedule, now=now, project_ids=project_ids, recent=recent.get(schedule["id"], []),
                            running=running.get(schedule["id"], 0))
            for schedule in _schedules()
        ],
    }


def list_runs(schedule_id: int, *, limit: int = 20, offset: int = 0, visible_ids=None) -> dict:
    _schedule(schedule_id)
    limit = max(1, min(int(limit), RUN_PAGE_MAX))
    offset = max(0, int(offset))
    scope_sql, scope_params = _run_scope(visible_ids)
    rows = db.fetch_all(
        f"""
        select {_RUN_COLUMNS}
        from report_schedule_runs r left join projects p on p.id = r.project_id
        where r.schedule_id = %s and {scope_sql}
        order by r.started_at desc, r.id desc
        limit %s offset %s
        """,
        (int(schedule_id), *scope_params, limit, offset),
    )
    total = db.fetch_one(
        f"select count(*) as total from report_schedule_runs r where r.schedule_id = %s and {scope_sql}",
        (int(schedule_id), *scope_params),
    )
    return {"runs": [_shape_run(row) for row in rows], "total": int((total or {}).get("total") or 0)}


def run_file(run_id: int, *, visible_ids=None) -> tuple[Path, str] | None:
    """(path on disk, download name) of a finished run's PDF, or None - also
    None when the run's project isn't in `visible_ids`."""
    row = db.fetch_one(
        "select project_id, file_path, filename from report_schedule_runs where id = %s and status = 'done'",
        (int(run_id),),
    )
    if not row or not row.get("file_path") or not _visible(row.get("project_id"), visible_ids):
        return None
    path = (STORAGE_DIR / row["file_path"]).resolve()
    if REPORTS_DIR.resolve() not in path.parents or not path.is_file():
        return None
    return path, row["filename"] or path.name


# --- Editing ------------------------------------------------------------------

def update_schedule(schedule_id: int, payload: dict, user: dict | None, *, visible_ids=None) -> dict:
    """Changes what an operator may change: `enabled`, `locale` and
    `project_ids`. Re-enabling a schedule restarts it from now (active_since).
    `project_ids` may name only projects in `visible_ids`; projects already on
    the schedule that the caller can't see are kept, not dropped."""
    current = _schedule(schedule_id)
    sets, params = [], []
    if "enabled" in payload:
        enabled = payload["enabled"]
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        sets.append("enabled = %s")
        params.append(enabled)
        if enabled and not current["enabled"]:
            sets.append("active_since = now()")
    if "locale" in payload:
        locale = str(payload["locale"] or "").strip().lower()
        if locale not in LOCALES:
            raise ValueError(f"locale must be one of: {', '.join(LOCALES)}.")
        sets.append("locale = %s")
        params.append(locale)
    if "project_ids" in payload:
        raw = payload["project_ids"]
        if not isinstance(raw, list):
            raise ValueError("project_ids must be a list.")
        try:
            wanted = list(dict.fromkeys(int(pid) for pid in raw))
        except (TypeError, ValueError):
            raise ValueError("project_ids must be project ids.") from None
        allowed = {int(project["id"]) for project in eligible_projects(visible_ids)}
        unknown = [pid for pid in wanted if pid not in allowed]
        if unknown:
            raise ValueError(f"Unknown or ineligible project(s): {', '.join(map(str, unknown))}.")
        hidden = [int(pid) for pid in (current["project_ids"] or []) if not _visible(pid, visible_ids)]
        sets.append("project_ids = %s")
        params.append(list(dict.fromkeys([*wanted, *hidden])))
    if not sets:
        raise ValueError("Nothing to change.")
    sets.append("updated_by = %s")
    params.append((user or {}).get("id"))
    db.execute(f"update report_schedules set {', '.join(sets)} where id = %s", (*params, int(schedule_id)))
    logger.info("Report schedule %s updated (%s)", current["key"], ", ".join(sorted(payload)))
    return next(item for item in list_schedules(visible_ids=visible_ids)["schedules"]
                if item["id"] == int(schedule_id))


# --- Running ------------------------------------------------------------------

def _expire_stale_runs() -> None:
    db.execute(
        """
        update report_schedule_runs
        set status = 'failed', error = 'interrupted', finished_at = now()
        where status = 'running' and started_at < now() - make_interval(mins => %s)
        """,
        (STALE_RUN_MINUTES,),
    )


def _mark_interrupted_runs() -> None:
    """At startup: a run still 'running' belonged to the process that just
    died - this backend runs as a single uvicorn process."""
    db.execute(
        """
        update report_schedule_runs
        set status = 'failed', error = 'restarted', finished_at = now()
        where status = 'running'
        """
    )


def _filters(schedule: dict, start: date, end: date) -> dict:
    if schedule["kind"] in ("newspaper", "sunday_report"):
        return {}
    if schedule["kind"] == "incidents":
        return {"conflicts_only": False, "query": None, "event_types": [], "date_from": start, "date_to": end}
    return {"event_type": schedule["event_type"] or None, "date": f"{start.isoformat()}..{end.isoformat()}",
            "place": None, "search": None}


def _finish(run_id: int, **fields) -> None:
    columns = ", ".join(f"{name} = %s" for name in fields)
    db.execute(f"update report_schedule_runs set {columns}, finished_at = now() where id = %s",
               (*fields.values(), int(run_id)))


def generate_run(run_id: int, schedule: dict, project_id: int, start: date, end: date) -> None:
    """Builds one run's PDF and records the outcome on its row. Never raises."""
    token = set_job_id(f"report-schedule-run-{run_id}")
    try:
        with _generate_lock:
            project = get_project(project_id)
            if not project:
                _finish(run_id, status="failed", error="project_missing")
                return
            locale = schedule["locale"] if schedule["locale"] in LOCALES else "en"
            labels = event_type_labels(locale)
            filters = _filters(schedule, start, end)
            stats: dict = {}
            logger.info("Scheduled report %s started for project %s (%s..%s)",
                        schedule["key"], project_id, start, end)
            if schedule["kind"] == "incidents":
                pdf_bytes, filename = page_exports.build_incidents_pdf(project, filters, locale, labels, stats=stats)
            elif schedule["kind"] == "newspaper":
                # A daily schedule's period is one day; a weekly one's is a
                # Monday-Sunday week, which is exactly a weekly edition.
                from services.reports import newspaper
                kind = "week" if schedule["cadence"] == "weekly" else "day"
                period = newspaper.Period(kind, newspaper.week_start(start) if kind == "week" else end)
                pdf_bytes, filename = page_exports.build_newspaper_pdf(project, locale, period=period, stats=stats)
            elif schedule["kind"] == "sunday_report":
                # Always the Monday-Sunday week the period covers; its missing
                # daily editions are written first.
                from services.reports import newspaper
                week = newspaper.Period("week", newspaper.week_start(start))
                pdf_bytes, filename = page_exports.build_sunday_report_pdf(project, locale, week=week, stats=stats)
            else:
                pdf_bytes, filename = page_exports.build_events_pdf(project, filters, locale, labels, {},
                                                                    stats=stats)
            directory = REPORTS_DIR / schedule["key"] / str(int(project_id))
            directory.mkdir(parents=True, exist_ok=True)
            disk_path = directory / f"{int(run_id)}-{filename}"
            disk_path.write_bytes(pdf_bytes)
            _finish(run_id, status="done", filename=filename, file_path=str(disk_path.relative_to(STORAGE_DIR)),
                    file_size=len(pdf_bytes), item_count=stats.get("count"))
            logger.info("Scheduled report %s finished for project %s (%s items)",
                        schedule["key"], project_id, stats.get("count"))
    except Exception:
        logger.exception("Scheduled report %s failed for project %s", schedule.get("key"), project_id)
        try:
            _finish(run_id, status="failed", error="generation_failed")
        except Exception:
            logger.warning("Could not record the failure of scheduled report run %s", run_id, exc_info=True)
    finally:
        reset_job_id(token)


def _claimed_projects(schedule_id: int, occurrence: datetime) -> set[int]:
    rows = db.fetch_all(
        "select project_id from report_schedule_runs "
        "where schedule_id = %s and scheduled_for = %s and trigger = 'schedule' and project_id is not null",
        (int(schedule_id), occurrence),
    )
    return {int(row["project_id"]) for row in rows}


def _claim(schedule: dict, project_id: int, occurrence: datetime, start: date, end: date) -> int | None:
    row = db.execute(
        """
        insert into report_schedule_runs (schedule_id, project_id, period_start, period_end, scheduled_for, trigger)
        values (%s, %s, %s, %s, %s, 'schedule')
        on conflict (schedule_id, project_id, scheduled_for) where trigger = 'schedule' do nothing
        returning id
        """,
        (int(schedule["id"]), int(project_id), start, end, occurrence),
    )
    return int(row["id"]) if row else None


def run_due(now: datetime | None = None) -> int:
    """Generates every report that is due and not yet claimed. Returns how
    many it started."""
    now = now or _now()
    _expire_stale_runs()
    started = 0
    existing = None
    for schedule in _schedules():
        if _stop.is_set():
            break
        if not schedule["enabled"] or not schedule["project_ids"]:
            continue
        occurrence = latest_occurrence(schedule, now)
        if occurrence is None or occurrence <= schedule["active_since"]:
            continue
        claimed = _claimed_projects(schedule["id"], occurrence)
        pending = [int(pid) for pid in schedule["project_ids"] if int(pid) not in claimed]
        if not pending:
            continue
        if existing is None:
            existing = {int(project["id"]) for project in eligible_projects()}
        start, end = period_for(schedule, occurrence)
        for project_id in pending:
            if project_id not in existing or _stop.is_set():
                continue
            run_id = _claim(schedule, project_id, occurrence, start, end)
            if run_id is None:
                continue
            started += 1
            generate_run(run_id, schedule, project_id, start, end)
    return started


def run_now(schedule_id: int, user: dict | None, now: datetime | None = None, *, visible_ids=None) -> dict:
    """Generates the schedule's most recent report again for each of its
    projects the caller can see (`visible_ids`), in the background (a
    'manual' run, beside the scheduled ones). Refused while one of this
    schedule's runs is still going."""
    schedule = _schedule(schedule_id)
    now = now or _now()
    _expire_stale_runs()
    allowed = {int(project["id"]) for project in eligible_projects(visible_ids)}
    targets = [int(pid) for pid in (schedule["project_ids"] or []) if int(pid) in allowed]
    if not targets:
        raise ValueError("Pick at least one project for this schedule first.")
    busy = db.fetch_one(
        "select count(*) as running from report_schedule_runs where schedule_id = %s and status = 'running'",
        (int(schedule_id),),
    )
    if int((busy or {}).get("running") or 0):
        raise ScheduleBusy(schedule_id)
    occurrence = latest_occurrence(schedule, now) or now
    start, end = period_for(schedule, occurrence)
    run_ids = []
    for project_id in targets:
        row = db.execute(
            """
            insert into report_schedule_runs
                (schedule_id, project_id, period_start, period_end, scheduled_for, trigger, triggered_by)
            values (%s, %s, %s, %s, %s, 'manual', %s)
            returning id
            """,
            (int(schedule_id), project_id, start, end, occurrence, (user or {}).get("id")),
        )
        run_ids.append((int(row["id"]), project_id))

    def work():
        for run_id, project_id in run_ids:
            generate_run(run_id, schedule, project_id, start, end)

    threading.Thread(target=work, name=f"report-schedule-{schedule['key']}", daemon=True).start()
    logger.info("Report schedule %s run on demand for %s project(s)", schedule["key"], len(run_ids))
    return {"run_ids": [run_id for run_id, _ in run_ids], "period_start": start.isoformat(),
            "period_end": end.isoformat()}


# --- Scheduler thread -----------------------------------------------------------

def _loop() -> None:
    # A short first wait lets startup (migrations, geocoder warm-up) settle.
    delay = 10
    while not _stop.wait(delay):
        delay = TICK_SECONDS
        try:
            run_due()
        except Exception:
            logger.warning("Scheduled reports tick failed", exc_info=True)


def start_scheduler() -> bool:
    """Starts the scheduler thread once per process (SCHEDULED_REPORTS_ENABLED)."""
    global _thread
    if not config.SCHEDULED_REPORTS_ENABLED or not config.DATABASE_URL:
        logger.info("Scheduled reports are off (SCHEDULED_REPORTS_ENABLED=false or no database).")
        return False
    if _thread is not None and _thread.is_alive():
        return True
    try:
        _mark_interrupted_runs()
    except Exception:
        logger.warning("Could not reset interrupted scheduled report runs", exc_info=True)
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="report-scheduler", daemon=True)
    _thread.start()
    logger.info("Scheduled reports started (timezone %s, every %ss)", config.REPORT_TIMEZONE, TICK_SECONDS)
    return True


def stop_scheduler() -> None:
    _stop.set()
