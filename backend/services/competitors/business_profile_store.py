"""The user's own business: the reference point for every competitor judgement.

A competitor report is only useful if the tool knows what the user actually
does. The original product read that off their website; this one has no web
access, so the profile is built the only honest way left: the user types what
their business is, and the LLM turns that into the same structured market
context (industry, market, positioning, offerings, audience, differentiators)
the analysis prompts expect.

That makes the description the user writes load-bearing rather than decorative -
a one-line description produces a thin profile, and a thin profile weakens every
"how does this affect us" judgement downstream - so the wizard asks for it
properly instead of treating it as an optional field.

Phase 05 adds strata-scraper's website scrape back as a separate, explicit,
online action (`scrape_website` / `build_profile_from_website`, route
POST .../profile/scrape): with COLLECTION_ENABLED on, up to MAX_PAGES pages of
the business's *own public website* are fetched through the SSRF-guarded
discovery fetch and read into the same profile. The typed-text path above is
unchanged and keeps working offline. Only the business's name, website,
description and its own public pages are ever sent to the model - never
uploaded documents or articles.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import config
import db
from llm_client import LLMError
from prompt_loader import load_prompt
from services.competitors import competitor_llm
from services.competitors.countries import country_label, validate_countries

logger = logging.getLogger(__name__)

PROMPT_VERSION = "competitor-profile-2026-08-24"

PROFILE_SYSTEM_PROMPT = load_prompt("competitor_profile_system_prompt.txt")
# strata-scraper's website-reading prompt (its competitor_profile_system_prompt.txt,
# renamed: the name collided with this app's typed-text prompt above).
SCRAPE_PROFILE_SYSTEM_PROMPT = load_prompt("competitor_profile_scrape_system_prompt.txt")
SCRAPE_PROMPT_VERSION = "competitor-profile-scrape-2026-12-08"

GENERATED_PROFILE_FIELDS = (
    "industry", "market", "geography", "positioning", "offerings", "audience",
    "differentiators", "keywords", "context_summary",
)


def _normalize_website(value: str | None) -> str:
    """Shape-check an optional website. Never fetched - it is recorded as
    reference information and, where the user gives no description, as one more
    hint about what the business is called."""
    url = str(value or "").strip()
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    netloc = urlparse(url).netloc.lower()
    if not netloc or "." not in netloc:
        return ""
    return url


def _strip_fences(text: str) -> str:
    text = str(text or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def _as_list(value, limit: int = 12) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def derive_profile(name: str, website: str, description: str) -> dict:
    """Turn what the user typed into structured market context via the LLM."""
    supplied = json.dumps(
        {"name": name or "", "website": website or "", "description": description or ""}
    )
    user_prompt = (
        f"What the user told us about their business:\n{supplied}\n\n"
        "There is no website text available - work only from what they told you, "
        "and leave a field empty rather than inventing detail it does not support."
    )

    try:
        raw = competitor_llm.chat(
            [
                {"role": "system", "content": PROFILE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
            max_tokens=1400,
            timeout=config.BUSINESS_PROFILE_LLM_TIMEOUT_SECONDS,
        )
        parsed = json.loads(_strip_fences(raw))
    except (LLMError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Business profile derivation failed: %s", exc)
        return {}

    if not isinstance(parsed, dict):
        return {}

    return {
        "name": str(parsed.get("name") or name or "").strip(),
        "industry": str(parsed.get("industry") or "").strip(),
        "market": str(parsed.get("market") or "").strip(),
        "geography": str(parsed.get("geography") or "").strip(),
        "positioning": str(parsed.get("positioning") or "").strip(),
        "offerings": _as_list(parsed.get("offerings")),
        "audience": _as_list(parsed.get("audience")),
        "differentiators": _as_list(parsed.get("differentiators")),
        "keywords": _as_list(parsed.get("keywords"), limit=20),
        "context_summary": str(parsed.get("context_summary") or "").strip(),
    }


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #
PROFILE_COLUMNS = """
    id, project_id, name, website, description, industry, market, geography,
    target_countries, positioning, offerings, audience, differentiators, keywords,
    context_summary, analysis_model, prompt_version,
    scrape_status, scrape_error, scraped_pages, scraped_chars, scraped_at, generated_language,
    created_at, updated_at
"""


def get_profile(project_id: int) -> dict | None:
    return db.fetch_one(
        f"select {PROFILE_COLUMNS} from business_profiles where project_id = %s",
        (int(project_id),),
    )


def build_scope_text(profile: dict | None) -> str:
    """What this study is actually about, for article-relevance screening
    (services/articles/relevance_screening.py). A competitor study's generic
    projects.description/keywords are typically left empty - this profile is
    where the real scope (industry/market/geography/positioning/...) lives."""
    if not profile:
        return ""
    parts = []
    for key in ("name", "description", "industry", "market", "geography", "positioning"):
        value = str(profile.get(key) or "").strip()
        if value:
            parts.append(value)
    for key in ("offerings", "audience", "differentiators", "keywords"):
        for value in profile.get(key) or []:
            text = str(value or "").strip()
            if text:
                parts.append(text)
    return "\n".join(parts)[:8000]


def upsert_profile(project_id: int, values: dict) -> dict | None:
    """Insert or update the profile for a project."""
    from psycopg.types.json import Jsonb

    payload = {
        "name": str(values.get("name") or "").strip() or "Unnamed business",
        "website": _normalize_website(values.get("website")) or None,
        "description": (str(values.get("description") or "").strip() or None),
        "industry": (str(values.get("industry") or "").strip() or None),
        "market": (str(values.get("market") or "").strip() or None),
        "geography": (str(values.get("geography") or "").strip() or None),
        "target_countries": Jsonb(validate_countries(values.get("target_countries"))),
        "positioning": (str(values.get("positioning") or "").strip() or None),
        "offerings": Jsonb(_as_list(values.get("offerings"))),
        "audience": Jsonb(_as_list(values.get("audience"))),
        "differentiators": Jsonb(_as_list(values.get("differentiators"))),
        "keywords": Jsonb(_as_list(values.get("keywords"), limit=20)),
        "context_summary": (str(values.get("context_summary") or "").strip() or None),
        "analysis_model": (str(values.get("analysis_model") or "").strip() or None),
        "prompt_version": str(values.get("prompt_version") or PROMPT_VERSION),
    }
    # The website scrape's bookkeeping is written only by the scrape itself:
    # a typed-text rebuild or an edit leaves what the last scrape read alone.
    if "scrape_status" in values:
        payload.update({
            "scrape_status": str(values.get("scrape_status") or "not_scraped"),
            "scrape_error": (str(values.get("scrape_error") or "").strip() or None),
            "scraped_pages": int(values.get("scraped_pages") or 0),
            "scraped_chars": int(values.get("scraped_chars") or 0),
            "scraped_at": values.get("scraped_at"),
        })
    if values.get("generated_language"):
        payload["generated_language"] = str(values["generated_language"]).strip().lower()

    fields = list(payload)
    assignments = ", ".join(f"{field} = excluded.{field}" for field in fields)
    return db.fetch_one(
        f"""
        insert into business_profiles (project_id, {', '.join(fields)})
        values (%s, {', '.join(['%s'] * len(fields))})
        on conflict (project_id) do update set {assignments}
        returning {PROFILE_COLUMNS}
        """,
        (int(project_id), *[payload[field] for field in fields]),
    )


def build_profile(project_id: int, values: dict) -> dict:
    """Derive market context from what the user typed, and persist it.

    `ai_derived` is False when the model call failed or came back unusable; the
    profile is still saved from the raw input in that case, so the wizard can
    say the structuring step didn't run rather than losing what was typed.
    """
    name = str(values.get("name") or "").strip()
    website = _normalize_website(values.get("website"))
    description = str(values.get("description") or "").strip()

    derived = derive_profile(name, website, description)

    merged = {
        "name": derived.get("name") or name,
        "website": website,
        "description": description,
        "target_countries": validate_countries(values.get("target_countries")),
        **{key: derived.get(key) for key in (
            "industry", "market", "geography", "positioning",
            "offerings", "audience", "differentiators", "keywords",
            "context_summary",
        )},
        "analysis_model": competitor_llm.model_name() if derived else None,
        "generated_language": "en" if derived else None,
    }

    saved = upsert_profile(project_id, merged)
    return {"profile": saved, "ai_derived": bool(derived)}


def profile_context(profile: dict | None) -> str:
    """Compact text block describing the business, for prompts."""
    if not profile:
        return ""
    parts = [f"Business: {profile.get('name') or 'unknown'}"]
    for label, key in (
        ("Industry", "industry"), ("Market", "market"),
        ("Geography", "geography"), ("Positioning", "positioning"),
    ):
        value = str(profile.get(key) or "").strip()
        if value:
            parts.append(f"{label}: {value}")
    countries = validate_countries(profile.get("target_countries"))
    if countries:
        parts.append(f"Target countries: {', '.join(country_label(code) for code in countries)}")
    for label, key in (
        ("Offerings", "offerings"), ("Audience", "audience"),
        ("Differentiators", "differentiators"),
    ):
        values = profile.get(key) or []
        if isinstance(values, list) and values:
            parts.append(f"{label}: {', '.join(str(v) for v in values[:8])}")
    summary = str(profile.get("context_summary") or "").strip()
    if summary:
        parts.append(f"Context: {summary}")
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Website scrape (phase 05, online, explicit) - ported from strata-scraper.
# --------------------------------------------------------------------------- #
# A handful of pages is plenty: the home page says what the company does, and
# about/product/pricing pages say who it is for and how it positions itself.
CANDIDATE_PATHS = (
    "", "/about", "/about-us", "/company", "/products", "/product",
    "/services", "/solutions", "/pricing", "/platform",
)
MAX_PAGES = 6
MAX_CHARS_PER_PAGE = 6000
MAX_CONTEXT_CHARS = 18000
MIN_PAGE_CHARS = 120
_LINK_WORDS = ("about", "product", "service", "solution", "pricing", "platform", "company")


def _site_root(value: str | None) -> str:
    url = _normalize_website(value)
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}" if url and parsed.netloc else ""


class _PageText(HTMLParser):
    """Visible text and links, without a crawl stack: the backend image has no
    trafilatura (that is the collector's), so this is the reader when it isn't
    installed."""

    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "form", "template"}
    BREAKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "section", "article", "br", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


def _page_text(html: str, url: str) -> tuple[str, list[str]]:
    parser = _PageText()
    try:
        parser.feed(html or "")
    except Exception:
        return "", []
    text = ""
    try:
        import trafilatura  # collector extras; optional here

        text = trafilatura.extract(html, url=url, include_comments=False) or ""
    except Exception:
        text = ""
    return (text.strip() or parser.text())[:MAX_CHARS_PER_PAGE], parser.links


def _internal_links(base: str, hrefs: list[str], limit: int = 6) -> list[str]:
    """Same-host about/product/... links from the home page, for when the
    guessed paths don't exist."""
    host = urlparse(base).netloc
    found: list[str] = []
    for href in hrefs:
        link = urljoin(base + "/", str(href).split("#")[0].strip())
        if urlparse(link).netloc != host or link in found:
            continue
        if any(word in link.lower() for word in _LINK_WORDS):
            found.append(link)
        if len(found) >= limit:
            break
    return found


def scrape_website(website: str, fetch=None) -> dict:
    """Read a company's own site: `{pages: [{url, chars, text}], text, chars,
    status, error}`, status `success`/`failed`/`skipped`/`disabled`. Never
    raises - a failed scrape is a reportable state. Fetches nothing unless
    COLLECTION_ENABLED; every page goes through the SSRF-guarded discovery
    fetch (redirect hops checked, size capped)."""
    if not config.COLLECTION_ENABLED:
        return {"pages": [], "text": "", "chars": 0, "status": "disabled", "error": "collection_disabled"}
    base = _site_root(website)
    if not base:
        return {"pages": [], "text": "", "chars": 0, "status": "skipped", "error": "no_website"}
    if fetch is None:
        from services.projects import project_discovery_web as web

        fetch = web.fetch_page_html

    home_html = fetch(base)
    if not home_html:
        return {"pages": [], "text": "", "chars": 0, "status": "failed", "error": "unreachable"}
    home_text, hrefs = _page_text(home_html, base)

    pages: list[dict] = []
    if len(home_text) >= MIN_PAGE_CHARS:
        pages.append({"url": base, "chars": len(home_text), "text": home_text})
    seen = {base, base + "/"}
    candidates = [urljoin(base + "/", path.lstrip("/")) for path in CANDIDATE_PATHS if path]
    candidates.extend(_internal_links(base, hrefs))
    for url in candidates:
        if len(pages) >= MAX_PAGES:
            break
        if url in seen:
            continue
        seen.add(url)
        html = fetch(url)
        if not html:
            continue
        text, _links = _page_text(html, url)
        if len(text) < MIN_PAGE_CHARS:  # nav-only or empty page
            continue
        pages.append({"url": url, "chars": len(text), "text": text})

    if not pages:
        return {"pages": [], "text": "", "chars": 0, "status": "failed", "error": "no_readable_text"}
    combined = "\n\n---\n\n".join(f"[{page['url']}]\n{page['text']}" for page in pages)[:MAX_CONTEXT_CHARS]
    return {"pages": pages, "text": combined, "chars": len(combined), "status": "success", "error": None}


def derive_profile_from_website(name: str, website: str, description: str, scraped_text: str) -> dict:
    """The scraped site text (plus what the user typed) as structured market
    context, in English like the typed-text profile."""
    supplied = json.dumps({"name": name or "", "website": website or "", "description": description or ""},
                          ensure_ascii=False)
    user_prompt = (
        f"What the user told us:\n{supplied}\n\n"
        f"Text extracted from their website:\n{scraped_text or '(none - rely on what the user told us)'}"
    )
    try:
        parsed = competitor_llm.chat_json(
            [
                {"role": "system", "content": SCRAPE_PROFILE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
            max_tokens=4000,
            timeout=config.BUSINESS_PROFILE_LLM_TIMEOUT_SECONDS,
            online=True,
        )
    except (LLMError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Business profile derivation from the website failed (%s)", type(exc).__name__)
        return {}
    if not isinstance(parsed, dict):
        return {}
    result = {
        "name": str(parsed.get("name") or name or "").strip(),
        "industry": str(parsed.get("industry") or "").strip(),
        "market": str(parsed.get("market") or "").strip(),
        "geography": str(parsed.get("geography") or "").strip(),
        "positioning": str(parsed.get("positioning") or "").strip(),
        "offerings": _as_list(parsed.get("offerings")),
        "audience": _as_list(parsed.get("audience")),
        "differentiators": _as_list(parsed.get("differentiators")),
        "keywords": _as_list(parsed.get("keywords"), limit=20),
        "context_summary": str(parsed.get("context_summary") or "").strip(),
    }
    return result if result["context_summary"] or result["market"] or result["industry"] else {}


def build_profile_from_website(project_id: int, values: dict, fetch=None) -> dict:
    """Scrape the business's website, derive market context from it, persist.

    The scrape outcome is always recorded - "read 5 pages" or "couldn't reach
    that site" - so a thin profile is visible rather than inferred later from
    poor competitor matches. A failed model call keeps the previous profile's
    derived fields rather than blanking them."""
    name = str(values.get("name") or "").strip()
    website = _normalize_website(values.get("website"))
    description = str(values.get("description") or "").strip()
    existing = get_profile(project_id) or {}

    scrape = scrape_website(website, fetch=fetch) if website else {
        "pages": [], "text": "", "chars": 0, "status": "skipped", "error": "no_website",
    }
    derived = derive_profile_from_website(name, website, description, scrape["text"])
    merged = {
        "name": derived.get("name") or name,
        "website": website,
        "description": description,
        "target_countries": validate_countries(values.get("target_countries")),
        **{key: (derived.get(key) if derived else existing.get(key)) for key in GENERATED_PROFILE_FIELDS},
        "scrape_status": scrape["status"],
        "scrape_error": scrape["error"],
        "scraped_pages": len(scrape["pages"]),
        "scraped_chars": scrape["chars"],
        "scraped_at": datetime.now(timezone.utc) if scrape["pages"] else None,
        "analysis_model": competitor_llm.model_name(online=True) if derived else existing.get("analysis_model"),
        "prompt_version": SCRAPE_PROMPT_VERSION if derived else existing.get("prompt_version"),
        "generated_language": "en" if derived else existing.get("generated_language"),
    }
    saved = upsert_profile(project_id, merged)
    return {
        "profile": saved,
        "scrape": {
            "status": scrape["status"],
            "error": scrape["error"],
            "pages": [{"url": page["url"], "chars": page["chars"]} for page in scrape["pages"]],
            "chars": scrape["chars"],
        },
        "ai_derived": bool(derived),
    }
