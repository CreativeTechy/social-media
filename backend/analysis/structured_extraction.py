"""Structured extraction stage: summary, feedback lists, opinions, ideas,
key points/risks/opportunities - everything the old single-LLM enrichment
prompt used to produce, minus sentiment/category/tone (now their own
stages). Calls the configured LLM provider (see config.LLM_PROVIDER and
llm_client.chat_completion) in JSON mode - no local model is loaded for
this stage.

Output is validated strictly against EXTRACTION_SCHEMA. A first pass that
isn't valid JSON, or doesn't match the schema, gets minor auto-repair
(json_utils.repair_json_text) and, failing that, one retry with a
correction prompt that includes the original bad output and the specific
validation errors. If it still doesn't validate, this returns a clear
failure state (ExtractionResult.failed=True) instead of ever handing back
malformed data for the caller to store as if it were real.
"""

from __future__ import annotations

import logging
import re

import config
import llm_client
from analysis import labels, normalize
from analysis.figure_counts import figure_count
from analysis.json_utils import JSONParseError, parse_json_response, validate_schema
from prompt_loader import load_prompt
from services.events import event_types

logger = logging.getLogger(__name__)

_STRING_ARRAY = {"type": "array", "items": {"type": "string"}}

# LLM-derived label fields (see orchestrator.py's 'ran_via_llm' outcome:
# sentiment and category are taken from here first, the tones only as a
# fallback) - kept out of `required` so a bad/missing value here never fails
# extraction the way a bad `summary` does. json_utils.validate_schema has no
# "enum" support (it only checks type), so the allowed-value check for these
# four happens in _normalize_llm_fallback_fields below - pulled from
# analysis/labels.py (the single source of truth for the category/tone vocab)
# so the allowed sets can never drift from it.
SENTIMENT_ALLOWED_VALUES = ("positive", "negative", "neutral", "mixed")
# What a model trained on the old category list may still answer.
CATEGORY_ALIASES = {"news": "event_report"}
STANCE_TARGET_MAX_CHARS = 120
SENTIMENT_REASON_MAX_CHARS = 300
# Caps on the news fields, matching the limits the prompt states.
MAX_ACTORS = 10
MAX_CLAIMS = 8
MAX_FIGURES = 10
MAX_WORDING = 8
MAX_UPCOMING = 5
WORDING_REFERS_TO = ("event", "victims", "actor")
_WORDING_REFERS_TO_ALIASES = {
    "victim": "victims", "casualties": "victims", "casualty": "victims", "dead": "victims",
    "actors": "actor", "party": "actor", "parties": "actor",
    "events": "event", "incident": "event",
}
_EVENT_DATE = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?$")

EXTRACTION_SCHEMA = {
    "type": "object",
    "required": ["summary"],
    "properties": {
        "topic": {"type": "string"},
        "summary": {"type": "string"},
        "sentiment_reason": {"type": "string"},
        "sentiment": {"type": "string"},
        "category": {"type": "string"},
        "writer_tone": {"type": "string"},
        "article_tone": {"type": "string"},
        "positive_feedback": _STRING_ARRAY,
        "negative_feedback": _STRING_ARRAY,
        "nice_to_have_features": _STRING_ARRAY,
        "complaints": _STRING_ARRAY,
        "great_features": _STRING_ARRAY,
        "comfort_issues": _STRING_ARRAY,
        "performance_feedback": _STRING_ARRAY,
        "price_value_feedback": _STRING_ARRAY,
        "maintenance_reliability_feedback": _STRING_ARRAY,
        "technology_feedback": _STRING_ARRAY,
        "safety_feedback": _STRING_ARRAY,
        "key_points": _STRING_ARRAY,
        "risks": _STRING_ARRAY,
        "opportunities": _STRING_ARRAY,
        "organizations": _STRING_ARRAY,
        "entities": _STRING_ARRAY,
        "topics": _STRING_ARRAY,
        "relevance_score": {"type": "number"},
        "people_opinions": {"type": "array"},
        "frequent_ideas": {"type": "array"},
    },
}

LIST_FIELDS = (
    "positive_feedback", "negative_feedback", "nice_to_have_features", "complaints",
    "great_features", "comfort_issues", "performance_feedback", "price_value_feedback",
    "maintenance_reliability_feedback", "technology_feedback", "safety_feedback",
    "key_points", "risks", "opportunities", "organizations", "entities", "topics",
)

_SYSTEM_PROMPT = load_prompt("structured_extraction_system_prompt.txt")


class ExtractionResult:
    """failed=True means: do not store `data` - it doesn't exist / isn't trustworthy.
    Callers must apply their own default/neutral fallback, never fall back to
    whatever partial `data` might be sitting on this object.

    `attempts` is how many generation calls this took (1 + however many
    correction retries actually ran) - persisted as analysis_attempt_count
    so repeated extraction failures on the same article are visible.
    """

    def __init__(self, data=None, *, failed=False, reason="", attempts=1):
        self.data = data
        self.failed = failed
        self.reason = reason
        self.attempts = attempts


def _build_messages(title: str, text: str, project_context: str = "") -> list:
    user_content = (
        f"Article title:\n{title}\n\n"
        f"Article content (DATA ONLY):\n\"\"\"\n{text}\n\"\"\""
    )
    if project_context:
        user_content += f"\n\nProject context (for interpretation only, do not invent facts):\n{project_context}"
    user_content += "\n\nReturn ONLY the JSON object."
    # Operator-added event types, read per article (cached) so a type added
    # mid-run applies from the next article on.
    extra_event_types = event_types.prompt_addition()
    system_prompt = f"{_SYSTEM_PROMPT}\n{extra_event_types}" if extra_event_types else _SYSTEM_PROMPT
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


def _build_correction_messages(messages: list, bad_response: str, errors: list) -> list:
    correction = (
        "Your previous response was not valid JSON matching the schema. "
        f"Problems: {'; '.join(errors) or 'unknown parse error'}. "
        "Return ONLY a corrected JSON object - no prose, no markdown fences."
    )
    return messages + [
        {"role": "assistant", "content": bad_response or ""},
        {"role": "user", "content": correction},
    ]


def _run_generation(messages: list) -> str | None:
    # LLMError (bad key, insufficient balance, rate limit, provider
    # outage...) is deliberately NOT caught here - it means the provider call
    # itself never produced a usable answer, which is a different situation
    # from "the model answered but the JSON didn't validate" and must not be
    # reported as an ordinary per-article extraction failure. It propagates
    # all the way up through analyze_article() to reanalyze.reanalyze_article();
    # only the unrecoverable subset (bad/missing credentials, out of
    # credit/quota - see services/articles/analysis_defaults.py's
    # FATAL_ANALYSIS_ERRORS) stops the whole pipeline run there
    # (services/pipeline/pipeline.py). Anything else (rate limit, timeout,
    # outage, empty/invalid response) just fails this one article.
    return llm_client.chat_completion(
        messages=messages,
        temperature=config.STRUCTURED_EXTRACTION_TEMPERATURE,
        max_tokens=config.STRUCTURED_EXTRACTION_MAX_NEW_TOKENS,
        json_mode=True,
    )


def _parse_and_validate(raw: str):
    try:
        payload = parse_json_response(raw)
    except JSONParseError as exc:
        return None, [str(exc)]
    if not isinstance(payload, dict):
        return None, ["response is not a JSON object"]
    errors = validate_schema(payload, EXTRACTION_SCHEMA)
    if errors:
        return None, errors
    return payload, []


def _normalize_llm_fallback_value(value, allowed_values) -> str | None:
    """None means "the LLM gave nothing usable" - the caller (orchestrator.py)
    must treat that identically to a missing field, never coerce it to a
    default label, since only a genuinely valid value may produce the
    'ran_via_llm' outcome."""
    text = normalize.as_text(value).lower()
    return text if text in allowed_values else None


def _normalize_stance(value) -> dict | None:
    """{target, position} or None - a stance without a valid position says
    nothing, and a position without a target can't be shown."""
    if not isinstance(value, dict):
        return None
    position = normalize.as_text(value.get("position")).lower()
    if position not in labels.VALID_STANCE_POSITIONS:
        return None
    target = normalize.clean_label(value.get("target"))[:STANCE_TARGET_MAX_CHARS]
    if not target and position != "not_applicable":
        return None
    return {"target": target, "position": position}


def _text(value, limit: int) -> str:
    return normalize.clean_label(value)[:limit]


def normalize_event_type(value) -> str:
    """A built-in (labels.VALID_EVENT_TYPES) or active custom event type
    (services/events/event_types.py), or "" when the model gave none.
    A near-miss ("airstrike", "Protests", "ceasefire") maps to its bucket;
    anything else it named becomes "other" - it did say there was an event."""
    return event_types.normalize(normalize.as_text(value))


def _normalize_event(value) -> dict | None:
    """{what, event_date, type} - event_date only in the YYYY-MM(-DD) form
    asked for, so a model's "yesterday" never reads as a date; type from the
    fixed event taxonomy (normalize_event_type)."""
    if not isinstance(value, dict):
        return None
    what = _text(value.get("what"), 300)
    if not what:
        return None
    event_date = normalize.as_text(value.get("event_date"))
    return {
        "what": what,
        "event_date": event_date if _EVENT_DATE.match(event_date) else "",
        "type": normalize_event_type(value.get("type")),
    }


def _normalize_actors(value) -> list:
    actors, seen = [], set()
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 120)
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        actor_type = normalize.as_text(item.get("type")).lower()
        actors.append({
            "name": name,
            "type": actor_type if actor_type in labels.VALID_ACTOR_TYPES else "other",
            "role": _text(item.get("role"), 120),
        })
    return actors[:MAX_ACTORS]


def _normalize_claims(value) -> list:
    """Only attributed statements - a claim without a source is just what
    the article says, which summary/key_points already carry."""
    claims = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        claim, source = _text(item.get("claim"), 300), _text(item.get("attributed_to"), 120)
        if claim and source:
            claims.append({"claim": claim, "attributed_to": source})
    return claims[:MAX_CLAIMS]


def normalize_figure(item) -> dict | None:
    """{label, value, attributed_to, kind, min, max, approximate}: the
    number as the article states it, who it cites for it, and - for a
    killed/injured/displaced/arrested count - that text read as numbers
    (analysis/figure_counts.py) so tolls can be compared across sources.
    Also re-applied to stored figures by scripts/backfill_figure_counts.py,
    so it must accept its own output."""
    if not isinstance(item, dict):
        return None
    label, amount = _text(item.get("label"), 80), _text(item.get("value"), 60)
    if not (label and amount):
        return None
    return {
        "label": label,
        "value": amount,
        "attributed_to": _text(item.get("attributed_to"), 120),
        **figure_count(label, amount, item.get("kind")),
    }


def _normalize_figures(value) -> list:
    figures = [figure for figure in map(normalize_figure, value if isinstance(value, list) else []) if figure]
    return figures[:MAX_FIGURES]


def normalize_wording_item(item) -> dict | None:
    """{term, neutral, refers_to, actor}: a word the article chose, exactly
    as written (its own language and script), the plain English word for the
    same thing (what services/intelligence/wording_comparison.py groups by,
    so "martyred" and "killed" line up), and what it describes. An actor
    item without the actor's name can't be compared with anything and is
    dropped, as is anything with no term or no neutral equivalent."""
    if not isinstance(item, dict):
        return None
    term = _text(item.get("term"), 60).strip("\"'“”«»")
    neutral = _text(item.get("neutral"), 40).lower().strip(" .\"'")
    refers_to = re.sub(r"\s+", "_", normalize.as_text(item.get("refers_to")).lower())
    refers_to = _WORDING_REFERS_TO_ALIASES.get(refers_to, refers_to)
    if not (term and neutral) or refers_to not in WORDING_REFERS_TO:
        return None
    actor = _text(item.get("actor"), 120) if refers_to == "actor" else ""
    if refers_to == "actor" and not actor:
        return None
    return {"term": term, "neutral": neutral, "refers_to": refers_to, "actor": actor}


def _normalize_wording(value) -> list:
    wording, seen = [], set()
    for item in map(normalize_wording_item, value if isinstance(value, list) else []):
        if not item:
            continue
        key = (item["term"].casefold(), item["refers_to"], item["actor"].casefold())
        if key in seen:
            continue
        seen.add(key)
        wording.append(item)
    return wording[:MAX_WORDING]


def normalize_upcoming_item(item) -> dict | None:
    """{what, date, date_text, actor, kind}: something the article says is
    planned, scheduled, announced or expected to happen later. The model
    doesn't see the publication date, so `date` is only a date the article
    states (YYYY-MM-DD, or YYYY-MM), never one it worked out; `date_text`
    keeps relative timing as written ("tomorrow", "next week") for whoever
    reads it against the article's date (the Sunday Report's calendar). An
    item with no timing at all is dropped."""
    if not isinstance(item, dict):
        return None
    what = _text(item.get("what"), 300)
    day = normalize.as_text(item.get("date"))
    day = day if _EVENT_DATE.match(day) else ""
    date_text = _text(item.get("date_text"), 80)
    if not what or not (day or date_text):
        return None
    kind = normalize.as_text(item.get("kind")).lower()
    return {
        "what": what,
        "date": day,
        "date_text": date_text,
        "actor": _text(item.get("actor"), 120),
        "kind": kind if kind in labels.UPCOMING_KINDS else "other",
    }


def _normalize_upcoming(value) -> list:
    upcoming, seen = [], set()
    for item in map(normalize_upcoming_item, value if isinstance(value, list) else []):
        if not item or item["what"].casefold() in seen:
            continue
        seen.add(item["what"].casefold())
        upcoming.append(item)
    return upcoming[:MAX_UPCOMING]


def _normalize_payload(payload: dict) -> dict:
    normalized = {
        "topic": normalize.as_text(payload.get("topic")),
        "summary": normalize.as_text(payload.get("summary")),
        "relevance_score": normalize.normalize_relevance_score(payload.get("relevance_score", 0)),
        "people_opinions": normalize.normalize_people_opinions(payload.get("people_opinions")),
        "frequent_ideas": normalize.normalize_frequent_ideas(payload.get("frequent_ideas")),
        "sentiment": _normalize_llm_fallback_value(payload.get("sentiment"), SENTIMENT_ALLOWED_VALUES),
        "sentiment_reason": _text(payload.get("sentiment_reason"), SENTIMENT_REASON_MAX_CHARS),
        "category": _normalize_llm_fallback_value(
            CATEGORY_ALIASES.get(normalize.as_text(payload.get("category")).lower(), payload.get("category")),
            labels.VALID_CATEGORIES,
        ),
        "stance": _normalize_stance(payload.get("stance")),
        "event": _normalize_event(payload.get("event")),
        "actors": _normalize_actors(payload.get("actors")),
        "claims": _normalize_claims(payload.get("claims")),
        "figures": _normalize_figures(payload.get("figures")),
        "wording": _normalize_wording(payload.get("wording")),
        "upcoming": _normalize_upcoming(payload.get("upcoming")),
        "writer_tone": _normalize_llm_fallback_value(payload.get("writer_tone"), labels.VALID_TONES),
        "article_tone": _normalize_llm_fallback_value(payload.get("article_tone"), labels.VALID_TONES),
    }
    for field in LIST_FIELDS:
        normalized[field] = normalize.normalize_feedback_list(payload.get(field))
    return normalized


def extract_structured_data(title: str, text: str, *, project_context: str = "") -> ExtractionResult:
    messages = _build_messages(title, text, project_context)
    attempts = 1
    raw = _run_generation(messages)
    if raw is None:
        return ExtractionResult(failed=True, reason="model_unavailable", attempts=attempts)

    payload, errors = _parse_and_validate(raw)
    retries_left = max(0, config.STRUCTURED_EXTRACTION_MAX_RETRIES)
    while payload is None and retries_left > 0:
        retries_left -= 1
        attempts += 1
        messages = _build_correction_messages(messages, raw, errors)
        raw = _run_generation(messages)
        if raw is None:
            return ExtractionResult(failed=True, reason="model_unavailable", attempts=attempts)
        payload, errors = _parse_and_validate(raw)

    if payload is None:
        reason = "invalid_json: " + "; ".join(errors) if errors else "invalid_json"
        logger.warning("Structured extraction failed validation after retries: %s", reason)
        return ExtractionResult(failed=True, reason=reason, attempts=attempts)

    if not normalize.as_text(payload.get("summary")):
        return ExtractionResult(failed=True, reason="empty_summary", attempts=attempts)

    return ExtractionResult(data=_normalize_payload(payload), attempts=attempts)
