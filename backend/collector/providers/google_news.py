"""Google News RSS search: feed URLs and redirect-link decoding.

A `keyword` source stores a Google News RSS search URL
(`news.google.com/rss/search?q=...`, see services/collection/source_types.py).
Each `<item><link>` in that feed is a news.google.com redirect wrapper, not
the publisher's URL; fetching it returns a short interstitial. The link is
decoded with googlenewsdecoder (ported from strata-scraper's
integrations/extraction/google_news.py and source_rss.py), which itself talks
to news.google.com only. Gated by COLLECTION_GOOGLE_NEWS_ENABLED.
"""

from __future__ import annotations

import logging
from urllib.parse import parse_qs, quote_plus, urlparse

import config
from collector.providers.common import host_of, redact

logger = logging.getLogger(__name__)

GOOGLE_NEWS_HOST = "news.google.com"


def is_google_news_link(url) -> bool:
    return host_of(url) == GOOGLE_NEWS_HOST


def search_feed_url(term: str) -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(term.strip())}"


def search_term(url) -> str:
    """The `q` of a Google News search URL ("" otherwise)."""
    parsed = urlparse(str(url or ""))
    if host_of(url) != GOOGLE_NEWS_HOST:
        return ""
    return (parse_qs(parsed.query).get("q") or [""])[0].strip()


def decoded_url(result) -> str | None:
    """The publisher URL from a gnewsdecoder result. Older releases report
    success as `status`, 0.2.x as `success` - accept either."""
    if not isinstance(result, dict):
        return None
    if not (result.get("success") or result.get("status")):
        return None
    url = result.get("decoded_url")
    return url if isinstance(url, str) and url.strip() else None


def resolve_link(wrapped_url: str) -> str | None:
    """Decode one news.google.com/rss/articles/<id> link (a blocking network
    round trip to news.google.com). None when disabled, the decoder isn't
    installed, or decoding fails - the caller skips that link rather than
    following an interstitial."""
    if not config.COLLECTION_GOOGLE_NEWS_ENABLED:
        return None
    try:
        from googlenewsdecoder import gnewsdecoder
    except Exception:  # optional dependency (requirements-collector.txt)
        logger.warning("googlenewsdecoder is not installed; Google News links cannot be resolved.")
        return None
    try:
        result = gnewsdecoder(wrapped_url, interval=1)
    except Exception as exc:
        logger.debug("Google News link decode failed for %s: %s", wrapped_url, redact(exc))
        return None
    return decoded_url(result)
