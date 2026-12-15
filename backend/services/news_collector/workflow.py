"""What the AI News Collector does, read from the live code and settings.

Backs the dashboard's Workflow & prompts page (GET /api/news-collector/workflow):
the steps runner.BriefingRun.execute goes through, in order, with what each one
runs on (our code, local embeddings, the worker LLM, a web-enabled model), the
settings that shape it on this server, and the exact system prompts it sends -
read from storage/prompts/ at request time, so an edited prompt shows here as
soon as the next briefing would use it. Never returns credentials or base URLs.

Ported from strata-scraper's services/news_collector/workflow.py. The settings
come from project_collection_settings (settings_store) rather than project
columns, and "enabled" is this product's gate: COLLECTION_ENABLED plus the
project's own switch.

The stage list is maintained by hand next to runner.py: a new step there needs
an entry here (and a description in the dashboard's newsCollector locale).
"""

from __future__ import annotations

import config
from prompt_loader import load_prompt
from services.news_collector import discovery, fetcher, indicators, retrieval, settings_store, steps, validate
from services.news_collector.collection_step import resolve_settings
from services.news_collector.indicators import load_targets
from services.news_collector.runner import llm_budget
from services.news_collector.screening import screening_mode
from services.news_collector.topics import parse_topics, topics_for_project
from services.news_collector.window import InvalidNewsCollectorDate

# Prompt files, in the order a briefing first uses them. `placeholders` names
# the {tokens} the code fills in before sending (steps.write_item,
# indicators.write_indicator); the values are what this project would get.
PROMPTS = (
    ("indicator_extract", "news_collector_indicator_extract_system_prompt.txt", "indicators"),
    ("indicator_writer", "news_collector_indicator_writer_system_prompt.txt", "indicators"),
    ("planner", "news_collector_planner_system_prompt.txt", "plan"),
    ("triage", "news_collector_triage_system_prompt.txt", "triage"),
    ("dedupe", "news_collector_dedupe_system_prompt.txt", "select"),
    ("writer", "news_collector_writer_system_prompt.txt", "write"),
)


def _worker_model() -> dict:
    """Which model answers the JSON steps - names only, never a key or URL."""
    if config.NEWS_COLLECTOR_LLM_BASE_URL:
        return {"source": "news_collector", "model": config.NEWS_COLLECTOR_LLM_MODEL or "qwen3:4b"}
    return {"source": config.LLM_PROVIDER, "model": config.NEWS_COLLECTOR_LLM_MODEL or config.LLM_CHAT_MODEL}


def _prompts(language: str) -> list[dict]:
    lang_name = steps.language_name(language)
    fill = {
        "writer": {"language_name": lang_name, "min_words": steps.MIN_WORDS, "max_words": steps.MAX_WORDS},
        "indicator_writer": {
            "language_name": lang_name,
            "min_words": indicators.INDICATOR_MIN_WORDS,
            "max_words": indicators.INDICATOR_MAX_WORDS,
        },
    }
    prompts = [
        {
            "key": key,
            "stage": stage,
            "file": f"storage/prompts/{filename}",
            "text": load_prompt(filename),
            "placeholders": fill.get(key, {}),
        }
        for key, filename, stage in PROMPTS
    ]
    # The discovery prompt is built in code (discovery.prompt_text), not a file.
    prompts.insert(2, {
        "key": "discovery",
        "stage": "retrieve",
        "file": "backend/services/news_collector/discovery.py",
        "text": discovery.prompt_text("{target_date}", "{timezone}", "{topic_description}", "{language_name}"),
        "placeholders": {"language_name": lang_name},
    })
    return prompts


def describe_workflow(settings: dict | None = None) -> dict:
    """The collector's stages, prompts and settings - for a project's saved
    News Collector settings (settings_store.get_settings) when given, else the
    server defaults."""
    project_enabled = None
    if settings is not None:
        project_enabled = bool(settings.get("news_collector_enabled"))
        try:
            resolved = resolve_settings(settings)
            language, count, tz_name = resolved.language, resolved.count, resolved.timezone
        except (InvalidNewsCollectorDate, ValueError):
            # A saved day that has aged out of range must not hide the page.
            language = settings.get("news_collector_language") or settings_store.DEFAULT_LANGUAGE
            count = settings.get("news_collector_count") or settings_store.DEFAULT_COUNT
            tz_name = settings.get("news_collector_timezone") or config.NEWS_COLLECTOR_DEFAULT_TIMEZONE
        topics = topics_for_project(settings)
        topics_source = "project" if parse_topics(settings.get("news_collector_topics")) else "template"
    else:
        language, count = settings_store.DEFAULT_LANGUAGE, settings_store.DEFAULT_COUNT
        tz_name = config.NEWS_COLLECTOR_DEFAULT_TIMEZONE
        topics = topics_for_project(None)
        topics_source = "template"

    discovery_provider = discovery.active_provider()
    search_backends = [name for name, _ in retrieval._enabled_backends()]
    if config.NEWS_COLLECTOR_GDELT:
        search_backends.append("gdelt")
    screening = screening_mode()
    has_indicators = any(topic.kind == "indicators" for topic in topics)
    has_news = any(topic.kind == "news" for topic in topics)

    stages = [
        {"key": "indicators", "runs_on": "llm", "enabled": has_indicators,
         "prompts": ["indicator_extract", "indicator_writer"],
         "params": {"lookback_days": config.NEWS_COLLECTOR_INDICATOR_LOOKBACK_DAYS,
                    "pages_per_indicator": indicators.MAX_PAGES_PER_INDICATOR,
                    "market_data": bool(config.NEWS_COLLECTOR_YAHOO_FINANCE),
                    "min_words": indicators.INDICATOR_MIN_WORDS,
                    "max_words": indicators.INDICATOR_MAX_WORDS}},
        {"key": "plan", "runs_on": "llm", "enabled": has_news, "prompts": ["planner"],
         "params": {"max_queries_per_language": steps.MAX_QUERIES_PER_LANGUAGE}},
        {"key": "retrieve", "runs_on": "code", "enabled": has_news,
         "prompts": ["discovery"] if discovery_provider else [],
         "params": {"backends": search_backends,
                    "discovery_provider": discovery_provider,
                    "candidates_per_topic": config.NEWS_COLLECTOR_CANDIDATES_PER_TOPIC}},
        {"key": "screen", "runs_on": "embedding", "enabled": has_news and screening != "off",
         "prompts": [],
         "params": {"mode": screening,
                    "accept_threshold": config.NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD,
                    "exclude_threshold": config.NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD,
                    "embedding_model": config.EMBEDDING_MODEL,
                    "reranker": bool(config.RERANKER_ENABLED)}},
        {"key": "triage", "runs_on": "llm", "enabled": has_news, "prompts": ["triage"],
         "params": {"max_events_per_topic": steps.MAX_EVENTS_PER_TOPIC, "snippet_chars": steps.SNIPPET_CHARS}},
        {"key": "select", "runs_on": "llm", "enabled": has_news, "prompts": ["dedupe"], "params": {}},
        {"key": "fetch", "runs_on": "code", "enabled": has_news, "prompts": [],
         "params": {"pages_per_event": fetcher.PAGES_PER_EVENT,
                    "attempts_per_event": fetcher.MAX_ATTEMPTS_PER_EVENT,
                    "min_text_chars": fetcher.MIN_TEXT_CHARS,
                    "deepseek_fetch_fallback": bool(config.NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK
                                                    and config.DEEPSEEK_API_KEY)}},
        {"key": "write", "runs_on": "llm", "enabled": has_news, "prompts": ["writer"],
         "params": {"min_words": steps.MIN_WORDS, "max_words": steps.MAX_WORDS,
                    "source_text_chars": steps.SOURCE_TEXT_CHARS, "attempts": 2}},
        # Not a recorded step of its own: runs inside write, before an item is kept.
        {"key": "validate", "runs_on": "code", "enabled": True, "prompts": [],
         "params": {"word_floor": validate.WORD_FLOOR, "word_ceiling": validate.WORD_CEILING,
                    "max_title_chars": validate.MAX_TITLE_CHARS}},
        {"key": "save", "runs_on": "code", "enabled": True, "prompts": [], "params": {}},
    ]

    return {
        "collection_enabled": bool(config.COLLECTION_ENABLED),
        # None when no project was asked about.
        "project_enabled": project_enabled,
        "language": language,
        "count": count,
        "timezone": tz_name,
        "worker": _worker_model(),
        "llm_budget": llm_budget(count),
        "llm_concurrency": config.NEWS_COLLECTOR_LLM_CONCURRENCY,
        "fetch_concurrency": config.NEWS_COLLECTOR_FETCH_CONCURRENCY,
        "stages": stages,
        "prompts": _prompts(language),
        "topics_source": topics_source,
        "topics": [topic.to_dict() for topic in topics],
        "indicators": [
            {"key": target.key, "name": target.name, "kind": target.kind, "unit": target.unit,
             "enabled": target.kind != "market" or bool(config.NEWS_COLLECTOR_YAHOO_FINANCE)}
            for target in load_targets()
        ],
    }
