"""Fetch and verify the pages behind a selected event.

Our own HTTP fetch plus trafilatura comes first; DeepSeek's Fetch API is the
opt-in fallback (NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK + DEEPSEEK_API_KEY)
for a page that blocks us or renders client-side. A page is only accepted if
it is a specific article (not a homepage), has real text, and is provably
from the target day - by its own publish date, or failing that the search
result's timestamp. Every URL (and the URL a redirect lands on) passes the
SSRF guard first.

trafilatura and googlenewsdecoder are imported lazily: the backend image
without the collector extras can still import this package (the API reads
history and settings through it), and only a worker that actually fetches
needs them.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timezone
from urllib.parse import urljoin, urlparse, urlunparse

import requests

import config
from content_guard import is_blocked_article, is_consent_title
from services.news_collector.models import Candidate, Event, FetchedPage
from services.news_collector.retrieval import USER_AGENT
from services.news_collector.window import DayWindow
from ssrf_guard import is_url_safe

logger = logging.getLogger(__name__)

MIN_TEXT_CHARS = 250
MAX_ATTEMPTS_PER_EVENT = 4
PAGES_PER_EVENT = 2


def _is_google_news(url: str) -> bool:
    return urlparse(url or "").netloc.lower().removeprefix("www.") == "news.google.com"


def decoded_url(result) -> str | None:
    """The publisher URL from a gnewsdecoder result, or None if it failed.
    Older releases report success as `status`, 0.2.x as `success`."""
    if not isinstance(result, dict):
        return None
    if not (result.get("success") or result.get("status")):
        return None
    url = result.get("decoded_url")
    return url if isinstance(url, str) and url.strip() else None


def resolve_url(url: str) -> str | None:
    if not _is_google_news(url):
        return url
    try:
        from googlenewsdecoder import gnewsdecoder

        result = gnewsdecoder(url, interval=1)
    except Exception as exc:
        logger.debug("news collector: Google News decode failed for %s: %s", url, exc)
        return None
    return decoded_url(result)


def canonical_url(url: str) -> str:
    """Drop the fragment and tracking parameters; keep everything else."""
    parsed = urlparse(url)
    query = "&".join(
        part for part in (parsed.query or "").split("&")
        if part and not part.lower().startswith(("utm_", "fbclid=", "gclid="))
    )
    return urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path, parsed.params, query, ""))


def _is_specific_page(url: str) -> bool:
    parsed = urlparse(url)
    return bool(parsed.netloc) and ((parsed.path or "/").strip("/") != "" or bool(parsed.query))


def _page_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _extract(html: str, url: str):
    import trafilatura

    extracted = trafilatura.extract(
        html, url=url, output_format="json", with_metadata=True, include_comments=False
    )
    if not extracted:
        return None
    return json.loads(extracted)


def _deepseek_fetch(url: str):
    resp = requests.post(
        config.NEWS_COLLECTOR_DEEPSEEK_FETCH_URL,
        headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}", "Content-Type": "application/json"},
        json={"url": url},
        timeout=40,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    return {"title": data.get("title") or "", "text": data.get("content") or "", "date": None}


MAX_REDIRECTS = 5


def _get_checked(url: str):
    """(response, final url), following redirects by hand so every hop is
    checked with is_url_safe() *before* it is requested - letting requests
    follow them and checking only the final URL would already have sent a
    request to an internal address a public page redirected to. (None, url)
    when a hop is refused."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not is_url_safe(current):
            return None, current
        resp = requests.get(current, headers={"User-Agent": USER_AGENT}, timeout=20, allow_redirects=False)
        location = resp.headers.get("Location") if resp.status_code in (301, 302, 303, 307, 308) else None
        if not location:
            return resp, current
        resp.close()
        current = urljoin(current, location)
    return None, current


def fetch_candidate(candidate: Candidate, window: DayWindow) -> FetchedPage | None:
    url = resolve_url(candidate.url)
    if not url or not url.startswith(("http://", "https://")) or not is_url_safe(url):
        return None

    doc, final_url = None, url
    try:
        resp, final_url = _get_checked(url)
        if resp is None:
            return None
        if resp.ok and resp.text:
            doc = _extract(resp.text, final_url)
    except Exception as exc:
        logger.debug("news collector: fetch failed for %s: %s", url, exc)

    if (not doc or len((doc.get("text") or "").strip()) < MIN_TEXT_CHARS) and (
        config.NEWS_COLLECTOR_DEEPSEEK_FETCH_FALLBACK and config.DEEPSEEK_API_KEY
    ):
        try:
            doc = _deepseek_fetch(url)
            final_url = url
        except Exception as exc:
            logger.debug("news collector: DeepSeek fetch fallback failed for %s: %s", url, exc)

    if not doc:
        return None
    text = (doc.get("text") or "").strip()
    title = (doc.get("title") or candidate.title or "").strip()
    final_url = canonical_url(final_url)
    if len(text) < MIN_TEXT_CHARS or is_consent_title(title) or is_blocked_article(final_url, title):
        return None
    if not _is_specific_page(final_url):
        return None

    # Date check: the page's own date wins; the search timestamp is the
    # fallback. A page that can prove neither is not used.
    page_day = _page_date(doc.get("date"))
    candidate_in_day = window.contains(candidate.published_at)
    if page_day is not None:
        if not window.contains_date(page_day):
            return None
        if candidate_in_day and candidate.date_precision == "exact":
            published_at, precision = candidate.published_at, "exact"
        else:
            published_at = datetime.combine(page_day, time(12, 0), tzinfo=window.tz).astimezone(timezone.utc)
            precision = "day"
    elif candidate_in_day:
        published_at, precision = candidate.published_at, candidate.date_precision
    else:
        return None

    return FetchedPage(
        url=final_url,
        title=title,
        text=text,
        published_at=published_at,
        publisher=candidate.publisher or urlparse(final_url).netloc,
        origin=candidate.origin,
        date_precision=precision,
    )


def fetch_event(event: Event, candidates_by_id: dict[int, Candidate], window: DayWindow) -> list[FetchedPage]:
    """Up to PAGES_PER_EVENT verified pages from different sites, best first."""
    pages: list[FetchedPage] = []
    hosts: set[str] = set()
    for candidate_id in event.candidate_ids[:MAX_ATTEMPTS_PER_EVENT]:
        candidate = candidates_by_id.get(candidate_id)
        if candidate is None:
            continue
        page = fetch_candidate(candidate, window)
        if page is None:
            continue
        host = urlparse(page.url).netloc.removeprefix("www.")
        if host in hosts:
            continue
        hosts.add(host)
        pages.append(page)
        if len(pages) >= PAGES_PER_EVENT:
            break
    return pages
