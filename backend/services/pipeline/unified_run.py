"""The unified run (phase 09): collect -> screen relevance -> analyze.

One run in the dashboard is one analysis `pipeline_runs` row. When it also
collects, `pipeline_runs.collection_run_id` points at the `collection_runs`
row the collector worker executes (crawl, optional News Collector, relevance
screening of what was collected). The worker never starts analysis: it runs in
its own process. Instead a collection run with `options.analyze` is *adopted*
here - the backend inserts the pipeline row (stage `collect`) and starts a
driver thread that waits for the collection run to finish, then hands the same
row to the ordinary analysis pipeline (`pipeline.run_analysis_pipeline`: the
relevance gate for whatever collection did not already score - decisions are
cached per article, so nothing is scored twice - then analysis and the
end-of-run steps).

Adoption happens in two places that share one idempotent path (`adopt`, backed
by a unique index on `collection_run_id`):

* a manual full run (`start_full_run`) adopts the collection run it just queued;
* the poller (`start_poller`, every `POLL_SECONDS`) adopts scheduled runs the
  worker queued, and re-attaches a driver to a unified run still in its
  collect stage after a backend restart.

Cancelling the pipeline row (the Stop button) cancels the collection run too.
A collection run that fails or is cancelled ends the unified run without
analyzing; `success` and `partial` continue.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timezone

import config
import db
from core.logging import reset_run_id, set_run_id
from services.common.stored_messages import encode, message

logger = logging.getLogger(__name__)

POLL_SECONDS = 15
DRIVE_POLL_SECONDS = 2
MAX_WAIT_FOR_OTHER_RUN_SECONDS = 30 * 60
ADOPT_WINDOW = "2 days"
_COLLECTION_TERMINAL = ("success", "partial", "failed", "cancelled")

_drivers: set[str] = set()
_drivers_lock = threading.Lock()
_poller: threading.Thread | None = None
_poller_stop = threading.Event()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scope(value) -> str:
    """The analysis stage's scope; "none" = collect only, no analysis stage."""
    return value if value in ("pending", "all", "none") else "pending"


# --- Adoption ----------------------------------------------------------------

def adopt(collection_run: dict) -> dict | None:
    """Create the pipeline row for a collection run that continues into
    analysis and start its driver. None when it was already adopted."""
    from services.pipeline import pipeline_runs

    options = collection_run.get("options") or {}
    project_id = collection_run.get("project_id")
    if project_id is None or not options.get("analyze"):
        return None
    run_id = uuid.uuid4().hex
    row = db.fetch_one(
        """
        insert into pipeline_runs (id, pipeline, project_id, status, stage, message, has_detail, collection_run_id)
        values (%s, 'analysis', %s, 'running', 'collect', %s, true, %s)
        on conflict (collection_run_id) where collection_run_id is not null do nothing
        returning id
        """,
        (run_id, int(project_id), encode(message("run_collecting")), str(collection_run["id"])),
    )
    if not row:
        return None
    _start_driver(run_id, int(project_id), str(collection_run["id"]), _scope(options.get("analysis_scope")))
    return pipeline_runs.get_pipeline_run(run_id)


def _start_driver(run_id: str, project_id: int, collection_run_id: str, scope: str) -> None:
    with _drivers_lock:
        if run_id in _drivers:
            return
        _drivers.add(run_id)
    threading.Thread(
        target=_drive, args=(run_id, project_id, collection_run_id, scope),
        name=f"unified-run-{run_id}", daemon=True,
    ).start()


# --- The driver --------------------------------------------------------------

def _finish(run_id: str, project_id: int, *, status: str, stage: str, msg: dict, error: dict | None = None) -> None:
    from services.pipeline import pipeline as pipe

    now = _now()
    fields = dict(status=status, stage=stage, message=encode(msg), finished_at=now)
    if error:
        fields["error"] = encode(error)
    if status == "cancelled":
        fields["cancelled_at"] = now
    pipe._finish_run(run_id, project_id, **fields)


def _drive(run_id: str, project_id: int, collection_run_id: str, scope: str) -> None:
    from services.collection import runs_store
    from services.pipeline import pipeline as pipe
    from services.pipeline.pipeline_runs import ACTIVE_STATUSES, get_pipeline_run, update_pipeline_run

    token = set_run_id(run_id)
    try:
        collection = None
        while True:
            row = get_pipeline_run(run_id)
            if not row or row["status"] not in ACTIVE_STATUSES:
                # Stopped from the Stop button (which also flags this run).
                runs_store.cancel_run(collection_run_id)
                pipe._clear_cancellation(run_id)
                return
            if pipe._is_cancel_requested(run_id):
                runs_store.cancel_run(collection_run_id)
                _finish(run_id, project_id, status="cancelled", stage="cancelled", msg=message("run_cancelled"))
                pipe._clear_cancellation(run_id)
                return
            collection = runs_store.get_run(collection_run_id)
            if collection is None or collection["status"] in _COLLECTION_TERMINAL:
                break
            time.sleep(DRIVE_POLL_SECONDS)

        status = (collection or {}).get("status")
        if status == "cancelled":
            _finish(run_id, project_id, status="cancelled", stage="cancelled", msg=message("run_cancelled"))
            return
        if status != "success" and status != "partial":
            _finish(run_id, project_id, status="failed", stage="error", msg=message("run_collection_failed"),
                    error=message("run_collection_failed"))
            return

        if scope == "none":
            _finish(run_id, project_id, status="success", stage="done", msg=message("run_collect_complete"))
            return

        # Two analysis passes over one project's articles would write over each
        # other: wait for any other active run to end first.
        waited = 0
        while waited < MAX_WAIT_FOR_OTHER_RUN_SECONDS:
            other = db.fetch_one(
                "select id from pipeline_runs where project_id = %s and id <> %s and pipeline = 'analysis' "
                "and status = any(%s) and created_at > now() - (%s || ' minutes')::interval limit 1",
                (project_id, run_id, list(ACTIVE_STATUSES), config.STALE_RUN_MINUTES),
            )
            if not other:
                break
            update_pipeline_run(run_id, stage="collect", message=encode(message("run_waiting_other")))
            if pipe._is_cancel_requested(run_id):
                break
            time.sleep(DRIVE_POLL_SECONDS)
            waited += DRIVE_POLL_SECONDS
        pipe.run_analysis_pipeline(run_id, project_id, scope)
    except Exception:
        logger.exception("unified run %s crashed while driving", run_id)
        try:
            _finish(run_id, project_id, status="failed", stage="error", msg=message("run_crashed"))
        except Exception:
            logger.exception("could not close unified run %s", run_id)
    finally:
        reset_run_id(token)
        with _drivers_lock:
            _drivers.discard(run_id)


# --- Starting a full run -------------------------------------------------------

def start_full_run(project_id: int, user: dict, *, scope: str = "pending") -> dict:
    """Queue a collection run that continues into analysis (`scope` pending |
    all) or, with scope "none", ends after collection and screening. Every
    such run is `options.analyze` - "adopt into a unified run" - whatever the
    scope. Returns
    {"run_id", "collection_run_id", "started"}; when the project already has an
    active run, that run is returned with started False. Raises
    runs_store.RunAlreadyActive / LookupError / ValueError like create_run."""
    from services.collection import runs_store, schedule
    from services.pipeline import pipeline as pipe
    from services.pipeline.pipeline_runs import get_active_run_for_project

    project_id = int(project_id)
    active = get_active_run_for_project(project_id)
    if active:
        return {"run_id": active["id"], "collection_run_id": active.get("collection_run_id"), "started": False}
    runs_store.reclaim_stale_runs()
    settings = schedule.get_settings(project_id)
    news = schedule._wants_news_collector(settings)
    has_sources = bool(db.fetch_one(
        "select 1 as x from project_sources ps join sources s on s.id = ps.source_id "
        "where ps.project_id = %s and s.enabled limit 1", (project_id,)))
    if not has_sources and not news:
        if scope == "none":
            raise ValueError("nothing_to_collect")
        # Nothing to collect: the run is analysis only.
        started = pipe.start_or_reuse_analysis_run(project_id, _scope(scope))
        return {"run_id": started["run_id"], "collection_run_id": None, "started": started["started"]}
    options = {"crawl": has_sources, "news_collector": news, "analyze": True, "analysis_scope": _scope(scope)}
    try:
        collection = runs_store.create_run(project_id, trigger="manual", requested_by=user.get("id"), options=options)
    except runs_store.RunAlreadyActive as exc:
        active_collection = exc.run or {}
        return {"run_id": None, "collection_run_id": active_collection.get("id"), "started": False}
    pipeline_row = adopt(collection)
    return {
        "run_id": pipeline_row["id"] if pipeline_row else None,
        "collection_run_id": collection["id"],
        "started": True,
    }


# --- Poller --------------------------------------------------------------------

def adopt_pending() -> int:
    """One poller tick: adopt scheduled/other analyze-requested collection runs
    and re-attach drivers lost to a restart. Returns how many were handled."""
    from services.collection import runs_store

    handled = 0
    for row in db.fetch_all(
        f"""
        select cr.id from collection_runs cr
        where coalesce(cr.options->>'analyze', 'false') = 'true'
          and cr.status in ('queued', 'running', 'success', 'partial')
          and cr.created_at > now() - interval '{ADOPT_WINDOW}'
          and not exists (select 1 from pipeline_runs pr where pr.collection_run_id = cr.id)
        order by cr.created_at
        """
    ) or []:
        run = runs_store.get_run(row["id"])
        if run and adopt(run):
            handled += 1
    for row in db.fetch_all(
        "select id, project_id, collection_run_id from pipeline_runs "
        "where status in ('queued', 'running') and stage = 'collect' and collection_run_id is not null"
    ) or []:
        with _drivers_lock:
            known = row["id"] in _drivers
        if known or row["project_id"] is None:
            continue
        run = runs_store.get_run(row["collection_run_id"])
        scope = _scope(((run or {}).get("options") or {}).get("analysis_scope"))
        _start_driver(row["id"], int(row["project_id"]), str(row["collection_run_id"]), scope)
        handled += 1
    return handled


def _poll_loop() -> None:
    while not _poller_stop.wait(POLL_SECONDS):
        try:
            adopt_pending()
        except Exception:
            logger.warning("unified run poller tick failed", exc_info=True)


def start_poller() -> None:
    global _poller
    if _poller is not None and _poller.is_alive():
        return
    _poller_stop.clear()
    _poller = threading.Thread(target=_poll_loop, name="unified-run-poller", daemon=True)
    _poller.start()


def stop_poller() -> None:
    _poller_stop.set()


# --- Read side -----------------------------------------------------------------

def collection_summary(run: dict, user: dict) -> dict | None:
    """The collect stage of a unified run for its detail page: the collection
    run, its per-source rows and its screening audit. Only for a caller who may
    view collection runs; others get just the link."""
    from services.auth import permissions_store
    from services.collection import runs_store, screening

    collection_id = run.get("collection_run_id")
    if not collection_id:
        return None
    if "collection.view" not in permissions_store.user_permission_keys(user):
        return {"id": collection_id, "restricted": True}
    collection = runs_store.get_run(collection_id)
    if not collection:
        return None
    return {
        "id": collection_id,
        "restricted": False,
        "run": collection,
        "sources": runs_store.get_run_sources(collection_id),
        "screenings": screening.list_run_screenings(collection_id),
    }
