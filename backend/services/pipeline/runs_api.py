"""The unified Runs view: analysis runs and collection runs in one list.

The two kinds live in different tables (`pipeline_runs` = analysis, A's
lineage; `collection_runs` = online collection, phase 02) and their ids are
independent text ids, so the same id can name one run of each kind - a
legacy strata-scraper link `/pipeline-runs/<id>` meant a *scrape* run, which
here is a collection run. Every entry therefore carries its `kind` and the
dashboard path of its own detail page (`detail_path`): `/pipeline-runs/<id>`
for analysis (existing analysis bookmarks keep working), `/collection-runs/<id>`
for collection. Nothing is ever resolved by id alone; `/api/runs/lookup/<id>`
is the one place that does, and it answers with every kind that matches so
the dashboard can ask instead of guessing.

Each kind needs its own permission (pipeline.view / collection.view) and is
limited to the caller's visible projects, exactly as its own routes are.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from services.auth import permissions_store
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none

router = APIRouter(tags=["runs"])

KINDS = ("analysis", "collection")
ACTIVE = ("queued", "running")


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def analysis_entry(run: dict, *, can_stop: bool) -> dict:
    return {
        "kind": "analysis",
        "id": run.get("id"),
        "pipeline": run.get("pipeline") or "analysis",
        "project_id": run.get("project_id"),
        "project_name": run.get("project_name"),
        "status": run.get("status"),
        "stage": run.get("stage"),
        "message": run.get("message") or "",
        "trigger": "manual",
        "created_at": _iso(run.get("created_at")),
        "started_at": _iso(run.get("started_at")),
        "finished_at": _iso(run.get("finished_at")),
        "counts": {
            "selected": run.get("articles_selected") or 0,
            "analyzed": run.get("articles_analyzed") or 0,
            "failed": run.get("articles_failed") or 0,
        },
        "detail_path": f"/pipeline-runs/{run.get('id')}",
        "stop_api": f"/api/pipeline-runs/{run.get('id')}/stop",
        "can_stop": bool(can_stop and run.get("status") in ACTIVE),
    }


def collection_entry(run: dict, *, can_stop: bool) -> dict:
    return {
        "kind": "collection",
        "id": run.get("id"),
        "pipeline": "collection",
        "project_id": run.get("project_id"),
        "project_name": run.get("project_name"),
        "status": run.get("status"),
        "stage": run.get("stage"),
        "message": run.get("message") or "",
        "trigger": run.get("trigger") or "manual",
        "created_at": _iso(run.get("created_at")),
        "started_at": _iso(run.get("started_at")),
        "finished_at": _iso(run.get("finished_at")),
        "counts": {
            "sources": run.get("sources_total") or 0,
            "sources_failed": run.get("sources_failed") or 0,
            "articles_new": run.get("articles_new") or 0,
            "articles_linked": run.get("articles_linked") or 0,
        },
        "detail_path": f"/collection-runs/{run.get('id')}",
        "stop_api": f"/api/collection-runs/{run.get('id')}/stop",
        "can_stop": bool(can_stop and run.get("status") in ACTIVE),
    }


def _sort_key(entry: dict):
    return str(entry.get("created_at") or "")


@router.get("/api/runs")
def list_runs(
    project_id: int | None = None,
    kind: str | None = None,
    limit: int = 50,
    user: dict = Depends(require_permission()),
):
    """Both kinds, newest first. `kind` = analysis | collection narrows it;
    a kind the caller may not view is left out (or 403 when asked for)."""
    from services.collection import runs_store
    from services.pipeline.pipeline_runs import list_pipeline_runs

    kind = (kind or "").strip().lower() or None
    if kind is not None and kind not in KINDS:
        raise HTTPException(status_code=400, detail="kind takes analysis or collection.")
    if project_id is not None:
        ensure_project_visible(project_id, user)
    limit = max(1, min(int(limit), 200))
    keys = permissions_store.user_permission_keys(user)
    visible = visible_project_ids_or_none(user)
    allowed = {"analysis": "pipeline.view" in keys, "collection": "collection.view" in keys}
    if kind is not None and not allowed[kind]:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    entries: list[dict] = []
    if allowed["analysis"] and kind in (None, "analysis"):
        for run in list_pipeline_runs(limit=limit, project_id=project_id, project_ids=visible):
            entries.append(analysis_entry(run, can_stop="pipeline.stop" in keys))
    if allowed["collection"] and kind in (None, "collection"):
        for run in runs_store.list_runs(project_ids=visible, project_id=project_id, limit=limit):
            entries.append(collection_entry(run, can_stop="collection.stop" in keys))
    entries.sort(key=_sort_key, reverse=True)
    return {
        "runs": entries[:limit],
        "kinds": [k for k in KINDS if allowed[k]],
    }


@router.get("/api/runs/lookup/{run_id}")
def lookup_run(run_id: str, user: dict = Depends(require_permission())):
    """Every visible run, of either kind, with this id - for an untyped link
    (`/runs/<id>`) or a legacy one. Two matches mean the id is ambiguous and
    the dashboard asks which one was meant."""
    from services.collection import runs_store
    from services.pipeline.pipeline_runs import get_pipeline_run

    keys = permissions_store.user_permission_keys(user)
    visible = visible_project_ids_or_none(user)
    visible_set = None if visible is None else {int(p) for p in visible}

    def can_see(run: dict | None) -> bool:
        if not run:
            return False
        if visible_set is None:
            return True
        return run.get("project_id") is not None and int(run["project_id"]) in visible_set

    matches = []
    if "pipeline.view" in keys:
        run = get_pipeline_run(run_id)
        if can_see(run):
            matches.append(analysis_entry(run, can_stop="pipeline.stop" in keys))
    if "collection.view" in keys:
        run = runs_store.get_run(run_id)
        if can_see(run):
            matches.append(collection_entry(run, can_stop="collection.stop" in keys))
    if not matches:
        raise HTTPException(status_code=404, detail="Run not found.")
    return {"matches": matches, "ambiguous": len(matches) > 1}
