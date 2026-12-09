"""Find who the competitors are, rank them by size, and locate their channels.

Ported from strata-scraper's services/competitors/competitor_discovery.py.
Online and opt-in: the routes that reach this module answer 409
`collection_disabled` unless COLLECTION_ENABLED is on, and each outbound tier
is its own switch (see config's "Online competitor workflow" block) - web
search (PROJECT_DISCOVERY_SEARCH_ENGINES), fetching a competitor's website or
a suggested URL (PROJECT_DISCOVERY_RESOLVE_URLS), fxtwitter
(PROJECT_DISCOVERY_VERIFY_X_HANDLES). With only COLLECTION_ENABLED on,
discovery asks the competitor model alone and fetches nothing. Every HTTP
request goes through services/projects/project_discovery_web (SSRF-guarded,
one stubbable seam). What leaves the machine is business-profile metadata
(name, website, industry, market, geography, positioning, offerings,
audience, target countries) and competitor names/websites - never uploaded
documents, articles or evidence.

Three stages, deliberately separate:

1. `discover_competitors()` - asks the model for the real companies competing
   with the profiled business, grounded by web-search snippets when search is
   on, ranked by size. No per-candidate web check here: most suggestions are
   never tracked.
2. `verify_competitor()` - runs once a user tracks an AI-suggested competitor:
   is its site reachable, does search know it.
3. `discover_accounts()` - one competitor's channels: site feed, homepage,
   social profiles from its own website and `site:` searches
   (channel_finder.py), X handles from the model checked against fxtwitter,
   hashtags/keywords from the model, review/discussion pages from search, and
   a fixed set of keyword searches. Evidence-backed channels come back
   `valid`, weaker ones `pending` for a person to confirm.

Jobs run as BackgroundTasks tracked in `competitor_discovery_runs`
(discovery_runs.py) rather than strata-scraper's in-memory registry.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import config
from llm_client import LLMError
from prompt_loader import load_prompt
from services.collection.source_types import derive_term_url
from services.competitors import channel_finder, competitor_llm, discovery_runs
from services.competitors.countries import COUNTRIES, country_label, validate_countries
from services.i18n.locales import language_instruction
from services.news_collector.language import text_matches_output_language
from services.projects import project_discovery_web as web

logger = logging.getLogger(__name__)

PROMPT_VERSION = "competitor-discovery-2026-12-08"

SIZE_TIERS = ("enterprise", "mid_market", "smb", "startup", "unknown")
TIER_WEIGHT = {"enterprise": 0, "mid_market": 1, "smb": 2, "startup": 3, "unknown": 4}

MAX_COMPETITORS = 12

DISCOVERY_SYSTEM_PROMPT = load_prompt("competitor_discovery_system_prompt.txt")
ACCOUNTS_SYSTEM_PROMPT = load_prompt("competitor_accounts_system_prompt.txt")

# Platforms an account may be saved under (competitors_store.PLATFORM_SOURCE_TYPE
# maps each onto a collection source type). `reddit`/`web` come from search
# hits, never from the model.
VALID_PLATFORMS = {
    "x", "hashtag", "keyword", "blog", "news", "reddit", "web",
    "linkedin", "threads", "facebook", "instagram",
}

# Cap per platform, so a verbose model reply can't flood a competitor with
# low-value channels.
MAX_ACCOUNTS_PER_PLATFORM = {
    "x": 5, "hashtag": 8, "keyword": 5, "blog": 2, "news": 1, "reddit": 2, "web": 3,
    "linkedin": 2, "threads": 2, "facebook": 2, "instagram": 2,
}

# Always added on top of what the model suggests. Search terms, not display
# copy: they follow the tracked market's language, not the UI's.
AUTO_KEYWORD_SUFFIXES = ("branches", "reviews", "news", "complaints", "promotions")
# Added when the competitor has an Arabic name - Arab-market coverage and
# complaints are mostly written in Arabic.
ARABIC_KEYWORD_SUFFIXES = ("تقييمات", "أخبار", "شكاوى")

# Review/discussion sites searched per competitor (strata-scraper's
# OPINION_QUERY_SITES). Yelp has little coverage outside these markets, so a
# study targeting none of them searches TripAdvisor instead.
OPINION_QUERY_SITES = ("reddit.com", "trustpilot.com", "yelp.com")
YELP_COUNTRIES = {"US", "CA", "GB", "AU"}

# Hosts that are never a company's own site, so never a competitor "website".
NON_COMPANY_HOSTS = {
    "wikipedia.org", "linkedin.com", "crunchbase.com", "glassdoor.com",
    "indeed.com", "facebook.com", "x.com", "twitter.com", "youtube.com",
    "instagram.com", "threads.com", "threads.net", "medium.com", "reddit.com",
    "quora.com", "g2.com", "capterra.com", "trustpilot.com", "bloomberg.com",
    "reuters.com", "forbes.com", "techcrunch.com", "producthunt.com", "github.com",
}

MAX_GROUNDING_QUERIES = 4
GROUNDING_RESULTS_PER_QUERY = 5
ACCOUNT_GROUNDING_QUERIES = 2
_ARABIC = re.compile(r"[؀-ۿ]")


def review_sites(target_countries: list[str] | None) -> tuple[str, ...]:
    sites = tuple(OPINION_QUERY_SITES)
    if target_countries and not (set(target_countries) & YELP_COUNTRIES):
        sites = tuple(site for site in sites if site != "yelp.com") + ("tripadvisor.com",)
    return sites


def _domain(url: str) -> str:
    url = str(url or "").strip()
    if url and "://" not in url:
        url = f"//{url}"
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _is_company_site(url: str) -> bool:
    host = _domain(url)
    if not host or "." not in host:
        return False
    return not any(host == bad or host.endswith(f".{bad}") for bad in NON_COMPANY_HOSTS)


def _as_list(value, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _arabic_name(value) -> str:
    """The `name_translations.ar` a model gave, when it really is Arabic script."""
    if not isinstance(value, dict):
        return ""
    text = str(value.get("ar") or "").strip()
    return text if text and _ARABIC.search(text) else ""


# --------------------------------------------------------------------------- #
# Outbound seams (each one off unless its tier is on)
# --------------------------------------------------------------------------- #

def _search_snippets(query: str) -> list[dict]:
    """[{url, title, snippet}] from the configured engines; [] when web search
    is off or failed."""
    try:
        return web.search_web(query, limit=GROUNDING_RESULTS_PER_QUERY) or []
    except Exception:
        return []


def _reachable(url: str) -> bool:
    if not config.PROJECT_DISCOVERY_RESOLVE_URLS or not url:
        return False
    try:
        return web.lightweight_fetch(url) is not None
    except Exception:
        return False


def _guess_site_feed(website: str) -> dict | None:
    """The company's own feed, if its homepage advertises one (or a common
    feed path answers). Only with URL fetching on."""
    if not website or not config.PROJECT_DISCOVERY_RESOLVE_URLS:
        return None
    try:
        found = web.discover_feed_urls(website)
    except Exception:
        found = []
    if found:
        return {"platform": "blog", "url": found[0], "handle": None, "confidence": 0.9,
                "validation_status": "valid", "validation_reason": "Advertised by the company's own website."}
    for hint in ("/feed", "/rss.xml", "/blog/feed"):
        candidate = website.rstrip("/") + hint
        fetched = None
        try:
            fetched = web.lightweight_fetch(candidate)
        except Exception:
            fetched = None
        if fetched and web.looks_like_feed_url(fetched["url"], fetched.get("content_type") or ""):
            return {"platform": "blog", "url": candidate, "handle": None, "confidence": 0.7,
                    "validation_status": "valid", "validation_reason": "A feed answers at the company's website."}
    return None


# --------------------------------------------------------------------------- #
# Stage 1: competitors
# --------------------------------------------------------------------------- #

def _grounding_queries(profile: dict, target_countries: list[str]) -> list[str]:
    """Queries whose results name the businesses really competing - built
    from the market/industry, not just the business's own name, so local
    players come up rather than only the global ones a model recalls."""
    market = str(profile.get("market") or "").strip()
    industry = str(profile.get("industry") or "").strip()
    name = str(profile.get("name") or "").strip()
    category = market or industry
    if not category and not name:
        return []
    places = [country_label(code) for code in target_countries] or [str(profile.get("geography") or "").strip()]
    places = [place for place in places if place]
    queries: list[str] = []
    for place in places:
        if category:
            queries.append(f"best {category} in {place}")
            queries.append(f"top {category} companies in {place}")
        if name:
            queries.append(f"{name} competitors in {place}")
    if not queries and name and category:
        queries.append(f"{name} competitors {category}")
    return queries[:MAX_GROUNDING_QUERIES]


def _grounding_context(profile: dict, target_countries: list[str], log=None) -> str:
    """Search results for the market as prompt text; "" when search is off or
    found nothing (discovery then relies on the model's own knowledge)."""
    log = log or (lambda _msg: None)
    if not config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        return ""
    queries = _grounding_queries(profile, target_countries)
    if not queries:
        return ""
    log(f"Searching the web for who competes in this market ({len(queries)} queries)...")
    with ThreadPoolExecutor(max_workers=min(4, len(queries))) as pool:
        batches = list(pool.map(_search_snippets, queries))
    lines: list[str] = []
    seen: set[str] = set()
    for item in (hit for batch in batches for hit in batch):
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        if not title or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        lines.append(f"- {title}" + (f" - {snippet[:220]}" if snippet else ""))
    if not lines:
        log("Search returned nothing usable; relying on the model's own knowledge.")
        return ""
    log(f"Collected {len(lines)} search results to ground the candidate list.")
    return "Web search results for this market:\n" + "\n".join(lines[:30])


def _ask_for_competitors(profile_context: str, exclude_domain: str, limit: int,
                         target_countries: list[str] | None = None, scope: str = "all",
                         grounding: str = "", locale: str = "en") -> list[dict]:
    """One discovery model call. `scope` is "local"/"global" when the ask is
    split in two (see discover_competitors), else "all"."""
    directive = ""
    if target_countries:
        names = ", ".join(country_label(code) for code in target_countries)
        if scope == "global":
            directive = (
                f"\n\nList only large multinational or regional chains that compete with "
                f"this business inside {names}, wherever they are headquartered. "
                f'Set "country" to each company\'s true ISO 3166-1 alpha-2 home country code.'
            )
        else:
            directive = (
                f"\n\nEvery company you list MUST be primarily headquartered or operating in: "
                f"{names}. Include local and independent players - single-country chains, "
                f"regional favourites, well-known independents - not only international brands. "
                f'Set "country" to its ISO 3166-1 alpha-2 code; omit any company you cannot '
                f"place in one of these countries rather than guessing."
            )
    if grounding:
        directive += f"\n\n{grounding}"
    ordering = "largest first" if scope != "local" else "most significant first"
    messages = [
        {"role": "system", "content": f"{DISCOVERY_SYSTEM_PROMPT}\n\n{language_instruction(locale)}"},
        {"role": "user", "content": (
            f"{profile_context}\n\n"
            f"Their own domain (never list this as a competitor): {exclude_domain or 'unknown'}\n\n"
            f"List up to {limit} competitors, {ordering}.{directive}"
        )},
    ]
    entries = None
    for attempt in range(2):
        try:
            raw = competitor_llm.chat(messages, temperature=0.2, max_tokens=6000,
                                      timeout=config.COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS, online=True)
            parsed = json.loads(competitor_llm.strip_fences(raw))
        except (LLMError, json.JSONDecodeError, ValueError) as exc:
            logger.warning("Competitor discovery model call failed (%s)", type(exc).__name__)
            return []
        entries = parsed.get("competitors") if isinstance(parsed, dict) else None
        if not isinstance(entries, list):
            return []
        mismatched = [
            value for entry in entries if isinstance(entry, dict)
            for value in (entry.get("description"), entry.get("why_competitor"))
            if value and not text_matches_output_language(value, locale)
        ]
        if not mismatched:
            break
        if attempt == 0:
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "The descriptive prose is not in the requested output language. "
                                            "Return the same JSON again, following this rule exactly: "
                                            f"{language_instruction(locale)}"},
            ]
    # One wrong-language field loses only that field, not the candidate.
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        for field in ("description", "why_competitor"):
            value = entry.get(field)
            if value and not text_matches_output_language(value, locale):
                entry[field] = ""
        entry["_scope"] = scope
    return [entry for entry in entries or [] if isinstance(entry, dict)]


def _corroborate(name: str, website: str, log=None) -> dict:
    """{reachable, search_hits, resolved_website} for one candidate. Both
    checks are tier-gated, so with them off nothing is fetched and the
    candidate is simply not corroborated."""
    log = log or (lambda _msg: None)
    resolved = web.normalize_url(website) if website else ""
    reachable = False
    if resolved and _is_company_site(resolved) and config.PROJECT_DISCOVERY_RESOLVE_URLS:
        log(f"{name}: checking {resolved} is reachable...")
        reachable = _reachable(resolved)
    hits = 0
    if config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        results = _search_snippets(f'"{name}" official site')
        hits = len(results)
        log(f"{name}: found {hits} search result{'' if hits == 1 else 's'}.")
        if not resolved:
            for item in results:
                candidate = web.normalize_url(item.get("url") or "")
                if candidate and _is_company_site(candidate):
                    resolved = candidate
                    break
    return {"reachable": reachable, "search_hits": hits, "resolved_website": resolved}


def verify_competitor(name: str, website: str | None, log=None) -> dict:
    """Corroborate one AI-suggested competitor when a user tracks it.
    `checked` is False when neither tier is on (nothing was looked at)."""
    checked = bool(config.PROJECT_DISCOVERY_RESOLVE_URLS or config.PROJECT_DISCOVERY_SEARCH_ENGINES)
    check = _corroborate(name, website or "", log)
    verified = bool(check["resolved_website"]) and (check["reachable"] or check["search_hits"] > 0)
    return {**check, "verified": verified, "checked": checked}


def discover_competitors(profile: dict, limit: int = MAX_COMPETITORS, corroborate: bool = False,
                         log=None, locale: str = "en") -> dict:
    """{competitors: [...], rejected: [...], error}, ranked largest first.
    Each accepted competitor carries `arabic_name` when the model gave one."""
    from services.competitors.business_profile_store import profile_context

    log = log or (lambda _msg: None)
    context = profile_context(profile)
    if not context:
        return {"competitors": [], "rejected": [], "error": "profile_required"}

    own_domain = _domain(profile.get("website") or "")
    target_countries = validate_countries(profile.get("target_countries"))
    filter_countries = target_countries
    capped = min(max(1, int(limit)), MAX_COMPETITORS)
    grounding = _grounding_context(profile, target_countries, log)

    if target_countries:
        # A single size-ranked list spends every slot on the biggest names,
        # which excludes the local players a country-scoped study is for - so
        # the local half gets its own call and its own slots.
        local_limit = max(3, capped // 2)
        global_limit = max(3, capped - local_limit)
        log(f"Asking the model for {local_limit} local and {global_limit} large competitors...")
        with ThreadPoolExecutor(max_workers=2) as pool:
            local_future = pool.submit(_ask_for_competitors, context, own_domain, local_limit,
                                       target_countries, "local", grounding, locale)
            global_future = pool.submit(_ask_for_competitors, context, own_domain, global_limit,
                                        target_countries, "global", grounding, locale)
        suggestions = (local_future.result() or []) + (global_future.result() or [])
    else:
        log("Asking the model for competitor candidates...")
        suggestions = _ask_for_competitors(context, own_domain, capped, None, "all", grounding, locale)

    if not suggestions and target_countries:
        log("No in-country candidates; retrying without the country restriction...")
        suggestions = _ask_for_competitors(context, own_domain, capped, None, "all", grounding, locale)
        filter_countries = []
    if not suggestions:
        return {"competitors": [], "rejected": [], "error": "no_competitors"}
    log(f"The model suggested {len(suggestions)} candidates.")

    def screen(countries: list[str]) -> tuple[list[dict], list[dict]]:
        kept: list[dict] = []
        dropped: list[dict] = []
        for entry in suggestions:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            website = str(entry.get("website") or "").strip()
            domain = _domain(website)
            if domain and domain == own_domain:
                dropped.append({"name": name, "reason_code": "ownBusiness", "reason_params": {}})
                continue
            if website and not _is_company_site(website):
                dropped.append({"name": name, "reason_code": "notCompanySite",
                                "reason_params": {"site": domain or website}})
                continue
            raw_country = str(entry.get("country") or "").strip().upper()
            country = raw_country if raw_country in COUNTRIES else None
            if countries and entry.get("_scope") != "global":
                if not country:
                    dropped.append({"name": name, "reason_code": "missingCountry", "reason_params": {}})
                    continue
                if country not in countries:
                    dropped.append({"name": name, "reason_code": "outsideCountries",
                                    "reason_params": {"country": country}})
                    continue
            # Where it competes with this business (not its home base): a
            # "global" chain was asked for because it trades inside the
            # target countries.
            if entry.get("_scope") == "global" and countries:
                operates_in = list(countries)
            elif country:
                operates_in = [country]
            else:
                operates_in = list(countries) if countries else []
            kept.append({"entry": entry, "name": name, "website": website, "country": country,
                         "operates_in_countries": operates_in})
        return kept, dropped

    candidates, rejected = screen(filter_countries)
    if filter_countries and not candidates:
        log("No candidate passed the country filter; keeping the unfiltered list instead.")
        candidates, rejected = screen([])

    checks: dict[int, dict] = {}
    if corroborate and candidates:
        with ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
            futures = {i: pool.submit(_corroborate, c["name"], c["website"], log) for i, c in enumerate(candidates)}
        checks = {i: future.result() for i, future in futures.items()}

    accepted: list[dict] = []
    seen_domains: set[str] = {own_domain} if own_domain else set()
    seen_names: set[str] = set()
    for i, candidate in enumerate(candidates):
        entry, name, website = candidate["entry"], candidate["name"], candidate["website"]
        if name.casefold() in seen_names:
            continue
        check = checks.get(i) or {"reachable": False, "search_hits": 0, "resolved_website": website}
        if corroborate:
            if not check["resolved_website"]:
                rejected.append({"name": name, "reason_code": "noWebsite", "reason_params": {}})
                continue
            if not check["reachable"] and check["search_hits"] == 0:
                rejected.append({"name": name, "reason_code": "uncorroborated", "reason_params": {}})
                continue
        resolved = check["resolved_website"] or website
        domain = _domain(resolved)
        if domain and domain in seen_domains:
            continue
        if domain:
            seen_domains.add(domain)
        seen_names.add(name.casefold())
        tier = str(entry.get("size_tier") or "unknown").strip().lower()
        if tier not in SIZE_TIERS:
            tier = "unknown"
        try:
            stated_rank = int(entry.get("size_rank"))
        except (TypeError, ValueError):
            stated_rank = None
        signals = {
            "basis": _as_list(entry.get("size_signals")),
            "why_competitor": str(entry.get("why_competitor") or "").strip(),
        }
        if corroborate:
            signals.update({"checked_live": True, "search_hits": check["search_hits"],
                            "site_reachable": check["reachable"]})
        accepted.append({
            "name": name,
            "arabic_name": _arabic_name(entry.get("name_translations")),
            "website": resolved or None,
            "domain": domain or None,
            "description": str(entry.get("description") or "").strip(),
            "country": candidate["country"],
            "operates_in_countries": candidate["operates_in_countries"],
            "size_tier": tier,
            "stated_rank": stated_rank,
            "size_signals": signals,
            "discovery_source": "ai",
            "generated_language": locale,
        })

    # Tier first (an enterprise outranks a startup whatever rank the model
    # claimed), then the model's own ranking, then name for stability.
    accepted.sort(key=lambda item: (
        TIER_WEIGHT.get(item["size_tier"], 4),
        item["stated_rank"] if item["stated_rank"] is not None else 999,
        item["name"].casefold(),
    ))
    for index, item in enumerate(accepted, start=1):
        item["size_rank"] = index
        item.pop("stated_rank", None)

    arabic_by_name = {str(e.get("name") or "").strip().casefold(): _arabic_name(e.get("name_translations"))
                      for e in suggestions}
    for item in rejected:
        item["arabic_name"] = arabic_by_name.get(item["name"].casefold(), "")
    return {"competitors": accepted, "rejected": rejected, "error": None}


# --------------------------------------------------------------------------- #
# Stage 3: channels
# --------------------------------------------------------------------------- #

def _account_grounding_context(name: str, log=None) -> str:
    log = log or (lambda _msg: None)
    if not name or not config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        return ""
    queries = [f"{name} twitter OR X account", f"{name} hashtag campaign"][:ACCOUNT_GROUNDING_QUERIES]
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        batches = list(pool.map(_search_snippets, queries))
    lines: list[str] = []
    seen: set[str] = set()
    for item in (hit for batch in batches for hit in batch):
        title = str(item.get("title") or "").strip()
        if not title or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        url = str(item.get("url") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        lines.append(f"- {title}" + (f" <{url}>" if url else "") + (f" - {snippet[:220]}" if snippet else ""))
    if not lines:
        return ""
    log(f"{name}: found {len(lines)} search results to ground channel discovery.")
    return "Web search results for this company's channels:\n" + "\n".join(lines[:20])


_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(str(text or "").casefold()))


def _name_overlap_ok(name: str, text: str) -> bool:
    """Enough of `name`'s words appear in `text` to trust a search hit is about
    this competitor rather than a same-named unrelated result."""
    name_words = _words(name)
    if not name_words:
        return False
    return len(name_words & _words(text)) >= max(1, (len(name_words) + 1) // 2)


def _review_candidates(name: str, log=None, sites: tuple[str, ...] | None = None) -> list[dict]:
    """Review and discussion pages about this competitor, from real search
    hits (never the model's memory): the best name-matching hit per site."""
    log = log or (lambda _msg: None)
    if not name or not config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        return []
    sites = sites or OPINION_QUERY_SITES
    with ThreadPoolExecutor(max_workers=len(sites)) as pool:
        results = dict(zip(sites, pool.map(lambda site: _search_snippets(f"site:{site} {name}"), sites)))
    candidates = []
    for site, hits in results.items():
        match = next((r for r in hits or []
                      if _name_overlap_ok(name, f"{r.get('title', '')} {r.get('snippet', '')}")), None)
        if not match or not match.get("url"):
            continue
        candidates.append({"platform": "reddit" if "reddit.com" in site else "web", "url": match["url"],
                           "handle": None, "confidence": 0.6, "validation_status": "valid",
                           "validation_reason": "Found by web search; the page names the company."})
    if candidates:
        log(f"{name}: found {len(candidates)} matching review/discussion page(s).")
    return candidates


def _ask_for_accounts(name: str, website: str, target_countries: list[str] | None = None,
                      grounding: str = "", locale: str = "en") -> list[dict]:
    directive = ""
    if target_countries:
        names = ", ".join(country_label(code) for code in target_countries)
        directive = (
            f"\n\nThis company is being tracked as a competitor specifically inside: "
            f"{names}. Prefer channels relevant there - the main global brand account, "
            f"or a regional account that actually covers {names} - over an account "
            f"scoped to somewhere else. Skip a regional handle for a different single "
            f"country unless it is the only account you know of."
        )
    if grounding:
        directive += f"\n\n{grounding}"
    try:
        parsed = competitor_llm.chat_json(
            [
                {"role": "system", "content": f"{ACCOUNTS_SYSTEM_PROMPT}\n\n{language_instruction(locale)}"},
                {"role": "user", "content": f"Company: {name}\nWebsite: {website or 'unknown'}{directive}"},
            ],
            temperature=0.0, max_tokens=6000, timeout=config.COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS,
            online=True,
        )
    except (LLMError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Account discovery model call failed (%s)", type(exc).__name__)
        return []
    entries = parsed.get("accounts") if isinstance(parsed, dict) else None
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def _handle_from_url(url: str) -> str | None:
    parts = [segment for segment in urlparse(str(url or "")).path.strip("/").split("/") if segment]
    if not parts:
        return None
    candidate = parts[-1] if parts[0] in {"company", "c", "user", "channel", "in", "hashtag"} else parts[0]
    return candidate if re.fullmatch(r"[A-Za-z0-9._-]{2,60}", candidate or "") else None


def _foreign_region_hit(handle: str, url: str, target_countries: list[str] | None) -> str | None:
    """A single-word country this channel looks scoped to that isn't a target
    ("@McD_Canada" in a Lebanon study) - the backstop for the prompt's rule."""
    if not target_countries:
        return None
    words = _words(f"{handle} {url}")
    if not words:
        return None
    target_words = {word for code in target_countries for word in _words(country_label(code))}
    for code, name in COUNTRIES.items():
        if code in target_countries:
            continue
        name_words = _words(name)
        if len(name_words) != 1:
            continue
        word = next(iter(name_words))
        if len(word) > 3 and word in words and word not in target_words:
            return name
    return None


def discover_accounts(name: str, website: str | None, target_countries: list[str] | None = None, log=None,
                      locale: str = "en", arabic_name: str = "", website_confirmed: bool = True) -> list[dict]:
    """Channels for one competitor, each with a `validation_status`: `valid`
    ones are linked as collection sources once saved, `pending` ones wait for
    a person. `arabic_name` adds the competitor's Arabic name to name matching
    and keyword coverage. `website_confirmed=False` (a website the model read
    out of uploaded documents, phase 06) keeps the website itself `pending`,
    so it is never linked and crawled before a person confirms it."""
    log = log or (lambda _msg: None)
    site = str(website or "").strip()
    names = [name] + ([arabic_name] if arabic_name and arabic_name.casefold() != name.casefold() else [])
    stem = channel_finder.domain_stem(site)
    accounts: list[dict] = []
    seen: set[str] = set()
    counts: dict[str, int] = {}

    feed = _guess_site_feed(site)
    if feed:
        accounts.append(feed)
        seen.add(feed["url"].lower())
        counts["blog"] = 1
    if site:
        accounts.append({"platform": "news", "url": site, "handle": _domain(site), "confidence": 1.0,
                         "validation_status": "valid" if website_confirmed else "pending",
                         "validation_reason": "The competitor's own website." if website_confirmed
                         else "Website read from an uploaded document; confirm it before it is collected."})
        seen.add(site.lower())
        counts["news"] = 1

    log(f"{name}: looking for social profiles on the company website and via web search...")
    with ThreadPoolExecutor(max_workers=4) as pool:
        website_future = pool.submit(channel_finder.website_social_channels, site, names, log)
        search_future = pool.submit(
            channel_finder.search_social_channels, names, site, _search_snippets, log
        ) if config.PROJECT_DISCOVERY_SEARCH_ENGINES else None
        grounding_future = pool.submit(_account_grounding_context, name, log)
        review_future = pool.submit(_review_candidates, name, log, review_sites(target_countries))
    grounding = grounding_future.result()

    log(f"{name}: asking the model for X accounts, hashtags and keywords to monitor...")
    model_entries = [
        {**entry, "origin": "model"}
        for entry in _ask_for_accounts(name, site, target_countries, grounding, locale)
        # LinkedIn/Facebook/Instagram/Threads never come from the model's memory.
        if str(entry.get("platform") or "").strip().lower() not in channel_finder.SEARCH_ONLY_PLATFORMS
    ]
    # Order is priority: dedup and the per-platform cap keep the first.
    candidates = [
        *website_future.result(), *(search_future.result() if search_future else []), *model_entries,
        *({**entry, "origin": "review"} for entry in review_future.result()),
    ]

    # X: canonicalise, then check each distinct handle exists (fxtwitter; a
    # handle that can't be checked stays pending when the model offered it).
    for entry in candidates:
        if str(entry.get("platform") or "").strip().lower() != "x":
            continue
        classified = channel_finder.classify_social_url(
            str(entry.get("url") or "").strip() or f"https://x.com/{str(entry.get('handle') or '').lstrip('@')}"
        )
        entry["url"], entry["handle"] = (classified[1], classified[2]) if classified else ("", "")
    x_handles = {entry["handle"].lower(): entry["handle"] for entry in candidates
                 if str(entry.get("platform") or "").strip().lower() == "x" and entry.get("handle")}
    x_checks: dict[str, dict] = {}
    if x_handles:
        with ThreadPoolExecutor(max_workers=min(4, len(x_handles))) as pool:
            futures = {key: pool.submit(channel_finder.verify_x_handle, handle, names, stem)
                       for key, handle in x_handles.items()}
        x_checks = {key: future.result() for key, future in futures.items()}

    for entry in candidates:
        platform = str(entry.get("platform") or "").strip().lower()
        handle = str(entry.get("handle") or "").strip()
        origin = entry.get("origin")
        status = entry.get("validation_status") or "valid"
        reason = entry.get("validation_reason")
        if platform == "keyword":
            # The model gives the phrase in `handle`; the search URL is derived.
            url = derive_term_url("keyword", handle or str(entry.get("url") or "").strip())
        else:
            url = web.normalize_url(str(entry.get("url") or "").strip())
        if platform not in VALID_PLATFORMS or not url or url.lower() in seen:
            continue
        if platform in channel_finder.SEARCH_ONLY_PLATFORMS and origin == "search" and counts.get(platform):
            continue  # the website's own link already covers this platform
        if origin == "model" and platform in ("blog", "news"):
            # A feed/newsroom URL from the model's memory is only a suggestion.
            status, reason = "pending", "Suggested by the model - confirm before tracking."
        if platform == "x":
            check = x_checks.get(handle.lower(), {"state": "unknown", "name_match": False})
            if check["state"] == "missing":
                continue
            if origin == "model":
                if check["state"] == "ok" and check["name_match"]:
                    status, reason = "valid", "Suggested by the model; the account exists on X and its name matches."
                elif check["state"] == "ok":
                    status, reason = "pending", ("Suggested by the model; the account exists but could not be "
                                                 "tied to this company - confirm before tracking.")
                else:
                    status, reason = "pending", ("Suggested by the model; the account could not be checked - "
                                                 "confirm before tracking.")
            elif status == "pending" and check["state"] == "ok" and check["name_match"]:
                status, reason = "valid", "Found by web search; the X profile's name matches the company."
        if _foreign_region_hit(handle, url, target_countries):
            continue
        if counts.get(platform, 0) >= MAX_ACCOUNTS_PER_PLATFORM.get(platform, 1):
            continue
        seen.add(url.lower())
        counts[platform] = counts.get(platform, 0) + 1
        try:
            confidence = max(0.0, min(float(entry.get("confidence", 0.5)), 1.0))
        except (TypeError, ValueError):
            confidence = 0.5
        accounts.append({
            "platform": platform, "url": url, "handle": handle.lstrip("@") or _handle_from_url(url),
            "confidence": confidence, "validation_status": status, "validation_reason": reason,
        })

    terms = [f"{name} {suffix}" for suffix in AUTO_KEYWORD_SUFFIXES]
    if arabic_name and arabic_name.casefold() != name.casefold():
        terms.append(arabic_name)
        terms.extend(f"{arabic_name} {suffix}" for suffix in ARABIC_KEYWORD_SUFFIXES)
    for term in terms:
        url = derive_term_url("keyword", term)
        if not url or url.lower() in seen:
            continue
        seen.add(url.lower())
        accounts.append({"platform": "keyword", "url": url, "handle": term, "confidence": 1.0,
                         "validation_status": "valid", "validation_reason": "Standard search keyword."})

    pending = sum(1 for account in accounts if account["validation_status"] == "pending")
    log(f"{name}: found {len(accounts)} channels" + (f" ({pending} need confirmation)." if pending else "."))
    return accounts


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #

def _arabic_names(project_id: int, names: list[str]) -> dict[str, str]:
    from services.competitors import competitor_name_translations

    return competitor_name_translations.cached_translations(project_id, "ar", names)


def _discover_accounts_for(targets: list[dict], project_id: int, target_countries, log, locale) -> dict[int, list]:
    if not targets:
        return {}
    arabic = _arabic_names(project_id, [t["name"] for t in targets])
    with ThreadPoolExecutor(max_workers=min(config.COMPETITOR_DISCOVERY_CONCURRENCY, len(targets))) as pool:
        futures = {
            t["id"]: pool.submit(discover_accounts, t["name"], t.get("website"), target_countries, log,
                                 locale, arabic.get(t["name"], ""),
                                 t.get("discovery_source") != "document")
            for t in targets
        }
    out = {}
    for target_id, future in futures.items():
        try:
            out[target_id] = future.result()
        except Exception:
            logger.warning("Channel discovery failed for competitor %s", target_id, exc_info=True)
            out[target_id] = []
    return out


def run_discovery_job(run_id: str, project_id: int, profile: dict, limit: int, with_accounts: bool,
                      locale: str = "en", link_sources: bool = False, created_by: int | None = None) -> None:
    """Background: name the competitors (and, with_accounts, find their
    channels), upsert them, record the outcome on the run row."""
    from services.competitors import competitor_name_translations, competitors_store

    log = discovery_runs.logger_for(run_id)
    discovery_runs.update_run(run_id, status="running", stage="discovering", message="Asking the model for competitors...")
    try:
        result = discover_competitors(profile, limit=limit, corroborate=False, log=log, locale=locale)
        if result.get("error") and not result.get("competitors"):
            discovery_runs.update_run(run_id, status="failed", stage="error", message=result["error"],
                                      error=result["error"])
            return
        records = []
        arabic: dict[str, str] = {}
        for entry in result["competitors"]:
            if entry.get("arabic_name"):
                arabic[entry["name"]] = entry["arabic_name"]
            record = competitors_store.upsert_competitor(
                project_id, {k: v for k, v in entry.items() if k != "arabic_name"})
            if record:
                records.append(record)
        competitor_name_translations.remember_translations(project_id, "ar", arabic)

        if with_accounts and records:
            discovery_runs.update_run(run_id, stage="accounts",
                                      message=f"Finding channels for {len(records)} competitors...")
            found = _discover_accounts_for(records, project_id, validate_countries(profile.get("target_countries")),
                                           log, locale)
            for record in records:
                for account in found.get(record["id"], []):
                    # Linked only for tracked competitors (link_account_as_source).
                    competitors_store.upsert_account(record["id"], account, link_sources=link_sources,
                                                     created_by=created_by)

        competitors_store.rerank_competitors(project_id)
        discovery_runs.update_run(run_id, status="success", stage="done",
                                  message=f"Discovered {len(records)} competitors.",
                                  discovered=len(records), rejected=result.get("rejected") or [])
    except Exception as exc:
        logger.warning("Competitor discovery job %s failed", run_id, exc_info=True)
        discovery_runs.update_run(run_id, status="failed", stage="error", message="Competitor discovery failed.",
                                  error=type(exc).__name__)


def run_accounts_discovery_job(run_id: str, project_id: int, targets: list[dict], locale: str = "en",
                               link_sources: bool = False, created_by: int | None = None) -> None:
    """Background: find channels for the given tracked competitors. Valid ones
    are linked as sources when the requester may create and link sources
    (`link_sources`); otherwise they wait for a validation by someone who may."""
    from services.competitors import business_profile_store, competitors_store

    log = discovery_runs.logger_for(run_id)
    discovery_runs.update_run(run_id, status="running", stage="accounts",
                              message=f"Finding channels for {len(targets)} competitors...")
    try:
        profile = business_profile_store.get_profile(project_id) or {}
        found = _discover_accounts_for(targets, project_id, validate_countries(profile.get("target_countries")),
                                       log, locale)
        saved = 0
        for target in targets:
            for account in found.get(target["id"], []):
                if competitors_store.upsert_account(target["id"], account, link_sources=link_sources,
                                                    created_by=created_by):
                    saved += 1
        discovery_runs.update_run(run_id, status="success", stage="done",
                                  message=f"Found {saved} channels across {len(targets)} competitors.",
                                  discovered=saved, rejected=[])
    except Exception as exc:
        logger.warning("Channel discovery job %s failed", run_id, exc_info=True)
        discovery_runs.update_run(run_id, status="failed", stage="error", message="Channel discovery failed.",
                                  error=type(exc).__name__)
