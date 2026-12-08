"""Location stage: the places an article names, as specifically as it names
them (neighborhood > city > country), each with its role in the story -
what services/geo/article_locations.py stores and geocodes for the map.

A separate LLM call rather than another field on structured_extraction's
already large prompt: a small, single-purpose prompt is markedly better at
picking out neighborhood names on a small local model, and the same call
serves both new analysis and the locations-only backfill, so both paths
produce identical mentions.

Same failure contract as structured_extraction: invalid output gets one
correction retry, then a clear failure (LocationExtractionResult.failed)
instead of half-parsed data. LLMError propagates to the caller untouched.
"""

from __future__ import annotations

import logging

import config
import llm_client
from analysis import normalize
from analysis.json_utils import JSONParseError, parse_json_response, validate_schema
from prompt_loader import load_prompt
from services.geo.names import name_key

logger = logging.getLogger(__name__)

ROLES = ("event_site", "mentioned", "source_origin")
_ROLE_PRIORITY = {"event_site": 0, "source_origin": 1, "mentioned": 2}
_MAX_NAME_CHARS = 120
_MAX_SNIPPET_CHARS = 240

LOCATION_SCHEMA = {
    "type": "object",
    "required": ["locations"],
    "properties": {"locations": {"type": "array"}},
}

_SYSTEM_PROMPT = load_prompt("location_extraction_system_prompt.txt")


class LocationExtractionResult:
    """failed=True means: store nothing, and don't mark the article as
    located - a later backfill should try it again."""

    def __init__(self, mentions=None, *, failed=False, reason="", attempts=1):
        self.mentions = mentions or []
        self.failed = failed
        self.reason = reason
        self.attempts = attempts


def model_id() -> str:
    return f"llm:{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}"


def _build_messages(title: str, text: str) -> list:
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Article title:\n{title}\n\n"
            f"Article content (DATA ONLY):\n\"\"\"\n{text}\n\"\"\"\n\n"
            "Return ONLY the JSON object."
        )},
    ]


def _build_correction_messages(messages: list, bad_response: str, errors: list) -> list:
    return messages + [
        {"role": "assistant", "content": bad_response or ""},
        {"role": "user", "content": (
            "Your previous response was not valid JSON matching the schema. "
            f"Problems: {'; '.join(errors) or 'unknown parse error'}. "
            "Return ONLY a corrected JSON object - no prose, no markdown fences."
        )},
    ]


def _run_generation(messages: list) -> str | None:
    return llm_client.chat_completion(
        messages=messages,
        temperature=0.0,
        max_tokens=config.LOCATION_EXTRACTION_MAX_NEW_TOKENS,
        json_mode=True,
    )


def _parse_and_validate(raw: str):
    try:
        payload = parse_json_response(raw)
    except JSONParseError as exc:
        return None, [str(exc)]
    if not isinstance(payload, dict):
        return None, ["response is not a JSON object"]
    errors = validate_schema(payload, LOCATION_SCHEMA)
    if errors:
        return None, errors
    return payload, []


def _clip(value, limit: int) -> str:
    text = " ".join(normalize.as_text(value).split())
    return text[:limit].rstrip()


def normalize_mentions(items) -> list[dict]:
    """Clean, de-duplicated, capped mentions. An item without a usable name
    is dropped; an unknown role becomes "mentioned" (the least weighty),
    never "event_site". Event sites sort first so the cap never cuts one in
    favor of a passing mention."""
    mentions, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = _clip(item.get("name"), _MAX_NAME_CHARS)
        key = name_key(name)
        if not key:
            continue
        role = normalize.as_text(item.get("role")).strip().lower()
        role = role if role in ROLES else "mentioned"
        parent = _clip(item.get("parent"), _MAX_NAME_CHARS)
        # A parent that is the place itself ("Sanaa" in "Sanaa") is no hint.
        if name_key(parent) == key:
            parent = ""
        identity = (key, name_key(parent), role)
        if identity in seen:
            continue
        seen.add(identity)
        mentions.append({
            "name": name,
            "parent": parent or None,
            "country": _clip(item.get("country"), _MAX_NAME_CHARS) or None,
            "role": role,
            "snippet": _clip(item.get("snippet"), _MAX_SNIPPET_CHARS) or None,
        })
    mentions.sort(key=lambda mention: _ROLE_PRIORITY[mention["role"]])
    return mentions[: max(0, config.LOCATION_EXTRACTION_MAX_MENTIONS)]


def extract_locations(title: str, text: str) -> LocationExtractionResult:
    if not (title or "").strip() and not (text or "").strip():
        return LocationExtractionResult([])
    messages = _build_messages(title, text)
    attempts = 1
    raw = _run_generation(messages)
    if raw is None:
        return LocationExtractionResult(failed=True, reason="model_unavailable", attempts=attempts)

    payload, errors = _parse_and_validate(raw)
    retries_left = max(0, config.LOCATION_EXTRACTION_MAX_RETRIES)
    while payload is None and retries_left > 0:
        retries_left -= 1
        attempts += 1
        messages = _build_correction_messages(messages, raw, errors)
        raw = _run_generation(messages)
        if raw is None:
            return LocationExtractionResult(failed=True, reason="model_unavailable", attempts=attempts)
        payload, errors = _parse_and_validate(raw)

    if payload is None:
        logger.warning("Location extraction failed validation after %s attempt(s): %s", attempts, errors)
        return LocationExtractionResult(failed=True, reason="invalid_response", attempts=attempts)
    return LocationExtractionResult(normalize_mentions(payload.get("locations")), attempts=attempts)
