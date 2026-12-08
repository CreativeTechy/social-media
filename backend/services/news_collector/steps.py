"""The news collector's LLM steps: plan, triage, dedupe, write.

Each step sends one small prompt, expects one small JSON object, and checks
it hard: an id the model was not shown is dropped, a malformed reply falls
back to a safe default. None of these ever sees or returns a URL.
"""

from __future__ import annotations

import json
import logging
import math

from services.news_collector.language import SUPPORTED_OUTPUT_LANGUAGES
from prompt_loader import load_prompt
from services.news_collector.llm import NewsCollectorLLM
from services.news_collector.models import Candidate, Event, FetchedPage
from services.news_collector.topics import Topic
from services.news_collector.window import DayWindow

logger = logging.getLogger(__name__)

MAX_QUERIES_PER_LANGUAGE = 5
MAX_EVENTS_PER_TOPIC = 8
SNIPPET_CHARS = 200
SOURCE_TEXT_CHARS = 2500
MIN_WORDS = 60
MAX_WORDS = 120

LANGUAGE_NAMES = {
    "ar": "Modern Standard Arabic (الفصحى)",
    "en": "English",
}


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code) or SUPPORTED_OUTPUT_LANGUAGES.get(code, code)


def _prompt(name: str) -> str:
    text = load_prompt(name)
    if not text:
        raise RuntimeError(f"Missing news collector prompt storage/prompts/{name}")
    return text


def _dedupe_terms(*groups) -> list[str]:
    seen, terms = set(), []
    for group in groups:
        for term in group or []:
            text = " ".join(str(term or "").split())
            if text and text.casefold() not in seen:
                seen.add(text.casefold())
                terms.append(text)
    return terms


# --- 1. plan ------------------------------------------------------------------

def plan_queries(llm: NewsCollectorLLM, topics: list[Topic], window: DayWindow) -> dict[str, dict[str, list[str]]]:
    """Seed queries per topic, extended by the model when it can.

    The seeds alone are a complete plan, so any failure here (bad JSON, an
    LLM error, the budget) degrades to them instead of failing the news collector.
    """
    plan = {
        topic.key: {lang: list(terms)[:MAX_QUERIES_PER_LANGUAGE] for lang, terms in topic.queries.items()}
        for topic in topics
    }
    user = json.dumps(
        {
            "target_date": window.target_date.isoformat(),
            "topics": [
                {"key": t.key, "description": t.description, "planned": plan.get(t.key, {})}
                for t in topics
            ],
        },
        ensure_ascii=False,
    )
    try:
        reply = llm.json_call(_prompt("news_collector_planner_system_prompt.txt"), user, max_tokens=1200)
    except Exception as exc:
        logger.info("news collector: planning step failed, using seed queries only: %s", exc)
        return plan
    extra = (reply or {}).get("queries")
    if not isinstance(extra, dict):
        return plan
    for topic in topics:
        suggested = extra.get(topic.key)
        if not isinstance(suggested, dict):
            continue
        for lang in ("en", "ar"):
            new_terms = suggested.get(lang)
            if not isinstance(new_terms, list):
                continue
            new_terms = [t for t in new_terms if isinstance(t, str) and 0 < len(t.split()) <= 8]
            plan.setdefault(topic.key, {})[lang] = _dedupe_terms(
                plan[topic.key].get(lang), new_terms
            )[:MAX_QUERIES_PER_LANGUAGE]
    return plan


# --- 2. triage ----------------------------------------------------------------

def _candidate_line(candidate: Candidate, window: DayWindow) -> str:
    when = ""
    if candidate.published_at is not None:
        when = candidate.published_at.astimezone(window.tz).strftime("%Y-%m-%d %H:%M")
    parts = [f"[{candidate.id}] {candidate.title}"]
    if candidate.publisher:
        parts.append(f"- {candidate.publisher}")
    if when:
        parts.append(f"({when})")
    line = " ".join(parts)
    if candidate.snippet:
        line += f" :: {candidate.snippet[:SNIPPET_CHARS]}"
    return line


def _clamp_importance(value) -> int:
    try:
        return max(1, min(10, int(round(float(value)))))
    except (TypeError, ValueError):
        return 1


def parse_events(reply, topic: Topic, candidates: list[Candidate], next_id) -> list[Event]:
    """Validate a triage reply against the candidates the model was shown."""
    allowed = {c.id for c in candidates}
    events = []
    claimed: set[int] = set()
    raw_events = (reply or {}).get("events") if isinstance(reply, dict) else None
    for raw in raw_events if isinstance(raw_events, list) else []:
        if not isinstance(raw, dict):
            continue
        summary = " ".join(str(raw.get("summary") or "").split())
        ids = []
        for value in raw.get("candidates") or []:
            try:
                candidate_id = int(value)
            except (TypeError, ValueError):
                continue
            # A number the model was not shown, or one already given to an
            # earlier event, is ignored rather than trusted.
            if candidate_id in allowed and candidate_id not in claimed and candidate_id not in ids:
                ids.append(candidate_id)
        if not summary or not ids:
            continue
        claimed.update(ids)
        events.append(
            Event(
                id=next_id(),
                topic=topic.key,
                summary=summary,
                importance=_clamp_importance(raw.get("importance")),
                candidate_ids=ids,
                contested=bool(raw.get("contested")),
            )
        )
        if len(events) >= MAX_EVENTS_PER_TOPIC:
            break
    return events


def triage_topic(llm: NewsCollectorLLM, topic: Topic, candidates: list[Candidate], window: DayWindow, next_id) -> list[Event]:
    if not candidates:
        return []
    user = "\n".join(
        [
            f"Topic: {topic.label}",
            f"Topic description: {topic.description}",
            f"Target date: {window.target_date.isoformat()}",
            "Search results:",
            *(_candidate_line(c, window) for c in candidates),
        ]
    )
    reply = llm.json_call(_prompt("news_collector_triage_system_prompt.txt"), user, max_tokens=1500)
    return parse_events(reply, topic, candidates, next_id)


# --- 3. dedupe + select ---------------------------------------------------------

def merge_duplicates(events: list[Event], groups) -> list[Event]:
    """Fold each duplicate group into its most important member."""
    by_id = {event.id: event for event in events}
    removed: set[int] = set()
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, list):
            continue
        members = []
        for value in group:
            try:
                event = by_id.get(int(value))
            except (TypeError, ValueError):
                event = None
            if event is not None and event.id not in removed and event not in members:
                members.append(event)
        if len(members) < 2:
            continue
        members.sort(key=lambda e: -e.importance)
        keeper = members[0]
        for other in members[1:]:
            for candidate_id in other.candidate_ids:
                if candidate_id not in keeper.candidate_ids:
                    keeper.candidate_ids.append(candidate_id)
            keeper.contested = keeper.contested and other.contested
            removed.add(other.id)
    return [event for event in events if event.id not in removed]


def dedupe_events(llm: NewsCollectorLLM, events: list[Event]) -> list[Event]:
    if len(events) < 2:
        return events
    user = "\n".join(f"{e.id} [{e.topic}] {e.summary}" for e in events)
    try:
        reply = llm.json_call(_prompt("news_collector_dedupe_system_prompt.txt"), user, max_tokens=600)
    except Exception as exc:
        logger.info("news collector: dedupe step failed, keeping events as they are: %s", exc)
        return events
    return merge_duplicates(events, (reply or {}).get("duplicates"))


def select_events(events: list[Event], topics: list[Topic], limit: int) -> list[Event]:
    """Most important first, with no topic taking more than its share.

    Slots a quota leaves empty are then filled from the overflow, so a quiet
    day on most topics still produces as many items as there is real news.
    """
    shares = {topic.key: topic.max_share for topic in topics}
    ordered = sorted(events, key=lambda e: (-e.importance, e.id))
    chosen, overflow, per_topic = [], [], {}
    for event in ordered:
        cap = max(1, math.ceil(limit * shares.get(event.topic, 0.3)))
        if len(chosen) < limit and per_topic.get(event.topic, 0) < cap:
            chosen.append(event)
            per_topic[event.topic] = per_topic.get(event.topic, 0) + 1
        else:
            overflow.append(event)
    for event in overflow:
        if len(chosen) >= limit:
            break
        chosen.append(event)
    chosen.sort(key=lambda e: (-e.importance, e.id))
    return chosen


# --- 4. write -------------------------------------------------------------------

def _source_block(index: int, page: FetchedPage, window: DayWindow) -> str:
    when = page.published_at.astimezone(window.tz).strftime("%Y-%m-%d %H:%M") if page.published_at else "unknown"
    return (
        f"Source {index} - {page.publisher or 'unknown publisher'} - published {when}\n"
        f"Headline: {page.title}\n"
        f"{page.text[:SOURCE_TEXT_CHARS]}"
    )


def write_item(
    llm: NewsCollectorLLM,
    event: Event,
    pages: list[FetchedPage],
    window: DayWindow,
    language: str,
    problems: list[str] | None = None,
):
    system = (
        _prompt("news_collector_writer_system_prompt.txt")
        .replace("{language_name}", language_name(language))
        .replace("{min_words}", str(MIN_WORDS))
        .replace("{max_words}", str(MAX_WORDS))
    )
    lines = [
        f"Development: {event.summary}",
        f"Target date: {window.target_date.isoformat()}",
    ]
    if event.contested:
        lines.append("Note: the main claim comes from a party to the conflict and is not independently confirmed.")
    lines.extend(_source_block(i, page, window) for i, page in enumerate(pages, start=1))
    if problems:
        lines.append("Your previous answer was rejected because: " + "; ".join(problems) + ". Fix these.")
    reply = llm.json_call(system, "\n\n".join(lines), max_tokens=1200)
    if not isinstance(reply, dict):
        return None
    return {
        "title": " ".join(str(reply.get("title") or "").split()),
        "text": " ".join(str(reply.get("text") or "").split()),
    }
