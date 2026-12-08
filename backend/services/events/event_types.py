"""Event types: the built-in taxonomy plus the ones an operator adds.

The built-ins (analysis/labels.py VALID_EVENT_TYPES and EVENT_TYPE_ALIASES)
stay in code and can't be edited or removed. Custom types live in the
`event_types` table (migrations/0067) and are global, like actor_overrides:
one list for every project. Structured extraction offers the active custom
types to the model next to the built-ins (prompt_addition()) and normalizes
its answer through normalize(); readers that count or validate a stored type
use all_type_keys(), which includes archived custom types, so an article
labelled before its type was removed still shows and filters by it.

A custom type's `key` is what lands in insight_json.event.type, so it never
changes after creation. Archiving only stops new analysis from using it.
"""

from __future__ import annotations

import logging
import re
import threading
import time

import config
import db
from analysis import labels

logger = logging.getLogger(__name__)

KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
MAX_ACTIVE_CUSTOM = 50
MAX_ALIASES = 20
MAX_LABEL_CHARS = 60
MAX_DESCRIPTION_CHARS = 300
MAX_ALIAS_CHARS = 40
COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
# Handed out in order to a new type created without a color, skipping any
# already in use - distinct from the built-ins' colors in the dashboard's
# lib/eventTypes.js.
DEFAULT_COLORS = (
    "#c2185b", "#00897b", "#5e35b1", "#f4511e", "#3949ab", "#7cb342",
    "#8d6e63", "#00acc1", "#d81b60", "#546e7a", "#fb8c00", "#43a047",
)

# How stale a type added from another process may be before this one sees it.
_RECHECK_SECONDS = 5.0
_cache_lock = threading.Lock()
_cache: dict = {"rows": None, "loaded_at": 0.0}

_COLUMNS = "key, label_en, label_ar, description, aliases, color, archived_at, created_at, updated_at"


def fold(value) -> str:
    """The spelling-insensitive form a type key or alias is compared in:
    lowercase, spaces/slashes/ampersands/dashes to one underscore - the same
    folding structured extraction has always applied to the model's answer."""
    text = str(value or "").strip().lower()
    text = re.sub(r"[\s/&-]+", "_", text)
    return re.sub(r"_+", "_", text).strip("_")


def slugify(value) -> str:
    """A key for a type created from its English label ("Cyber attack" ->
    cyber_attack): fold() plus dropping anything outside [a-z0-9_]."""
    text = re.sub(r"[^a-z0-9_]", "", fold(value))
    text = re.sub(r"_+", "_", text).strip("_")
    if text and not text[0].isalpha():
        text = f"type_{text}"
    return text[:40].rstrip("_")


# --- reading --------------------------------------------------------------

def _load_custom() -> list[dict]:
    if not config.DATABASE_URL:
        return []
    try:
        rows = db.fetch_all(f"select {_COLUMNS} from event_types order by created_at, key")
    except Exception:
        logger.warning("event_types unreadable; using the built-in event types only", exc_info=True)
        return []
    return [_shape(row) for row in rows or [] if isinstance(row, dict) and row.get("key")]


def _shape(row: dict) -> dict:
    archived_at = row.get("archived_at")
    return {
        "key": row["key"],
        "label_en": row.get("label_en") or row["key"],
        "label_ar": row.get("label_ar") or "",
        "description": row.get("description") or "",
        "aliases": [alias for alias in (row.get("aliases") or []) if alias],
        "color": row.get("color") or "",
        "archived": archived_at is not None,
        "archived_at": archived_at.isoformat() if hasattr(archived_at, "isoformat") else archived_at,
    }


def custom_types() -> list[dict]:
    """Every custom type, archived ones included, oldest first. Cached for
    _RECHECK_SECONDS; a write in this process clears it (clear_cache())."""
    now = time.monotonic()
    with _cache_lock:
        if _cache["rows"] is not None and now - _cache["loaded_at"] < _RECHECK_SECONDS:
            return _cache["rows"]
    rows = _load_custom()
    with _cache_lock:
        _cache.update(rows=rows, loaded_at=now)
    return rows


def clear_cache() -> None:
    with _cache_lock:
        _cache.update(rows=None, loaded_at=0.0)


def active_custom_types() -> list[dict]:
    return [item for item in custom_types() if not item["archived"]]


def all_type_keys() -> tuple[str, ...]:
    """Every type a stored article may carry, in display order: the built-ins,
    then custom types (archived included), with "other" last."""
    builtin = [key for key in labels.VALID_EVENT_TYPES if key != "other"]
    custom = [item["key"] for item in custom_types() if item["key"] not in labels.VALID_EVENT_TYPES]
    return tuple(builtin + custom + ["other"])


def normalize(value) -> str:
    """One known type key, or "" when the model gave none. Exact built-in
    key, then exact active custom key, then a built-in alias, then a custom
    alias; anything else it named is "other" - it did say there was an event.
    Built-ins win, and create/update refuse a custom alias that would clash,
    so adding a type can never quietly re-route a built-in answer."""
    text = fold(value)
    if not text:
        return ""
    if text in labels.VALID_EVENT_TYPES:
        return text
    active = active_custom_types()
    for item in active:
        if item["key"] == text:
            return text
    if text in labels.EVENT_TYPE_ALIASES:
        return labels.EVENT_TYPE_ALIASES[text]
    for item in active:
        if text in item["aliases"]:
            return item["key"]
    return "other"


def prompt_addition() -> str:
    """The extra lines structured extraction's system prompt gets for the
    active custom types, or "" when there are none."""
    active = active_custom_types()
    if not active:
        return ""
    entries = []
    for item in active:
        description = _one_line(item["description"]) or _one_line(item["label_en"])
        entries.append(f"{item['key']} ({description})")
    return (
        "Additional event types: event.type may also be one of "
        + "|".join(entries)
        + " - choose one of these exactly like the listed types when it describes the main event better than any"
        " of them, and before falling back to other."
    )


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def list_for_api(*, include_usage: bool = False) -> dict:
    """GET /api/event-types: built-in keys (the dashboard names them from its
    own catalogs) and every custom type with what the editor shows."""
    custom = [dict(item) for item in custom_types()]
    result = {
        "builtin": list(labels.VALID_EVENT_TYPES),
        "custom": custom,
        "max_active_custom": MAX_ACTIVE_CUSTOM,
    }
    if include_usage:
        builtin = list(labels.VALID_EVENT_TYPES)
        usage = _usage_counts(builtin + [item["key"] for item in custom])
        for item in custom:
            item["article_count"] = usage.get(item["key"], 0)
        result["builtin_usage"] = {key: usage.get(key, 0) for key in builtin}
    return result


def _usage_counts(keys: list[str]) -> dict[str, int]:
    if not config.DATABASE_URL or not keys:
        return {}
    try:
        rows = db.fetch_all(
            """
            select insight_json -> 'event' ->> 'type' as event_type, count(*) as n
            from articles
            where insight_json -> 'event' ->> 'type' = any(%s)
            group by 1
            """,
            (keys,),
        )
    except Exception:
        logger.warning("could not count articles per custom event type", exc_info=True)
        return {}
    return {row["event_type"]: int(row["n"]) for row in rows or []}


# --- writing --------------------------------------------------------------

def _taken_words(exclude_key: str | None = None) -> dict[str, str]:
    """Every key and alias already in use -> what owns it, for clash checks.
    Archived custom types still hold their key (stored articles use it) but
    release their aliases."""
    taken = {key: f"built-in type {key}" for key in labels.VALID_EVENT_TYPES}
    # The evidence filter's "reports any event" value (evidence_links.EVENT_TYPE_ANY).
    taken["any"] = "the 'any event type' filter"
    taken.update({alias: f"built-in type {target}" for alias, target in labels.EVENT_TYPE_ALIASES.items()})
    for item in _load_custom():
        if item["key"] == exclude_key:
            continue
        taken[item["key"]] = f"event type {item['key']}"
        if not item["archived"]:
            taken.update({alias: f"event type {item['key']}" for alias in item["aliases"]})
    return taken


def _clean_text(payload: dict, field: str, limit: int, *, required: bool = False) -> str:
    value = _one_line(payload.get(field))
    if required and not value:
        raise ValueError(f"{field} is required.")
    if len(value) > limit:
        raise ValueError(f"{field} must be at most {limit} characters.")
    return value


def _clean_aliases(raw, key: str, taken: dict[str, str]) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = raw.split(",")
    if not isinstance(raw, list):
        raise ValueError("aliases must be a list of words.")
    aliases: list[str] = []
    for item in raw:
        alias = fold(item)
        if not alias or alias == key or alias in aliases:
            continue
        if len(alias) > MAX_ALIAS_CHARS:
            raise ValueError(f"Alias '{alias}' is longer than {MAX_ALIAS_CHARS} characters.")
        if alias in taken:
            raise ValueError(f"Alias '{alias}' is already used by {taken[alias]}.")
        aliases.append(alias)
    if len(aliases) > MAX_ALIASES:
        raise ValueError(f"At most {MAX_ALIASES} aliases.")
    return aliases


def _clean_color(raw, *, fallback: str = "") -> str:
    value = str(raw or "").strip()
    if not value:
        return fallback
    if not COLOR_PATTERN.match(value):
        raise ValueError("color must look like #1a2b3c.")
    return value.lower()


def _next_color() -> str:
    used = {item["color"] for item in _load_custom()}
    for color in DEFAULT_COLORS:
        if color not in used:
            return color
    return DEFAULT_COLORS[len(used) % len(DEFAULT_COLORS)]


def _get(key: str) -> dict | None:
    row = db.fetch_one(f"select {_COLUMNS} from event_types where key = %s", (key,))
    return _shape(row) if row else None


def create(payload: dict, user: dict | None) -> dict:
    payload = payload or {}
    label_en = _clean_text(payload, "label_en", MAX_LABEL_CHARS, required=True)
    label_ar = _clean_text(payload, "label_ar", MAX_LABEL_CHARS)
    description = _clean_text(payload, "description", MAX_DESCRIPTION_CHARS)
    key = fold(payload.get("key")) if payload.get("key") else slugify(label_en)
    if not KEY_PATTERN.match(key or ""):
        raise ValueError(
            "The key must start with a letter and use only lowercase letters, digits and underscores "
            "(2-40 characters) - give an English label or set the key explicitly."
        )
    taken = _taken_words()
    if key in taken:
        raise ValueError(f"'{key}' is already used by {taken[key]}.")
    if len(active_custom_types()) >= MAX_ACTIVE_CUSTOM:
        raise ValueError(f"At most {MAX_ACTIVE_CUSTOM} custom event types can be active at once.")
    aliases = _clean_aliases(payload.get("aliases"), key, taken)
    color = _clean_color(payload.get("color")) or _next_color()
    db.execute(
        """
        insert into event_types (key, label_en, label_ar, description, aliases, color, created_by, updated_by)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (key, label_en, label_ar, description, aliases, color, _user_id(user), _user_id(user)),
    )
    clear_cache()
    return _get(key)


def update(key: str, payload: dict, user: dict | None) -> dict:
    """Edit a custom type's labels, description, aliases or color. The key
    never changes - stored articles carry it."""
    payload = payload or {}
    current = _get(key)
    if current is None:
        if key in labels.VALID_EVENT_TYPES:
            raise ValueError("Built-in event types can't be edited.")
        raise LookupError(key)
    label_en = _clean_text(payload, "label_en", MAX_LABEL_CHARS, required=True) if "label_en" in payload else current["label_en"]
    label_ar = _clean_text(payload, "label_ar", MAX_LABEL_CHARS) if "label_ar" in payload else current["label_ar"]
    description = (
        _clean_text(payload, "description", MAX_DESCRIPTION_CHARS) if "description" in payload else current["description"]
    )
    aliases = (
        _clean_aliases(payload.get("aliases"), key, _taken_words(exclude_key=key))
        if "aliases" in payload else current["aliases"]
    )
    color = _clean_color(payload.get("color"), fallback=current["color"]) if "color" in payload else current["color"]
    db.execute(
        """
        update event_types
        set label_en = %s, label_ar = %s, description = %s, aliases = %s, color = %s, updated_by = %s
        where key = %s
        """,
        (label_en, label_ar, description, aliases, color, _user_id(user), key),
    )
    clear_cache()
    return _get(key)


def archive(key: str, user: dict | None) -> dict:
    """Stop offering a custom type to analysis. Articles already labelled with
    it keep it; a re-analysis picks another type for them."""
    if key in labels.VALID_EVENT_TYPES:
        raise ValueError("Built-in event types can't be removed.")
    if _get(key) is None:
        raise LookupError(key)
    db.execute(
        "update event_types set archived_at = coalesce(archived_at, now()), updated_by = %s where key = %s",
        (_user_id(user), key),
    )
    clear_cache()
    return _get(key)


def restore(key: str, user: dict | None) -> dict:
    current = _get(key)
    if current is None:
        raise LookupError(key)
    if not current["archived"]:
        return current
    if len(active_custom_types()) >= MAX_ACTIVE_CUSTOM:
        raise ValueError(f"At most {MAX_ACTIVE_CUSTOM} custom event types can be active at once.")
    # Its aliases were released while archived; drop any another type has
    # taken since rather than refusing the restore.
    taken = _taken_words(exclude_key=key)
    aliases = [alias for alias in current["aliases"] if alias not in taken]
    db.execute(
        "update event_types set archived_at = null, aliases = %s, updated_by = %s where key = %s",
        (aliases, _user_id(user), key),
    )
    clear_cache()
    return _get(key)


def _user_id(user: dict | None):
    return (user or {}).get("id")
