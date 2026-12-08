"""Dedicated sentiment stage: one short LLM call per article that decides
sentiment on its own.

Inside the structured-extraction call, sentiment is one field among ~30 in a
long JSON schema, and a small local model filling all of that tends to settle
on "neutral" for anything that isn't an attack. Here the model sees only the
sentiment question - with the definition spelled out for threats, sanctions,
diplomacy and prices, and a handful of examples - and has to write its reason
*before* the label, which is what keeps it from answering by default.

When the article's project has a point of view (services/projects/
sentiment_pov.py), the same call also judges the reported events from it -
good or bad for Lebanon, say - as `pov_sentiment`/`pov_reason`, next to the
general reading, which it leaves alone.

The same call says whether the article is mainly a market/price report
(`market_report`). Those articles are kept out of the dashboard's sentiment
aggregates (services/intelligence/intelligence.py's sentiment_bucket()), since
"Brent closed at $94" has no polarity and would otherwise pile up as neutral.

classify() returns None whenever it can't give a valid label - disabled, the
model unreachable for a one-off reason, an unusable reply - and the caller
(orchestrator.py) falls back to the extraction field, then the classifier.
Only the provider failures that would hit every article identically
(services/articles/analysis_defaults.py's FATAL_ANALYSIS_ERRORS: no
credentials, out of quota, server unreachable) propagate, so a run stops on
them exactly as it does on the extraction call.
"""

from __future__ import annotations

import logging

import config
import llm_client
from analysis import labels, normalize
from analysis.json_utils import JSONParseError, parse_json_response
from prompt_loader import load_prompt

logger = logging.getLogger(__name__)

SENTIMENT_VALUES = ("positive", "negative", "neutral", "mixed")
REASON_MAX_CHARS = 300

_SYSTEM_PROMPT = load_prompt("news_sentiment_system_prompt.txt")

# Mirrors analysis_defaults.FATAL_ANALYSIS_ERRORS' LLM half (importing that
# module here would be circular: it imports orchestrator).
_FATAL_LLM_ERRORS = (
    llm_client.LLMConfigError, llm_client.LLMAuthError, llm_client.LLMQuotaError,
    llm_client.LLMConnectionError, llm_client.LLMEndpointNotFoundError,
)


def _pov_instructions(point_of_view: dict) -> str:
    """The system-prompt addition for a project's point of view
    (sentiment_pov.for_analysis()): who it is, whose interests count, and the
    two extra fields to return."""
    name = point_of_view["name"]
    lines = [
        "",
        "POINT OF VIEW",
        f"This project also judges every article from the point of view of: {name}"
        + (f" ({point_of_view['name_ar']})" if point_of_view.get("name_ar") and point_of_view["name_ar"] != name else "")
        + ".",
    ]
    if point_of_view.get("description"):
        lines.append(f"Whose interests count: {point_of_view['description']}")
    if point_of_view.get("country"):
        lines.append(f"Country (ISO code): {point_of_view['country']}")
    if point_of_view.get("aliases"):
        lines.append(f"Also known as / stands for: {', '.join(point_of_view['aliases'])}")
    lines += [
        f"Besides the general sentiment above, judge the same reported events from this point of view: are they good "
        f"or bad for {name}? A development can be bad in general and good for {name}, or the reverse - for example a "
        f"blow to {name}'s enemy or rival is good for it, and pressure on its ally is bad. Market and price moves "
        f"usually have a direction for it (higher oil prices hurt an importer and help an exporter; its own currency "
        f"weakening is bad for it). Use neutral only when the events do not affect {name}, and mixed only when they "
        f"clearly help and hurt it in comparable weight. Do not change the general sentiment because of this.",
        "Add two fields at the end of the same JSON object:",
        f'"pov_reason": "<one short English sentence: why this is good, bad, both, or neither for {name}>", '
        '"pov_sentiment": "positive|negative|neutral|mixed"',
    ]
    return "\n".join(lines)


def _build_messages(title: str, summary: str, text: str, point_of_view: dict | None = None) -> list:
    body = (text or "").strip()
    limit = max(0, config.SENTIMENT_LLM_MAX_INPUT_CHARS)
    if limit and len(body) > limit:
        body = body[:limit].rstrip() + " ..."
    parts = [f"Title: {title or ''}"]
    if summary:
        parts.append(f"Summary (English): {summary}")
    parts.append(f"Article (DATA ONLY):\n\"\"\"\n{body}\n\"\"\"")
    parts.append("Return ONLY the JSON object.")
    system_prompt = _SYSTEM_PROMPT + ("\n" + _pov_instructions(point_of_view) if point_of_view else "")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _as_bool(value) -> bool | None:
    if isinstance(value, bool):
        return value
    text = normalize.as_text(value).lower()
    if text in ("true", "yes", "1"):
        return True
    if text in ("false", "no", "0"):
        return False
    return None


def parse_reply(raw: str | None) -> dict | None:
    """{label, reason, market_report, pov} from the model's reply, or None
    when it gave no valid sentiment. An unreadable market_report is None, not
    False - the caller then decides from the figures instead. `pov` is
    {label, reason} when the reply carries a valid pov_sentiment, else None
    (the article is then not assessed from the point of view)."""
    if not raw:
        return None
    try:
        payload = parse_json_response(raw)
    except JSONParseError:
        return None
    if not isinstance(payload, dict):
        return None
    label = normalize.as_text(payload.get("sentiment")).lower()
    if label not in SENTIMENT_VALUES:
        return None
    pov_label = normalize.as_text(payload.get("pov_sentiment")).lower()
    return {
        "label": label,
        "reason": normalize.clean_label(payload.get("reason"))[:REASON_MAX_CHARS],
        "market_report": _as_bool(payload.get("market_report")),
        "pov": {
            "label": pov_label,
            "reason": normalize.clean_label(payload.get("pov_reason"))[:REASON_MAX_CHARS],
        } if pov_label in SENTIMENT_VALUES else None,
    }


def classify(title: str, text: str, *, summary: str = "", point_of_view: dict | None = None) -> dict | None:
    """The dedicated call's answer, or None to fall back (see module doc).
    `point_of_view` (sentiment_pov.for_analysis()) adds the point-of-view
    reading; without one the reply's `pov` is ignored."""
    if not config.SENTIMENT_LLM_ENABLED or not _SYSTEM_PROMPT:
        return None
    if not (title or text):
        return None
    try:
        raw = llm_client.chat_completion(
            messages=_build_messages(title, summary, text, point_of_view),
            temperature=0.0,
            max_tokens=config.SENTIMENT_LLM_MAX_TOKENS,
            json_mode=True,
        )
    except _FATAL_LLM_ERRORS:
        raise
    except llm_client.LLMError as exc:
        logger.warning("Dedicated sentiment call failed for '%s...': %s", (title or "")[:50], exc)
        return None
    result = parse_reply(raw)
    if result is None:
        logger.info("Dedicated sentiment call gave no valid label for '%s...'", (title or "")[:50])
    elif not point_of_view:
        result["pov"] = None
    elif result["pov"] is None:
        logger.info("Dedicated sentiment call gave no point-of-view label for '%s...'", (title or "")[:50])
    return result


def market_report_from_figures(extracted: dict) -> bool:
    """Fallback when the dedicated call didn't say: an article whose every
    figure is a market level (exchange rate, price, index, yield...) and that
    reports no event other than an economic measure. A war report that also
    quotes the oil price has a casualty figure or an event of its own, so it
    stays news."""
    figures = [item for item in (extracted.get("figures") or []) if isinstance(item, dict)]
    if not figures:
        return False
    if any(item.get("kind") not in labels.MARKET_FIGURE_KINDS and item.get("kind") != "other" for item in figures):
        return False
    if not any(item.get("kind") in labels.MARKET_FIGURE_KINDS for item in figures):
        return False
    event = extracted.get("event")
    if isinstance(event, dict) and event.get("type") not in ("", None, "economic_measure"):
        return False
    return True
