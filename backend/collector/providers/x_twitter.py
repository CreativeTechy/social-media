"""Single X/Twitter post hydration through the public api.fxtwitter.com.

Ported from strata-scraper's source_rss.py `_hydrate_tweet`. x.com serves
posts as a client-rendered shell, so a status URL (from a `tweet` source or
a link found on a `username` page) is read from fxtwitter's JSON instead.
Gated by COLLECTION_X_ENABLED. Only the post's handle and id are sent.
"""

from __future__ import annotations

import logging

import requests

import config
from collector.providers.common import TWEET_STATUS_RE, now_iso, redact

logger = logging.getLogger(__name__)

FXTWITTER_URL = "https://api.fxtwitter.com/{handle}/status/{tweet_id}"


def article_from_fxtwitter(payload, handle: str, tweet_id: str, source_url: str | None = None) -> dict | None:
    tweet = (payload or {}).get("tweet") or {}
    text = (tweet.get("text") or "").strip()
    if not text:
        return None
    author = (tweet.get("author") or {}).get("screen_name") or handle
    return {
        "url": tweet.get("url") or f"https://x.com/{handle}/status/{tweet_id}",
        "source": f"x.com/{author}",
        "source_url": source_url,
        "title": f"@{author}",
        "author": author,
        "published": tweet.get("created_at") or tweet.get("created_timestamp"),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "fxtwitter",
    }


def hydrate_tweet(url: str) -> dict | None:
    """The post at `url` as an article dict, or None (not a status URL,
    deleted/protected, fxtwitter unavailable, or X collection disabled)."""
    if not config.COLLECTION_X_ENABLED:
        return None
    match = TWEET_STATUS_RE.search(url or "")
    if not match:
        return None
    handle, tweet_id = match.groups()
    try:
        resp = requests.get(
            FXTWITTER_URL.format(handle=handle, tweet_id=tweet_id),
            headers={"User-Agent": config.COLLECTION_USER_AGENT},
            timeout=15,
        )
        if not resp.ok:
            return None
        return article_from_fxtwitter(resp.json(), handle, tweet_id, url)
    except Exception as exc:
        logger.info("fxtwitter lookup failed for %s: %s", url, redact(exc))
        return None
