"""Discovery: a web-enabled model suggests extra candidates for a topic.

Opt-in (NEWS_COLLECTOR_DISCOVERY_PROVIDER, "off" by default). The suggestions
are candidates and nothing more. They join the same pool as the results our
own search found and go through the same screening, triage, fetch and date
checks, so a page the model "found" but that does not exist, is off topic, or
is from another day never reaches a saved item. Any failure here (missing
key, provider error, budget) simply means no extra candidates.

The provider calls (strata-scraper kept them in its llm_client.web_discovery)
live here rather than in llm_client, because only the collector uses them;
they still go through llm_client._post for the request, error mapping and
timing log. Only the URLs a provider reports in its structured search results
or citations are used - never links parsed out of the model's prose. The
prompt carries the target day and the topic's own description, nothing else.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

import config
import llm_client
from llm_client import LLMConfigError
from services.news_collector.llm import BudgetExceeded, NewsCollectorLLM
from services.news_collector.retrieval import SearchStats, deepseek_search, google_news_search, provider_date
from services.news_collector.steps import language_name
from services.news_collector.topics import Topic
from services.news_collector.window import DayWindow

logger = logging.getLogger(__name__)

MAX_DISCOVERED_PER_TOPIC = 15
DISCOVERY_PROVIDERS = ("deepseek", "openai", "ollama")
DISCOVERY_TIMEOUT_SECONDS = 180


def active_provider() -> str | None:
    """The configured discovery provider, if it is usable right now."""
    provider = config.NEWS_COLLECTOR_DISCOVERY_PROVIDER
    if provider not in DISCOVERY_PROVIDERS:
        return None
    if provider == "deepseek" and not config.DEEPSEEK_API_KEY:
        return None
    if provider == "openai" and not config.OPENAI_API_KEY:
        return None
    return provider


def build_prompt(topic: Topic, window: DayWindow, language: str) -> str:
    return prompt_text(window.target_date.isoformat(), window.tz.key, topic.description, language_name(language))


def prompt_text(day: str, timezone_name: str, description: str, language_label: str) -> str:
    return (
        f"Find the most important news developments published on {day} "
        f"({timezone_name} time) about: {description}\n\n"
        "Search in English and in Arabic. Prefer primary sources (official government, military, "
        "White House or UN statements) and established outlets (Reuters, AP, AFP, BBC, Al Jazeera, "
        "major regional media) over aggregators. Only include specific articles or official "
        f"statements published on {day}, not homepages or topic pages.\n\n"
        f"List each development in one line of {language_label} with the source you found it in."
    )


# --- provider calls -------------------------------------------------------------

def _collect_url_dicts(node, found, depth=0):
    """Every dict under `node` that carries a `url` - provider citation and
    source objects nest differently between API versions."""
    if depth > 12:
        return
    if isinstance(node, dict):
        url = node.get("url")
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            found.append(node)
        for value in node.values():
            if isinstance(value, (dict, list)):
                _collect_url_dicts(value, found, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _collect_url_dicts(value, found, depth + 1)


def _normalize_sources(raw_sources):
    sources, seen = [], set()
    for item in raw_sources:
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        sources.append({
            "url": url,
            "title": str(item.get("title") or "").strip(),
            "snippet": str(item.get("snippet") or item.get("cited_text") or "").strip(),
            "published_at": item.get("published_at") or item.get("page_age") or item.get("date"),
            "publisher": str(item.get("site_name") or item.get("publisher") or "").strip(),
        })
    return sources


def _deepseek_discovery(prompt, *, deep):
    """DeepSeek chat completions with its server-side `deepseek_web_search` tool."""
    if not config.DEEPSEEK_API_KEY:
        raise LLMConfigError("DEEPSEEK_API_KEY is not configured")
    body = {
        "model": config.NEWS_COLLECTOR_DISCOVERY_MODEL or config.DEEPSEEK_CHAT_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "tools": [{"type": "deepseek_web_search"}],
        "thinking": {"type": "enabled" if deep else "disabled"},
        "max_tokens": 4000,
    }
    payload = llm_client._post(config.DEEPSEEK_CHAT_BASE_URL, body, DISCOVERY_TIMEOUT_SECONDS,
                               api_key=config.DEEPSEEK_API_KEY)
    message = ((payload.get("choices") or [{}])[0] or {}).get("message") or {}
    found = []
    _collect_url_dicts(message.get("server_tool_calls"), found)
    _collect_url_dicts(message.get("annotations"), found)
    return _normalize_sources(found)


def _openai_discovery(prompt):
    """OpenAI Responses API with the built-in `web_search` tool."""
    if not config.OPENAI_API_KEY:
        raise LLMConfigError("OPENAI_API_KEY is not configured")
    body = {
        "model": config.NEWS_COLLECTOR_DISCOVERY_MODEL or config.OPENAI_CHAT_MODEL,
        "input": prompt,
        "tools": [{"type": "web_search"}],
        "include": ["web_search_call.action.sources"],
    }
    if config.OPENAI_REASONING_EFFORT:
        body["reasoning"] = {"effort": config.OPENAI_REASONING_EFFORT}
    payload = llm_client._post(config.OPENAI_CHAT_BASE_URL, body, DISCOVERY_TIMEOUT_SECONDS,
                               api_key=config.OPENAI_API_KEY)
    found = []
    for item in payload.get("output") or []:
        if item.get("type") in ("web_search_call", "message"):
            _collect_url_dicts(item, found)
    return _normalize_sources(found)


_OLLAMA_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_news",
        "description": "Search recent news articles. Returns results with title, url and publish date.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "2-6 word news search query"},
                "language": {"type": "string", "enum": ["en", "ar"], "description": "Language of the query"},
            },
            "required": ["query"],
        },
    },
}


def _ollama_discovery(prompt, *, search_tool):
    """A local model in a function-tool loop. It has no web access of its own:
    the tool is this app's own search code, so every source it can return is
    one our code found."""
    messages = [{"role": "user", "content": prompt}]
    found = []
    for _step in range(config.NEWS_COLLECTOR_DISCOVERY_MAX_STEPS):
        body = {
            "model": config.NEWS_COLLECTOR_DISCOVERY_MODEL or config.OLLAMA_CHAT_MODEL,
            "messages": messages,
            "tools": [_OLLAMA_SEARCH_TOOL],
            "temperature": 0.2,
        }
        payload = llm_client._post(config.OLLAMA_CHAT_BASE_URL, body, DISCOVERY_TIMEOUT_SECONDS,
                                   api_key=config.OLLAMA_API_KEY or "ollama")
        message = ((payload.get("choices") or [{}])[0] or {}).get("message") or {}
        tool_calls = message.get("tool_calls") or []
        messages.append({k: v for k, v in message.items() if k in ("role", "content", "tool_calls")})
        if not tool_calls:
            break
        for call in tool_calls:
            function = call.get("function") or {}
            try:
                args = json.loads(function.get("arguments") or "{}")
            except ValueError:
                args = {}
            results = []
            if function.get("name") == "search_news" and str(args.get("query") or "").strip():
                try:
                    results = search_tool(str(args["query"]).strip(), str(args.get("language") or "en"))
                except Exception as exc:
                    logger.info("news collector: ollama discovery search tool failed: %s", exc)
            found.extend(row for row in results if isinstance(row, dict))
            listing = [
                {"title": row.get("title"), "url": row.get("url"), "published_at": str(row.get("published_at") or "")}
                for row in results[:10]
            ]
            messages.append({"role": "tool", "tool_call_id": call.get("id") or "",
                             "content": json.dumps(listing, ensure_ascii=False)})
    return _normalize_sources(found)


def web_discovery(prompt: str, *, provider: str, search_tool=None) -> list[dict]:
    if provider == "deepseek":
        return _deepseek_discovery(prompt, deep=config.NEWS_COLLECTOR_DISCOVERY_DEEP)
    if provider == "openai":
        return _openai_discovery(prompt)
    if provider == "ollama":
        if search_tool is None:
            raise LLMConfigError("ollama discovery needs a search tool")
        return _ollama_discovery(prompt, search_tool=search_tool)
    raise LLMConfigError(f"Unknown discovery provider: {provider!r}")


def _search_tool(window: DayWindow, stats: SearchStats):
    """Our own search code, offered to a local model as a function tool."""

    def search(query: str, language: str):
        language = language if language in ("en", "ar") else "en"
        stats.calls += 1
        if config.NEWS_COLLECTOR_DEEPSEEK_SEARCH and config.DEEPSEEK_API_KEY:
            return deepseek_search(query, language, window, limit=10)
        if config.NEWS_COLLECTOR_GOOGLE_NEWS:
            return google_news_search(query, language, window, limit=10)
        return []

    return search


def discover_for_topic(
    llm: NewsCollectorLLM, topic: Topic, window: DayWindow, language: str, stats: SearchStats
) -> list[tuple[str, str, list[dict]]]:
    """[(origin, query, rows)] ready for retrieval.merge_results, or []."""
    provider = active_provider()
    if not provider:
        return []
    try:
        llm.reserve()
    except BudgetExceeded:
        return []
    try:
        sources = web_discovery(build_prompt(topic, window, language), provider=provider,
                                search_tool=_search_tool(window, stats))
    except Exception as exc:
        stats.errors.append(f"discovery:{provider}: {type(exc).__name__}")
        logger.info("news collector: discovery via %s failed for %s: %s", provider, topic.key, exc)
        return []
    rows = []
    for source in sources or []:
        url = source.get("url") or ""
        if not url.startswith(("http://", "https://")):
            continue
        published = source.get("published_at")
        if isinstance(published, datetime):
            published_at, precision = published, source.get("date_precision") or "exact"
        else:
            published_at, precision = provider_date(published, window)
        rows.append({
            "url": url,
            "title": source.get("title") or "",
            "snippet": source.get("snippet") or "",
            "publisher": source.get("publisher") or "",
            "published_at": published_at,
            "date_precision": precision,
        })
        if len(rows) >= MAX_DISCOVERED_PER_TOPIC:
            break
    return [(f"discovery:{provider}", topic.label, rows)] if rows else []
