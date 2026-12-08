"""Apify Instagram scraping, for `instagram` sources (ported from
strata-scraper's scraper/apify_instagram.py). instagram.com gates posts
behind a session, so Apify is the only path.

Kinds: profile (instagram.com/<handle>/), hashtag (/explore/tags/<tag>/) and
search (/explore/search/keyword/?q= - a storage-only shape: Instagram has no
post-text search, so the actor resolves the term to its hashtag).
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import now_iso

RESERVED_PATH_SEGMENTS = {
    "explore", "accounts", "direct", "stories", "reels", "reel", "p", "tv",
    "about", "developer", "legal", "privacy", "api", "graphql", "embed",
}


def instagram_kind(url):
    path = (urlparse(url or "").path or "").strip("/")
    if not path:
        return None
    if path.startswith("explore/tags/"):
        return "hashtag"
    if path.startswith("explore/search/"):
        return "search"
    if path.split("/", 1)[0].lower() in RESERVED_PATH_SEGMENTS:
        return None
    return "profile"


def instagram_search_query(url):
    return (parse_qs(urlparse(url or "").query).get("q") or [""])[0].strip()


def _post_url(post):
    url = (post.get("url") or post.get("postUrl") or "").strip()
    if url:
        return url
    code = str(post.get("shortCode") or post.get("shortcode") or "").strip()
    return f"https://www.instagram.com/p/{code}/" if code else ""


def _article_from_post(post, source_url, source_name):
    if not isinstance(post, dict):
        return None
    url = _post_url(post)
    text = (post.get("caption") or post.get("text") or post.get("description") or "").strip()
    if not url or not text:
        return None
    username = (post.get("ownerUsername") or post.get("username") or post.get("ownerFullName") or "").strip()
    return {
        "url": url,
        "source": f"instagram.com/{username}" if username else "instagram.com",
        "source_url": source_url,
        "source_name": source_name,
        "title": f"@{username}" if username else "Instagram post",
        "author": username or None,
        "published": post.get("timestamp") or post.get("takenAt") or post.get("publishedAt"),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_instagram",
    }


def articles_from_posts(posts, source_url, source_name):
    return [a for a in (_article_from_post(p, source_url, source_name) for p in posts or []) if a]


def _run(payload, label, max_items):
    payload = {**payload, "resultsType": "posts", "resultsLimit": limit(max_items, config.APIFY_INSTAGRAM_MAX_POSTS)}
    return run_actor_sync(config.APIFY_INSTAGRAM_ACTOR, payload, actor_label=label,
                          timeout=config.APIFY_INSTAGRAM_TIMEOUT_SECONDS)


def apify_instagram_profile_posts(profile_url, source_url, source_name, max_items=None):
    return articles_from_posts(_run({"directUrls": [profile_url]}, "Instagram profile posts", max_items),
                               source_url, source_name)


def apify_instagram_hashtag_posts(hashtag_url, source_url, source_name, max_items=None):
    return articles_from_posts(_run({"directUrls": [hashtag_url]}, "Instagram hashtag posts", max_items),
                               source_url, source_name)


def apify_instagram_search_posts(query, source_url, source_name, max_items=None):
    posts = _run({"search": query, "searchType": "hashtag", "searchLimit": 1}, "Instagram search", max_items)
    return articles_from_posts(posts, source_url, source_name)
