"""The RSS collection spider - the narrow path ported from strata-scraper's
scraper/spiders/source_rss.py (parse_source -> parse_feed -> parse_article,
with parse_homepage's feed discovery for a homepage URL).

Only `rss` and `web` sources are collected here. keyword/hashtag/username/
social sources (Google News, GDELT, Apify, Reddit, Telegram, fxtwitter) are
phase 04 and are reported as `skipped` on the run rather than silently
ignored.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from urllib.parse import urlparse

import scrapy
import trafilatura

import config
from content_guard import is_blocked_domain, is_consent_title

SUPPORTED_TYPES = {"rss", "web"}
BLOCKED_STATUS_CODES = {401, 403, 429, 451, 503}


def _first(node, *paths):
    for path in paths:
        value = node.xpath(path).get()
        if value and value.strip():
            return value.strip()
    return None


class RssSpider(scrapy.Spider):
    name = "collect_rss"
    custom_settings = {"HTTPERROR_ALLOW_ALL": True}

    def __init__(self, run_id: str, project_id: int, sources: list[dict], *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.run_id = run_id
        self.project_id = int(project_id)
        self.sources = sources
        self.seen_urls: set[str] = set()
        self.items_by_source: Counter = Counter()
        self.stats_by_source: dict[str, Counter] = defaultdict(Counter)
        self.status_by_source: dict[str, dict] = {}
        self.cancelled = False

    # --- bookkeeping ----------------------------------------------------
    def _note(self, key, **fields):
        self.status_by_source.setdefault(key, {}).update({k: v for k, v in fields.items() if v is not None})

    async def start(self):
        for request in self.start_requests():
            yield request

    def start_requests(self):
        for source in self.sources:
            key = source["source_key"]
            if (source.get("source_type") or "rss") not in SUPPORTED_TYPES:
                self._note(key, status="skipped", fetch_note="Source type not collected by the RSS path yet.")
                continue
            yield scrapy.Request(
                source["url"],
                callback=self.parse_source,
                errback=self.on_error,
                meta={"source": source, "dont_redirect": False},
                dont_filter=True,
            )

    def on_error(self, failure):
        source = failure.request.meta.get("source") or {}
        key = source.get("source_key")
        if key and failure.request.url == source.get("url"):
            self._note(key, status="failed", error=str(failure.value)[:500])

    # --- parsing --------------------------------------------------------
    def parse_source(self, response):
        source = response.meta["source"]
        key = source["source_key"]
        self._note(key, http_status=response.status)
        if response.status in BLOCKED_STATUS_CODES:
            self._note(key, status="failed", network_blocked=True,
                       fetch_note=f"HTTP {response.status}: the source refused this server.")
            return
        if response.status >= 400:
            self._note(key, status="failed", fetch_note=f"HTTP {response.status}")
            return
        content_type = (response.headers.get(b"Content-Type") or b"").decode("utf-8", "ignore").lower()
        feed_like = (
            "xml" in content_type
            or response.xpath("local-name(/*)").get() in {"rss", "feed", "RDF"}
            or bool(response.xpath("//item").get())
        )
        if feed_like:
            yield from self.parse_feed(response)
            return
        if source.get("source_type") == "rss":
            from trafilatura.feeds import find_feed_urls

            try:
                feeds = find_feed_urls(response.url)
            except Exception:
                feeds = []
            for feed_url in feeds[:3]:
                yield response.follow(feed_url, callback=self.parse_feed, errback=self.on_error,
                                      meta={"source": source})
            if feeds:
                return
        # A web page: extract it as one article.
        yield from self._article(response, source, {})

    def parse_feed(self, response):
        source = response.meta["source"]
        key = source["source_key"]
        response.selector.remove_namespaces()
        entries = response.xpath("//item") + response.xpath("//entry")
        for entry in entries:
            if self.items_by_source[key] >= config.COLLECTION_MAX_ITEMS_PER_SOURCE:
                break
            link = _first(entry, "link/text()", "link[@rel='alternate']/@href", "link/@href", "guid/text()")
            if not link:
                continue
            feed_item = {
                "title": _first(entry, "title/text()"),
                "summary": _first(entry, "description/text()", "summary/text()"),
                "published": _first(entry, "pubDate/text()", "published/text()", "updated/text()", "date/text()"),
                "author": _first(entry, "author/name/text()", "creator/text()", "author/text()"),
                "guid": _first(entry, "guid/text()", "id/text()"),
                "feed_url": response.url,
            }
            self.items_by_source[key] += 1
            yield response.follow(link, callback=self.parse_article, errback=self.on_item_error,
                                  meta={"source": source, "feed_item": feed_item})

    def on_item_error(self, failure):
        source = failure.request.meta.get("source") or {}
        if source.get("source_key"):
            self.stats_by_source[source["source_key"]]["item_errors"] += 1

    def parse_article(self, response):
        yield from self._article(response, response.meta["source"], response.meta.get("feed_item") or {})

    def _article(self, response, source, feed_item):
        key = source["source_key"]
        if response.status >= 400:
            self.stats_by_source[key]["item_errors"] += 1
            return
        if is_blocked_domain(response.url):
            self.stats_by_source[key]["content_filtered"] += 1
            return
        url = response.url
        if url in self.seen_urls:
            self.stats_by_source[key]["duplicate"] += 1
            return
        self.seen_urls.add(url)
        extracted = trafilatura.extract(response.text, url=url, output_format="json",
                                        with_metadata=True, include_comments=False)
        doc = json.loads(extracted) if extracted else {}
        text = (doc.get("text") or "").strip()
        title = doc.get("title") or feed_item.get("title") or ""
        if is_consent_title(title) or len(text) < config.COLLECTION_MIN_TEXT_CHARS:
            self.stats_by_source[key]["content_filtered"] += 1
            return
        yield {
            "_source": source,
            "url": url,
            "title": title,
            "text": text,
            "summary": feed_item.get("summary") or "",
            "author": doc.get("author") or feed_item.get("author"),
            # The feed's own date is the publisher's claim, kept as written;
            # the page's extracted date is the fallback.
            "published": feed_item.get("published") or doc.get("date"),
            "publisher": doc.get("sitename") or urlparse(url).netloc,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "origin_metadata": {
                key_: value for key_, value in {
                    "feed_url": feed_item.get("feed_url"),
                    "guid": feed_item.get("guid"),
                    "feed_title": feed_item.get("title"),
                    "page_date": doc.get("date"),
                    "language": doc.get("language"),
                    "http_status": response.status,
                }.items() if value not in (None, "")
            },
        }
