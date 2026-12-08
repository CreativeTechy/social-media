"""The collection spider: every strata-scraper source type.

Ported from strata-scraper's scraper/spiders/source_rss.py (phase 03 took its
RSS path; phase 04 the rest). One source = one entry point in `start()`,
dispatched on its type (services/collection/source_types.py):

* rss / web - the source URL; a feed's items are followed, a homepage
  without a feed exposes its feed `<link>`s or its same-domain links, every
  page goes through trafilatura;
* keyword - Google News RSS search (COLLECTION_GOOGLE_NEWS_ENABLED; item
  links decoded to the publisher URL), GDELT (COLLECTION_GDELT_ENABLED) and
  Apify tweet search (APIFY_API_TOKEN);
* hashtag - Apify tweet search, and/or the x.com hashtag page
  (COLLECTION_X_ENABLED);
* username - the x.com profile page and its status links, hydrated through
  fxtwitter (COLLECTION_X_ENABLED);
* tweet - one post through fxtwitter (COLLECTION_X_ENABLED);
* reddit - Apify, else the OAuth API (REDDIT_OAUTH_CLIENT_ID/SECRET), else
  the public `.json` endpoints (COLLECTION_REDDIT_PUBLIC_ENABLED), with each
  post's comment tree;
* telegram - `t.me/s/<channel>` previews and each message's discussion
  widget (COLLECTION_TELEGRAM_ENABLED);
* facebook / instagram / linkedin / threads - Apify only;
* social - a legacy type, collected as whatever its URL actually is.

A source whose provider is not enabled is `skipped` with the setting it
needs; providers are never called without their gate. Per source the spider
records what strata-scraper's source diagnostics did (HTTP status, blocked,
notes, duplicate/content_filtered/date_filtered/item_errors counts) for
crawl.finalize_sources(). Items are capped per source
(COLLECTION_MAX_ITEMS_PER_SOURCE, or the source's own settings.max_items
when lower) and dropped outside the project's start/end dates.

Blocking provider calls (Apify, GDELT, fxtwitter, Google News decoding,
the Reddit token) run on a small thread pool, off the reactor.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
import logging
from urllib.parse import urljoin, urlparse

import scrapy
import trafilatura

import config
from collector import diagnostics
from collector.providers import (
    apify_common,
    apify_facebook,
    apify_instagram,
    apify_linkedin,
    apify_reddit,
    apify_threads,
    apify_twitter,
    gdelt,
    google_news,
    social_sources,
    x_twitter,
)
from collector.providers.common import (
    TWEET_STATUS_RE,
    host_of,
    is_reddit_blocked_payload,
    is_telegram_channel_unavailable,
    normalize_published,
    now_iso,
    redact,
)
from content_guard import is_blocked_domain, is_consent_title
from services.collection import source_types
from timestamps import parse_published

logger = logging.getLogger(__name__)

BLOCKED_STATUS_CODES = {401, 403, 429, 451}
REDIRECT_STATUS_CODES = [301, 302, 303, 307, 308]
MAX_PAGE_LINKS = 120
MAX_SOCIAL_LINKS = 40
APIFY_TYPES = {"facebook", "instagram", "linkedin", "threads"}


def _first(node, *paths):
    for path in paths:
        value = node.xpath(path).get()
        if value and value.strip():
            return value.strip()
    return None


def _parse_json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _as_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


class SourceSpider(scrapy.Spider):
    name = "collect_sources"
    custom_settings = {"HTTPERROR_ALLOW_ALL": True}

    def __init__(self, run_id: str, project_id: int, sources: list[dict], *args,
                 date_window=None, gdelt_filters=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.run_id = run_id
        self.project_id = int(project_id)
        self.sources = sources
        self.date_window = tuple(_as_date(v) for v in (date_window or (None, None)))
        self.gdelt_filters = gdelt_filters or (list(config.GDELT_SOURCE_COUNTRIES), list(config.GDELT_SOURCE_LANGUAGES))
        self.seen_urls: set[str] = set()
        self.items_by_source: Counter = Counter()
        self.stats_by_source: dict[str, Counter] = defaultdict(Counter)
        self.status_by_source: dict[str, dict] = {}
        self.cancelled = False
        self._executor: ThreadPoolExecutor | None = None
        self._reddit_token: str | None = None
        self._reddit_token_checked = False

    # --- bookkeeping ----------------------------------------------------
    def _note(self, key, **fields):
        self.status_by_source.setdefault(key, {}).update({k: v for k, v in fields.items() if v is not None})

    def _add_note(self, key, text, *, error=False):
        entry = self.status_by_source.setdefault(key, {})
        text = redact(text)
        if text and text not in entry.setdefault("notes", []):
            entry["notes"].append(text)
        if error:
            entry["errors"] = True

    def _fail(self, key, note, **fields):
        self._note(key, status="failed", **fields)
        self._add_note(key, note, error=True)

    def _skip(self, key, reason):
        self._note(key, status="skipped")
        self._add_note(key, reason)

    def _count(self, key, stat, amount=1):
        self.stats_by_source[key][stat] += amount

    def _cap(self, source) -> int:
        cap = int(config.COLLECTION_MAX_ITEMS_PER_SOURCE)
        own = (source.get("settings") or {}).get("max_items")
        if isinstance(own, int) and own > 0:
            cap = min(cap, own)
        return max(1, cap)

    def _room(self, source) -> int:
        return max(0, self._cap(source) - self.items_by_source[source["source_key"]])

    def _in_window(self, published) -> bool:
        start, end = self.date_window
        if not (start or end) or not published:
            return True
        parsed, _precision = parse_published(published)
        if parsed is None:  # unknown dates are never guessed - keep the item
            return True
        day = parsed.date()
        return not ((start and day < start) or (end and day > end))

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=config.GOOGLE_NEWS_DECODE_CONCURRENCY,
                                                thread_name_prefix="collector-provider")
        return self._executor

    async def _blocking(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool(), fn, *args)

    def closed(self, reason):
        if self._executor is not None:
            self._executor.shutdown(wait=True)

    # --- items ------------------------------------------------------------
    def _emit(self, source, post: dict, *, counted=False, extra=None) -> dict | None:
        """A provider's post (url/title/text/author/published/source) as a
        collected item, or None when it is filtered out."""
        key = source["source_key"]
        url = str(post.get("url") or "").strip()
        if not url or not str(post.get("text") or "").strip():
            self._count(key, "item_errors")
            return None
        if is_blocked_domain(url):
            self._count(key, "content_filtered")
            return None
        if url in self.seen_urls:
            self._count(key, "duplicate")
            return None
        if not counted and not self._room(source):
            return None
        published, published_tz = normalize_published(post.get("published"))
        if not self._in_window(published):
            self._count(key, "date_filtered")
            return None
        self.seen_urls.add(url)
        if not counted:
            self.items_by_source[key] += 1
        origin = {
            "provider": post.get("provider") or source["source_type"],
            "platform_source": post.get("source"),
            "published_raw": None if post.get("published") in (None, "") else str(post.get("published")),
            **(extra or {}),
        }
        return {
            "_source": source,
            "url": url,
            "title": str(post.get("title") or "").strip(),
            "text": str(post.get("text") or "").strip(),
            "summary": "",
            "author": post.get("author"),
            "published": published,
            "published_timezone": published_tz,
            "publisher": post.get("source") or host_of(url),
            "fetched_at": post.get("fetched_at") or now_iso(),
            "origin_metadata": {k: v for k, v in origin.items() if v not in (None, "")},
        }

    def _request(self, source, url, callback, *, root=False, platform="web", obey_robots=True,
                 dont_redirect=False, headers=None, meta=None):
        request_meta = {"source": source, "root": root, **social_sources.proxy_meta(platform)}
        if not obey_robots:
            request_meta["dont_obey_robotstxt"] = True
        if dont_redirect:
            request_meta["dont_redirect"] = True
            request_meta["handle_httpstatus_list"] = REDIRECT_STATUS_CODES
        request_meta.update(meta or {})
        return scrapy.Request(
            url, callback=callback, errback=self.on_error if root else self.on_item_error,
            meta=request_meta, headers=headers or None, dont_filter=root,
        )

    # --- entry points -------------------------------------------------------
    async def start(self):
        for source in self.sources:
            source = dict(source)
            settings = source.get("settings")
            if isinstance(settings, str):
                settings = _parse_json(settings)
            source["settings"] = settings if isinstance(settings, dict) else {}
            source["source_type"] = source_types.resolve_source_type(
                source.get("source_type") or "rss", source.get("url") or "")
            key = source["source_key"]
            handler = getattr(self, f"_start_{source['source_type']}", None)
            if handler is None:
                self._skip(key, f"Source type {source['source_type']!r} is not collected.")
                continue
            try:
                async for output in handler(source):
                    yield output
            except Exception as exc:  # one broken source never stops the others
                logger.exception("Collecting source %s failed", key)
                self._fail(key, f"Collection failed: {exc}", error=redact(exc))

    def start_requests(self):
        yield from ()

    async def _start_rss(self, source):
        yield self._request(source, source["url"], self.parse_source, root=True)

    _start_web = _start_rss

    async def _start_keyword(self, source):
        key, url, settings = source["source_key"], source["url"], source["settings"]
        term = source_types.keyword_term(url, source.get("name"))
        providers = settings.get("providers") or source_types.KEYWORD_PROVIDERS
        used = []
        if "google_news" in providers and config.COLLECTION_GOOGLE_NEWS_ENABLED and google_news.is_google_news_link(url):
            used.append("google_news")
            # A syndication feed meant for aggregation (strata-scraper skips
            # robots.txt for it too).
            yield self._request(source, url, self.parse_source, root=True, obey_robots=False)
        if "gdelt" in providers and config.COLLECTION_GDELT_ENABLED and term:
            used.append("gdelt")
            countries = settings.get("gdelt_countries") or self.gdelt_filters[0]
            languages = settings.get("gdelt_languages") or self.gdelt_filters[1]
            try:
                results = await self._blocking(
                    gdelt.gdelt_search, term, min(config.COLLECTION_GDELT_MAX_RECORDS, self._room(source) or 1),
                    countries, languages)
            except gdelt.GdeltError as exc:
                self._add_note(key, str(exc), error=True)
                results = []
            for result in results:
                if not self._room(source):
                    break
                if result["url"] in self.seen_urls:
                    self._count(key, "duplicate")
                    continue
                self.items_by_source[key] += 1
                yield self._request(source, result["url"], self.parse_article, meta={
                    "counted": True,
                    "feed_item": {"title": result.get("title"), "provider": "gdelt",
                                  "seendate": result.get("seendate"), "domain": result.get("domain")},
                })
        if "apify" in providers and config.apify_configured() and term:
            used.append("apify")
            async for item in self._apify(source, "X search", apify_twitter.apify_twitter_search_posts,
                                          term, url, source.get("name"), self._room(source)):
                yield item
        if not used:
            self._skip(key, "No keyword provider is enabled: set COLLECTION_GOOGLE_NEWS_ENABLED, "
                            "COLLECTION_GDELT_ENABLED or APIFY_API_TOKEN.")

    async def _start_hashtag(self, source):
        key, url = source["source_key"], source["url"]
        tag = source_types.hashtag_term(url, source.get("name"))
        used = False
        if config.apify_configured() and tag:
            used = True
            async for item in self._apify(source, "X search", apify_twitter.apify_twitter_search_posts,
                                          f"#{tag}", url, source.get("name"), self._room(source)):
                yield item
        if config.COLLECTION_X_ENABLED:
            used = True
            yield self._request(source, url, self.parse_source, root=True, obey_robots=False)
        if not used:
            self._skip(key, "X hashtag pages expose no posts to an unauthenticated crawler: set APIFY_API_TOKEN "
                            "to search posts (or COLLECTION_X_ENABLED to try the page).")

    async def _start_username(self, source):
        if not config.COLLECTION_X_ENABLED:
            self._skip(source["source_key"], "X collection is off: set COLLECTION_X_ENABLED.")
            return
        yield self._request(source, source["url"], self.parse_source, root=True, obey_robots=False)

    async def _start_tweet(self, source):
        key = source["source_key"]
        if not config.COLLECTION_X_ENABLED:
            self._skip(key, "X collection is off: set COLLECTION_X_ENABLED.")
            return
        post = await self._blocking(x_twitter.hydrate_tweet, source["url"])
        if not post:
            self._fail(key, "Could not fetch this post (deleted, private/protected, or fxtwitter.com is unavailable).")
            return
        item = self._emit(source, post)
        if item:
            yield item

    async def _start_reddit(self, source):
        key, url = source["source_key"], source["url"]
        if config.apify_configured():
            async for item in self._apify(source, "Reddit", apify_reddit.apify_reddit_posts,
                                          url, url, source.get("name"), self._room(source)):
                yield item
            return
        token = await self._reddit_oauth_token()
        if token:
            fetch_url, headers = social_sources.reddit_oauth_request_url(url), social_sources.reddit_oauth_headers(token)
        elif config.COLLECTION_REDDIT_PUBLIC_ENABLED:
            fetch_url, headers = social_sources.reddit_fetch_url(url), None
        elif config.reddit_oauth_configured():
            self._fail(key, "The Reddit OAuth token request failed (check REDDIT_OAUTH_CLIENT_ID/SECRET).")
            return
        else:
            self._skip(key, "Reddit needs APIFY_API_TOKEN, REDDIT_OAUTH_CLIENT_ID/SECRET, "
                            "or COLLECTION_REDDIT_PUBLIC_ENABLED=true.")
            return
        if not fetch_url:
            self._fail(key, f"Unrecognized Reddit source URL: {url!r}")
            return
        yield self._request(source, fetch_url, self.parse_source, root=True, platform="reddit",
                            obey_robots=False, headers=headers)

    async def _reddit_oauth_token(self):
        if not self._reddit_token_checked:
            self._reddit_token_checked = True
            if config.reddit_oauth_configured():
                self._reddit_token = await self._blocking(social_sources.fetch_reddit_oauth_token)
        return self._reddit_token

    async def _start_telegram(self, source):
        if not config.COLLECTION_TELEGRAM_ENABLED:
            self._skip(source["source_key"], "Telegram collection is off: set COLLECTION_TELEGRAM_ENABLED.")
            return
        # Redirects off: a private/missing channel answers 302 to an
        # app-install page, which must be seen as such.
        yield self._request(source, source["url"], self.parse_source, root=True, platform="telegram",
                            obey_robots=False, dont_redirect=True)

    async def _start_apify_platform(self, source):
        key, url, name, stype = source["source_key"], source["url"], source.get("name"), source["source_type"]
        if not config.apify_configured():
            self._skip(key, f"APIFY_API_TOKEN not set - {stype} sources require Apify.")
            return
        room = self._room(source)
        call = None
        if stype == "linkedin":
            kind = apify_linkedin.linkedin_kind(url)
            if kind == "search":
                call = (apify_linkedin.apify_linkedin_search_posts, apify_linkedin.linkedin_search_query(url) or name)
            elif kind in {"company", "profile"}:
                call = (apify_linkedin.apify_linkedin_page_posts, url)
        elif stype == "threads":
            kind = apify_threads.threads_kind(url)
            if kind == "search":
                call = (apify_threads.apify_threads_search_posts, apify_threads.threads_search_query(url) or name)
            elif kind == "profile":
                call = (apify_threads.apify_threads_profile_posts, apify_threads.threads_handle(url))
        elif stype == "facebook":
            kind = apify_facebook.facebook_kind(url)
            call = {
                "search": (apify_facebook.apify_facebook_search_posts, apify_facebook.facebook_search_query(url) or name),
                "group": (apify_facebook.apify_facebook_group_posts, url),
                "profile": (apify_facebook.apify_facebook_profile_posts, url),
                "page": (apify_facebook.apify_facebook_page_posts, url),
            }.get(kind)
        elif stype == "instagram":
            kind = apify_instagram.instagram_kind(url)
            call = {
                "search": (apify_instagram.apify_instagram_search_posts, apify_instagram.instagram_search_query(url) or name),
                "hashtag": (apify_instagram.apify_instagram_hashtag_posts, url),
                "profile": (apify_instagram.apify_instagram_profile_posts, url),
            }.get(kind)
        else:
            kind = None
        if call is None or not call[1]:
            self._fail(key, f"Unrecognized {stype} source URL: {url!r}")
            return
        fn, target = call
        async for item in self._apify(source, f"{stype} {kind}", fn, target, url, name, room):
            yield item

    _start_linkedin = _start_threads = _start_facebook = _start_instagram = _start_apify_platform

    async def _apify(self, source, label, fn, *args):
        """Run one Apify provider call off the reactor and emit its posts. A
        billing block or a failed run is that source's note; an empty
        dataset is just empty."""
        key = source["source_key"]

        def call():
            try:
                posts = fn(*args)
                return posts, apify_common.take_last_failure(), None
            except (apify_common.ApifyBillingError, apify_common.ApifyNotConfigured) as exc:
                return [], None, str(exc)

        posts, failure, blocked = await self._blocking(call)
        if blocked:
            self._add_note(key, blocked, error=True)
        elif failure and not posts:
            self._add_note(key, f"Apify run failed ({label}) - {failure}", error=True)
        for post in posts:
            item = self._emit(source, post)
            if item:
                yield item

    # --- callbacks ------------------------------------------------------------
    def on_error(self, failure):
        """Root request failed without any response (DNS, refused, timeout,
        refused by the SSRF guard)."""
        source = failure.request.meta.get("source") or {}
        key = source.get("source_key")
        if key:
            message = redact(getattr(failure, "value", "") or failure.getErrorMessage())
            self._fail(key, f"Request failed: {message}", error=message)

    def on_item_error(self, failure):
        source = failure.request.meta.get("source") or {}
        if source.get("source_key"):
            self._count(source["source_key"], "item_errors")

    async def parse_source(self, response):
        source = response.meta["source"]
        key, stype = source["source_key"], source["source_type"]
        self._note(key, http_status=response.status)
        if response.status in BLOCKED_STATUS_CODES:
            detail = diagnostics.describe_blocked_response(response)
            logger.warning("BLOCKED source=%s %s", key, detail)
            self._fail(key, detail, network_blocked=True, root_failed=True)
            return
        if stype == "telegram" and is_telegram_channel_unavailable(response.status):
            self._fail(key, "Telegram channel unavailable (private, not a channel, or missing).")
            return
        if response.status >= 400 or response.status in REDIRECT_STATUS_CODES:
            logger.warning("HTTP %s fetching source %s: %s", response.status, key,
                           diagnostics.describe_blocked_response(response))
            self._fail(key, f"HTTP {response.status} for {response.url}.", root_failed=True)
            return
        if stype == "reddit":
            for output in self.parse_reddit_listing(response):
                yield output
            return
        if stype == "telegram":
            for output in self.parse_telegram_channel(response):
                yield output
            return
        content_type = (response.headers.get(b"Content-Type") or b"").decode("utf-8", "ignore").lower()
        feed_like = (
            "xml" in content_type
            or response.xpath("local-name(/*)").get() in {"rss", "feed", "RDF"}
            or bool(response.xpath("//item").get())
        )
        if feed_like:
            async for output in self.parse_feed(response):
                yield output
            return
        if stype == "rss":
            for output in self.parse_homepage(response):
                yield output
            return
        if stype in {"username", "hashtag"}:
            async for output in self.parse_social_page(response):
                yield output
            return
        for output in self.parse_page(response, follow_links=stype in {"web", "keyword"}):
            yield output

    async def parse_feed(self, response):
        """RSS/Atom items -> one follow per article link (Google News links
        decoded to the publisher first)."""
        source = response.meta["source"]
        key = source["source_key"]
        response.selector.remove_namespaces()
        entries = response.xpath("//item") + response.xpath("//entry")
        wrapped = []
        for entry in entries:
            if not self._room(source):
                break
            link = _first(entry, "link/text()", "link[@rel='alternate']/@href", "link/@href", "guid/text()")
            if not link:
                self._count(key, "item_errors")
                continue
            link = urljoin(response.url, link)
            feed_item = {
                "title": _first(entry, "title/text()"),
                "summary": _first(entry, "description/text()", "summary/text()"),
                "published": _first(entry, "pubDate/text()", "published/text()", "updated/text()", "date/text()"),
                "author": _first(entry, "author/name/text()", "creator/text()", "author/text()"),
                "guid": _first(entry, "guid/text()", "id/text()"),
                "publisher": _first(entry, "source/text()"),
                "feed_url": response.url,
            }
            if not self._in_window(normalize_published(feed_item["published"])[0]):
                self._count(key, "date_filtered")
                continue
            if google_news.is_google_news_link(link):
                wrapped.append((link, feed_item))
                self.items_by_source[key] += 1
                continue
            if link in self.seen_urls:
                self._count(key, "duplicate")
                continue
            self.items_by_source[key] += 1
            yield response.follow(link, callback=self.parse_article, errback=self.on_item_error,
                                  meta={"source": source, "feed_item": feed_item, "counted": True})
        if not wrapped:
            return
        if not config.COLLECTION_GOOGLE_NEWS_ENABLED:
            self._count(key, "item_errors", len(wrapped))
            self._add_note(key, "Google News links need COLLECTION_GOOGLE_NEWS_ENABLED to be resolved.")
            return
        loop = asyncio.get_running_loop()

        def resolve(link, feed_item):
            return link, feed_item, google_news.resolve_link(link)

        futures = [loop.run_in_executor(self._pool(), resolve, link, item) for link, item in wrapped]
        for future in asyncio.as_completed(futures):
            link, feed_item, resolved = await future
            if not resolved:
                self._count(key, "item_errors")
                continue
            if resolved in self.seen_urls:
                self._count(key, "duplicate")
                continue
            yield scrapy.Request(resolved, callback=self.parse_article, errback=self.on_item_error, meta={
                "source": source, "counted": True,
                "feed_item": {**feed_item, "provider": "google_news", "google_news_url": link},
            })

    def parse_homepage(self, response):
        """An `rss` source that answered HTML: follow the feeds it declares,
        else its same-domain links. Feed discovery reads this response only
        (no second, unguarded fetch)."""
        source = response.meta["source"]
        feeds = []
        for link in response.css('link[rel~="alternate"]'):
            kind = (link.attrib.get("type") or "").lower()
            href = link.attrib.get("href")
            if href and ("rss" in kind or "atom" in kind or "xml" in kind):
                feeds.append(urljoin(response.url, href))
        if feeds:
            for feed_url in list(dict.fromkeys(feeds))[:3]:
                yield response.follow(feed_url, callback=self.parse_feed, errback=self.on_item_error,
                                      meta={"source": source})
            return
        yield from self.parse_page(response, follow_links=True)

    def parse_page(self, response, follow_links=False):
        """Extract the page itself; optionally follow its same-domain links."""
        source = response.meta["source"]
        key = source["source_key"]
        yield from self._article(response, source, response.meta.get("feed_item") or {})
        if not follow_links:
            return
        selectors = ('a[href*="/20"]::attr(href)', "article a::attr(href)", "h1 a::attr(href)",
                     "h2 a::attr(href)", "h3 a::attr(href)", "main a::attr(href)", "a::attr(href)")
        candidates = []
        for selector in selectors:
            candidates.extend(response.css(selector).getall())
        seen = set()
        host = urlparse(response.url).netloc
        for href in candidates:
            if len(seen) >= MAX_PAGE_LINKS or not self._room(source):
                break
            link = urljoin(response.url, href.split("#")[0].strip())
            if not link or link in seen or link == response.url:
                continue
            seen.add(link)
            if urlparse(link).netloc != host or link.lower().startswith(("javascript:", "mailto:", "tel:")):
                continue
            if link in self.seen_urls:
                self._count(key, "duplicate")
                continue
            self.items_by_source[key] += 1
            yield response.follow(link, callback=self.parse_article, errback=self.on_item_error,
                                  meta={"source": source, "counted": True})

    async def parse_social_page(self, response):
        """x.com profile/hashtag page: the posts it links to, hydrated
        through fxtwitter (the page itself is a client-rendered shell)."""
        source = response.meta["source"]
        key = source["source_key"]
        links = []
        for href in response.css('a[href*="/status/"]::attr(href)').getall():
            link = urljoin(response.url, href.split("#")[0].strip())
            if TWEET_STATUS_RE.search(link) and host_of(link) in {"x.com", "twitter.com"} and link not in links:
                links.append(link)
            if len(links) >= MAX_SOCIAL_LINKS:
                break
        if not links and source["source_type"] == "hashtag" and not config.apify_configured():
            self._add_note(key, "X hashtag pages are rendered client-side and expose no posts to an "
                                "unauthenticated crawler. Configure APIFY_API_TOKEN to search posts instead.")
        for link in links:
            if not self._room(source):
                break
            post = await self._blocking(x_twitter.hydrate_tweet, link)
            if not post:
                self._count(key, "item_errors")
                continue
            item = self._emit(source, post)
            if item:
                yield item

    def parse_reddit_listing(self, response):
        source = response.meta["source"]
        key = source["source_key"]
        payload = _parse_json(response.text)
        if payload is None:
            self._fail(key, "Reddit answered something other than JSON.")
            return
        if is_reddit_blocked_payload(payload):
            self._fail(key, "Reddit source unavailable (private, banned, quarantined or blocked).")
            return
        items, permalinks = social_sources.extract_reddit_listing(payload)
        for post in items:
            item = self._emit(source, self._reddit_post(post))
            if item:
                yield item
        token = self._reddit_token if "oauth.reddit.com" in response.url else None
        for permalink in permalinks:
            if not self._room(source):
                break
            yield self._request(source, social_sources.reddit_comments_url(permalink, token),
                                self.parse_reddit_comments, platform="reddit", obey_robots=False,
                                headers=social_sources.reddit_oauth_headers(token))

    def parse_reddit_comments(self, response):
        source = response.meta["source"]
        if response.status >= 300:
            self._count(source["source_key"], "item_errors")
            return
        for post in social_sources.extract_reddit_comment_tree(_parse_json(response.text)):
            item = self._emit(source, self._reddit_post(post))
            if item:
                yield item

    @staticmethod
    def _reddit_post(post):
        return {**post, "source": f"reddit.com/r/{post['subreddit']}" if post.get("subreddit") else "reddit.com",
                "provider": "reddit"}

    def parse_telegram_channel(self, response):
        source = response.meta["source"]
        key = source["source_key"]
        messages = social_sources.extract_telegram_messages(response.selector)
        if not messages:
            self._add_note(key, "The Telegram channel has no public messages.")
            return
        for message in messages:
            item = self._emit(source, self._telegram_post(message))
            if item:
                yield item
            if message["channel"] and message["msg_id"] and self._room(source):
                yield self._request(
                    source, social_sources.telegram_discussion_url(message["channel"], message["msg_id"]),
                    self.parse_telegram_discussion, platform="telegram", obey_robots=False,
                    meta={"channel": message["channel"]})

    def parse_telegram_discussion(self, response):
        source = response.meta["source"]
        if response.status >= 300:
            self._count(source["source_key"], "item_errors")
            return
        channel = response.meta.get("channel")
        for message in social_sources.extract_telegram_messages(response.selector):
            item = self._emit(source, self._telegram_post(message, channel=channel, is_reply=True))
            if item:
                yield item

    @staticmethod
    def _telegram_post(message, channel=None, is_reply=False):
        channel = channel or message["channel"]
        if is_reply:
            title = f"Reply in @{channel} discussion" if channel else "Telegram discussion reply"
        else:
            title = f"Telegram post from @{channel}" if channel else "Telegram post"
        return {**message, "title": title, "source": f"t.me/{channel}" if channel else "t.me",
                "provider": "telegram"}

    async def parse_article(self, response):
        source = response.meta["source"]
        if TWEET_STATUS_RE.search(response.url or "") and config.COLLECTION_X_ENABLED:
            post = await self._blocking(x_twitter.hydrate_tweet, response.url)
            if post:
                item = self._emit(source, post, counted=bool(response.meta.get("counted")))
                if item:
                    yield item
                return
        for item in self._article(response, source, response.meta.get("feed_item") or {}):
            yield item

    def _article(self, response, source, feed_item):
        key = source["source_key"]
        counted = bool(response.meta.get("counted"))
        if response.status >= 400:
            self._count(key, "item_errors")
            return
        url = response.url
        if is_blocked_domain(url):
            self._count(key, "content_filtered")
            return
        if url in self.seen_urls:
            self._count(key, "duplicate")
            return
        if not counted and not self._room(source):
            return
        self.seen_urls.add(url)
        extracted = trafilatura.extract(response.text, url=url, output_format="json",
                                        with_metadata=True, include_comments=False)
        doc = json.loads(extracted) if extracted else {}
        text = (doc.get("text") or "").strip()
        title = doc.get("title") or feed_item.get("title") or ""
        if is_consent_title(title) or len(text) < config.COLLECTION_MIN_TEXT_CHARS:
            self._count(key, "content_filtered")
            return
        provider = feed_item.get("provider") or ("rss" if feed_item.get("feed_url") else source["source_type"])
        # A feed's own date is the publisher's claim, kept as written; the
        # page's extracted date is the fallback. GDELT's seendate is when
        # GDELT saw the article, so the page's date wins there.
        if provider == "gdelt":
            raw_published = doc.get("date") or feed_item.get("seendate")
        else:
            raw_published = feed_item.get("published") or doc.get("date")
        published, published_tz = normalize_published(raw_published)
        if not self._in_window(published):
            self._count(key, "date_filtered")
            return
        if not counted:
            self.items_by_source[key] += 1
        origin = {
            "provider": provider,
            "feed_url": feed_item.get("feed_url"),
            "guid": feed_item.get("guid"),
            "feed_title": feed_item.get("title"),
            "google_news_url": feed_item.get("google_news_url"),
            "gdelt_seendate": feed_item.get("seendate"),
            "page_date": doc.get("date"),
            "language": doc.get("language"),
            "http_status": response.status,
        }
        yield {
            "_source": source,
            "url": url,
            "title": title,
            "text": text,
            "summary": feed_item.get("summary") or "",
            "author": doc.get("author") or feed_item.get("author"),
            "published": published,
            "published_timezone": published_tz,
            "publisher": doc.get("sitename") or feed_item.get("publisher") or urlparse(url).netloc,
            "fetched_at": now_iso(),
            "origin_metadata": {k: v for k, v in origin.items() if v not in (None, "")},
        }


# Phase 03's name for the same spider.
RssSpider = SourceSpider
