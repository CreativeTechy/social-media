"""Apify Facebook scraping, for `facebook` sources (ported from
strata-scraper's scraper/apify_facebook.py). Pages, groups, profiles and
search results are behind a login wall or client-rendered, so Apify is the
only path.

Kinds, read off the stored URL: group (/groups/<slug> or a /share/g/<code>
share link), search (/search/top/?q=), profile (/people/<name>/<id>,
/profile.php?id=<id>, or a vanity URL carrying the `fb_kind=profile` marker
source_types.py adds when an operator picks "profile" for a bare slug), and
page (any other vanity URL). The marker is stripped before a URL reaches an
actor.

Two actor families answer differently: apify/facebook-posts-scraper and
apify/facebook-groups-scraper use url/text/time(ISO)/user.name;
cleansyntax/facebook-profile-posts-scraper uses url/message/
timestamp(Unix epoch)/author.name - hence the aliases below.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlencode, urlparse

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import normalize_published, now_iso


def facebook_kind(url):
    parsed = urlparse(url or "")
    path = (parsed.path or "").rstrip("/")
    query = parse_qs(parsed.query)
    if path.startswith("/groups/") or path.startswith("/share/g/"):
        return "group"
    if path.startswith("/search"):
        return "search"
    if path == "/profile.php" and (query.get("id") or [""])[0].strip():
        return "profile"
    if path.startswith("/people/"):
        return "profile"
    if not path:
        return None
    if (query.get("fb_kind") or [""])[0].strip().lower() == "profile":
        return "profile"
    return "page"


def facebook_search_query(url):
    return (parse_qs(urlparse(url or "").query).get("q") or [""])[0].strip()


def actor_target_url(url):
    """`url` without the fb_kind marker (never a real Facebook parameter)."""
    parsed = urlparse(url or "")
    query = {k: v for k, v in parse_qs(parsed.query).items() if k != "fb_kind"}
    return parsed._replace(query=urlencode(query, doseq=True)).geturl()


def _post_url(post):
    return (post.get("url") or post.get("postUrl") or post.get("facebookUrl") or post.get("link") or "").strip()


def _post_text(post):
    return (post.get("text") or post.get("message") or post.get("content") or post.get("caption") or "").strip()


def _post_author(post):
    def nested(key):
        value = post.get(key)
        return value if isinstance(value, dict) else {}

    return (
        post.get("pageName") or post.get("groupName") or post.get("authorName")
        or nested("user").get("name") or nested("author").get("name")
        or nested("page").get("name") or nested("group").get("name") or ""
    ).strip()


def _published_value(post):
    raw = post.get("time") or post.get("date") or post.get("publishedAt")
    if raw:
        return raw
    timestamp = post.get("timestamp")
    if isinstance(timestamp, (int, float)):
        return normalize_published(timestamp)[0]
    return timestamp


def _article_from_post(post, source_url, source_name):
    if not isinstance(post, dict):
        return None
    url, text = _post_url(post), _post_text(post)
    if not url or not text:
        return None
    author_name = _post_author(post)
    return {
        "url": url,
        "source": "facebook.com",
        "source_url": source_url,
        "source_name": source_name,
        "title": author_name or "Facebook post",
        "author": author_name or None,
        "published": _published_value(post),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_facebook",
    }


def articles_from_posts(posts, source_url, source_name):
    return [a for a in (_article_from_post(p, source_url, source_name) for p in posts or []) if a]


def apify_facebook_page_posts(page_url, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_FACEBOOK_PAGES_ACTOR,
        {"startUrls": [{"url": actor_target_url(page_url)}], "resultsLimit": limit(max_items, config.APIFY_FACEBOOK_MAX_POSTS)},
        actor_label="Facebook page posts",
        timeout=config.APIFY_FACEBOOK_PAGES_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)


def apify_facebook_group_posts(group_url, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_FACEBOOK_GROUPS_ACTOR,
        {"startUrls": [{"url": actor_target_url(group_url)}], "resultsLimit": limit(max_items, config.APIFY_FACEBOOK_MAX_POSTS)},
        actor_label="Facebook group posts",
        timeout=config.APIFY_FACEBOOK_GROUPS_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)


def apify_facebook_profile_posts(profile_url, source_url, source_name, max_items=None):
    # This actor is slow (~55s for 5 posts), hence its own smaller cap.
    posts = run_actor_sync(
        config.APIFY_FACEBOOK_PROFILE_ACTOR,
        {
            "endpoint": "profile_posts_by_url",
            "urls_text": actor_target_url(profile_url),
            "max_posts": limit(max_items, config.APIFY_FACEBOOK_PROFILE_MAX_POSTS),
        },
        actor_label="Facebook profile posts",
        timeout=config.APIFY_FACEBOOK_PROFILE_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)


def apify_facebook_search_posts(query, source_url, source_name, max_items=None):
    posts = run_actor_sync(
        config.APIFY_FACEBOOK_SEARCH_ACTOR,
        {"endpoint": "search_posts_by_keyword", "keywords_text": query,
         "max_posts": limit(max_items, config.APIFY_FACEBOOK_MAX_POSTS)},
        actor_label="Facebook search",
        timeout=config.APIFY_FACEBOOK_SEARCH_TIMEOUT_SECONDS,
    )
    return articles_from_posts(posts, source_url, source_name)
