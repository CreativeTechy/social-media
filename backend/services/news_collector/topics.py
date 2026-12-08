"""What the news collector covers: the global topic template, or a project's own list.

The template (storage/prompts/news_collector_topics.default.json) is the original
ChatGPT prompt's sections A-F. Each topic carries seed queries in English and
Arabic so retrieval still has something to search for if the planning step
fails or the budget runs out before it.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from prompt_loader import PROMPTS_DIR

logger = logging.getLogger(__name__)

TEMPLATE_FILE = "news_collector_topics.default.json"
_KEY_RE = re.compile(r"[^a-z0-9_]+")
DEFAULT_MAX_SHARE = 0.3


TOPIC_KINDS = ("news", "indicators")


@dataclass
class Topic:
    key: str
    label: str
    description: str
    max_share: float = DEFAULT_MAX_SHARE
    queries: dict[str, list[str]] = field(default_factory=dict)
    # "news" topics go through search -> triage -> write; the "indicators"
    # topic is the market/fuel/currency track (indicators.py), and `targets`
    # narrows it to some of the indicator template's keys (None = all).
    kind: str = "news"
    targets: list[str] | None = None

    def to_dict(self) -> dict:
        data = {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "max_share": self.max_share,
            "kind": self.kind,
            "queries": self.queries,
        }
        if self.targets is not None:
            data["targets"] = self.targets
        return data


def _clean_queries(value) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    cleaned = {}
    for lang, items in value.items():
        if isinstance(items, str):
            items = [items]
        terms = [str(item).strip() for item in items or [] if str(item or "").strip()]
        if terms:
            cleaned[str(lang).strip().lower()] = terms
    return cleaned


def _topic_from_dict(raw) -> Topic | None:
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") or "").strip()
    key = _KEY_RE.sub("_", str(raw.get("key") or label).strip().lower()).strip("_")
    if not key or not label:
        return None
    try:
        share = float(raw.get("max_share") or DEFAULT_MAX_SHARE)
    except (TypeError, ValueError):
        share = DEFAULT_MAX_SHARE
    kind = str(raw.get("kind") or "news").strip().lower()
    if kind not in TOPIC_KINDS:
        kind = "news"
    targets = raw.get("targets")
    if targets is not None:
        targets = [str(item).strip() for item in targets if str(item or "").strip()] if isinstance(targets, list) else None
    return Topic(
        key=key,
        label=label,
        description=str(raw.get("description") or label).strip(),
        max_share=min(max(share, 0.05), 1.0),
        queries=_clean_queries(raw.get("queries")),
        kind=kind,
        targets=targets,
    )


def parse_topics(raw) -> list[Topic]:
    topics, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        topic = _topic_from_dict(item)
        if topic and topic.key not in seen:
            seen.add(topic.key)
            topics.append(topic)
    return topics


def default_topics() -> list[Topic]:
    try:
        raw = json.loads((PROMPTS_DIR / TEMPLATE_FILE).read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Could not read the news collector topic template %s", TEMPLATE_FILE)
        return []
    return parse_topics(raw)


def topics_for_project(project: dict | None) -> list[Topic]:
    """The project's own topics when it has a usable list, else the template."""
    own = parse_topics((project or {}).get("news_collector_topics"))
    return own or default_topics()
