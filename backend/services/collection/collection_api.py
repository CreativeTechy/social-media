"""Collection HTTP API: sources, project links, runs and provenance reads.

Every route is RBAC-gated (`require_permission`) *and* project-scoped:
a user who isn't linked to a project gets 404 for that project's links, runs
and observations exactly as if they didn't exist - including when the run is
looked up directly by id (strata-scraper's run routes had no such check).
Collection source management lives under `/api/sources`, distinct from the
per-project source-intelligence grouping at `/api/projects/{id}/sources`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

import db
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none
from services.collection import runs_store, sources_store

router = APIRouter(tags=["collection"])


def _visible(user: dict) -> list[int] | None:
    return visible_project_ids_or_none(user)


def get_visible_run(run_id: str, user: dict) -> dict:
    """The run, or 404 when it doesn't exist *or* the user can't see its
    project. A run whose project was deleted is visible to full access only."""
    run = runs_store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Collection run not found.")
    visible = _visible(user)
    if visible is not None and (run.get("project_id") is None or int(run["project_id"]) not in set(visible)):
        raise HTTPException(status_code=404, detail="Collection run not found.")
    return run


def _value_error(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --- Sources ----------------------------------------------------------------

@router.get("/api/sources")
def list_sources(project_id: int | None = None, user: dict = Depends(require_permission("sources.view"))):
    if project_id is not None:
        ensure_project_visible(project_id, user)
    return {"sources": sources_store.list_sources(project_id=project_id, visible_project_ids=_visible(user))}


@router.post("/api/sources")
def create_source(payload: dict, user: dict = Depends(require_permission("sources.create"))):
    try:
        source = sources_store.create_source(payload or {}, created_by=user.get("id"))
    except ValueError as exc:
        raise _value_error(exc) from exc
    except Exception as exc:  # unique url
        if "sources_url_key" in str(exc) or "duplicate key" in str(exc):
            raise HTTPException(status_code=409, detail="A source with this URL already exists.") from exc
        raise
    return {"source": source}


@router.put("/api/sources/{source_id}")
def update_source(source_id: int, payload: dict, user: dict = Depends(require_permission("sources.update"))):
    try:
        source = sources_store.update_source(source_id, payload or {})
    except ValueError as exc:
        raise _value_error(exc) from exc
    if not source:
        raise HTTPException(status_code=404, detail="Source not found.")
    return {"source": source}


@router.delete("/api/sources/{source_id}")
def delete_source(source_id: int, user: dict = Depends(require_permission("sources.delete"))):
    if not sources_store.delete_source(source_id):
        raise HTTPException(status_code=404, detail="Source not found.")
    return {"ok": True}


@router.get("/api/projects/{project_id}/collection-sources")
def list_project_collection_sources(project_id: int, user: dict = Depends(require_permission("sources.view"))):
    ensure_project_visible(project_id, user)
    return {"sources": sources_store.list_project_sources(project_id)}


@router.post("/api/projects/{project_id}/collection-sources/{source_id}")
def link_project_source(project_id: int, source_id: int, user: dict = Depends(require_permission("sources.update"))):
    ensure_project_visible(project_id, user)
    if not sources_store.get_source(source_id):
        raise HTTPException(status_code=404, detail="Source not found.")
    sources_store.link_source(project_id, source_id)
    return {"sources": sources_store.list_project_sources(project_id)}


@router.delete("/api/projects/{project_id}/collection-sources/{source_id}")
def unlink_project_source(project_id: int, source_id: int, user: dict = Depends(require_permission("sources.update"))):
    ensure_project_visible(project_id, user)
    sources_store.unlink_source(project_id, source_id)
    return {"sources": sources_store.list_project_sources(project_id)}


# --- Runs -------------------------------------------------------------------

@router.get("/api/collection-runs")
def list_collection_runs(
    project_id: int | None = None,
    limit: int = 20,
    user: dict = Depends(require_permission("collection.view")),
):
    if project_id is not None:
        ensure_project_visible(project_id, user)
    return {"runs": runs_store.list_runs(project_ids=_visible(user), project_id=project_id, limit=limit)}


_RUN_OPTION_KEYS = ("news_collector", "target_date", "language", "count", "force")


def _run_options(payload: dict) -> dict:
    """What a manual run should do besides crawling its sources."""
    raw = (payload or {}).get("options") or {}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="options must be an object.")
    options = {key: raw[key] for key in _RUN_OPTION_KEYS if key in raw}
    options["news_collector"] = bool(options.get("news_collector"))
    if "count" in options:
        try:
            options["count"] = max(1, min(200, int(options["count"])))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="options.count must be an integer.")
    if options.get("language") not in (None, "ar", "en"):
        raise HTTPException(status_code=400, detail="options.language must be ar or en.")
    return options


def _require_collection_enabled() -> None:
    import config

    if not config.COLLECTION_ENABLED:
        raise HTTPException(status_code=409, detail="collection_disabled")


def _queue_run(project_id: int, user: dict, *, source_ids=None, options=None, retry_of=None) -> dict:
    """Queue a run, or hand back the project's active one. Shared by start
    and retry; the one-active-run index makes the check-then-insert safe."""
    runs_store.reclaim_stale_runs()
    active = runs_store.active_run_for_project(project_id)
    if active:
        return {"run": active, "started": False}
    try:
        run = runs_store.create_run(project_id, source_ids=source_ids, trigger="manual",
                                    requested_by=user.get("id"), options=options, retry_of=retry_of)
    except runs_store.RunAlreadyActive as exc:
        return {"run": exc.run, "started": False}
    except LookupError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not run["sources_total"] and not (run.get("options") or {}).get("news_collector"):
        runs_store.update_run(run["id"], status="failed", stage="done", message="No enabled sources linked.",
                              error="no_sources", finished_at=datetime.now(timezone.utc))
        run = runs_store.get_run(run["id"])
    return {"run": run, "started": True}


@router.post("/api/collection-runs")
def start_collection_run(payload: dict, user: dict = Depends(require_permission("collection.run"))):
    """Queue a collection run for one project. The collector worker claims and
    executes it; this request only records it. Refused (409) while online
    collection is disabled. While the project already has an active run, that
    run is returned with `started: false`. `options.news_collector` adds the
    AI News Collector step (target_date/language/count/force override the
    project's News Collector settings for this run)."""
    _require_collection_enabled()
    try:
        project_id = int((payload or {}).get("project_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="project_id is required.")
    ensure_project_visible(project_id, user)
    source_ids = (payload or {}).get("source_ids")
    if source_ids is not None:
        try:
            source_ids = [int(s) for s in source_ids]
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="source_ids must be integers.")
    return _queue_run(project_id, user, source_ids=source_ids, options=_run_options(payload))


@router.post("/api/collection-runs/{run_id}/retry")
def retry_collection_run(run_id: str, user: dict = Depends(require_permission("collection.run"))):
    """Queue a new run retrying a failed, partial or cancelled one: the
    sources that did not succeed (every source of a failed or cancelled run),
    limited to those still linked and enabled, with the same options. The
    new run records `retry_of`."""
    _require_collection_enabled()
    run = get_visible_run(run_id, user)
    if run["status"] not in ("failed", "partial", "cancelled"):
        raise HTTPException(status_code=409, detail="run_not_retryable")
    if run.get("project_id") is None:
        raise HTTPException(status_code=409, detail="run_project_deleted")
    sources = runs_store.get_run_sources(run_id)
    retry_all = run["status"] != "partial"
    wanted = {
        int(s["source_id"]) for s in sources
        if s.get("source_id") is not None and (retry_all or s["status"] in ("failed", "cancelled"))
    }
    linked = {int(s["id"]) for s in sources_store.list_project_sources(int(run["project_id"]))
              if s.get("enabled", True)}
    source_ids = sorted(wanted & linked)
    options = dict(run.get("options") or {})
    news_row = next((s for s in sources if s["source_key"] == "news_collector"), None)
    if not retry_all:
        # A News Collector step that succeeded is not repeated.
        options["news_collector"] = bool(news_row and news_row["status"] in ("failed", "cancelled"))
    options["crawl"] = bool(source_ids)
    if not source_ids and not options.get("news_collector"):
        raise HTTPException(status_code=409, detail="nothing_to_retry")
    return _queue_run(int(run["project_id"]), user, source_ids=source_ids, options=options, retry_of=run_id)


@router.post("/api/collection-runs/{run_id}/stop")
def stop_collection_run(run_id: str, user: dict = Depends(require_permission("collection.stop"))):
    """Cancel a queued or running run. The status flips immediately - from
    then on ingestion refuses this run's items atomically - and the worker
    kills the crawl at its next heartbeat."""
    get_visible_run(run_id, user)
    run = runs_store.cancel_run(run_id)
    return {"run": run or runs_store.get_run(run_id)}


@router.get("/api/collection-runs/{run_id}")
def get_collection_run(run_id: str, user: dict = Depends(require_permission("collection.view"))):
    run = get_visible_run(run_id, user)
    return {"run": run, "sources": runs_store.get_run_sources(run_id)}


@router.get("/api/collection-runs/{run_id}/articles")
def list_collection_run_articles(
    run_id: str,
    limit: int = 50,
    offset: int = 0,
    user: dict = Depends(require_permission("collection.view")),
):
    run = get_visible_run(run_id, user)
    rows = db.fetch_all(
        """
        select distinct on (a.id) a.id, a.url, a.title, a.source, a.published, a.published_at,
               a.analysis_status, o.source_key, o.observed_at, o.content_changed
        from collection_observations o join articles a on a.id = o.article_id
        where o.collection_run_id = %s and o.project_id = %s
        order by a.id, o.observed_at
        limit %s offset %s
        """,
        (run_id, run.get("project_id"), max(1, min(int(limit), 500)), max(0, int(offset))),
    )
    return {"articles": rows}


# --- Article provenance -----------------------------------------------------

@router.get("/api/articles/{article_id}/collection-provenance")
def get_article_collection_provenance(article_id: int, user: dict = Depends(require_permission("articles.view"))):
    """How the article first arrived and every collection observation of it,
    limited to projects the user can see. 404 when the article isn't in any
    visible project."""
    visible = _visible(user)
    if visible is not None:
        row = db.fetch_one(
            "select 1 from article_projects where article_id = %s and project_id = any(%s) limit 1",
            (int(article_id), [int(p) for p in visible]),
        )
        if not row:
            raise HTTPException(status_code=404, detail="Article not found.")
    origin = runs_store.get_article_origin(article_id)
    if origin is None and visible is None:
        if not db.fetch_one("select 1 from articles where id = %s", (int(article_id),)):
            raise HTTPException(status_code=404, detail="Article not found.")
    if origin and visible is not None and origin.get("first_seen_project_id") not in (None, *visible):
        # First seen for a project this user can't see: keep the kind and
        # time, hide where.
        origin = {**origin, "first_seen_project_id": None, "first_seen_collection_run_id": None,
                  "first_seen_source_url": None}
    return {
        "origin": origin,
        "observations": runs_store.list_article_observations(article_id, project_ids=visible),
    }


@router.get("/api/collection-runs/{run_id}/screenings")
def list_collection_run_screenings(run_id: str, user: dict = Depends(require_permission("collection.view"))):
    """The run's relevance-screening audit: every decision, and what it did
    (kept / unlinked from this project / protected / dropped)."""
    from services.collection import screening

    get_visible_run(run_id, user)
    return {"screenings": screening.list_run_screenings(run_id)}


# --- Schedule ---------------------------------------------------------------

@router.get("/api/projects/{project_id}/collection-schedule")
def get_collection_schedule(project_id: int, user: dict = Depends(require_permission("collection.view"))):
    from services.collection import schedule

    ensure_project_visible(project_id, user)
    return {"schedule": schedule.get_settings(project_id)}


@router.put("/api/projects/{project_id}/collection-schedule")
def put_collection_schedule(project_id: int, payload: dict,
                            user: dict = Depends(require_permission("projects.update"))):
    """Save a project's repeat schedule. Allowed while collection is off: the
    schedule only fires once COLLECTION_ENABLED is set and a worker runs."""
    from services.collection import schedule

    ensure_project_visible(project_id, user)
    try:
        return {"schedule": schedule.update_schedule(project_id, payload or {})}
    except ValueError as exc:
        raise _value_error(exc)


# --- Health -----------------------------------------------------------------

@router.get("/api/collection/health")
def collection_health(user: dict = Depends(require_permission("collection.view"))):
    """Is online collection on, is a worker alive, and how is the queue?
    Run counts are limited to the caller's visible projects; the worker list
    is global, but a worker's current run is hidden unless visible."""
    import config

    visible = _visible(user)
    scope, params = "", []
    if visible is not None:
        scope = "and project_id = any(%s)"
        params.append([int(p) for p in visible])
    workers = db.fetch_all(
        """
        select worker_id, hostname, state, current_run_id, started_at, heartbeat_at, runs_completed,
               (heartbeat_at >= now() - make_interval(secs => %s)) as alive
        from collection_workers order by heartbeat_at desc limit 20
        """,
        (int(config.COLLECTOR_WORKER_STALE_SECONDS),),
    ) or []
    if visible is not None:
        current = [w["current_run_id"] for w in workers if w.get("current_run_id")]
        allowed = {
            row["id"] for row in db.fetch_all(
                "select id from collection_runs where id = any(%s) and project_id = any(%s)",
                (current, [int(p) for p in visible]),
            ) or []
        } if current else set()
        for worker in workers:
            if worker.get("current_run_id") not in allowed:
                worker["current_run_id"] = None
    queue = db.fetch_one(
        f"""
        select count(*) filter (where status = 'queued') as queued,
               count(*) filter (where status = 'running') as running,
               count(*) filter (where status = 'running' and coalesce(heartbeat_at, claimed_at, created_at)
                                < now() - make_interval(mins => %s)) as stale,
               max(finished_at) filter (where status in ('success', 'partial')) as last_success_at,
               max(finished_at) filter (where status = 'failed') as last_failure_at
        from collection_runs where true {scope}
        """,
        (int(config.COLLECTION_STALE_MINUTES), *params),
    ) or {}
    due = db.fetch_one(
        f"""
        select count(*) as scheduled_projects, min(next_run_at) as next_run_at
        from project_collection_settings
        where repeat_enabled and next_run_at is not null {scope}
        """,
        tuple(params),
    ) or {}
    alive = [w for w in workers if w.get("alive")]
    if not config.COLLECTION_ENABLED:
        status = "disabled"
    elif not alive:
        status = "no_worker"
    elif queue.get("stale"):
        status = "degraded"
    else:
        status = "ok"
    return {
        "status": status,
        "collection_enabled": bool(config.COLLECTION_ENABLED),
        "screening_mode": getattr(config, "COLLECTION_RELEVANCE_SCREENING_MODE", "observe"),
        "workers": workers,
        "queue": queue,
        "schedule": due,
    }
