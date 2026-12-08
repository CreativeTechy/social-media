"""Project discovery, the default source pack and source diagnostics
(integration phase 04).

Discovery (`/api/projects/{id}/discovery/...`) is online: every route answers
409 `collection_disabled` unless `COLLECTION_ENABLED` is on. Running it needs
`projects.update` (it drafts changes to the project) and the project must be
visible to the caller; accepting suggestions needs `projects.update` for terms
and `sources.create` + `sources.update` for sources. Nothing is written by a
discovery request itself - only by `.../discovery/accept`.

The default pack (`/api/projects/{id}/collection-sources/defaults`) and the
diagnostics reads (`/api/sources/{id}/diagnostics`, `/api/sources/last-outcomes`)
only touch the database, so they work with collection off.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException

import config
import db
from services.auth import permissions_store
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none
from services.collection import default_sources, sources_store
from services.projects import project_discovery

router = APIRouter(tags=["discovery"])

DIAGNOSTIC_COLUMNS = """
    rs.run_id, rs.source_key, rs.source_id, rs.source_url, rs.source_type, rs.status, rs.items_seen,
    rs.duplicate, rs.content_filtered, rs.date_filtered, rs.articles_new, rs.articles_existing,
    rs.articles_linked, rs.observations, rs.http_status, rs.network_blocked, rs.fetch_note, rs.error,
    rs.item_errors, rs.rejected, rs.started_at, rs.finished_at,
    r.project_id, r.project_name, r.status as run_status, r.trigger as run_trigger, r.created_at as run_created_at
"""


def _require_collection() -> None:
    if not config.COLLECTION_ENABLED:
        raise HTTPException(status_code=409, detail="collection_disabled")


def _locale(payload: dict | None, accept_language: str | None) -> str:
    requested = str((payload or {}).get("locale") or "").strip().lower()
    if requested in config.SUPPORTED_LOCALES:
        return requested
    header = (accept_language or "").split(",")[0].split("-")[0].strip().lower()
    return header if header in config.SUPPORTED_LOCALES else config.DEFAULT_LOCALE


def _project(project_id: int, user: dict) -> dict:
    from services.projects import projects_store

    ensure_project_visible(project_id, user)
    project = projects_store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _draft(project: dict, payload: dict | None) -> dict:
    """The stored project, with unsaved edits from the request's `project`
    object laid over it (so a person can discover from what they are typing).
    `project_metadata()` keeps only the whitelisted fields either way."""
    overrides = (payload or {}).get("project")
    if not isinstance(overrides, dict):
        return project
    merged = dict(project)
    for field in project_discovery.METADATA_FIELDS:
        if field in overrides:
            merged[field] = overrides[field]
    return merged


def _value_error(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --- Discovery ----------------------------------------------------------------

@router.post("/api/projects/{project_id}/discovery/metadata")
def suggest_metadata(
    project_id: int,
    payload: dict | None = None,
    user: dict = Depends(require_permission("projects.update")),
    accept_language: str | None = Header(default=None),
):
    _require_collection()
    project = _project(project_id, user)
    try:
        return {"suggestions": project_discovery.suggest_metadata(_draft(project, payload), _locale(payload, accept_language))}
    except ValueError as exc:
        raise _value_error(exc) from exc


@router.post("/api/projects/{project_id}/discovery/sources")
def discover_sources(
    project_id: int,
    payload: dict | None = None,
    user: dict = Depends(require_permission("projects.update")),
    accept_language: str | None = Header(default=None),
):
    _require_collection()
    project = _project(project_id, user)
    try:
        return {"discovery": project_discovery.discover_sources(_draft(project, payload), _locale(payload, accept_language))}
    except ValueError as exc:
        raise _value_error(exc) from exc


def _term_route(kind: str):
    def discover_terms(
        project_id: int,
        payload: dict | None = None,
        user: dict = Depends(require_permission("projects.update")),
        accept_language: str | None = Header(default=None),
    ):
        _require_collection()
        project = _project(project_id, user)
        try:
            return {"discovery": project_discovery.discover_terms(_draft(project, payload), kind, _locale(payload, accept_language))}
        except ValueError as exc:
            raise _value_error(exc) from exc

    discover_terms.__name__ = f"discover_{kind}"
    router.post(f"/api/projects/{{project_id}}/discovery/{kind}", name=f"discover_{kind}")(discover_terms)


# keywords | hashtags | accounts: one suggestion kind each, minus what the
# project already has (accounts also returns `pending` handles to confirm).
for _kind in project_discovery.TERM_KINDS:
    _term_route(_kind)


def _list(payload: dict, key: str) -> list:
    value = payload.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail=f"{key}_invalid")
    return value


@router.post("/api/projects/{project_id}/discovery/accept")
def accept_suggestions(
    project_id: int,
    payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    """Apply what a person ticked: `keywords`/`hashtags`/`usernames` (added to
    the project, never replacing), `target_audience`, and `sources`
    ([{url, name, source_type, settings}] - created when new, then linked).
    Idempotent: accepting the same thing twice changes nothing the second time."""
    _require_collection()
    payload = payload if isinstance(payload, dict) else {}
    sources = _list(payload, "sources")
    if sources:
        held = permissions_store.user_permission_keys(user)
        if not {"sources.create", "sources.update"}.issubset(held):
            raise HTTPException(status_code=403, detail="Insufficient permissions.")
    _project(project_id, user)
    keywords, hashtags, usernames = _list(payload, "keywords"), _list(payload, "hashtags"), _list(payload, "usernames")
    terms = {"project": None, "added": {"keywords": [], "hashtags": [], "usernames": []}, "target_audience_set": False}
    if keywords or hashtags or usernames or str(payload.get("target_audience") or "").strip():
        try:
            terms = project_discovery.apply_terms(
                project_id, keywords=keywords, hashtags=hashtags, usernames=usernames,
                target_audience=payload.get("target_audience"),
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Project not found.") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail="project_update_failed") from exc
    result = project_discovery.accept_sources(project_id, sources, created_by=user.get("id")) if sources else {
        "created": [], "existing": [], "linked": [], "already_linked": [], "skipped": [],
    }
    return {
        "project": terms["project"],
        "added": terms["added"],
        "target_audience_set": terms["target_audience_set"],
        "sources": result,
        "project_sources": sources_store.list_project_sources(project_id),
    }


# --- Default source pack --------------------------------------------------------

@router.get("/api/sources/defaults")
def list_default_sources(user: dict = Depends(require_permission("sources.view"))):
    return {"sources": list(default_sources.load_default_sources())}


@router.get("/api/projects/{project_id}/collection-sources/defaults")
def get_project_default_sources(project_id: int, user: dict = Depends(require_permission("sources.view"))):
    ensure_project_visible(project_id, user)
    return default_sources.default_sources_status(project_id)


@router.post("/api/projects/{project_id}/collection-sources/defaults")
def apply_project_default_sources(
    project_id: int, user: dict = Depends(require_permission("sources.create", "sources.update"))
):
    _project(project_id, user)
    result = default_sources.apply_default_sources(project_id, created_by=user.get("id"))
    return {**result, "sources": sources_store.list_project_sources(project_id)}


# --- Source diagnostics ---------------------------------------------------------

def _visible_filter(user: dict) -> tuple[str, tuple]:
    visible = visible_project_ids_or_none(user)
    if visible is None:
        return "", ()
    return " and r.project_id = any(%s)", ([int(p) for p in visible],)


@router.get("/api/sources/last-outcomes")
def list_last_outcomes(user: dict = Depends(require_permission("sources.view"))):
    """Each source's most recent collection outcome, from runs of projects the
    caller can see: {outcomes: {source_id: row}}."""
    where, params = _visible_filter(user)
    rows = db.fetch_all(
        f"""
        select distinct on (rs.source_id) {DIAGNOSTIC_COLUMNS}
        from collection_run_sources rs join collection_runs r on r.id = rs.run_id
        where rs.source_id is not null{where}
        order by rs.source_id, coalesce(rs.finished_at, rs.started_at, r.created_at) desc
        """,
        params,
    )
    return {"outcomes": {str(row["source_id"]): row for row in rows}}


@router.get("/api/sources/{source_id}/diagnostics")
def get_source_diagnostics(source_id: int, limit: int = 20, user: dict = Depends(require_permission("sources.view"))):
    """The source's recent per-run outcomes (status, HTTP status, network
    block, fetch note, error, counts), only from runs of visible projects,
    plus a summary over those rows."""
    source = sources_store.get_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found.")
    where, params = _visible_filter(user)
    rows = db.fetch_all(
        f"""
        select {DIAGNOSTIC_COLUMNS}
        from collection_run_sources rs join collection_runs r on r.id = rs.run_id
        where rs.source_id = %s{where}
        order by coalesce(rs.finished_at, rs.started_at, r.created_at) desc
        limit %s
        """,
        (int(source_id), *params, max(1, min(int(limit), 100))),
    )
    consecutive_failures = 0
    for row in rows:
        if row["status"] != "failed":
            break
        consecutive_failures += 1
    summary = {
        "runs": len(rows),
        "last_status": rows[0]["status"] if rows else None,
        "last_at": (rows[0]["finished_at"] or rows[0]["started_at"] or rows[0]["run_created_at"]) if rows else None,
        "consecutive_failures": consecutive_failures,
        "failed": sum(1 for r in rows if r["status"] == "failed"),
        "network_blocked": sum(1 for r in rows if r["network_blocked"]),
        "articles_new": sum(int(r["articles_new"] or 0) for r in rows),
    }
    return {"source": source, "diagnostics": rows, "summary": summary}
