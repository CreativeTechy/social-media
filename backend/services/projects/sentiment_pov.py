"""A project's sentiment point of view (table project_sentiment_pov).

Sentiment's general reading asks whether what an article reports is good or
bad "for the people involved" - which has no answer for much news until you
say whose interests count: oil up is bad for Lebanon and good for Saudi
Arabia. A project can name one point of view; analysis then also judges each
article from it (analysis/news_sentiment.py, in the same dedicated call) and
stores the result as insight_json.pov_sentiment = {label, reason, pov_name,
pov_key}, next to the untouched general reading.

`pov_key` is what ties a stored reading to the point of view it was judged
from: a reading counts only while its key matches the project's current one
(services/intelligence/intelligence.py's pov_sentiment_bucket()), so
renaming or replacing the point of view leaves older readings "not assessed
from this view" until the articles are re-analyzed. Editing only the
description, country or aliases keeps the key.
"""

from __future__ import annotations

import logging
import re

import db

logger = logging.getLogger(__name__)

MAX_ALIASES = 20
NAME_MAX_CHARS = 120
ALIAS_MAX_CHARS = 80
DESCRIPTION_MAX_CHARS = 300

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")


class SentimentPovError(ValueError):
    """A point of view that can't be saved as given (the message says why)."""


def _clean_line(value, limit: int) -> str:
    text = re.sub(r"\s+", " ", _CONTROL_CHARS.sub(" ", str(value or ""))).strip()
    return text[:limit].strip()


def pov_key(name_en: str, name_ar: str = "") -> str:
    """The identity of a point of view: its English name, else its Arabic
    one, case- and space-insensitive. "" when it has neither."""
    name = _clean_line(name_en, NAME_MAX_CHARS) or _clean_line(name_ar, NAME_MAX_CHARS)
    return name.casefold()


def _empty() -> dict:
    return {
        "name_en": "", "name_ar": "", "country": "", "aliases": [], "description": "",
        "configured": False, "key": "", "updated_at": None,
    }


def get_pov(project_id: int) -> dict:
    """The project's point of view; `configured` False when it has none (or
    the read failed - analysis then simply gives the general reading)."""
    try:
        row = db.fetch_one(
            """select name_en, name_ar, country, aliases, description, updated_at
               from public.project_sentiment_pov where project_id = %s""",
            (int(project_id),),
        )
    except Exception:
        logger.warning("Reading the sentiment point of view of project %s failed", project_id, exc_info=True)
        row = None
    if not row:
        return _empty()
    pov = {
        "name_en": row.get("name_en") or "",
        "name_ar": row.get("name_ar") or "",
        "country": row.get("country") or "",
        "aliases": list(row.get("aliases") or []),
        "description": row.get("description") or "",
    }
    pov["key"] = pov_key(pov["name_en"], pov["name_ar"])
    pov["configured"] = bool(pov["key"])
    updated_at = row.get("updated_at")
    pov["updated_at"] = updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at
    return pov


def save_pov(project_id: int, payload: dict, user: dict | None) -> dict:
    """Sets the point of view from {name_en, name_ar, country, aliases,
    description}. Both names empty clears it (clear_pov())."""
    if not isinstance(payload, dict):
        raise SentimentPovError("Expected a JSON object.")
    name_en = _clean_line(payload.get("name_en"), NAME_MAX_CHARS)
    name_ar = _clean_line(payload.get("name_ar"), NAME_MAX_CHARS)
    country = _clean_line(payload.get("country"), 2).upper()
    description = _clean_line(payload.get("description"), DESCRIPTION_MAX_CHARS)
    raw_aliases = payload.get("aliases") or []
    if isinstance(raw_aliases, str):
        raw_aliases = raw_aliases.split(",")
    if not isinstance(raw_aliases, list):
        raise SentimentPovError("aliases must be a list of strings.")
    aliases: list[str] = []
    for alias in raw_aliases:
        text = _clean_line(alias, ALIAS_MAX_CHARS)
        if text and text.casefold() not in {a.casefold() for a in aliases}:
            aliases.append(text)
    if len(aliases) > MAX_ALIASES:
        raise SentimentPovError(f"At most {MAX_ALIASES} aliases.")
    if country:
        from services.competitors.countries import COUNTRIES
        if not _COUNTRY_CODE.match(country) or country not in COUNTRIES:
            raise SentimentPovError("country must be an ISO 3166 alpha-2 code.")
    if not (name_en or name_ar):
        if country or aliases or description:
            raise SentimentPovError("Give the point of view a name.")
        return clear_pov(project_id)
    db.execute(
        """
        insert into public.project_sentiment_pov
            (project_id, name_en, name_ar, country, aliases, description, updated_by)
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (project_id) do update
           set name_en = excluded.name_en, name_ar = excluded.name_ar, country = excluded.country,
               aliases = excluded.aliases, description = excluded.description,
               updated_by = excluded.updated_by
        """,
        (int(project_id), name_en, name_ar, country, aliases, description, (user or {}).get("id")),
    )
    logger.info("Sentiment point of view of project %s set", project_id)
    return get_pov(project_id)


def clear_pov(project_id: int) -> dict:
    db.execute("delete from public.project_sentiment_pov where project_id = %s", (int(project_id),))
    logger.info("Sentiment point of view of project %s cleared", project_id)
    return _empty()


def for_analysis(pov: dict | None) -> dict | None:
    """What analysis needs of a configured point of view (None otherwise):
    the name the prompt uses, the key the reading is stored under, and the
    details that help the model judge it."""
    if not pov or not pov.get("configured"):
        return None
    return {
        "name": pov.get("name_en") or pov.get("name_ar"),
        "name_ar": pov.get("name_ar") or "",
        "key": pov.get("key") or pov_key(pov.get("name_en", ""), pov.get("name_ar", "")),
        "country": pov.get("country") or "",
        "aliases": list(pov.get("aliases") or []),
        "description": pov.get("description") or "",
    }
