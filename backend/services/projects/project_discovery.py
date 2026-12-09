"""Project discovery: suggest monitoring terms, accounts and collection
sources for a project, and accept the ones a person picks.

Ported from strata-scraper's `services/projects/project_discovery.py`
(`discover_project_links`) and `projects_ai.py` (`suggest_project_metadata`),
with three deliberate differences:

* **Suggest, then accept.** B created and linked every discovered source as
  soon as discovery ran. Here discovery only *returns* suggestions; nothing is
  written until `accept_sources()` / `apply_terms()` run on what a person
  ticked, and both are idempotent (an existing source is linked, not
  duplicated; a term already on the project is not added twice).
* **Metadata only.** `project_metadata()` is the single privacy boundary: the
  model and every outbound tier only ever see the project's name,
  description, location, target audience, keywords, hashtags and usernames.
  Discovery never reads documents, articles, evidence or private prompts.
* **Every outbound tier is opt-in.** The configured LLM drafts suggestions;
  web search grounding, URL resolution, GDELT and fxtwitter checks each have
  their own `config.PROJECT_DISCOVERY_*` switch, all off (see
  `project_discovery_web.py`). With all of them off a suggested URL comes
  back `verified: false` and a suggested X handle comes back pending.

The API (`project_discovery_api.py`) refuses all of this with 409
`collection_disabled` unless `COLLECTION_ENABLED` is on.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import config
import db
from prompt_loader import load_prompt
from services.collection import sources_store
from services.i18n.locales import language_instruction
from services.projects import project_discovery_web as web

logger = logging.getLogger(__name__)

# The only project fields discovery may send anywhere.
METADATA_FIELDS = (
    "name", "description", "location", "location_type", "target_audience", "hashtags", "keywords", "usernames",
)
TERM_KINDS = {"keywords": "keywords", "hashtags": "hashtags", "accounts": "usernames"}

GROUNDING_RESULTS_PER_QUERY = 5
MAX_GROUNDING_LINES = 15
MAX_SOURCE_CANDIDATES = 40
MAX_QUERIES = 12
GDELT_MAX_TERMS = 10
GDELT_MAX_DOMAINS = 10
GDELT_MAX_FEEDS = 5
MAX_ACCEPT_SOURCES = 50

_GDELT_SKIP_DOMAINS = (
    "news.google.com", "msn.com", "yahoo.com", "aol.com", "youtube.com",
    "facebook.com", "x.com", "twitter.com", "linkedin.com", "instagram.com",
    "reddit.com", "tiktok.com",
)

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "is", "it", "of",
    "on", "or", "that", "the", "this", "to", "with", "your", "their", "our", "will", "about", "into", "over",
    "after", "before", "more", "than",
}

_REASONS = {
    "en": {
        "username": "From the project's accounts.",
        "domain": "Resolved from an AI domain suggestion.",
        "feed": "Resolved from an AI feed suggestion.",
        "social": "Resolved from an AI social suggestion.",
        "page": "Resolved from an AI page suggestion.",
        "gdelt": "Published {count} recent article(s) matching the project's keywords (found via GDELT).",
    },
    "ar": {
        "username": "من حسابات المشروع.",
        "domain": "تم التوصل إليه من اقتراح نطاق بالذكاء الاصطناعي.",
        "feed": "تم التوصل إليه من اقتراح خلاصة بالذكاء الاصطناعي.",
        "social": "تم التوصل إليه من اقتراح حساب اجتماعي بالذكاء الاصطناعي.",
        "page": "تم التوصل إليه من اقتراح صفحة بالذكاء الاصطناعي.",
        "gdelt": "ينشر {count} من المقالات الحديثة المطابقة لكلمات المشروع المفتاحية (عُثر عليه عبر GDELT).",
    },
}


# --------------------------------------------------------------------------- #
# Project metadata (the privacy boundary)
# --------------------------------------------------------------------------- #

def clean_terms(values) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = re.split(r"[\n,]", values)
    elif not isinstance(values, (list, tuple)):
        values = [values]
    out, seen = [], set()
    for value in values:
        text = " ".join(str(value or "").split())
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append(text)
    return out


def project_metadata(project: dict) -> dict:
    """The whitelisted subset of a project that discovery may send out."""
    project = project if isinstance(project, dict) else {}
    meta = {}
    for field in METADATA_FIELDS:
        if field in {"hashtags", "keywords", "usernames"}:
            meta[field] = clean_terms(project.get(field))
        else:
            meta[field] = " ".join(str(project.get(field) or "").split())
    return meta


def _context(meta: dict) -> str:
    parts = []
    for key, label in (
        ("name", "Name"), ("location", "Location"), ("location_type", "Location type"),
        ("target_audience", "Target audience"), ("description", "Description"),
    ):
        if meta.get(key):
            parts.append(f"{label}: {meta[key]}")
    for key, label in (("hashtags", "Hashtags"), ("keywords", "Keywords"), ("usernames", "Usernames")):
        if meta.get(key):
            parts.append(f"{label}: {', '.join(meta[key])}")
    return "\n".join(parts)


def _locale(locale: str | None) -> str:
    return locale if locale in config.SUPPORTED_LOCALES else config.DEFAULT_LOCALE


_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")


def text_matches_locale(text: str, locale: str) -> bool:
    """Prose (a reason, the target audience) is shown only when it is in the
    interface language's script; an empty string always matches."""
    text = str(text or "")
    if not text.strip():
        return True
    arabic, latin = len(_ARABIC.findall(text)), len(_LATIN.findall(text))
    return arabic >= latin if locale == "ar" else latin >= arabic


# --------------------------------------------------------------------------- #
# LLM
# --------------------------------------------------------------------------- #

def _extract_json(text: str):
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.endswith("```"):
            raw = raw[:-3]
    raw = raw.strip()
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", text or "", re.S)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except ValueError:
            return None


def _ask_model(prompt_file: str, user_content: str, locale: str, *, max_tokens: int):
    """The parsed JSON reply, or None when the model is unreachable or its
    reply isn't JSON - callers fall back rather than fail the request. Only
    the failure's type is logged, never the prompt or the reply."""
    import llm_client

    system = f"{load_prompt(prompt_file)}\n\nOutput language: {language_instruction(locale)}"
    try:
        content = llm_client.chat_completion(
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user_content}],
            temperature=0.2,
            max_tokens=max_tokens,
            timeout=config.PROJECT_DISCOVERY_LLM_TIMEOUT_SECONDS,
            json_mode=True,
            # DISCOVERY_LLM_PROVIDER when set; never changes analysis' provider.
            **config.discovery_llm_overrides(),
        )
    except Exception as exc:
        logger.warning("project discovery: model call failed (%s)", type(exc).__name__)
        return None
    payload = _extract_json(content)
    if not isinstance(payload, dict):
        logger.warning("project discovery: model reply was not a JSON object")
        return None
    return payload


# --------------------------------------------------------------------------- #
# Terms and accounts
# --------------------------------------------------------------------------- #

def _normalize_items(values, prefix: str = "", limit: int = 6) -> list[str]:
    out, seen = [], set()
    for text in clean_terms(values):
        if prefix and text.startswith(prefix):
            text = text[len(prefix):].strip()
        if prefix:
            text = text.replace(" ", "")
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append(f"{prefix}{text}")
        if len(out) >= limit:
            break
    return out


def normalize_handle(value) -> str:
    text = str(value or "").strip()
    for prefix in ("https://x.com/", "https://twitter.com/", "http://x.com/", "http://twitter.com/",
                   "https://www.x.com/", "https://www.twitter.com/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    text = text.split("/", 1)[0].split("?", 1)[0].strip().lstrip("@")
    return re.sub(r"[^A-Za-z0-9_]", "", text)[:15]


def normalize_usernames(values, limit: int = 8) -> list[str]:
    out, seen = [], set()
    for value in clean_terms(values):
        handle = normalize_handle(value)
        if not handle or handle.lower() in seen:
            continue
        seen.add(handle.lower())
        out.append(f"@{handle}")
        if len(out) >= limit:
            break
    return out


def _keyword_candidates(name: str, description: str) -> list[str]:
    words = re.findall(r"[^\W_][^\W_&+-]{2,}", f"{name} {description}".lower(), re.UNICODE)
    counts = Counter(w for w in words if w not in STOPWORDS and not w.isdigit())
    return [w for w, _ in counts.most_common(12)]


def _fallback_metadata(meta: dict, locale: str) -> dict:
    """Offline heuristic when the model is unavailable: keywords from the
    project's own name and description. No usernames - a guessed handle is
    an invented one."""
    name, description = meta.get("name") or "", meta.get("description") or ""
    candidates = _keyword_candidates(name, description)
    if locale == "ar":
        keywords = [name] + [w for w in candidates if text_matches_locale(w, "ar")]
    else:
        keywords = candidates
    keywords = clean_terms(keywords)
    if locale == "ar":
        audience = f"المتابعون لـ {name}" if name else "القراء والمتخصصون المتابعون للموضوع"
    else:
        audience = f"People following {name}" if name else "Readers and professionals tracking the topic"
    return {
        "target_audience": audience,
        "hashtags": _normalize_items([name] + keywords[:4], prefix="#", limit=5),
        "keywords": keywords[:6],
        "usernames": [],
        "source": "heuristic",
    }


def _grounding_queries(meta: dict) -> list[str]:
    name = meta.get("name") or ""
    lead = " ".join((meta.get("description") or "").split()[:8])
    queries = [name, f"{name} {lead}" if lead else "", f"site:x.com {name}"]
    return list(dict.fromkeys(q for q in queries if q.strip()))


def _grounding_context(results: list[dict]) -> str:
    lines = []
    for item in results[:MAX_GROUNDING_LINES]:
        title, snippet = (item.get("title") or "")[:160], (item.get("snippet") or "")[:240]
        if title or snippet:
            lines.append(f"- {title} | {snippet} ({item.get('url')})")
    return "\n".join(lines)


def _search_x_handles(results: list[dict]) -> set[str]:
    handles = set()
    for item in results:
        parsed = urlparse(item.get("url") or "")
        host = (parsed.netloc or "").lower().removeprefix("www.")
        segments = [s for s in parsed.path.split("/") if s]
        if host in {"x.com", "twitter.com"} and len(segments) == 1:
            handle = normalize_handle(segments[0])
            if handle:
                handles.add(handle.lower())
    return handles


def _verify_usernames(usernames: list[str], name: str, seen_handles: set[str]):
    """(confirmed, pending). With fxtwitter checks off every handle is pending
    ("unchecked") - a person confirms it. With them on, a missing account is
    dropped and one that exists is confirmed when it matches the project
    name or showed up in the search results."""
    handles = [u.lstrip("@") for u in usernames if u.lstrip("@")]
    if not handles:
        return [], []
    if not config.PROJECT_DISCOVERY_VERIFY_X_HANDLES:
        return [], [{"username": f"@{h}", "reason": "unchecked"} for h in handles]
    with ThreadPoolExecutor(max_workers=min(4, len(handles))) as pool:
        checks = list(pool.map(lambda h: web.verify_x_handle(h, [name]), handles))
    confirmed, pending = [], []
    for handle, check in zip(handles, checks):
        if check["state"] == "missing":
            continue
        if check["state"] == "ok" and (check["name_match"] or handle.lower() in seen_handles):
            confirmed.append(f"@{handle}")
        else:
            pending.append({"username": f"@{handle}", "reason": "not_matched" if check["state"] == "ok" else "unchecked"})
    return confirmed, pending


def suggest_metadata(project: dict, locale: str | None = None) -> dict:
    """Target audience, hashtags, keywords and X usernames for a project.

    {target_audience, hashtags, keywords, usernames (confirmed), pending_usernames
    [{username, reason}], grounded, source ("llm"|"heuristic"), warnings}."""
    locale = _locale(locale)
    meta = project_metadata(project)
    if not meta["name"]:
        raise ValueError("project_name_required")
    fallback = _fallback_metadata(meta, locale)
    warnings: list[str] = []

    results = web.search_web_many(_grounding_queries(meta), limit=GROUNDING_RESULTS_PER_QUERY)
    grounding = _grounding_context(results)
    seen_handles = _search_x_handles(results)
    if config.PROJECT_DISCOVERY_SEARCH_ENGINES and not grounding:
        warnings.append("search_empty")

    user_content = f"Project metadata:\n{_context(meta)}\n"
    if grounding:
        user_content += f"\nWeb search results:\n{grounding}\n"
    payload = _ask_model("project_discovery_metadata_system_prompt.txt", user_content, locale, max_tokens=600)

    result = fallback
    if payload is None:
        warnings.append("llm_unavailable")
    else:
        audience = " ".join(str(payload.get("target_audience") or "").split())
        if not text_matches_locale(audience, locale):
            audience = ""
        result = {
            "target_audience": audience or fallback["target_audience"],
            "hashtags": _normalize_items(payload.get("hashtags") or [], prefix="#", limit=6) or fallback["hashtags"],
            "keywords": _normalize_items(payload.get("keywords") or [], limit=8) or fallback["keywords"],
            "usernames": normalize_usernames(payload.get("usernames") or [], limit=5),
            "source": "llm",
        }
    confirmed, pending = _verify_usernames(result["usernames"], meta["name"], seen_handles)
    return {
        **result,
        "usernames": confirmed,
        "pending_usernames": pending,
        "grounded": bool(grounding),
        "warnings": warnings,
    }


def _missing(values: list[str], existing: list[str], *, handles: bool = False) -> list[str]:
    def key(value):
        return normalize_handle(value).lower() if handles else str(value).lstrip("#").lower()

    have = {key(v) for v in existing}
    return [v for v in values if key(v) and key(v) not in have]


def discover_terms(project: dict, kind: str, locale: str | None = None) -> dict:
    """One kind of suggestion (keywords | hashtags | accounts), minus what the
    project already has."""
    if kind not in TERM_KINDS:
        raise ValueError("discovery_kind_invalid")
    meta = project_metadata(project)
    suggested = suggest_metadata(project, locale)
    field = TERM_KINDS[kind]
    out = {
        "kind": kind,
        "suggestions": _missing(suggested[field], meta[field], handles=kind == "accounts"),
        "grounded": suggested["grounded"],
        "source": suggested["source"],
        "warnings": suggested["warnings"],
    }
    if kind == "accounts":
        pending = [p for p in suggested["pending_usernames"] if _missing([p["username"]], meta["usernames"], handles=True)]
        out["pending"] = pending
    return out


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #

def _host(url: str) -> str:
    host = (urlparse(url or "").netloc or "").lower().split("@")[-1].split(":")[0]
    for prefix in ("www.", "m.", "mobile.", "old."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def infer_source_type(url: str) -> str:
    """Best guess from the URL's own shape (strata-scraper's
    `_infer_source_type`): a feed is rss, each platform with a dedicated
    collection tier gets its own type, anything else is a web page."""
    if web.looks_like_feed_url(url):
        return "rss"
    host, path = _host(url), (urlparse(url or "").path or "").rstrip("/").lower()
    if host == "reddit.com" or host.endswith(".reddit.com") or host == "redd.it":
        return "reddit"
    if host in {"t.me", "telegram.me"}:
        return "telegram"
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return "linkedin"
    if host in {"threads.net", "threads.com"}:
        return "threads"
    if host in {"facebook.com", "fb.com", "fb.me"}:
        return "facebook"
    if host == "instagram.com":
        return "instagram"
    if host in {"x.com", "twitter.com"}:
        if re.search(r"^/[^/]+/status/\d+", path):
            return "tweet"
        if path.startswith("/hashtag/"):
            return "hashtag"
        return "username"
    return "web"


def default_name(url: str) -> str:
    return _host(url) or url or "Source"


def _fallback_reason(kind: str, locale: str) -> str:
    return _REASONS[locale][kind]


def _build_queries(meta: dict) -> list[str]:
    name = meta.get("name") or ""
    terms = meta["hashtags"] + meta["keywords"] + meta["usernames"]
    combined = []
    if name:
        combined += [f"{name} news", f"{name} reviews", f"site:reddit.com {name}"]
    for term in terms:
        term = term.lstrip("#@").strip()
        if not term:
            continue
        combined.append(term)
        if name:
            combined.append(f"{name} {term}")
        combined.append(f"site:x.com {term}")
    if name and not combined:
        combined.append(name)
    return list(dict.fromkeys(q for q in combined if q))[:MAX_QUERIES]


def _grounded_user_content(meta: dict, candidates: list[dict]) -> str:
    lines = []
    for index, item in enumerate(candidates, start=1):
        title, snippet = (item.get("title") or "")[:160], (item.get("snippet") or "")[:240]
        lines.append(f"[{index}] {item['url']}\n    {title}" + (f"\n    {snippet}" if snippet else ""))
    return f"Project metadata:\n{_context(meta)}\n\nSearch results:\n" + "\n".join(lines) + "\n"


def _picks(payload: dict, candidates: list[dict], locale: str) -> list[dict]:
    """The model's picked indices mapped back to the search results - the URL
    and title always come from the result, never from the model's text."""
    picks = payload.get("picks") if isinstance(payload, dict) else None
    out, seen = [], set()
    for pick in picks if isinstance(picks, list) else []:
        index, reason = (pick.get("index"), str(pick.get("reason") or "").strip()) if isinstance(pick, dict) else (pick, "")
        try:
            index = int(index)
        except (TypeError, ValueError):
            continue
        if not 1 <= index <= len(candidates) or index in seen:
            continue
        seen.add(index)
        item = candidates[index - 1]
        out.append({"kind": "url", "value": item["url"], "title": item.get("title") or "",
                    "reason": reason if text_matches_locale(reason, locale) else "", "origin": "search"})
    return out[:10]


def _recalled(payload: dict, locale: str) -> list[dict]:
    items = (payload.get("suggested_sources") or payload.get("links") or []) if isinstance(payload, dict) else []
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            item = {"kind": "url", "value": item}
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("type") or "url").strip().lower()
        value = str(item.get("value") or item.get("url") or "").strip()
        if not value or f"{kind}:{value.lower()}" in seen:
            continue
        seen.add(f"{kind}:{value.lower()}")
        reason = str(item.get("reason") or "").strip()
        out.append({"kind": kind if kind in {"url", "domain", "rss"} else "url", "value": value,
                    "title": str(item.get("title") or "").strip(),
                    "reason": reason if text_matches_locale(reason, locale) else "", "origin": "model"})
    return out[:10]


def _model_suggestions(meta: dict, locale: str, warnings: list[str]):
    """(suggestions, grounded). Grounded = the model picked from real search
    results; otherwise (search off, or every engine came back empty) it
    recalls sources from its own knowledge."""
    candidates = []
    if config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        results = web.search_web_many(_build_queries(meta), limit=5)
        candidates = [r for r in results if not web.is_search_engine_url(r["url"])][:MAX_SOURCE_CANDIDATES]
        if not candidates:
            warnings.append("search_empty")
    if candidates:
        payload = _ask_model("project_discovery_sources_grounded_system_prompt.txt",
                             _grounded_user_content(meta, candidates), locale, max_tokens=900)
        if payload is None:
            warnings.append("llm_unavailable")
            return [], True
        return _picks(payload, candidates, locale), True
    payload = _ask_model("project_discovery_sources_recall_system_prompt.txt",
                         f"Project metadata:\n{_context(meta)}\n", locale, max_tokens=900)
    if payload is None:
        warnings.append("llm_unavailable")
        return [], False
    return _recalled(payload, locale), False


def _suggestion(url, title, reason, source_type, origin, verified):
    return {"url": url, "name": title or default_name(url), "reason": reason, "source_type": source_type,
            "origin": origin, "verified": verified}


def _resolve(item: dict, locale: str) -> list[dict]:
    """A model/search suggestion as zero or one collection source. With URL
    resolution off the suggestion is shaped but not fetched (verified=False);
    with it on, a dead link is dropped and a site is swapped for its feed."""
    kind, value = item.get("kind") or "url", str(item.get("value") or "").strip()
    title, reason, origin = item.get("title") or "", item.get("reason") or "", item.get("origin") or "model"
    url = web.normalize_url(value if value.startswith("http") else f"https://{value.lstrip('/')}")
    if not url or web.is_search_engine_url(url):
        return []
    if kind == "domain":
        parsed = urlparse(url)
        url = f"{parsed.scheme}://{parsed.netloc}"

    if not config.PROJECT_DISCOVERY_RESOLVE_URLS:
        source_type = "rss" if kind == "rss" else infer_source_type(url)
        key = "feed" if source_type == "rss" else ("domain" if kind == "domain" else "page")
        return [_suggestion(url, title, reason or _fallback_reason(key, locale), source_type, origin, False)]

    if kind == "domain":
        feeds = web.discover_feed_urls(url)
        if feeds:
            return [_suggestion(feeds[0], title or default_name(url), reason or _fallback_reason("domain", locale),
                                "rss", origin, True)]
    checked = web.lightweight_fetch(url)
    if not checked:
        return []
    final = web.normalize_url(checked.get("url") or url) or url
    content_type = checked.get("content_type") or ""
    if kind == "rss" or web.looks_like_feed_url(final, content_type):
        feed = final
        if not web.looks_like_feed_url(final, content_type):
            feed = (web.discover_feed_urls(final) or [final])[0]
        return [_suggestion(feed, title, reason or _fallback_reason("feed", locale), "rss", origin, True)]
    source_type = infer_source_type(final)
    if source_type != "web":
        return [_suggestion(final, title, reason or _fallback_reason("social", locale), source_type, origin, True)]
    feeds = web.discover_feed_urls(final)
    if feeds:
        return [_suggestion(feeds[0], title, reason or _fallback_reason("page", locale), "rss", origin, True)]
    return [_suggestion(final, title, reason or _fallback_reason("page", locale), "web", origin, True)]


def _gdelt_skip(domain: str) -> bool:
    return any(domain == skip or domain.endswith(f".{skip}") for skip in _GDELT_SKIP_DOMAINS)


def _probe_domain_feed(domain: str) -> str:
    feeds = web.discover_feed_urls(f"https://{domain}")
    return feeds[0] if feeds else ""


def _gdelt_sources(meta: dict, locale: str) -> list[dict]:
    if not config.PROJECT_DISCOVERY_GDELT_ENABLED:
        return []
    terms = meta["keywords"] + [t.lstrip("#") for t in meta["hashtags"]]
    terms = [t for t in dict.fromkeys(terms) if len(t) >= 3][:GDELT_MAX_TERMS]
    if not terms:
        return []
    domains = [(d, n) for d, n in web.gdelt_top_domains(terms, limit=GDELT_MAX_DOMAINS * 2) if not _gdelt_skip(d)]
    domains = domains[:GDELT_MAX_DOMAINS]
    if not domains:
        return []
    with ThreadPoolExecutor(max_workers=len(domains)) as pool:
        feeds = list(pool.map(_probe_domain_feed, [d for d, _ in domains]))
    out = []
    for (domain, count), feed in zip(domains, feeds):
        if feed:
            out.append(_suggestion(feed, default_name(f"https://{domain}"),
                                   _fallback_reason("gdelt", locale).format(count=count), "rss", "gdelt", True))
        if len(out) >= GDELT_MAX_FEEDS:
            break
    return out


def _annotate(project_id: int | None, suggestions: list[dict]) -> list[dict]:
    """Mark suggestions that already exist as a source, and those already
    linked to this project, so the panel can say so instead of re-offering."""
    urls = [s["url"] for s in suggestions]
    if not urls:
        return suggestions
    existing = {row["url"]: int(row["id"]) for row in db.fetch_all("select id, url from sources where url = any(%s)", (urls,))}
    linked = set()
    if project_id is not None and existing:
        linked = {
            int(row["source_id"]) for row in db.fetch_all(
                "select source_id from project_sources where project_id = %s and source_id = any(%s)",
                (int(project_id), list(existing.values())),
            )
        }
    for s in suggestions:
        source_id = existing.get(s["url"])
        s["existing_source_id"] = source_id
        s["linked"] = source_id in linked if source_id else False
    return suggestions


def discover_sources(project: dict, locale: str | None = None) -> dict:
    """Collection source suggestions for a project - nothing is created.

    {suggestions: [{url, name, source_type, reason, origin, verified,
    existing_source_id, linked}], grounded, tiers, warnings}."""
    locale = _locale(locale)
    meta = project_metadata(project)
    if not meta["name"]:
        raise ValueError("project_name_required")
    warnings: list[str] = []
    suggestions: list[dict] = []
    seen: set[str] = set()

    def add(items):
        for item in items:
            if item["url"] and item["url"] not in seen:
                seen.add(item["url"])
                suggestions.append(item)

    add(
        _suggestion(f"https://x.com/{handle}", f"@{handle}", _fallback_reason("username", locale), "username",
                    "project", False)
        for handle in (normalize_handle(u) for u in meta["usernames"]) if handle
    )
    model_items, grounded = _model_suggestions(meta, locale, warnings)
    resolved: list[dict] = []
    if model_items:
        if config.PROJECT_DISCOVERY_RESOLVE_URLS:
            with ThreadPoolExecutor(max_workers=min(6, len(model_items))) as pool:
                batches = list(pool.map(lambda item: _resolve(item, locale), model_items))
        else:
            batches = [_resolve(item, locale) for item in model_items]
        resolved = [s for batch in batches for s in batch]
        if not resolved and config.PROJECT_DISCOVERY_RESOLVE_URLS:
            warnings.append("nothing_resolved")
    add(resolved[: max(1, config.PROJECT_DISCOVERY_MAX_SOURCES)])
    add(_gdelt_sources(meta, locale))
    return {
        "suggestions": _annotate(project.get("id"), suggestions),
        "grounded": grounded,
        "tiers": {
            "search": bool(config.PROJECT_DISCOVERY_SEARCH_ENGINES),
            "resolve": config.PROJECT_DISCOVERY_RESOLVE_URLS,
            "gdelt": config.PROJECT_DISCOVERY_GDELT_ENABLED,
            "verify_handles": config.PROJECT_DISCOVERY_VERIFY_X_HANDLES,
        },
        "warnings": list(dict.fromkeys(warnings)),
    }


# --------------------------------------------------------------------------- #
# Accepting suggestions
# --------------------------------------------------------------------------- #

def merge_terms(existing: list[str], added: list[str], *, kind: str) -> list[str]:
    if kind == "usernames":
        added = normalize_usernames(added, limit=100)
    elif kind == "hashtags":
        added = _normalize_items(added, prefix="#", limit=100)
    else:
        added = clean_terms(added)
    merged = list(existing)
    merged += _missing(added, existing, handles=kind == "usernames")
    return clean_terms(merged)


def apply_terms(project_id: int, *, keywords=None, hashtags=None, usernames=None, target_audience=None) -> dict:
    """Add accepted terms to the project (never removes any) through the
    regular project update, so the project embedding follows. Returns
    {project, added: {keywords, hashtags, usernames}, target_audience_set}."""
    from services.projects import projects_store

    project = projects_store.get_project(project_id)
    if not project:
        raise LookupError("project_not_found")
    updated = dict(project)
    added = {}
    for field, values in (("keywords", keywords), ("hashtags", hashtags), ("usernames", usernames)):
        before = project.get(field) or []
        updated[field] = merge_terms(before, clean_terms(values), kind=field) if values else before
        added[field] = updated[field][len(before):]
    audience = " ".join(str(target_audience or "").split())
    if audience:
        updated["target_audience"] = audience
    changed = any(added.values()) or (audience and audience != project.get("target_audience"))
    if changed:
        updated.pop("user_ids", None)  # keep the project's user links untouched
        result = projects_store.update_project(project_id, updated)
        project = result or projects_store.get_project(project_id)
    return {"project": project, "added": added, "target_audience_set": bool(audience) and bool(changed)}


def _find_source_id(url: str) -> int | None:
    row = db.fetch_one("select id from sources where url = %s", (url,))
    return int(row["id"]) if row else None


def accept_sources(project_id: int, items: list, *, created_by: int | None = None) -> dict:
    """Create (when new) and link each accepted source. Idempotent: a URL
    that already is a source is linked as it is, never edited; a link that
    already exists is reported as such. One invalid item never loses the rest."""
    result = {"created": [], "existing": [], "linked": [], "already_linked": [], "skipped": []}
    for raw in (items or [])[:MAX_ACCEPT_SOURCES]:
        item = raw if isinstance(raw, dict) else {"url": raw}
        url = web.normalize_url(str(item.get("url") or "")) or str(item.get("url") or "").strip()
        if not url:
            result["skipped"].append({"url": str(item.get("url") or ""), "error": "source_url_required"})
            continue
        source_id = _find_source_id(url)
        if source_id is None:
            payload = {
                "url": url,
                "name": str(item.get("name") or "").strip() or default_name(url),
                "source_type": str(item.get("source_type") or infer_source_type(url)).strip().lower(),
                "enabled": True,
                "settings": {**(item.get("settings") if isinstance(item.get("settings"), dict) else {}),
                             "discovered": True},
            }
            try:
                source = sources_store.create_source(payload, created_by=created_by)
                source_id = int(source["id"])
                result["created"].append(source_id)
            except ValueError as exc:
                result["skipped"].append({"url": url, "error": str(exc)})
                continue
            except Exception as exc:  # a concurrent accept created it first
                source_id = _find_source_id(url)
                if source_id is None:
                    logger.warning("project discovery: could not create a source (%s)", type(exc).__name__)
                    result["skipped"].append({"url": url, "error": "source_create_failed"})
                    continue
                result["existing"].append(source_id)
        else:
            result["existing"].append(source_id)
        if sources_store.link_source(project_id, source_id):
            result["linked"].append(source_id)
        else:
            result["already_linked"].append(source_id)
    return result
