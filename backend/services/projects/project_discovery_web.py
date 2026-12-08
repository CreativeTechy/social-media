"""Outbound requests for project discovery - every one of them, in one place.

Ported from strata-scraper's `project_discovery.py` (DuckDuckGo/Bing HTML
search, suggested-URL validation and feed lookup), `scraper/gdelt.py`
(`gdelt_top_domains`) and `competitors/channel_finder.verify_x_handle`
(fxtwitter). Each tier is off unless its `config.PROJECT_DISCOVERY_*` switch
is on, and the caller (`project_discovery.py`) only ever passes it the
project's own metadata terms or URLs the model/search suggested - never
document text, articles or evidence.

All HTTP goes through `_get()`/`_head()` so tests can stub one seam and no
test ever reaches the network. URLs that come from a model or a search
result are SSRF-checked on every redirect hop (`_safe()`), the same guard the
collector uses; the fixed hosts here (search engines, GDELT, fxtwitter) are
constants.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse, urlunparse

import requests

import config
from ssrf_guard import is_url_safe

logger = logging.getLogger(__name__)

DUCKDUCKGO_URL = "https://html.duckduckgo.com/html/"
BING_URL = "https://www.bing.com/search"
GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
FXTWITTER_URL = "https://api.fxtwitter.com/{handle}"

MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 512 * 1024
_X_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")


# --------------------------------------------------------------------------- #
# HTTP seam
# --------------------------------------------------------------------------- #

def _headers() -> dict:
    return {"User-Agent": config.PROJECT_DISCOVERY_USER_AGENT or "StrataUnifiedDiscovery/1.0", "Accept": "*/*"}


def _get(url: str, *, params: dict | None = None, timeout: float | None = None, stream: bool = False,
         allow_redirects: bool = True):
    return requests.get(
        url, params=params, headers=_headers(), allow_redirects=allow_redirects,
        timeout=timeout or config.PROJECT_DISCOVERY_HTTP_TIMEOUT_SECONDS, stream=stream,
    )


def _head(url: str, *, timeout: float | None = None):
    return requests.head(
        url, headers=_headers(), allow_redirects=False,
        timeout=timeout or config.PROJECT_DISCOVERY_HTTP_TIMEOUT_SECONDS,
    )


def _safe(url: str) -> bool:
    if config.COLLECTION_ALLOW_PRIVATE_HOSTS:
        return urlparse(url or "").scheme in {"http", "https"}
    return is_url_safe(url)


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #

def normalize_url(url: str) -> str:
    """http(s) URL with tracking parameters dropped and the host lower-cased;
    "" for anything else. A bare domain ("example.com") becomes https."""
    url = unescape((url or "").strip())
    if not url:
        return ""
    parsed = urlparse(url)
    if not parsed.scheme and not parsed.netloc and "." in parsed.path.split("/", 1)[0]:
        url = f"https://{url}"
        parsed = urlparse(url)
    if "duckduckgo.com" in (parsed.netloc or "").lower() and parsed.path.startswith("/l/"):
        candidate = (parse_qs(parsed.query).get("uddg") or [""])[0]
        if candidate:
            parsed = urlparse(unquote(candidate))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    query = parse_qs(parsed.query, keep_blank_values=True)
    kept = {
        key: value for key, value in query.items()
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid", "ref", "ref_src"}
    }
    normalized_query = "&".join(
        f"{quote_plus(key)}={quote_plus(value[0])}" if value else quote_plus(key)
        for key, value in kept.items()
    )
    normalized = urlunparse(
        (parsed.scheme, parsed.netloc.lower(), parsed.path or "", parsed.params or "", normalized_query, parsed.fragment or "")
    )
    return normalized.rstrip("/")


_SEARCH_ENGINE_HOSTS = ("duckduckgo.com", "bing.com", "google.com", "news.google.com", "search.yahoo.com")


def is_search_engine_url(url: str) -> bool:
    host = (urlparse(url or "").netloc or "").lower()
    return any(host == engine or host.endswith(f".{engine}") for engine in _SEARCH_ENGINE_HOSTS)


def looks_like_feed_url(url: str, content_type: str = "") -> bool:
    path = (urlparse(url or "").path or "").lower().rstrip("/")
    content_type = (content_type or "").lower()
    return (
        path.endswith((".rss", ".xml", ".atom", "/feed", "/rss"))
        or "rss" in content_type
        or "atom" in content_type
        or ("xml" in content_type and "html" not in content_type)
    )


# --------------------------------------------------------------------------- #
# Web search (DuckDuckGo / Bing HTML)
# --------------------------------------------------------------------------- #

class _ResultParser(HTMLParser):
    """A tiny CSS-free scraper for search result pages: a result opens at an
    element carrying `result_class`; inside it the first link carrying
    `link_class` (or inside an <h2>, for Bing) is the hit and text inside an
    element carrying `snippet_class` (or any <p>, for Bing) is the snippet."""

    def __init__(self, *, result_tag, result_class, link_class=None, snippet_class=None):
        super().__init__(convert_charrefs=True)
        self.result_tag, self.result_class = result_tag, result_class
        self.link_class, self.snippet_class = link_class, snippet_class
        self.results: list[dict] = []
        self._depth = 0  # nesting depth inside the current result element
        self._current: dict | None = None
        self._in_link = self._in_snippet = self._in_h2 = False

    @staticmethod
    def _classes(attrs) -> set[str]:
        return set((dict(attrs).get("class") or "").split())

    def handle_starttag(self, tag, attrs):
        classes = self._classes(attrs)
        if self._current is None:
            if tag == self.result_tag and self.result_class in classes:
                self._current = {"url": "", "title": "", "snippet": ""}
                self._depth = 1
            return
        if tag == self.result_tag:
            self._depth += 1
        if tag == "h2":
            self._in_h2 = True
        if tag == "a" and not self._current["url"]:
            wanted = (self.link_class in classes) if self.link_class else self._in_h2
            if wanted:
                self._current["url"] = dict(attrs).get("href") or ""
                self._in_link = True
        if not self._in_snippet and (
            (self.snippet_class and self.snippet_class in classes) or (not self.snippet_class and tag == "p")
        ):
            self._in_snippet = tag

    def handle_endtag(self, tag):
        if self._current is None:
            return
        if tag == "a":
            self._in_link = False
        if tag == "h2":
            self._in_h2 = False
        if self._in_snippet and tag == self._in_snippet:
            self._in_snippet = False
        if tag == self.result_tag:
            self._depth -= 1
            if self._depth <= 0:
                self.results.append(self._current)
                self._current = None
                self._in_link = self._in_snippet = self._in_h2 = False

    def handle_data(self, data):
        if self._current is None:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._in_link:
            self._current["title"] = f"{self._current['title']} {text}".strip()
        elif self._in_snippet:
            self._current["snippet"] = f"{self._current['snippet']} {text}".strip()


def _entries(parsed: list[dict], engine: str, query: str, limit: int) -> list[dict]:
    out = []
    for item in parsed:
        url = normalize_url(item.get("url") or "")
        if not url:
            continue
        out.append({"url": url, "title": item.get("title") or "", "snippet": item.get("snippet") or "",
                    "source": engine, "query": query})
        if len(out) >= limit:
            break
    return out


def parse_duckduckgo(html: str, query: str = "", limit: int = 5) -> list[dict]:
    parser = _ResultParser(result_tag="div", result_class="result", link_class="result__a", snippet_class="result__snippet")
    parser.feed(html or "")
    return _entries(parser.results, "duckduckgo", query, limit)


def parse_bing(html: str, query: str = "", limit: int = 5) -> list[dict]:
    parser = _ResultParser(result_tag="li", result_class="b_algo")
    parser.feed(html or "")
    return _entries(parser.results, "bing", query, limit)


def fetch_search_page(engine: str, query: str) -> str:
    """The raw result page for one query; "" on any failure."""
    url = DUCKDUCKGO_URL if engine == "duckduckgo" else BING_URL
    try:
        resp = _get(url, params={"q": query})
        resp.raise_for_status()
        return resp.text or ""
    except Exception as exc:
        logger.warning("project discovery: %s search failed (%s)", engine, type(exc).__name__)
        return ""


_PARSERS = {"duckduckgo": parse_duckduckgo, "bing": parse_bing}


def search_web(query: str, limit: int = 5) -> list[dict]:
    """The configured engines in order; the first that returns anything wins
    (one engine's results are enough to ground a prompt). [] when web search
    is off or every engine failed."""
    for engine in config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        parser = _PARSERS.get(engine)
        if not parser:
            continue
        results = parser(fetch_search_page(engine, query), query, limit)
        if results:
            return results
    return []


def search_web_many(queries: list[str], limit: int = 5, max_workers: int = 4) -> list[dict]:
    queries = [q for q in queries if q]
    if not queries or not config.PROJECT_DISCOVERY_SEARCH_ENGINES:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(queries)))) as pool:
        batches = list(pool.map(lambda q: search_web(q, limit=limit), queries))
    seen, results = set(), []
    for batch in batches:
        for item in batch:
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            results.append(item)
    return results


# --------------------------------------------------------------------------- #
# Suggested-URL validation and feed lookup
# --------------------------------------------------------------------------- #

class UnsafeRedirect(Exception):
    """A URL, or a redirect it led to, points at a host we must not fetch."""


def _follow(url: str, method: str = "head"):
    """(final_url, response) following redirects by hand so every hop is
    SSRF-checked; (url, None) when the request fails or redirects too often.
    Raises UnsafeRedirect when any hop is unsafe."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not _safe(current):
            raise UnsafeRedirect(current)
        try:
            resp = _head(current) if method == "head" else _get(current, stream=True, allow_redirects=False)
        except Exception:
            return current, None
        if resp.status_code in {301, 302, 303, 307, 308} and resp.headers.get("Location"):
            if method != "head":
                resp.close()
            current = urljoin(current, resp.headers["Location"])
            continue
        return current, resp
    return current, None


def lightweight_fetch(url: str) -> dict | None:
    """{url, content_type, status_code} for a reachable URL, else None.
    HEAD first; a server that refuses HEAD gets one streamed GET."""
    if not url:
        return None
    try:
        final, resp = _follow(url, "head")
        if resp is not None and resp.status_code not in {401, 403, 405} and resp.status_code < 400:
            return {"url": final, "content_type": (resp.headers.get("Content-Type") or "").lower(),
                    "status_code": resp.status_code}
        final, resp = _follow(url, "get")
    except UnsafeRedirect:
        return None
    if resp is None:
        return None
    try:
        if resp.status_code >= 400:
            return None
        return {"url": final, "content_type": (resp.headers.get("Content-Type") or "").lower(),
                "status_code": resp.status_code}
    finally:
        resp.close()


class _FeedLinkParser(HTMLParser):
    FEED_TYPES = {"application/rss+xml", "application/atom+xml", "application/feed+json", "application/xml", "text/xml"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        values = dict(attrs)
        rel = (values.get("rel") or "").lower().split()
        if "alternate" in rel and (values.get("type") or "").lower() in self.FEED_TYPES and values.get("href"):
            self.hrefs.append(values["href"])


def fetch_page_html(url: str) -> str:
    """A page's HTML, capped at MAX_PAGE_BYTES; "" when unsafe/unreachable."""
    try:
        _final, resp = _follow(url, "get")
    except UnsafeRedirect:
        return ""
    if resp is None:
        return ""
    try:
        if resp.status_code >= 400:
            return ""
        chunks, size = [], 0
        for chunk in resp.iter_content(chunk_size=16384):
            chunks.append(chunk)
            size += len(chunk)
            if size >= MAX_PAGE_BYTES:
                break
        return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
    except Exception:
        return ""
    finally:
        resp.close()


def discover_feed_urls(page_url: str) -> list[str]:
    """Feeds a page advertises with <link rel="alternate" type="...rss+xml">."""
    html = fetch_page_html(page_url)
    if not html:
        return []
    parser = _FeedLinkParser()
    try:
        parser.feed(html)
    except Exception:
        return []
    out = []
    for href in parser.hrefs:
        url = normalize_url(urljoin(page_url, href))
        if url and url not in out:
            out.append(url)
    return out


# --------------------------------------------------------------------------- #
# GDELT top publishers (strata-scraper's gdelt_top_domains)
# --------------------------------------------------------------------------- #

def _quote(term: str) -> str:
    term = str(term or "").replace('"', "").strip()
    return f'"{term}"' if " " in term else term


def _or_block(parts: list[str]) -> str:
    parts = [p for p in parts if p]
    return "(" + " OR ".join(parts) + ")" if len(parts) > 1 else (parts[0] if parts else "")


def gdelt_query(terms: list[str], languages: list[str] | None = None) -> str:
    term_block = _or_block([_quote(t) for t in terms if str(t or "").strip()])
    if not term_block:
        return ""
    lang_block = _or_block([f"sourcelang:{lang}" for lang in languages or [] if re.fullmatch(r"[a-z]+", lang)])
    return " ".join(p for p in (term_block, lang_block) if p)


def gdelt_top_domains(terms: list[str], limit: int = 10) -> list[tuple[str, int]]:
    """Publishers covering any of `terms`, busiest first. [] when the tier is
    off or the request fails."""
    if not config.PROJECT_DISCOVERY_GDELT_ENABLED:
        return []
    query = gdelt_query(terms, config.PROJECT_DISCOVERY_GDELT_LANGUAGES)
    if not query:
        return []
    try:
        resp = _get(GDELT_DOC_URL, params={"query": query, "mode": "artlist", "format": "json",
                                           "maxrecords": 250, "sort": "hybridrel"})
        resp.raise_for_status()
        articles = (resp.json() or {}).get("articles") or []
    except Exception as exc:
        logger.warning("project discovery: GDELT request failed (%s)", type(exc).__name__)
        return []
    counts = Counter(
        str(item.get("domain") or "").strip().lower() for item in articles if str(item.get("domain") or "").strip()
    )
    return counts.most_common(limit)


# --------------------------------------------------------------------------- #
# X handle existence (fxtwitter)
# --------------------------------------------------------------------------- #

def _name_tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[^\W_]+", (text or "").lower()) if len(tok) >= 3}


def verify_x_handle(handle: str, names: list[str]) -> dict:
    """{"state": "ok"|"missing"|"unknown", "name_match": bool}. `missing` is a
    definite "no such account"; `unknown` says nothing about the account."""
    handle = str(handle or "").lstrip("@")
    if not _X_HANDLE.match(handle):
        return {"state": "missing", "name_match": False}
    if not config.PROJECT_DISCOVERY_VERIFY_X_HANDLES:
        return {"state": "unknown", "name_match": False}
    try:
        resp = _get(FXTWITTER_URL.format(handle=handle), timeout=12)
    except Exception:
        return {"state": "unknown", "name_match": False}
    if resp.status_code == 404:
        return {"state": "missing", "name_match": False}
    if not resp.ok:
        return {"state": "unknown", "name_match": False}
    try:
        user = (resp.json() or {}).get("user") or {}
    except ValueError:
        return {"state": "unknown", "name_match": False}
    if not user:
        return {"state": "missing", "name_match": False}
    wanted = set().union(*(_name_tokens(n) for n in names)) if names else set()
    compact = {re.sub(r"\W", "", n.lower()) for n in names if n}
    seen = _name_tokens(f"{user.get('screen_name') or handle} {user.get('name') or ''}")
    match = bool(wanted & seen) or handle.lower() in compact
    return {"state": "ok", "name_match": match}
