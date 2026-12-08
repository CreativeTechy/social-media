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


@router.post("/api/collection-runs")
def start_collection_run(payload: dict, user: dict = Depends(require_permission("collection.run"))):
    """Queue a collection run for one project. The collector worker claims and
    executes it; this request only records it. Refused (409) while online
    collection is disabled, or while the project already has an active run."""
    import config

    if not config.COLLECTION_ENABLED:
        raise HTTPException(status_code=409, detail="collection_disabled")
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
    active = runs_store.active_run_for_project(project_id)
    if active:
        return {"run": active, "started": False}
    try:
        run = runs_store.create_run(project_id, source_ids=source_ids, trigger="manual", requested_by=user.get("id"))
    except LookupError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not run["sources_total"]:
        runs_store.update_run(run["id"], status="failed", stage="done", message="No enabled sources linked.",
                              error="no_sources", finished_at=datetime.now(timezone.utc))
        run = runs_store.get_run(run["id"])
    return {"run": run, "started": True}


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
