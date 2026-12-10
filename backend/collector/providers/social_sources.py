"""Reddit and Telegram response parsing, kept free of Scrapy.

Ported from strata-scraper's scraper/social_sources.py. Only JSON-shaped
dicts/lists and, for Telegram, a parsel Selector (or raw HTML) cross this
boundary, so the parsing is unit-testable with recorded responses.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from urllib.parse import urlparse

import requests

import config
from collector.providers.common import is_reddit_blocked_payload, redact

logger = logging.getLogger(__name__)


# --- Proxy support (optional) -------------------------------------------------

def proxy_meta(platform: str) -> dict:
    """{"proxy": url} to merge into a Scrapy request's meta. reddit/telegram
    use their own proxy when set; everything falls back to SCRAPE_PROXY_URL.
    All unset (the default) returns {}."""
    platform_proxy = {"reddit": config.REDDIT_PROXY_URL, "telegram": config.TELEGRAM_PROXY_URL}.get(platform, "")
    proxy = platform_proxy or config.SCRAPE_PROXY_URL
    return {"proxy": proxy} if proxy else {}


def _requests_proxies(platform: str) -> dict | None:
    proxy = proxy_meta(platform).get("proxy")
    return {"http": proxy, "https": proxy} if proxy else None


# --- Reddit OAuth (optional) --------------------------------------------------
# App-only ("client_credentials") access through a registered Reddit app.

REDDIT_OAUTH_TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_OAUTH_API_BASE = "https://oauth.reddit.com"
_DEFAULT_OAUTH_USER_AGENT = "strata-unified-collector/1.0"


def fetch_reddit_oauth_token() -> str | None:
    """An app-only OAuth bearer token, or None when OAuth isn't configured or
    the request fails. Never raises; the credentials never reach a log."""
    if not config.reddit_oauth_configured():
        return None
    try:
        response = requests.post(
            REDDIT_OAUTH_TOKEN_URL,
            data={"grant_type": "client_credentials"},
            auth=(config.REDDIT_OAUTH_CLIENT_ID, config.REDDIT_OAUTH_CLIENT_SECRET),
            headers={"User-Agent": config.REDDIT_OAUTH_USER_AGENT or _DEFAULT_OAUTH_USER_AGENT},
            proxies=_requests_proxies("reddit"),
            timeout=15,
        )
        if not response.ok:
            logger.warning("Reddit OAuth token request answered HTTP %s.", response.status_code)
            return None
        return (response.json() or {}).get("access_token") or None
    except Exception as exc:  # network failure: fall back, never fatal
        logger.warning("Reddit OAuth token request failed: %s", redact(exc))
        return None


def reddit_oauth_request_url(url: str) -> str | None:
    """A stored reddit.com URL as the matching oauth.reddit.com API path (no
    `.json`: the OAuth API answers JSON based on the Authorization header)."""
    parsed = urlparse(url or "")
    if not _is_reddit_url(parsed):
        return None
    path = (parsed.path or "").rstrip("/")
    if not path:
        return None
    if path.startswith("/search"):
        query = f"{parsed.query}&limit=25" if parsed.query else "limit=25"
        return f"{REDDIT_OAUTH_API_BASE}/search?{query}"
    return f"{REDDIT_OAUTH_API_BASE}{path}?limit=25"


def reddit_oauth_comments_url(permalink: str) -> str | None:
    # A permalink is a path; anything else ("@host", "//host") is refused.
    if not permalink or not str(permalink).startswith("/") or str(permalink).startswith("//"):
        return None
    return f"{REDDIT_OAUTH_API_BASE}{permalink}"


def reddit_oauth_headers(token: str | None) -> dict:
    return {"Authorization": f"Bearer {token}"} if token else {}


# --- Reddit -------------------------------------------------------------------

def _is_reddit_url(parsed) -> bool:
    """Only a reddit.com URL with an absolute path may be re-based onto a
    Reddit host - the OAuth variant carries the bearer token, and a stored
    value written around source_types.prepare() (an import, direct SQL) such
    as "@evil.example/x" would otherwise become https://oauth.reddit.com@evil.example/x."""
    host = (parsed.hostname or "").lower()
    return (host == "reddit.com" or host.endswith(".reddit.com")) and (parsed.path or "").startswith("/")


def reddit_fetch_url(url: str) -> str | None:
    """A stored reddit.com URL (subreddit/user/search) as its public `.json`
    listing endpoint."""
    parsed = urlparse(url or "")
    if not _is_reddit_url(parsed):
        return None
    path = (parsed.path or "").rstrip("/")
    if not path:
        return None
    base = "https://www.reddit.com/search.json" if path.startswith("/search") else f"https://www.reddit.com{path}.json"
    query = f"{parsed.query}&limit=25" if parsed.query else "limit=25"
    return f"{base}?{query}"


def reddit_comments_url(permalink: str, token: str | None) -> str:
    if token:
        return reddit_oauth_comments_url(permalink) or f"https://www.reddit.com{permalink}.json"
    return f"https://www.reddit.com{permalink}.json"


def _reddit_epoch_to_iso(value) -> str | None:
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _reddit_post_item(data: dict) -> dict | None:
    permalink = data.get("permalink")
    if not permalink:
        return None
    title = data.get("title") or ""
    text = (data.get("selftext") or "").strip() or title
    if not text:
        return None
    return {
        "url": f"https://www.reddit.com{permalink}",
        "subreddit": data.get("subreddit") or "",
        "title": title,
        "author": data.get("author"),
        "published": _reddit_epoch_to_iso(data.get("created_utc")),
        "text": text,
    }


def _reddit_comment_item(data: dict, post_permalink: str | None = None) -> dict | None:
    body = (data.get("body") or "").strip()
    if not body or body in {"[deleted]", "[removed]"}:
        return None
    comment_id = data.get("id") or ""
    permalink = data.get("permalink") or (f"{post_permalink}{comment_id}/" if post_permalink and comment_id else None)
    if not permalink:
        return None
    return {
        "url": f"https://www.reddit.com{permalink}",
        "subreddit": data.get("subreddit") or "",
        "title": data.get("link_title") or f"Comment by u/{data.get('author') or 'unknown'}",
        "author": data.get("author"),
        "published": _reddit_epoch_to_iso(data.get("created_utc")),
        "text": body,
    }


def extract_reddit_listing(payload) -> tuple[list[dict], list[str]]:
    """(post and comment items, post permalinks to fetch comments for) from a
    subreddit/user/search Listing payload."""
    items: list[dict] = []
    permalinks: list[str] = []
    if not isinstance(payload, dict) or is_reddit_blocked_payload(payload):
        return items, permalinks
    for child in (payload.get("data") or {}).get("children") or []:
        kind, data = child.get("kind"), child.get("data") or {}
        if kind == "t3":
            item = _reddit_post_item(data)
            if item:
                items.append(item)
            if data.get("permalink"):
                permalinks.append(data["permalink"])
        elif kind == "t1":
            item = _reddit_comment_item(data)
            if item:
                items.append(item)
    return items, permalinks


def extract_reddit_comment_tree(payload) -> list[dict]:
    """Every comment and nested reply from a post-detail payload
    (`[post_listing, comments_listing]`)."""
    if not isinstance(payload, list) or len(payload) < 2:
        return []
    post_children = ((payload[0] or {}).get("data") or {}).get("children") or []
    post_permalink = (post_children[0].get("data") or {}).get("permalink") if post_children else None
    comments_listing = payload[1] or {}
    if is_reddit_blocked_payload(comments_listing):
        return []
    items: list[dict] = []

    def walk(node):
        kind, data = node.get("kind"), node.get("data") or {}
        if kind != "t1":
            return
        item = _reddit_comment_item(data, post_permalink)
        if item:
            items.append(item)
        replies = data.get("replies")
        if isinstance(replies, dict):
            for child in (replies.get("data") or {}).get("children") or []:
                walk(child)

    for child in (comments_listing.get("data") or {}).get("children") or []:
        walk(child)
    return items


# --- Telegram -----------------------------------------------------------------

def extract_telegram_messages(selector_or_html) -> list[dict]:
    """One dict per message on a `t.me/s/<channel>` preview or a discussion
    embed. Takes a parsel Selector (a Scrapy response's `.selector`) or HTML."""
    from parsel import Selector

    selector = Selector(text=selector_or_html) if isinstance(selector_or_html, str) else selector_or_html
    items = []
    for wrap in selector.css(".tgme_widget_message_wrap"):
        message = wrap.css(".tgme_widget_message")
        data_post = message.attrib.get("data-post") if message else None
        if not data_post:
            continue
        text = " ".join(part.strip() for part in wrap.css(".tgme_widget_message_text ::text").getall() if part.strip())
        if not text:
            continue
        channel, _, msg_id = data_post.partition("/")
        published = wrap.css(".tgme_widget_message_date time::attr(datetime)").get()
        author = (wrap.css(".tgme_widget_message_owner_name, .tgme_widget_message_author").xpath("string()").get() or "").strip()
        items.append({
            "url": f"https://t.me/{data_post}",
            "channel": channel,
            "msg_id": msg_id,
            "text": text,
            "published": published,
            "author": author or channel,
        })
    return items


def telegram_discussion_url(channel: str, msg_id: str) -> str:
    return f"https://t.me/{channel}/{msg_id}?embed=1&discussion=1&comments_limit=50"
