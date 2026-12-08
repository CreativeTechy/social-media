"""Shared helpers for the collection providers: URL shapes, publish-date
normalization and secret redaction."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from urllib.parse import urlparse

import config

# An individual post on x.com/twitter.com: (handle, status id).
TWEET_STATUS_RE = re.compile(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status/(\d+)")

# Redirect statuses a `t.me/s/<channel>` preview answers with when the
# channel is private, not a channel, or missing (requests are made with
# redirects disabled so this is what the spider sees).
TELEGRAM_UNAVAILABLE_STATUSES = (301, 302, 303, 307, 308)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_tweet_url(url) -> bool:
    return bool(TWEET_STATUS_RE.search(str(url or "")))


def is_telegram_channel_unavailable(status) -> bool:
    return status in TELEGRAM_UNAVAILABLE_STATUSES


def is_reddit_blocked_payload(payload) -> bool:
    """True when a Reddit JSON response is an error/interstitial rather than
    a Listing (private, banned or quarantined communities, blocked requests)."""
    if not isinstance(payload, dict):
        return False
    if "error" in payload:
        return True
    return str(payload.get("reason") or "").strip().lower() in {"private", "banned", "quarantined"}


def host_of(url) -> str:
    host = (urlparse(str(url or "").strip()).netloc or "").lower()
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


# --- Publish dates -----------------------------------------------------------
# Providers report dates in several shapes. They are passed on as written
# whenever timestamps.parse_published() can read them (ingestion parses
# `published` itself); only shapes it cannot read are rewritten to ISO 8601:
# Unix epochs (Reddit, Facebook profile actor), X's "Mon Nov 30 08:15:00
# +0000 2026" (fxtwitter, the Apify tweet actor) and GDELT's 20261130T081500Z.
# `published_timezone` is the offset the provider stated, never guessed.

_TWITTER_FORMAT = "%a %b %d %H:%M:%S %z %Y"
_GDELT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T?(\d{2})(\d{2})(\d{2})Z?$")
_OFFSET_RE = re.compile(r"(?:([+-])(\d{2}):?(\d{2})|(?<![A-Za-z])(Z|UTC|GMT))\s*$", re.I)


def _epoch_iso(value) -> str | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 10_000_000_000:  # milliseconds
        number /= 1000.0
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _offset_label(text: str) -> str | None:
    match = _OFFSET_RE.search(text)
    if not match:
        return None
    if match.group(4):
        return "UTC"
    sign, hours, minutes = match.group(1), match.group(2), match.group(3)
    if hours == "00" and minutes == "00":
        return "UTC"
    return f"{sign}{hours}:{minutes}"


def normalize_published(value) -> tuple[str | None, str | None]:
    """(published, published_timezone) for a provider's raw date value."""
    if value is None or value == "":
        return None, None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.isoformat(), None
        return value.isoformat(), _offset_label(value.isoformat())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        iso = _epoch_iso(value)
        return (iso, "UTC") if iso else (None, None)
    text = str(value).strip()
    if not text:
        return None, None
    if re.fullmatch(r"\d{9,13}(?:\.\d+)?", text):
        iso = _epoch_iso(text)
        return (iso, "UTC") if iso else (text, None)
    gdelt = _GDELT_RE.match(text)
    if gdelt:
        y, mo, d, h, mi, s = gdelt.groups()
        return f"{y}-{mo}-{d}T{h}:{mi}:{s}+00:00", "UTC"
    try:
        parsed = datetime.strptime(text, _TWITTER_FORMAT)
        iso = parsed.isoformat()
        return iso, _offset_label(iso)
    except ValueError:
        pass
    return text, _offset_label(text)


# --- Secrets -----------------------------------------------------------------

def _secrets() -> list[str]:
    values = [
        config.APIFY_API_TOKEN,
        config.REDDIT_OAUTH_CLIENT_SECRET,
        config.REDDIT_OAUTH_CLIENT_ID,
        config.SCRAPE_PROXY_URL,
        config.REDDIT_PROXY_URL,
        config.TELEGRAM_PROXY_URL,
    ]
    out = []
    for value in values:
        value = str(value or "").strip()
        if len(value) >= 4:
            out.append(value)
            # A proxy's embedded credentials can surface on their own.
            parsed = urlparse(value)
            if parsed.password:
                out.append(parsed.password)
    return sorted(set(out), key=len, reverse=True)


_TOKEN_PARAM_RE = re.compile(r"((?:token|access_token|api_key|apikey|key|secret)=)[^&\s'\"]+", re.I)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I)


def redact(text, limit: int = 500) -> str:
    """`text` with every configured credential (and anything shaped like one)
    masked - for run notes, errors and logs."""
    out = str(text or "")
    for secret in _secrets():
        out = out.replace(secret, "***")
    out = _TOKEN_PARAM_RE.sub(r"\1***", out)
    out = _BEARER_RE.sub(r"\1***", out)
    out = " ".join(out.split())
    if limit and len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out
