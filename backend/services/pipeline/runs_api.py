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

import db
from services.auth import permissions_store
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none

router = APIRouter(tags=["runs"])

KINDS = ("analysis", "collection")
ACTIVE = ("queued", "running")


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def analysis_entry(run: dict, *, can_stop: bool, trigger: str = "manual") -> dict:
    return {
        "kind": "analysis",
        "collection_run_id": run.get("collection_run_id"),
        "id": run.get("id"),
        "pipeline": run.get("pipeline") or "analysis",
        "project_id": run.get("project_id"),
        "project_name": run.get("project_name"),
        "status": run.get("status"),
        "stage": run.get("stage"),
        "message": run.get("message") or "",
        "trigger": trigger,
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
    # A collection run adopted by a unified run is that run's collect stage,
    # not a row of its own.
    adopted: set[str] = set()
    if allowed["analysis"] and kind in (None, "analysis"):
        runs = list_pipeline_runs(limit=limit, project_id=project_id, project_ids=visible)
        linked = [r["collection_run_id"] for r in runs if r.get("collection_run_id")]
        triggers = {c["id"]: c.get("trigger") for c in (
            db.fetch_all("select id, trigger from collection_runs where id = any(%s)", (linked,)) if linked else []
        )}
        for run in runs:
            entries.append(analysis_entry(run, can_stop="pipeline.stop" in keys,
                                          trigger=triggers.get(run.get("collection_run_id")) or "manual"))
    if allowed["collection"] and kind in (None, "collection"):
        collection_runs = runs_store.list_runs(project_ids=visible, project_id=project_id, limit=limit)
        ids = [r["id"] for r in collection_runs]
        if ids:
            adopted = {r["collection_run_id"] for r in db.fetch_all(
                "select collection_run_id from pipeline_runs where collection_run_id = any(%s)", (ids,))}
        for run in collection_runs:
            if run["id"] not in adopted:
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
            entry = collection_entry(run, can_stop="collection.stop" in keys)
            # A collection run adopted by a unified run is that run's collect
            # stage: its page is the unified run's page.
            adopted = db.fetch_one("select id from pipeline_runs where collection_run_id = %s", (str(run_id),))
            if adopted:
                entry["unified_run_id"] = adopted["id"]
                if "pipeline.view" in keys:
                    entry["detail_path"] = f"/pipeline-runs/{adopted['id']}"
            matches.append(entry)
    if not matches:
        raise HTTPException(status_code=404, detail="Run not found.")
    return {"matches": matches, "ambiguous": len(matches) > 1}


# --- Starting a run ------------------------------------------------------------

MODES = ("full", "collect", "analyze")


@router.post("/api/runs")
def start_run(payload: dict, user: dict = Depends(require_permission("pipeline.run"))):
    """Start a run for one project. `mode`:

    * `full` - collect, screen relevance, analyze (needs `collection.run` and
      online collection enabled; a project with nothing to collect runs analysis only);
    * `collect` - collection only: the same run row, ending after collection and
      the relevance screening of what was collected (no analysis stage);
    * `analyze` - screen and analyze what the project already holds.

    `scope` (`pending` | `all`) is what the analysis stage covers; `all`
    re-analyzes every article. While the project already has an active run,
    that run is returned with `started: false`."""
    from services.collection import collection_api
    from services.pipeline import pipeline as pipe
    from services.pipeline import unified_run

    payload = payload or {}
    mode = str(payload.get("mode") or "analyze").strip().lower()
    if mode not in MODES:
        raise HTTPException(status_code=400, detail="mode takes full, collect or analyze.")
    scope = str(payload.get("scope") or "pending").strip().lower()
    if scope not in ("pending", "all"):
        raise HTTPException(status_code=400, detail="scope must be 'pending' or 'all'.")
    try:
        project_id = int(payload.get("project_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="project_id is required.")
    ensure_project_visible(project_id, user)
    if mode != "analyze":
        if "collection.run" not in permissions_store.user_permission_keys(user):
            raise HTTPException(status_code=403, detail="Insufficient permissions.")
        collection_api._require_collection_enabled()

    if mode == "analyze":
        started = pipe.start_or_reuse_analysis_run(project_id, scope)
        return {"mode": mode, "run_id": started["run_id"], "collection_run_id": None,
                "started": started["started"], "detail_path": _analysis_path(started["run_id"])}
    try:
        result = unified_run.start_full_run(project_id, user, scope="none" if mode == "collect" else scope)
    except LookupError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=409 if str(exc) == "nothing_to_collect" else 400, detail=str(exc))
    return {"mode": mode, **result, "detail_path": _analysis_path(result.get("run_id"))}


def _analysis_path(run_id):
    return f"/pipeline-runs/{run_id}" if run_id else None

