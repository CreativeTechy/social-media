"""Apify LinkedIn scraping, for `linkedin` sources (ported from
strata-scraper's scraper/apify_linkedin.py). LinkedIn shows nothing without
a logged-in, JS-rendered session, so Apify is the only path.

The stored URL carries the kind: company (/company/<slug>), profile
(/in/<slug>) or search (/search/results/content/?keywords=...).
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import now_iso


def linkedin_kind(url):
    path = (urlparse(url or "").path or "").rstrip("/")
    if path.startswith("/search/results/content"):
        return "search"
    if path.startswith("/company/"):
        return "company"
    if path.startswith("/in/"):
        return "profile"
    return None


def linkedin_search_query(url):
    return (parse_qs(urlparse(url or "").query).get("keywords") or [""])[0].strip()


def _article_from_post(post, source_url, source_name):
    if not isinstance(post, dict):
        return None
    url = (post.get("linkedinUrl") or post.get("shareLinkedinUrl") or "").strip()
    text = (post.get("content") or "").strip()
    if not url or not text:
        return None
    author = post.get("author") or {}
    author_name = (author.get("name") or "").strip()
    posted_at = (post.get("postedAt") or {}).get("date") if isinstance(post.get("postedAt"), dict) else post.get("postedAt")
    return {
        "url": url,
        "source": (author.get("linkedinUrl") or "linkedin.com").strip(),
        "source_url": source_url,
        "source_name": source_name,
        "title": author_name or "LinkedIn post",
        "author": author_name or None,
        "published": posted_at,
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_linkedin",
    }


def articles_from_posts(posts, source_url, source_name):
    return [a for a in (_article_from_post(p, source_url, source_name) for p in posts or []) if a]


def apify_linkedin_page_posts(page_url, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_LINKEDIN_POSTS_ACTOR,
        {"targetUrls": [page_url], "maxPosts": limit(max_items, config.APIFY_LINKEDIN_MAX_POSTS)},
        actor_label="LinkedIn page posts",
        timeout=config.APIFY_LINKEDIN_POSTS_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)


def apify_linkedin_search_posts(query, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_LINKEDIN_SEARCH_ACTOR,
        {"searchQueries": [query], "maxPosts": limit(max_items, config.APIFY_LINKEDIN_MAX_POSTS)},
        actor_label="LinkedIn post search",
        timeout=config.APIFY_LINKEDIN_SEARCH_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)
