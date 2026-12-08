"""The collection worker's entry point for the AI News Collector.

    run_news_collector_step(run, *, should_cancel) -> summary dict

`run` is a `collection_runs` row whose `options.news_collector` is true (the
row is re-read for `options` when the caller's dict doesn't carry them). The
step reads the project's News Collector settings
(`project_collection_settings.news_collector_*`), overridden per run by
`options.target_date` / `language` / `count` / `force`, runs the briefing
(runner.py) and saves its items through the collection ingestion contract
under the "news_collector" pseudo source.

It also owns the run's pseudo-source row in `collection_run_sources`
(source_key "news_collector"): created `running` when the step starts and
closed with the step's status (success / empty / failed / cancelled /
skipped), its note and error. Ingestion advances that row's article counters
as items are saved. The caller should not write that row itself.

Gates, in order - each returns without any network access:
  * `options.news_collector` not set -> skipped/not_requested (nothing recorded);
  * COLLECTION_ENABLED false -> skipped/collection_disabled;
  * project gone -> failed/project_not_found;
  * project's news_collector_enabled false -> skipped/project_not_enabled;
  * bad date/language/count/timezone -> failed/invalid_settings;
  * target day outside the project's start/end dates -> skipped/outside_project_window;
  * a successful briefing for the same project/day/language within
    NEWS_COLLECTOR_REFRESH_HOURS and no `force` -> skipped/recent_success.

Idempotent per run: a second call for a run whose briefing already finished
success/empty returns that result without doing anything; any other earlier
attempt (failed, cancelled, interrupted) is re-run on the same briefing row,
and re-saving an item it already saved is a no-op in ingestion.

`should_cancel()` is checked before every step and inside the per-topic /
per-batch loops; when it turns true the step returns status `cancelled`
(nothing written after that point). It is also a good place for the caller
to heartbeat - a briefing on a local model can take many minutes.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable

import config
import db
from services.news_collector import news_collector_store as store
from services.news_collector import screening, settings_store
from services.news_collector.discovery import active_provider
from services.news_collector.language import SUPPORTED_OUTPUT_LANGUAGES
from services.news_collector.runner import (
    NEWS_COLLECTOR_SOURCE_NAME,
    BriefingRun,
    NewsCollectorCancelled,
    NewsCollectorSettings,
    RunNotActive,
    pseudo_source,
)
from services.news_collector.topics import topics_for_project
from services.news_collector.window import InvalidNewsCollectorDate, coerce_date, resolve_target_date
from services.collection.ingest import NEWS_COLLECTOR_SOURCE_KEY, NEWS_COLLECTOR_SOURCE_TYPE

logger = logging.getLogger(__name__)

SUMMARY_KEYS = ("status", "reason", "candidates", "screened", "dropped", "saved",
                "articles_new", "articles_existing", "error")
# A finished briefing in one of these is returned as-is on a repeat call.
DONE_STATUSES = ("success", "empty")


def resolve_settings(settings: dict, *, target_date=None, language=None, count=None) -> NewsCollectorSettings:
    """Per-run overrides on top of the project's saved settings. Raises
    InvalidNewsCollectorDate / ValueError for a bad date, language or count."""
    tz_name = settings.get("news_collector_timezone") or config.NEWS_COLLECTOR_DEFAULT_TIMEZONE
    lang = str(language or settings.get("news_collector_language") or settings_store.DEFAULT_LANGUAGE).strip().lower()
    if lang not in SUPPORTED_OUTPUT_LANGUAGES:
        raise ValueError(f"Unsupported news collector language: {lang!r}")
    try:
        n = int(count if count not in (None, "") else settings.get("news_collector_count") or settings_store.DEFAULT_COUNT)
    except (TypeError, ValueError) as exc:
        raise ValueError("News collector count must be a number.") from exc
    if not 1 <= n <= settings_store.MAX_COUNT:
        raise ValueError(f"News collector count must be between 1 and {settings_store.MAX_COUNT}.")
    day = resolve_target_date(target_date or settings.get("news_collector_date"), tz_name)
    return NewsCollectorSettings(target_date=day, language=lang, count=n, timezone=tz_name)


def _summary(status: str, reason: str, *, briefing: dict | None = None, error: str | None = None, **counts) -> dict:
    summary = {
        "status": status,
        "reason": reason,
        "candidates": int(counts.get("candidates") or 0),
        "screened": int(counts.get("screened") or 0),
        "dropped": int(counts.get("dropped") or 0),
        "saved": int(counts.get("saved") or 0),
        "articles_new": int(counts.get("articles_new") or 0),
        "articles_existing": int(counts.get("articles_existing") or 0),
        "error": error or None,
    }
    summary["news_collector_run_id"] = (briefing or {}).get("id")
    return summary


def _summary_from_row(row: dict) -> dict:
    return _summary(
        row["status"], row.get("reason") or "", briefing=row, error=row.get("error"),
        candidates=row.get("candidates_found"), screened=row.get("candidates_screened"),
        dropped=row.get("candidates_dropped"), saved=row.get("items_saved"),
        articles_new=row.get("articles_new"), articles_existing=row.get("articles_existing"),
    )


def _run_options(run: dict) -> dict:
    options = run.get("options")
    if options is None:
        row = db.fetch_one("select options from collection_runs where id = %s", (str(run["id"]),))
        options = (row or {}).get("options")
    return options if isinstance(options, dict) else {}


def _open_source_row(run_id: str, project_id: int | None) -> None:
    source = pseudo_source(project_id or 0)
    db.execute(
        """
        insert into collection_run_sources (run_id, source_key, source_url, source_name, source_type, status, started_at)
        values (%s, %s, %s, %s, %s, 'running', now())
        on conflict (run_id, source_key) do update set
            status = 'running', error = null, fetch_note = null, finished_at = null,
            started_at = coalesce(collection_run_sources.started_at, now())
        """,
        (run_id, NEWS_COLLECTOR_SOURCE_KEY, source["url"], NEWS_COLLECTOR_SOURCE_NAME, NEWS_COLLECTOR_SOURCE_TYPE),
    )


def _close_source_row(run_id: str, status: str, *, note: str | None, error: str | None,
                      dropped: int = 0, rejected: int = 0) -> None:
    try:
        db.execute(
            """
            update collection_run_sources set status = %s, fetch_note = %s, error = %s,
                content_filtered = %s, rejected = %s, finished_at = now()
            where run_id = %s and source_key = %s
            """,
            (status, (note or None) and note[:1000], (error or None) and error[:2000], int(dropped), int(rejected),
             run_id, NEWS_COLLECTOR_SOURCE_KEY),
        )
    except Exception:
        logger.warning("news collector: could not close the run-source row for run %s", run_id, exc_info=True)


def _record_outcome_only(run_id: str, project_id: int | None, status: str, reason: str, note: str,
                         **fields) -> dict:
    """A briefing that ended before doing any work: still recorded (history
    and the run's source row say why), with no step rows."""
    briefing = store.start_attempt(run_id, project_id)
    _open_source_row(run_id, project_id)
    briefing = store.update_run(
        briefing["id"], status=status, stage="done", reason=reason, note=note,
        finished_at=datetime.now(timezone.utc), **fields,
    ) or briefing
    _close_source_row(run_id, status, note=note, error=None)
    return _summary(status, reason, briefing=briefing)


def _project(project_id) -> dict | None:
    if project_id is None:
        return None
    return db.fetch_one("select id, name, start_date, end_date from projects where id = %s", (int(project_id),))


def _outside_project_window(project: dict, day) -> bool:
    start = coerce_date(project.get("start_date"))
    end = coerce_date(project.get("end_date"))
    return bool((start and day < start) or (end and day > end))


def run_news_collector_step(run: dict, *, should_cancel: Callable[[], bool]) -> dict:
    """Run (or return the already finished) News Collector briefing of one
    collection run. See the module docstring for the contract."""
    run_id = str(run["id"])
    project_id = run.get("project_id")
    project_id = int(project_id) if project_id is not None else None
    options = _run_options(run)
    if not options.get("news_collector"):
        return _summary("skipped", "not_requested")

    existing = store.get_by_collection_run(run_id)
    if existing and existing["status"] in DONE_STATUSES:
        return _summary_from_row(existing)

    if not config.COLLECTION_ENABLED:
        return _record_outcome_only(run_id, project_id, "skipped", "collection_disabled",
                                    "Online collection is disabled (COLLECTION_ENABLED=false).")
    project = _project(project_id)
    if not project:
        return _record_outcome_only(run_id, None, "failed", "project_not_found", "Project not found.")
    saved_settings = settings_store.get_settings(project_id)
    if not saved_settings.get("news_collector_enabled"):
        return _record_outcome_only(run_id, project_id, "skipped", "project_not_enabled",
                                    "The AI News Collector is not enabled for this project.")
    try:
        settings = resolve_settings(
            saved_settings,
            target_date=options.get("target_date"),
            language=options.get("language"),
            count=options.get("count"),
        )
    except (InvalidNewsCollectorDate, ValueError) as exc:
        return _record_outcome_only(run_id, project_id, "failed", "invalid_settings", str(exc))
    run_fields = dict(target_date=settings.target_date, language=settings.language, timezone=settings.timezone,
                      requested_count=settings.count, force=bool(options.get("force")))
    if _outside_project_window(project, settings.target_date):
        return _record_outcome_only(
            run_id, project_id, "skipped", "outside_project_window",
            f"{settings.target_date.isoformat()} is outside the project's date window.", **run_fields)
    if should_cancel():
        return _record_outcome_only(run_id, project_id, "cancelled", "cancelled", "Cancelled before it started.",
                                    **run_fields)

    briefing = store.start_attempt(run_id, project_id)
    _open_source_row(run_id, project_id)
    topics = topics_for_project(saved_settings)
    store.update_run(briefing["id"], **run_fields, discovery_provider=active_provider(),
                     topics=[topic.to_dict() for topic in topics])

    if not options.get("force"):
        recent = store.find_recent_success(project_id, settings.target_date, settings.language,
                                           hours=config.NEWS_COLLECTOR_REFRESH_HOURS, exclude_id=briefing["id"])
        if recent:
            note = (f"Reused the briefing from {recent['started_at']:%Y-%m-%d %H:%M} UTC "
                    f"({recent['items_saved']} items); refreshes after {config.NEWS_COLLECTOR_REFRESH_HOURS}h.")
            row = store.update_run(briefing["id"], status="skipped", stage="done", reason="recent_success",
                                   note=note, reused_run_id=recent["id"],
                                   finished_at=datetime.now(timezone.utc)) or briefing
            _close_source_row(run_id, "skipped", note=note, error=None)
            return _summary("skipped", "recent_success", briefing=row)

    if not topics:
        note = "No News Collector topics are configured."
        row = store.update_run(briefing["id"], status="failed", stage="done", reason="no_topics", note=note,
                               finished_at=datetime.now(timezone.utc)) or briefing
        _close_source_row(run_id, "failed", note=note, error=None)
        return _summary("failed", "no_topics", briefing=row)

    # A re-executed briefing screens its candidates anew.
    screening.clear_run_screenings(run_id)
    briefing_run = BriefingRun(project_id=project_id, collection_run_id=run_id, briefing_id=briefing["id"],
                               settings=settings, topics=topics, should_cancel=should_cancel)
    outcome = briefing_run.outcome
    error = None
    try:
        briefing_run.execute()
    except (NewsCollectorCancelled, RunNotActive) as exc:
        outcome.status = "cancelled"
        outcome.reason = "cancelled" if isinstance(exc, NewsCollectorCancelled) else "run_not_active"
        outcome.note = "News Collector cancelled." if isinstance(exc, NewsCollectorCancelled) \
            else "The collection run stopped being active while the briefing ran."
    except Exception as exc:
        logger.exception("news collector: briefing failed for project %s run %s", project_id, run_id)
        outcome.status, outcome.reason = "failed", "error"
        outcome.note = "News Collector failed."
        error = f"{type(exc).__name__}: {exc}"

    errors = ([error] if error else []) + outcome.errors
    error_text = "\n".join(errors[:20]) or None
    row = store.update_run(
        briefing["id"],
        status=outcome.status, stage="done", reason=outcome.reason, note=outcome.note, error=error_text,
        candidates_found=outcome.candidates, candidates_discovered=outcome.discovered,
        candidates_screened=outcome.screened, candidates_excluded=outcome.excluded,
        candidates_dropped=outcome.dropped, items_written=outcome.written, items_rejected=outcome.rejected,
        items_saved=outcome.saved, articles_new=outcome.articles_new, articles_existing=outcome.articles_existing,
        llm_calls=briefing_run.llm.calls, search_calls=briefing_run.stats.calls,
        finished_at=datetime.now(timezone.utc),
    ) or briefing
    _close_source_row(run_id, outcome.status, note=outcome.note, error=error_text,
                      dropped=outcome.dropped, rejected=outcome.rejected)
    logger.info(
        "news collector: project=%s run=%s date=%s lang=%s status=%s reason=%s saved=%s candidates=%s llm_calls=%s",
        project_id, run_id, settings.target_date, settings.language, outcome.status, outcome.reason,
        outcome.saved, outcome.candidates, briefing_run.llm.calls,
    )
    return _summary_from_row(row)
