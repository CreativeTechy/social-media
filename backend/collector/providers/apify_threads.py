"""Apify Threads scraping, for `threads` sources (ported from
strata-scraper's scraper/apify_threads.py). threads.com is a JS-rendered SPA
that gates most posts behind a session, so Apify is the only path.

Kinds: profile (threads.com/@<handle>) and search (threads.com/search?q=).
The actor's field names come from its documentation, so a couple of aliases
are checked per field.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import now_iso


def threads_kind(url):
    path = (urlparse(url or "").path or "").rstrip("/")
    if path.startswith("/search"):
        return "search"
    if path.startswith("/@"):
        return "profile"
    return None


def threads_search_query(url):
    return (parse_qs(urlparse(url or "").query).get("q") or [""])[0].strip()


def threads_handle(url):
    return (urlparse(url or "").path or "").rstrip("/").rsplit("/@", 1)[-1].strip("/")


def _post_url(post, username):
    url = (post.get("url") or post.get("postUrl") or post.get("threadUrl") or post.get("permalink") or "").strip()
    if url:
        return url
    code = str(post.get("code") or post.get("postId") or "").strip()
    if code and username:
        return f"https://www.threads.com/@{username}/post/{code}"
    return ""


def _article_from_post(post, source_url, source_name):
    if not isinstance(post, dict):
        return None
    author = post.get("author") if isinstance(post.get("author"), dict) else {}
    username = (post.get("username") or author.get("username") or "").strip()
    url = _post_url(post, username)
    text = (post.get("text") or post.get("caption") or "").strip()
    if not url or not text:
        return None
    full_name = (post.get("fullName") or author.get("fullName") or "").strip()
    return {
        "url": url,
        "source": f"threads.com/@{username}" if username else "threads.com",
        "source_url": source_url,
        "source_name": source_name,
        "title": f"@{username}" if username else (full_name or "Threads post"),
        "author": username or full_name or None,
        "published": post.get("timestamp") or post.get("publishedAt") or post.get("takenAt"),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_threads",
    }


def articles_from_posts(posts, source_url, source_name):
    return [a for a in (_article_from_post(p, source_url, source_name) for p in posts or []) if a]


def apify_threads_profile_posts(username, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_THREADS_ACTOR,
        {"mode": "posts", "usernames": [username], "maxPosts": limit(max_items, config.APIFY_THREADS_MAX_POSTS)},
        actor_label="Threads profile posts",
        timeout=config.APIFY_THREADS_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)


def apify_threads_search_posts(query, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_THREADS_ACTOR,
        {"mode": "search", "searchQueries": [query], "maxPosts": limit(max_items, config.APIFY_THREADS_MAX_POSTS)},
        actor_label="Threads search",
        timeout=config.APIFY_THREADS_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)
