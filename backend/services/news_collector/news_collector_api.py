"""AI News Collector HTTP API (integration phase 04).

Mirrors strata-scraper's api/routers/news_collector.py for what this product
keeps: a project's briefing history, one briefing in detail (its steps,
candidates, screening decisions and saved articles) and the project's News
Collector settings. There is no "start" route: a briefing is a collection
run with `options.news_collector=true`, queued through POST
/api/collection-runs and executed by the collector worker.

Reads need `collection.view`; changing settings needs `projects.update`.
Every route is project-scoped: a project the user can't see answers 404
exactly like one that doesn't exist, including a briefing looked up by id.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

import config
import db
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none
from services.news_collector import news_collector_store as store
from services.news_collector import settings_store
from services.news_collector.indicators import load_targets
from services.news_collector.topics import default_topics
from services.news_collector.window import resolve_timezone

router = APIRouter(tags=["news-collector"])

NOT_FOUND = "Not found."


def _project_or_404(project_id: int, user: dict) -> dict:
    ensure_project_visible(project_id, user)
    project = db.fetch_one("select id, name from projects where id = %s", (int(project_id),))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _briefing_or_404(briefing_id: int, user: dict) -> dict:
    briefing = store.get_run(briefing_id)
    if not briefing:
        raise HTTPException(status_code=404, detail="News Collector run not found.")
    visible = visible_project_ids_or_none(user)
    if visible is not None and (briefing.get("project_id") is None or int(briefing["project_id"]) not in set(visible)):
        raise HTTPException(status_code=404, detail="News Collector run not found.")
    return briefing


def _published_date(item: dict, tz) -> str | None:
    """YYYY-MM-DDTHH:MM:SS in the briefing's timezone, or YYYY-MM-DD when the
    source only gave a date - never a time nobody reported."""
    value = item.get("published_at")
    if not isinstance(value, datetime):
        return str(item.get("published") or "")[:10] or None
    if item.get("published_precision") == "day":
        return str(item.get("published") or "")[:10] or value.date().isoformat()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")


def _defaults() -> dict:
    return {
        "collection_enabled": bool(config.COLLECTION_ENABLED),
        "language": settings_store.DEFAULT_LANGUAGE,
        "count": settings_store.DEFAULT_COUNT,
        "max_count": settings_store.MAX_COUNT,
        "max_days_back": config.NEWS_COLLECTOR_MAX_DAYS_BACK,
        "timezone": config.NEWS_COLLECTOR_DEFAULT_TIMEZONE,
        "indicator_lookback_days": config.NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS,
        # The full template, so the editor can start from it and a project
        # left at NULL shows exactly what it runs.
        "topics": [topic.to_dict() for topic in default_topics()],
        "indicators": [
            {"key": target.key, "name": target.name, "kind": target.kind,
             "enabled": target.kind != "market" or bool(config.NEWS_COLLECTOR_YAHOO_FINANCE)}
            for target in load_targets()
        ],
    }


def _shape_run(row: dict) -> dict:
    out = dict(row)
    if isinstance(out.get("target_date"), date):
        out["target_date"] = out["target_date"].isoformat()
    return out


@router.get("/api/projects/{project_id}/news-collector/runs")
def list_project_news_collector_runs(
    project_id: int,
    limit: int = 20,
    offset: int = 0,
    user: dict = Depends(require_permission("collection.view")),
):
    """The project's briefing history, newest first."""
    _project_or_404(project_id, user)
    return {
        "runs": [_shape_run(row) for row in store.list_runs(project_id, limit=limit, offset=offset)],
        "total": store.count_runs(project_id),
    }


@router.get("/api/news-collector/runs/{briefing_id}")
def get_news_collector_run(briefing_id: int, user: dict = Depends(require_permission("collection.view"))):
    """One briefing: its steps, candidates, screening decisions and the
    articles it saved (linking to /articles/:id)."""
    briefing = _briefing_or_404(briefing_id, user)
    tz = resolve_timezone(briefing.get("timezone"))
    collection_run = db.fetch_one(
        "select id, status, stage, trigger, options, started_at, finished_at from collection_runs where id = %s",
        (briefing["collection_run_id"],),
    )
    items = [
        {
            "rank": item["rank"], "topic": item["topic"], "kind": item["kind"], "origin": item["origin"],
            "outcome": item["outcome"], "article_id": item["article_id"], "title": item["title"],
            "text": item["text"], "source_url": item["source_url"], "url": item["url"],
            "published_date": _published_date(item, tz), "analysis_status": item["analysis_status"],
        }
        for item in store.list_items(briefing["id"])
    ]
    return {
        "run": _shape_run(briefing),
        "collection_run": collection_run,
        "steps": store.list_steps(briefing["id"]),
        "candidates": store.list_candidates(briefing["id"]),
        "screenings": store.list_screenings(briefing["collection_run_id"]),
        "items": items,
    }


@router.get("/api/projects/{project_id}/news-collector/settings")
def get_project_news_collector_settings(project_id: int, user: dict = Depends(require_permission("collection.view"))):
    _project_or_404(project_id, user)
    return {"settings": settings_store.public(settings_store.get_settings(project_id)), "defaults": _defaults()}


@router.put("/api/projects/{project_id}/news-collector/settings")
def update_project_news_collector_settings(
    project_id: int,
    payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _project_or_404(project_id, user)
    try:
        saved = settings_store.save_settings(project_id, payload or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"settings": settings_store.public(saved), "defaults": _defaults()}
