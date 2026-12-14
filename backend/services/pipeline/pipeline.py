"""Shared analysis pipeline execution.

One run = re-run the AI stage pipeline (backend/analysis/orchestrator.py) over
every article a project holds that is in scope, recording progress into
`pipeline_runs` as it goes so the dashboard can watch it live.

Why this is a thread and not a subprocess
-----------------------------------------
The crawler this product was forked from ran `scrapy crawl` as a child process,
so stopping a run meant killing a process tree. There is no external process
here: analysis is a sequence of in-process model/LLM calls, so a run is a
worker thread and cancellation is a flag checked between articles. That also
means a stop lands within one article rather than instantly - accepted, since
an article is seconds of work, not a whole crawl.

Articles are analyzed through a small thread pool (ANALYSIS_CONCURRENCY,
default 2) rather than serially: with `LLM_PROVIDER=ollama` the ceiling is the
local model host, not an API quota, and one in-flight request usually leaves
the machine idle between tokens. Keep it low - every worker competes for the
same local GPU/CPU as the embedding model.

A run also stops early - the same way a user-requested cancellation does -
when an article's analysis raises one of FATAL_ANALYSIS_ERRORS (see
services/articles/analysis_defaults.py): reanalyze_article() flags that
result `fatal`, and _analyze() below turns it into a PipelineFatalError so
the rest of `rows` is never handed to doomed calls against an unusable
provider.
"""

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import config
import db
from core.logging import reset_run_id, set_run_id
from services.articles.certainty import compute_project_certainty
from services.incidents.incidents import compute_project_incidents
from services.articles.idea_comparisons import generate_idea_comparisons
from services.articles.reanalyze import mark_processing, reanalyze_article
from services.articles.relevance_screening import (
    ScreeningCancelled,
    current_rules_version,
    project_relevance_snapshot_ids,
    screen_project_articles,
)
from services.pipeline.pipeline_runs import (
    create_pipeline_run,
    get_active_run_for_project,
    update_pipeline_run,
    upsert_pipeline_run_document_stats,
)
from services.evidence.workspace import capture_run_snapshot, generate_for_run
from services.projects.projects_store import get_project, record_run_completion
from services.common.stored_messages import encode, exception_message, message
from services.reports import predictions as report_predictions

logger = logging.getLogger(__name__)

# Articles whose analysis has not succeeded yet - the default scope, so a
# re-run after a provider outage picks up exactly what the outage cost and
# doesn't spend the model's time re-deriving answers that already landed.
PENDING_STATUSES = ("pending", "processing", "failed")

# Label for articles that belong to the project but came from somewhere other
# than an uploaded document (a JSONL import, most often).
UNATTRIBUTED = "Imported articles"

# Runs that have been asked to cancel. Checked before each article is handed to
# the pool and again inside the worker, so a stop lands at the next article
# boundary rather than mid-analysis.
_cancel_requested = set()
_registry_lock = threading.Lock()

# Projects whose start_or_reuse_analysis_run() call landed while a run was
# already active for them - see that function's docstring and
# _maybe_start_followup() below. A run's own work set is frozen once at
# `prepare` (_select_articles, called from _run_analysis_pipeline), so an
# article materialized afterward - another document finishing its LLM split,
# another batch of JSONL records being approved - is invisible to it and
# would otherwise sit at analysis_status='pending' with no run left to ever
# pick it up.
_pending_followup = set()


class PipelineCancelled(Exception):
    """Raised internally when a run is stopped by the user."""


class PipelineFatalError(Exception):
    """Raised internally when an article's analysis fails with one of
    FATAL_ANALYSIS_ERRORS (see services/articles/analysis_defaults.py) - the
    provider itself is unusable, so every remaining article would fail the
    exact same way. Stops the run the same way PipelineCancelled does,
    instead of grinding through the rest as doomed per-article calls."""


def _is_cancel_requested(run_id):
    with _registry_lock:
        return run_id in _cancel_requested


def _clear_cancellation(run_id):
    with _registry_lock:
        _cancel_requested.discard(run_id)


def cancel_pipeline_run(run_id: str) -> bool:
    """Request cancellation of a run.

    Always returns True: unlike the scrape pipeline this replaces, there is no
    child process to find and kill - the run's own worker sees the flag at its
    next article boundary. A stop for a run that already finished is harmless
    (the flag is cleared when a run ends).
    """
    with _registry_lock:
        _cancel_requested.add(run_id)
    return True


def _now():
    return datetime.now(timezone.utc).isoformat()


def start_or_reuse_analysis_run(project_id: int, scope: str = "pending") -> dict:
    """Start a tracked pipeline run over this project's pending articles, or
    hand back whichever run is already active for it.

    Every place that lands new articles in a project (a document approval, a
    JSONL import) calls this so analysis always shows up as a real run on the
    Analysis Runs page rather than loose untracked background work. Spawns its
    own thread instead of relying on FastAPI's BackgroundTasks, so it can be
    called from any background job - not just from inside a request handler.

    One run at a time per project (same rule POST /api/analysis-runs
    enforces): a second worker analyzing the same rows would write over the
    first. A caller invoked while an earlier run is already past its
    `prepare` stage won't have its rows picked up by *that* run - instead this
    marks the project in _pending_followup, and _maybe_start_followup() below
    starts exactly one more run for it once the active one finishes, so the
    caller's articles are still picked up rather than left pending forever.
    """
    project_id = int(project_id)
    active = get_active_run_for_project(project_id)
    if active:
        with _registry_lock:
            _pending_followup.add(project_id)
        # The run seen above can finish - and _maybe_start_followup() below
        # can drain _pending_followup while it was still empty - in the
        # window between the read above and the write just above it: this
        # thread reads "active", loses the scheduler to the run's own
        # finishing thread, and only then writes its mark, by which point
        # nothing is left to notice it. Re-checking and self-draining here
        # closes that race. The extra query only happens on this (already
        # DB-bound) branch, and _maybe_start_followup()'s own check-and-
        # discard is atomic under _registry_lock, so calling it again here is
        # always safe - it no-ops if this mark (or one like it) was already
        # consumed by whichever run actually is still active.
        if not get_active_run_for_project(project_id):
            _maybe_start_followup(project_id)
            active = get_active_run_for_project(project_id)
        if active:
            return {"run_id": active["id"], "started": False}
        # Nothing active and nothing pending any more (another concurrent
        # caller's check already handled this project's mark) - there is
        # genuinely no outstanding work for this project right now.
        return {"run_id": None, "started": False}
    run = create_pipeline_run(status="queued", stage="queued", message=encode(message("run_queued")), project_id=project_id)
    run_id = run["id"] if run else uuid.uuid4().hex
    threading.Thread(
        target=run_analysis_pipeline,
        args=(run_id, project_id, scope if scope in ("pending", "all") else "pending"),
        name=f"analysis-run-{run_id}",
        daemon=True,
    ).start()
    return {"run_id": run_id, "started": True}


def _project_has_pending_articles(project_id: int) -> bool:
    """Cheap existence check used to gate a follow-up run (_maybe_start_followup
    below) on there actually being work left. Without it, every follow-up
    starts unconditionally and pays for a full `prepare` stage - including
    relevance screening's title/text/embedding_json fetch for every article
    in the project - just to discover there was nothing to do, which is the
    common case: the run that just finished, and the caller that marked the
    project, both typically raced over the *same* small batch of articles,
    already covered.

    Fails open (assumes there is work) on any error: this check only exists
    to save a wasted run, and skipping a follow-up because the check itself
    broke would silently reintroduce the stranded-work failure the mark
    mechanism exists to prevent."""
    try:
        exclude_sql, exclude_params = _enforce_excluded_filter()
        row = db.fetch_one(
            f"""
            select exists (
                select 1
                from article_projects ap
                join articles a on a.id = ap.article_id
                where ap.project_id = %s
                  and coalesce(a.analysis_status, 'pending') = any(%s)
                  {exclude_sql}
            ) as has_pending
            """,
            (int(project_id), list(PENDING_STATUSES), *exclude_params),
        )
        return bool((row or {}).get("has_pending"))
    except Exception:
        logger.exception("checking for pending work before a follow-up run failed for project %s", project_id)
        return True


def _maybe_start_followup(project_id: int) -> None:
    """Called once a run finishes on its own (not by user cancellation) - see
    the `finally` block in _run_analysis_pipeline. Starts exactly one more run
    if start_or_reuse_analysis_run() was asked to queue work for this project
    while this run was already active (_pending_followup), and there is
    actually still pending work for it (_project_has_pending_articles) - the
    mark alone only means a caller *asked* while a run was active, not that
    the run it deferred to left something behind.

    Bounded to one extra run per finish rather than looping here: the
    follow-up run goes through _run_analysis_pipeline like any other, so if
    *more* work lands while it too is active, this same check fires again
    when it finishes - a project with a steady trickle of approvals
    eventually catches up run by run instead of this function blocking to
    drain an unbounded queue."""
    with _registry_lock:
        pending = int(project_id) in _pending_followup
        _pending_followup.discard(int(project_id))
    if pending and _project_has_pending_articles(project_id):
        start_or_reuse_analysis_run(project_id)


# --------------------------------------------------------------------------- #
# Selecting the work
# --------------------------------------------------------------------------- #
def _enforce_excluded_filter() -> tuple[str, list]:
    """SQL fragment (+ its params) dropping articles an `enforce`-mode run has
    a *currently valid* cached 'excluded' decision for - one whose content
    hash, embedding model and screening calibration still match. A stale
    decision (the article's content changed, or the accept/exclude
    thresholds were retuned, since it was cached) is deliberately NOT matched
    here, so the article still gets picked up as a pending candidate and
    properly re-screened - comparing only `relevance_decision` used to make a
    stale exclusion permanent instead of ever letting screening's own
    cache-validity check run against it again (PR #66 review F006).

    Without this filter at all, an excluded article's analysis_status stays
    'pending' forever (it's never handed to reanalyze_article, so nothing
    ever moves it out of that status), and every later pending-scope query
    would otherwise keep re-selecting it as a "candidate" only to have
    screening's own cache immediately drop it again. Only meaningful in
    `enforce` mode - `observe` and `off` never actually exclude anything, so
    the article really is still pending there. Assumes `a` (articles) and
    `ap` (article_projects) are already joined in the caller's query.

    Scope hash (the project's own embedding-defining text) is deliberately
    left out of the comparison: matching it would need a project lookup on
    every candidate-selection query just to build a SQL filter, and a scope
    change is corrected the next time the article is screened as a genuine
    candidate anyway, same as any other cache signal screening validates."""
    if config.ARTICLE_RELEVANCE_SCREENING_MODE != "enforce":
        return "", []
    return (
        "and not (coalesce(ap.relevance_decision, '') = 'excluded'"
        " and ap.relevance_content_hash = a.content_hash"
        " and ap.relevance_model = %s"
        " and ap.relevance_rules_version = %s)",
        [config.EMBEDDING_MODEL, current_rules_version()],
    )


def _select_articles(project_id, scope, included_article_ids=None):
    """Every in-scope article for the project, with the document it came from.

    Left-joined through project_document_articles: an article that was imported
    rather than split out of a document simply has no document row, and lands
    under UNATTRIBUTED in the per-document breakdown.

    `included_article_ids`, when not None, is the relevance gate's admitted
    set (see screen_project_articles below) - an empty list here means the
    gate admitted nothing, so this returns no rows rather than silently
    falling back to "no filter".
    """
    status_filter = ""
    exclude_screened_out = ""
    relevance_filter = ""
    params = [int(project_id)]
    if scope != "all":
        status_filter = "and coalesce(a.analysis_status, 'pending') = any(%s)"
        params.append(list(PENDING_STATUSES))
        exclude_screened_out, exclude_params = _enforce_excluded_filter()
        params.extend(exclude_params)
    if included_article_ids is not None:
        included_article_ids = [int(article_id) for article_id in included_article_ids]
        if not included_article_ids:
            return []
        relevance_filter = "and a.id = any(%s)"
        params.append(included_article_ids)

    rows = db.fetch_all(
        f"""
        select distinct on (a.id)
               a.id,
               pd.id as document_id,
               pd.original_filename as document
        from articles a
        inner join article_projects ap on ap.article_id = a.id
        left join project_document_articles pda
               on pda.article_id = a.id and pda.project_id = ap.project_id
        left join project_documents pd on pd.id = pda.document_id
        where ap.project_id = %s
          {status_filter}
          {exclude_screened_out}
          {relevance_filter}
        order by a.id asc
        """,
        tuple(params),
    )
    return rows or []


def _initial_document_stats(rows):
    stats = {}
    for row in rows:
        label = (row.get("document") or UNATTRIBUTED).strip() or UNATTRIBUTED
        entry = stats.setdefault(
            label,
            {"document_id": row.get("document_id"), "selected": 0, "analyzed": 0, "failed": 0, "note": ""},
        )
        entry["selected"] += 1
    return stats


# --------------------------------------------------------------------------- #
# Running it
# --------------------------------------------------------------------------- #
def _finish_run(run_id, project_id, **fields):
    """Persist the terminal pipeline_runs state and stamp the project's last run."""
    update_pipeline_run(run_id, **fields)
    if project_id is not None:
        record_run_completion(project_id, status=fields.get("status"), completed_at=datetime.now(timezone.utc))


def _regenerate_idea_comparisons(project_id):
    """Refresh cross-source idea comparisons after a run analyzed at least one
    article - opinion-monitor projects only ('competitor' mode has its own
    findings pipeline; see services/competitors/competitor_analysis.py).
    Best-effort: a failure here (e.g. the LLM provider being down) must not
    turn an otherwise-successful analysis run into a failed one."""
    try:
        project = get_project(project_id)
        if project and project.get("mode") != "competitor":
            generate_idea_comparisons(project_id)
    except Exception:
        logger.exception("run for project %s: idea comparison regeneration failed", project_id)


def _recompute_certainty(run_id, project_id):
    """Rebuild every article's certainty label once this run's ideas have
    landed - after idea comparisons, whose `diverges` verdicts it reads. Rules
    only, no LLM call; best-effort like the comparisons themselves."""
    try:
        compute_project_certainty(project_id, run_id=run_id)
    except Exception:
        logger.exception("run %s: certainty recompute failed", run_id)


def _recompute_incidents(run_id, project_id):
    """Regroup the project's articles into incidents now that this run's
    events, actors and event sites have landed. Rules only, no LLM call;
    best-effort like certainty."""
    try:
        compute_project_incidents(project_id, run_id=run_id)
    except Exception:
        logger.exception("run %s: incident recompute failed", run_id)


def _generate_evidence_after_analysis(run_id: str, project_id: int) -> None:
    """Build evidence after the analysis run has reached its terminal state.

    Evidence owns its status and errors in evidence_run_status/evidence_generations.
    A failure here must never rewrite a completed analytical result as failed.
    """
    try:
        generate_for_run(run_id, project_id)
    except Exception:
        logger.exception("run %s: post-analysis evidence generation failed", run_id)


def _queue_evidence_after_analysis(run_id: str, project_id: int) -> None:
    threading.Thread(
        target=_generate_evidence_after_analysis,
        args=(run_id, project_id),
        name=f"evidence-run-{run_id}",
        daemon=True,
    ).start()


def _queue_predictions_after_analysis(project_id: int) -> None:
    """Refresh the Reports page's AI Predictions for its default view, like
    the executive summary is ready when the report opens. Best-effort: the
    generation is its own background job with its own failure record, and
    starting it must not turn a finished run into a failed one."""
    try:
        project = get_project(project_id)
        if project and project.get("mode") != "competitor":
            report_predictions.start_after_analysis(project)
    except Exception:
        logger.exception("run for project %s: starting AI predictions failed", project_id)


def run_analysis_pipeline(run_id: str, project_id: int | None = None, scope: str = "pending"):
    """Analyze this project's articles, recording progress into `pipeline_runs`.

    `scope` is "pending" (only articles whose analysis hasn't succeeded) or
    "all" (re-analyze everything the project holds).
    """
    run_id_token = set_run_id(run_id)
    started = time.monotonic()
    logger.info("run %s started: project=%s scope=%s concurrency=%s",
                run_id, project_id, scope, config.ANALYSIS_CONCURRENCY)
    try:
        _run_analysis_pipeline(run_id, project_id, scope)
    finally:
        # The terminal status/counters are logged where the run is finished
        # (one line per outcome below); this one only adds how long it took.
        logger.info("run %s ended after %.1fs", run_id, time.monotonic() - started)
        reset_run_id(run_id_token)


def _run_analysis_pipeline(run_id: str, project_id: int | None, scope: str):
    if _is_cancel_requested(run_id):
        _finish_run(
            run_id,
            project_id,
            status="cancelled",
            stage="cancelled",
            message=encode(message("run_cancelled_before_start")),
            cancelled_at=_now(),
            finished_at=_now(),
        )
        _clear_cancellation(run_id)
        return

    if project_id is None:
        _finish_run(
            run_id,
            project_id,
            status="failed",
            stage="error",
            message=encode(message("run_no_project")),
            error=encode(message("run_no_project")),
            finished_at=_now(),
        )
        _clear_cancellation(run_id)
        return

    started = _now()
    try:
        update_pipeline_run(
            run_id,
            status="running",
            stage="prepare",
            message=encode(message("run_selecting")),
            started_at=started,
            prepare_started_at=started,
        )

        # This run's own candidate set (respecting `scope`) - screening below
        # only evaluates these, not every article the project has ever held,
        # so a pending-only run doesn't pay to re-screen articles it already
        # analyzed and isn't about to touch again.
        candidate_rows = _select_articles(project_id, scope)
        candidate_ids = [int(row["id"]) for row in candidate_rows]

        update_pipeline_run(run_id, message=encode(message("run_screening")))
        try:
            screening = screen_project_articles(
                project_id, run_id, article_ids=candidate_ids,
                should_cancel=lambda: _is_cancel_requested(run_id),
            )
        except ScreeningCancelled:
            # A real stop request, not an infrastructure failure - must not
            # be swallowed by the fail-open handling below.
            raise PipelineCancelled()
        except Exception:
            # Relevance is an optimization and safety gate, not a reason to
            # lose an analysis run. Any infrastructure or classifier failure
            # falls back to the former behavior and keeps every article.
            logger.exception("run %s: relevance screening failed; including all articles", run_id)
            screening = {
                "mode": "fallback",
                "screened": 0,
                "included": 0,
                "excluded": 0,
                "needs_review": 0,
                "included_ids": None,
            }
        update_pipeline_run(
            run_id,
            articles_screened=screening["screened"],
            articles_included=screening["included"],
            articles_excluded=screening["excluded"],
            articles_needs_review=screening["needs_review"],
            screening_mode=screening["mode"],
        )

        rows = _select_articles(project_id, scope, screening["included_ids"])
        # The evidence snapshot covers the *whole* project corpus, not just
        # this run's candidates - screening["included_ids"] can't drive this:
        # it's scoped to `candidate_ids` above, so a pending-only run would
        # otherwise freeze only its own new articles and drop every earlier
        # document's evidence from the default view (see PR #66 review F001).
        # project_relevance_snapshot_ids reads the whole corpus's cached
        # decisions and manual overrides instead - cheap, no re-screening.
        try:
            snapshot_ids = project_relevance_snapshot_ids(project_id, screening["mode"])
        except Exception:
            logger.exception(
                "run %s: computing the evidence snapshot's admitted corpus failed; snapshotting everything",
                run_id,
            )
            snapshot_ids = None
        capture_run_snapshot(run_id, project_id, article_ids=snapshot_ids)
        document_stats = _initial_document_stats(rows)
        upsert_pipeline_run_document_stats(run_id, document_stats)
        update_pipeline_run(
            run_id,
            articles_selected=len(rows),
            prepare_finished_at=_now(),
        )

        if not rows:
            _finish_run(
                run_id,
                project_id,
                status="success",
                stage="no_work",
                message=encode(message(
                    "run_none_relevant"
                    if screening["screened"] and not screening["included"]
                    else "run_nothing_pending"
                    if scope != "all"
                    else "run_no_articles"
                )),
                articles_selected=0,
                articles_analyzed=0,
                articles_failed=0,
                analysis_finished_at=_now(),
                finished_at=_now(),
            )
            return

        if _is_cancel_requested(run_id):
            raise PipelineCancelled()

        analysis_started = _now()
        update_pipeline_run(
            run_id,
            stage="analyze",
            message=encode(message("run_analyzing", {"total": len(rows)})),
            analysis_started_at=analysis_started,
        )

        counters = {"analyzed": 0, "failed": 0}
        counters_lock = threading.Lock()

        def _analyze(row):
            if _is_cancel_requested(run_id):
                raise PipelineCancelled()
            article_id = int(row["id"])
            label = (row.get("document") or UNATTRIBUTED).strip() or UNATTRIBUTED
            mark_processing(article_id)
            result = reanalyze_article(article_id, run_id=run_id)
            ok = bool(result.get("ok"))

            with counters_lock:
                counters["analyzed" if ok else "failed"] += 1
                entry = document_stats.setdefault(
                    label,
                    {"document_id": row.get("document_id"), "selected": 0, "analyzed": 0, "failed": 0, "note": ""},
                )
                entry["analyzed" if ok else "failed"] += 1
                if not ok and result.get("analysis_error"):
                    entry["note"] = str(result["analysis_error"])[:500]
                snapshot = dict(counters)
                document_snapshot = {label: dict(entry)}

            # Written per article rather than once at the end so the dashboard's
            # progress bar and per-document breakdown fill in while the run is
            # still going, the way the crawler's per-source rows used to.
            update_pipeline_run(
                run_id,
                articles_analyzed=snapshot["analyzed"],
                articles_failed=snapshot["failed"],
                message=encode(message("run_progress", {
                    "done": snapshot["analyzed"] + snapshot["failed"], "total": len(rows),
                })),
            )
            upsert_pipeline_run_document_stats(run_id, document_snapshot)

            if result.get("fatal"):
                # analysis_error is the provider's error code (reanalyze.py).
                raise PipelineFatalError(str(result.get("analysis_error") or "llm_connection_error"))

        workers = max(1, int(config.ANALYSIS_CONCURRENCY))
        if workers == 1:
            for row in rows:
                _analyze(row)
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="analysis") as pool:
                # map() re-raises the first worker exception here, which is how
                # a cancellation mid-run reaches the handler below.
                list(pool.map(_analyze, rows))

        if _is_cancel_requested(run_id):
            raise PipelineCancelled()

        upsert_pipeline_run_document_stats(run_id, document_stats)
        failed = counters["failed"]
        analyzed = counters["analyzed"]
        summary = f"Analysis complete: {analyzed} analyzed" + (f", {failed} failed" if failed else "")
        successful = not (failed and not analyzed)
        _finish_run(
            run_id,
            project_id,
            # A run that analyzed nothing successfully while every article
            # failed is a failed run, not a run with a footnote - that is what
            # a misconfigured or unreachable local model looks like from here.
            status="success" if successful else "failed",
            stage="done" if successful else "error",
            message=encode(message("run_complete_with_failures" if failed else "run_complete",
                                   {"analyzed": analyzed, "failed": failed})),
            error=None if successful else encode(message("run_all_failed")),
            articles_analyzed=analyzed,
            articles_failed=failed,
            analysis_finished_at=_now(),
            finished_at=_now(),
        )
        logger.info("run %s: %s (selected=%s, status=%s).", run_id, summary, len(rows),
                    "success" if successful else "failed")
        if analyzed:
            _regenerate_idea_comparisons(project_id)
            _recompute_certainty(run_id, project_id)
            _recompute_incidents(run_id, project_id)
            _queue_evidence_after_analysis(run_id, project_id)
            _queue_predictions_after_analysis(project_id)
    except PipelineCancelled:
        _finish_run(
            run_id,
            project_id,
            status="cancelled",
            stage="cancelled",
            message=encode(message("run_cancelled")),
            cancelled_at=_now(),
            finished_at=_now(),
        )
        logger.info("run %s cancelled.", run_id)
    except PipelineFatalError as exc:
        _finish_run(
            run_id,
            project_id,
            status="failed",
            stage="error",
            # str(exc) is the stopping article's analysis_error - a provider
            # error code the dashboard words (stored_messages' convention).
            message=encode(message("run_stopped", cause=str(exc))),
            error=str(exc),
            articles_analyzed=counters["analyzed"],
            articles_failed=counters["failed"],
            analysis_finished_at=_now(),
            finished_at=_now(),
        )
        logger.warning("run %s stopped: provider unusable (%s).", run_id, exc)
    except Exception as exc:  # noqa: BLE001 - terminal state must carry the reason
        logger.exception("run %s crashed.", run_id)
        _finish_run(
            run_id,
            project_id,
            status="failed",
            stage="error",
            message=encode(message("run_crashed")),
            # Worded on the run page in the reader's language; the traceback
            # (and a database error's own text) stays in the log above.
            error=encode(exception_message(exc)),
            finished_at=_now(),
        )
    finally:
        # A run that ended because a user cancelled it should not immediately
        # restart itself - _is_cancel_requested is checked before it's
        # cleared below, so this only fires for a run that ran to its own
        # natural conclusion (success, failed, fatal, or crashed).
        if not _is_cancel_requested(run_id):
            _maybe_start_followup(project_id)
        _clear_cancellation(run_id)
