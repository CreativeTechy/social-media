"""Apify tweet search, for `keyword` and `hashtag` sources (ported from
strata-scraper's scraper/apify_twitter.py). X serves hashtag/search pages as
a client-rendered shell with no tweets in the HTML; Apify's tweet-search
actor returns full tweet text in its dataset."""

from __future__ import annotations

import config
from collector.providers.apify_common import limit, run_actor_sync
from collector.providers.common import now_iso


def _article_from_tweet(tweet, source_url, source_name):
    if not isinstance(tweet, dict):
        return None
    url = (tweet.get("url") or tweet.get("twitterUrl") or "").strip()
    text = (tweet.get("fullText") or tweet.get("text") or "").strip()
    if not url or not text:
        return None
    author = tweet.get("author") or {}
    handle = (author.get("userName") or author.get("username") or "").strip()
    return {
        "url": url,
        "source": f"x.com/{handle}" if handle else "x.com",
        "source_url": source_url,
        "source_name": source_name,
        "title": f"@{handle}" if handle else (author.get("name") or "Tweet"),
        "author": handle or (author.get("name") or "").strip() or None,
        "published": tweet.get("createdAt"),
        "text": text,
        "fetched_at": now_iso(),
        "provider": "apify_twitter",
    }


def articles_from_tweets(tweets, source_url, source_name):
    return [a for a in (_article_from_tweet(t, source_url, source_name) for t in tweets or []) if a]


def apify_twitter_search_posts(query, source_url, source_name, max_items=None):
    """Tweets matching a keyword or "#hashtag" across X."""
    tweets = run_actor_sync(
        config.APIFY_TWITTER_SEARCH_ACTOR,
        {"searchTerms": [query], "maxItems": limit(max_items, config.APIFY_TWITTER_MAX_TWEETS), "sort": "Latest"},
        actor_label="Twitter/X tweet search",
        timeout=config.APIFY_TWITTER_SEARCH_TIMEOUT_SECONDS,
    )
    return articles_from_tweets(tweets, source_url, source_name)
