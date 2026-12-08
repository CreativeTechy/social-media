"""On-demand (re)analysis for a single stored article.

This is the "run the analysis pipeline on this article again" primitive.
Two callers sit on top of it: the FastAPI layer (main.py, the project
document endpoints) queues it via BackgroundTasks for one-off retries, and
services/pipeline/pipeline.py drives it in bulk as a tracked analysis run.
It always runs in-process - a single article is seconds of model calls, not
work that needs its own process.
"""

from __future__ import annotations

from datetime import datetime, timezone

import db
from analysis.orchestrator import analyze_article
from core.logging import reset_run_id, set_run_id
from services.articles.analysis_defaults import FATAL_ANALYSIS_ERRORS
from services.articles.article_analyses import ensure_adhoc_snapshot_run, record_analysis_snapshot
from services.articles.store import save_articles
from services.common.api_errors import is_database_error
from services.common.stored_messages import exception_code
from services.geo.article_locations import locate_after_analysis
import logging

logger = logging.getLogger(__name__)

# source_provenance carries `original_url` (a JSONL record's own url, or an
# LLM split's document-level "Original publisher URL") - store.py's
# _resolved_publisher_url() prefers it over `url` (which is itself synthetic,
# document://project-document/<id>/article/<candidate>, for an LLM split with
# no such override) when (re)computing `verified`/`source_domain`. Without it
# here, a reanalysis pass would resolve off the synthetic `url` instead and
# blank out both fields the very first time an approved candidate is
# reanalyzed - see test_reanalyze.py's ArticleSourceFieldsTests and
# ReanalyzeArticleTests.test_reanalysis_carries_source_provenance_into_the_saved_article.
ARTICLE_SOURCE_FIELDS = (
    "id", "url", "source", "source_url", "title", "author", "published", "text",
    "source_provenance",
)


def load_article_for_reanalysis(article_id: int) -> dict | None:
    return db.fetch_one(
        "select {} from articles where id = %s".format(", ".join(ARTICLE_SOURCE_FIELDS)),
        (article_id,),
    )


def mark_processing(article_id: int) -> None:
    """Best-effort - if analysis_status doesn't exist yet (pre-migration),
    this silently no-ops rather than blocking the reanalysis itself."""
    try:
        db.execute(
            "update articles set analysis_status = 'processing' where id = %s",
            (article_id,),
        )
    except Exception:
        logger.debug("mark_processing(): ignored error, using fallback", exc_info=True)
        pass


def mark_reprocess_requested(article_id: int) -> str:
    """Stamp reprocess_requested_at (audit marker: "a fresh analysis was
    explicitly requested at X") and flip analysis_status to processing.
    Returns the timestamp used, even if the write itself silently no-ops
    on a pre-migration database missing these columns."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        db.execute(
            "update articles set reprocess_requested_at = %s, analysis_status = 'processing' where id = %s",
            (now, article_id),
        )
    except Exception:
        logger.debug("mark_reprocess_requested(): ignored error, using fallback", exc_info=True)
        pass
    return now


def _mark_failed(article_id: int, error: str) -> None:
    try:
        db.execute(
            "update articles set analysis_status = 'failed', analysis_error = %s, "
            "analysis_finished_at = %s where id = %s",
            (error[:2000], datetime.now(timezone.utc).isoformat(), article_id),
        )
    except Exception:
        logger.warning("Could not record article %s as failed", article_id, exc_info=True)
        pass


def _primary_project_id_for_article(article_id: int) -> int | None:
    """The single project this article is already linked to, if exactly
    one - used to scope idea-cluster attribution for on-demand reanalysis,
    which (unlike a scrape run) has no single "run for project X" context
    to draw from otherwise. None (no scoping) if the article is linked to
    zero or multiple projects."""
    try:
        rows = db.fetch_all(
            "select distinct project_id from article_projects where article_id = %s",
            (article_id,),
        )
    except Exception:
        logger.warning("_primary_project_id_for_article() failed; using fallback", exc_info=True)
        return None
    ids = [row.get("project_id") for row in rows or [] if row.get("project_id") is not None]
    return int(ids[0]) if len(ids) == 1 else None


def _project_context_for(project_id: int | None) -> str:
    """The project's scope as one short text block, so the extraction stage's
    `relevance_score` rates fit with *this project* rather than how
    substantive the article is in general. Empty (the prompt's generic
    fallback) when the article has no single project or the lookup fails -
    an article linked to several projects has no one scope to rate against."""
    if project_id is None:
        return ""
    try:
        from services.projects.projects_store import get_project
        project = get_project(project_id) or {}
    except Exception:
        logger.warning("_project_context_for() failed; using fallback", exc_info=True)
        return ""
    parts = []
    for label, value in (("Project", project.get("name")), ("Description", project.get("description")),
                         ("Location", project.get("location"))):
        text = " ".join(str(value or "").split())
        if text:
            parts.append(f"{label}: {text}")
    keywords = [str(k).strip() for k in (project.get("keywords") or []) if str(k or "").strip()]
    if keywords:
        parts.append(f"Keywords: {', '.join(keywords)}")
    return "\n".join(parts)[:1500]


def _point_of_view_for(project_id: int | None) -> dict | None:
    """The project's sentiment point of view (services/projects/
    sentiment_pov.py) in the shape analysis takes, or None - no single
    project (like _project_context_for()), none set, or the lookup failed;
    the article then gets only the general sentiment reading."""
    if project_id is None:
        return None
    try:
        from services.projects import sentiment_pov
        return sentiment_pov.for_analysis(sentiment_pov.get_pov(project_id))
    except Exception:
        logger.warning("_point_of_view_for() failed; using fallback", exc_info=True)
        return None


def reanalyze_article(article_id: int, run_id: str | None = None) -> dict:
    """Runs synchronously in whatever context calls it - the FastAPI routes
    in main.py invoke this via BackgroundTasks so the request itself
    returns immediately. Always returns a result dict, never raises -
    failures are reported in the dict and persisted to analysis_error.

    `run_id`, when this is part of a tracked analysis run, tags the article
    with that run so per-run dashboard/report scoping works. save_articles
    only fills it in where it is still null, so an article keeps the run that
    first analyzed it rather than being re-attributed on every retry - and
    because of that, `articles.pipeline_run_id` alone cannot say what a *later*
    run concluded. record_analysis_snapshot() below is what makes runs
    independently comparable: it freezes this run's conclusions into
    article_analyses, keyed by (run_id, article_id), while the article row keeps
    only the latest."""
    token = set_run_id(run_id)
    try:
        article = load_article_for_reanalysis(article_id)
        if not article:
            return {"article_id": article_id, "ok": False, "analysis_status": "not_found", "analysis_error": "article_not_found"}

        try:
            project_id = _primary_project_id_for_article(article_id)
            result = analyze_article(
                dict(article), project_context=_project_context_for(project_id),
                point_of_view=_point_of_view_for(project_id),
            )
        except FATAL_ANALYSIS_ERRORS as e:
            # The provider itself is unusable (bad credentials, no quota,
            # unreachable host) - every remaining article would fail the exact
            # same way. Still recorded as this article's own failure (an
            # operator looking at just this row must see why it has no
            # analysis), but flagged `fatal` so pipeline.py stops the run
            # instead of grinding through the rest as doomed per-article calls.
            logger.warning("Article %s analysis stopped, provider unusable: %s", article_id, e)
            # The provider's stable code (the dashboard words it), never its
            # raw response text.
            error = exception_code(e)
            _mark_failed(article_id, error)
            return {
                "article_id": article_id, "ok": False, "analysis_status": "failed",
                "analysis_error": error, "fatal": True,
            }
        except Exception as e:
            logger.warning("Article %s analysis failed: %s", article_id, e, exc_info=True)
            error = exception_code(e)
            _mark_failed(article_id, error)
            return {"article_id": article_id, "ok": False, "analysis_status": "failed", "analysis_error": error}

        merged = {**article, **result}
        try:
            saved, _ = save_articles([merged], project_id=project_id, run_id=run_id)
        except Exception as e:
            logger.warning("Article %s analysis could not be saved: %s", article_id, e, exc_info=True)
            error = "save_failed" if is_database_error(e) else exception_code(e, prefix="save_failed")
            _mark_failed(article_id, error)
            return {"article_id": article_id, "ok": False, "analysis_status": "failed", "analysis_error": error}

        # After save_articles, never before: `segment` is derived from people-opinion
        # votes in a follow-up UPDATE inside that call, so a snapshot taken any
        # earlier would read the pre-analysis value. Failure here is swallowed by
        # record_analysis_snapshot - losing a comparison point must not fail an
        # article the run genuinely analyzed.
        #
        # A one-off retry (run_id is None - main.py's .../analyze, .../reprocess,
        # batch .../analyze) still gets snapshotted, against a synthetic
        # per-project-per-day run (see ensure_adhoc_snapshot_run) - otherwise this
        # save is invisible to point-in-time historical reporting,
        # which can only compare against what article_analyses actually recorded.
        if saved:
            # Before the snapshot, and never fatal to this article (see
            # locate_after_analysis): resolved event sites can replace the
            # article's region, and the snapshot should freeze that one.
            locate_after_analysis(article_id, article, result)
            snapshot_run_id = run_id or ensure_adhoc_snapshot_run(project_id)
            if snapshot_run_id:
                record_analysis_snapshot(snapshot_run_id, article_id)

        return {
            "article_id": article_id,
            "ok": bool(saved) and result.get("analysis_status") == "success",
            "analysis_status": result.get("analysis_status"),
            "analysis_error": result.get("analysis_error"),
        }
    finally:
        reset_run_id(token)


def reanalyze_articles(article_ids: list[int], run_id: str | None = None) -> list[dict]:
    return [reanalyze_article(article_id, run_id=run_id) for article_id in article_ids]
