"""A project's News Collector settings: `project_collection_settings.news_collector_*`.

strata-scraper kept these on `projects.ai_briefing_*`; here they live in the
per-project collection settings row (migration 0076), which a project only
has once something collection-related was saved for it. No row = defaults,
with the collector off.
"""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.types.json import Jsonb

import config
import db
from services.news_collector.language import SUPPORTED_OUTPUT_LANGUAGES
from services.news_collector.topics import parse_topics
from services.news_collector.window import InvalidNewsCollectorDate, coerce_date, resolve_target_date

DEFAULT_LANGUAGE = "ar"
DEFAULT_COUNT = 30
MAX_COUNT = 100

FIELDS = (
    "news_collector_enabled", "news_collector_language", "news_collector_count",
    "news_collector_date", "news_collector_timezone", "news_collector_topics",
)


def defaults() -> dict:
    return {
        "news_collector_enabled": False,
        "news_collector_language": DEFAULT_LANGUAGE,
        "news_collector_count": DEFAULT_COUNT,
        "news_collector_date": None,
        "news_collector_timezone": config.NEWS_COLLECTOR_DEFAULT_TIMEZONE,
        "news_collector_topics": None,
    }


def get_settings(project_id: int) -> dict:
    row = db.fetch_one(
        f"select {', '.join(FIELDS)}, updated_at from project_collection_settings where project_id = %s",
        (int(project_id),),
    )
    settings = defaults()
    if row:
        settings.update({key: row[key] for key in FIELDS})
        settings["updated_at"] = row.get("updated_at")
    return settings


def validate(payload: dict, current: dict | None = None) -> dict:
    """The full settings after applying `payload` (only the keys it carries)
    over `current`. Raises ValueError with a short code-like message."""
    merged = {**defaults(), **{key: value for key, value in (current or {}).items() if key in FIELDS}}
    aliases = {key.removeprefix("news_collector_"): key for key in FIELDS}
    for key, value in (payload or {}).items():
        target = aliases.get(key, key)
        if target in FIELDS:
            merged[target] = value

    merged["news_collector_enabled"] = bool(merged["news_collector_enabled"])
    language = str(merged["news_collector_language"] or DEFAULT_LANGUAGE).strip().lower()
    if language not in SUPPORTED_OUTPUT_LANGUAGES:
        raise ValueError("invalid_language")
    merged["news_collector_language"] = language
    try:
        count = int(merged["news_collector_count"] if merged["news_collector_count"] not in (None, "") else DEFAULT_COUNT)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_count") from exc
    if not 1 <= count <= MAX_COUNT:
        raise ValueError("invalid_count")
    merged["news_collector_count"] = count

    tz_name = str(merged["news_collector_timezone"] or "").strip() or config.NEWS_COLLECTOR_DEFAULT_TIMEZONE
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("invalid_timezone") from exc
    merged["news_collector_timezone"] = tz_name

    raw_date = merged["news_collector_date"]
    if raw_date in (None, ""):
        merged["news_collector_date"] = None
    else:
        try:
            day = coerce_date(raw_date)
            # Same bounds a run applies: not in the future, not older than
            # NEWS_COLLECTOR_MAX_DAYS_BACK.
            resolve_target_date(day, tz_name)
        except InvalidNewsCollectorDate as exc:
            raise ValueError("invalid_date") from exc
        merged["news_collector_date"] = day

    topics = merged["news_collector_topics"]
    if topics in (None, "", []):
        merged["news_collector_topics"] = None
    else:
        parsed = parse_topics(topics)
        if not parsed:
            raise ValueError("invalid_topics")
        merged["news_collector_topics"] = [topic.to_dict() for topic in parsed]
    return merged


def save_settings(project_id: int, payload: dict) -> dict:
    """Validate and upsert. Only the News Collector columns are written; a
    project's schedule settings in the same row are left as they are."""
    settings = validate(payload, get_settings(project_id))
    topics = settings["news_collector_topics"]
    db.execute(
        f"""
        insert into project_collection_settings (project_id, {', '.join(FIELDS)})
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (project_id) do update set
            {', '.join(f'{key} = excluded.{key}' for key in FIELDS)}
        """,
        (
            int(project_id), settings["news_collector_enabled"], settings["news_collector_language"],
            settings["news_collector_count"], settings["news_collector_date"],
            settings["news_collector_timezone"], Jsonb(topics) if topics is not None else None,
        ),
    )
    return get_settings(project_id)


def public(settings: dict) -> dict:
    """JSON-safe settings for the API."""
    out = dict(settings)
    if isinstance(out.get("news_collector_date"), date):
        out["news_collector_date"] = out["news_collector_date"].isoformat()
    return out
