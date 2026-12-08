"""Apify Reddit scraping, for `reddit` sources (ported from strata-scraper's
scraper/apify_reddit.py). Preferred over the reddit.com/*.json endpoints,
which Reddit blocks for most requesters.

A subreddit (/r/<name>) or user (/user/<name>) URL goes in as `startUrls`; a
search URL's whole `q` (including a `subreddit:` operator for a
subreddit-scoped search) goes through the actor's `searches` field, since a
search URL in `startUrls` fails the run with "Invalid input."
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import now_iso


def search_query(reddit_url):
    path = (urlparse(reddit_url or "").path or "").rstrip("/")
    if path != "/search":
        return None
    return (parse_qs(urlparse(reddit_url).query).get("q") or [""])[0].strip() or None


def _article_from_post(post, source_url, source_name):
    if not isinstance(post, dict):
        return None
    url = (post.get("url") or "").strip()
    text = (post.get("body") or post.get("title") or "").strip()
    if not url or not text:
        return None
    subreddit = (post.get("communityName") or post.get("parsedCommunityName") or "").strip().removeprefix("r/")
    username = (post.get("username") or "").strip()
    return {
        "url": url,
        "source": f"reddit.com/r/{subreddit}" if subreddit else "reddit.com",
        "source_url": source_url,
        "source_name": source_name,
        "title": post.get("title") or (f"Comment by u/{username}" if username else "Reddit post"),
        "author": username or None,
        "published": post.get("createdAt"),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_reddit",
    }


def articles_from_posts(posts, source_url, source_name):
    return [a for a in (_article_from_post(p, source_url, source_name) for p in posts or []) if a]


def build_payload(reddit_url, max_items=None) -> dict:
    query = search_query(reddit_url)
    payload = {"searches": [query]} if query else {"startUrls": [{"url": reddit_url}]}
    payload["maxItems"] = limit(max_items, config.APIFY_REDDIT_MAX_ITEMS)
    return payload


def apify_reddit_posts(reddit_url, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_REDDIT_SEARCH_ACTOR,
        build_payload(reddit_url, max_items),
        actor_label="Reddit search",
        timeout=config.APIFY_REDDIT_SEARCH_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)
