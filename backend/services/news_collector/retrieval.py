"""Search backends the news collector's own code calls.

Each backend turns one query into raw result dicts; `retrieve_for_topic`
merges them into numbered Candidates for one topic, drops anything dated
outside the target day, and dedupes. Nothing here involves an LLM.

Backends:
- Google News RSS search (free, supports after:/before:, per-language edition;
  NEWS_COLLECTOR_GOOGLE_NEWS, on by default once the collector itself is on)
- GDELT DOC API (free, absolute UTC window, heavily rate limited;
  NEWS_COLLECTOR_GDELT, off by default)
- DeepSeek Search API (paid per request, dated and authority-ranked results;
  NEWS_COLLECTOR_DEEPSEEK_SEARCH + DEEPSEEK_API_KEY, off by default)

A query is built only from a News Collector topic's own label/seed queries
and the planner's additions to them - never from uploaded text.
"""

from __future__ import annotations

import logging
import re
import threading
import time as time_module
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urlparse

import requests

import config
from services.news_collector.gdelt import gdelt_search
from services.news_collector.models import Candidate
from services.news_collector.topics import Topic
from services.news_collector.window import DayWindow
from trusted_sources import is_trusted_domain

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Google News editions per news collector query language.
_GOOGLE_NEWS_EDITIONS = {
    "ar": {"hl": "ar", "gl": "LB", "ceid": "LB:ar"},
    "en": {"hl": "en-US", "gl": "US", "ceid": "US:en"},
}


@dataclass
class SearchStats:
    calls: int = 0
    errors: list[str] = field(default_factory=list)


def _parse_datetime(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            # GDELT's seendate: 20261129T101500Z
            try:
                parsed = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


_BEIJING_OFFSET = timedelta(hours=8)


def provider_date(value, window: DayWindow) -> tuple[datetime | None, str]:
    """Normalize a DeepSeek search/web-tool date for the window check.

    DeepSeek reports dates at day precision as midnight Beijing time
    (observed live: an article whose URL says 2026/11/30 comes back as
    2026-11-29T16:00:00Z). Read naively, that is 18:00 the previous day in
    Beirut and the result would be dropped as off-day. A timestamp at exactly
    16:00:00 UTC is therefore treated as a calendar day and placed at noon of
    that day in the news collector's timezone; anything else is a real time.
    """
    parsed = value if isinstance(value, datetime) else _parse_datetime(value)
    if parsed is None:
        return None, "unknown"
    utc = parsed.astimezone(timezone.utc)
    if (utc.hour, utc.minute, utc.second, utc.microsecond) == (16, 0, 0, 0):
        day = (utc + _BEIJING_OFFSET).date()
        return datetime.combine(day, time(12, 0), tzinfo=window.tz).astimezone(timezone.utc), "day"
    return utc, "exact"


def provider_day_date(value, window: DayWindow) -> datetime | None:
    return provider_date(value, window)[0]


# Google News RSS answers bursts with 429s (observed live once the indicator
# and news tracks searched in parallel), so requests are spaced out and a 429
# gets one delayed retry.
GOOGLE_NEWS_MIN_INTERVAL_SECONDS = 1.0
GOOGLE_NEWS_RETRY_DELAY_SECONDS = 5.0
_google_news_lock = threading.Lock()
_google_news_last = 0.0


def _google_news_throttle():
    global _google_news_last
    with _google_news_lock:
        wait = GOOGLE_NEWS_MIN_INTERVAL_SECONDS - (time_module.monotonic() - _google_news_last)
        if wait > 0:
            time_module.sleep(wait)
        _google_news_last = time_module.monotonic()


def google_news_search(query: str, lang: str, window: DayWindow, *, limit: int = 30) -> list[dict]:
    edition = _GOOGLE_NEWS_EDITIONS.get(lang) or _GOOGLE_NEWS_EDITIONS["en"]
    q = f"{query} after:{window.search_after()} before:{window.search_before()}"
    url = (
        f"https://news.google.com/rss/search?q={quote_plus(q)}"
        f"&hl={edition['hl']}&gl={edition['gl']}&ceid={quote_plus(edition['ceid'])}"
    )
    _google_news_throttle()
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20)
    if resp.status_code == 429:
        time_module.sleep(GOOGLE_NEWS_RETRY_DELAY_SECONDS)
        _google_news_throttle()
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=20)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    results = []
    for item in root.iter("item"):
        if len(results) >= limit:
            break
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        source = item.find("source")
        publisher = (source.text or "").strip() if source is not None else ""
        # Google appends " - Publisher" to every headline.
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -len(publisher) - 3].strip()
        if not (title and link):
            continue
        results.append(
            {
                "url": link,
                "title": title,
                "publisher": publisher,
                "published_at": _parse_datetime(item.findtext("pubDate")),
                "snippet": "",
            }
        )
    return results


def gdelt_window_search(query, lang: str, window: DayWindow, *, limit: int = 40) -> list[dict]:
    """`query` may be a list of terms (OR-ed). No language filter: GDELT
    matches English terms against its translations of non-English coverage,
    so filtering by publisher language would throw that coverage away."""
    rows = gdelt_search(query, max_records=limit, start=window.start_utc, end=window.end_utc)
    return [
        {
            "url": row.get("url") or "",
            "title": row.get("title") or "",
            "publisher": row.get("domain") or "",
            "published_at": _parse_datetime(row.get("seendate")),
            "snippet": "",
        }
        for row in rows
    ]


def deepseek_search(query: str, lang: str, window: DayWindow, *, limit: int = 20) -> list[dict]:
    """DeepSeek's standalone Search API (https://api-docs.deepseek.com/guides/search).

    Dates and language are query operators (after:/before:/lang:); results
    carry their own RFC 3339 `date` and an `authority` score 0-4.
    """
    q = f"{query} after:{window.search_after()} before:{window.search_before()} lang:{lang}"
    resp = requests.post(
        config.NEWS_COLLECTOR_DEEPSEEK_SEARCH_URL,
        headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}", "Content-Type": "application/json"},
        json={"query": q[:128], "count": max(1, min(limit, 50))},
        timeout=30,
    )
    resp.raise_for_status()
    results = []
    for row in (resp.json() or {}).get("results") or []:
        url = (row.get("url") or "").strip()
        if not url:
            continue
        try:
            authority = int(row.get("authority"))
        except (TypeError, ValueError):
            authority = None
        published_at, precision = provider_date(row.get("date"), window)
        results.append(
            {
                "url": url,
                "title": (row.get("title") or "").strip(),
                "publisher": (row.get("site_name") or urlparse(url).netloc or "").strip(),
                "published_at": published_at,
                "date_precision": precision,
                "snippet": (row.get("summary") or row.get("snippet") or "").strip(),
                "authority": authority if authority is not None and authority >= 0 else None,
            }
        )
    return results


def _enabled_backends() -> list[tuple[str, callable]]:
    backends = []
    if config.NEWS_COLLECTOR_GOOGLE_NEWS:
        backends.append(("google_news", google_news_search))
    if config.NEWS_COLLECTOR_DEEPSEEK_SEARCH and config.DEEPSEEK_API_KEY:
        backends.append(("deepseek_search", deepseek_search))
    return backends


_TITLE_KEY_RE = re.compile(r"\W+", re.UNICODE)


def _title_key(title: str) -> str:
    return _TITLE_KEY_RE.sub(" ", (title or "").casefold()).strip()


class CandidatePool:
    """Numbers candidates across topics so an id names exactly one result."""

    def __init__(self):
        self._next_id = 1
        self.by_id: dict[int, Candidate] = {}

    def add(self, topic: str, origin: str, row: dict, query: str = "") -> Candidate:
        candidate = Candidate(
            id=self._next_id,
            url=row["url"],
            title=row.get("title") or "",
            topic=topic,
            origin=origin,
            snippet=row.get("snippet") or "",
            publisher=row.get("publisher") or "",
            published_at=row.get("published_at"),
            query=query,
            authority=row.get("authority"),
            date_precision=row.get("date_precision") or "exact",
        )
        self.by_id[candidate.id] = candidate
        self._next_id += 1
        return candidate


def _priority(candidate: Candidate, window: DayWindow):
    """Sort key: dated in-window first, then authority, then trusted domains."""
    return (
        0 if window.contains(candidate.published_at) else 1,
        -(candidate.authority or 0),
        0 if is_trusted_domain(candidate.url) else 1,
    )


def merge_results(
    pool: CandidatePool,
    topic: Topic,
    window: DayWindow,
    batches: list[tuple[str, str, list[dict]]],
    *,
    limit: int,
) -> list[Candidate]:
    """Turn (origin, query, rows) batches into this topic's candidate list.

    A result dated outside the day is dropped here; an undated one is kept
    and has to prove its date when it is fetched.
    """
    seen_urls, seen_titles = set(), set()
    kept: list[Candidate] = []
    for origin, query, rows in batches:
        for row in rows:
            url = (row.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            published = row.get("published_at")
            if published is not None and not window.contains(published):
                continue
            title_key = _title_key(row.get("title") or "")
            if url in seen_urls or (title_key and title_key in seen_titles):
                continue
            seen_urls.add(url)
            if title_key:
                seen_titles.add(title_key)
            kept.append(pool.add(topic.key, origin, row, query))
    kept.sort(key=lambda c: _priority(c, window))
    return kept[:limit]


def retrieve_for_topic(
    pool: CandidatePool,
    topic: Topic,
    queries: dict[str, list[str]],
    window: DayWindow,
    stats: SearchStats,
    *,
    limit: int | None = None,
    extra_batches: list[tuple[str, str, list[dict]]] | None = None,
) -> list[Candidate]:
    """Run every enabled backend for every (language, query) of one topic."""
    limit = limit or config.NEWS_COLLECTOR_CANDIDATES_PER_TOPIC
    jobs = [
        (origin, backend, lang, query)
        for origin, backend in _enabled_backends()
        for lang, terms in queries.items()
        for query in terms
    ]

    def run(job):
        origin, backend, lang, query = job
        try:
            return origin, query, backend(query, lang, window)
        except Exception as exc:
            return origin, query, exc

    batches: list[tuple[str, str, list[dict]]] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(jobs)))) as executor:
        for origin, query, result in executor.map(run, jobs):
            stats.calls += 1
            if isinstance(result, Exception):
                stats.errors.append(f"{origin}: {result}")
                logger.info("news collector: %s search failed for %r: %s", origin, query, result)
                continue
            batches.append((origin, query, result))

    # GDELT allows one request every few seconds, so it gets a single OR
    # query per topic rather than one per term.
    if config.NEWS_COLLECTOR_GDELT:
        english = queries.get("en") or []
        if english:
            try:
                stats.calls += 1
                batches.append(("gdelt", " OR ".join(english[:4]), gdelt_window_search(english[:4], "en", window)))
            except Exception as exc:
                stats.errors.append(f"gdelt: {exc}")

    batches.extend(extra_batches or [])
    return merge_results(pool, topic, window, batches, limit=limit)
