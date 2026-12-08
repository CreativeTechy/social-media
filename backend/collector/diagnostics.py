"""Per-source fetch diagnostics: what a run records about each source.

Ported from strata-scraper's services/pipeline/source_diagnostics.py and the
spider's `_describe_blocked_response`. There the spider wrote a side-channel
file that a later stage merged into the run; here the spider keeps the same
facts in memory and crawl.finalize_sources() writes them straight onto the
run's `collection_run_sources` row (http_status, network_blocked,
fetch_note, error and the duplicate / content_filtered / date_filtered /
item_errors / rejected counters).

Notes are plain language and short: response headers and body previews go
to the log only (strata-scraper stripped them before showing a note too),
and every note passes through providers.common.redact().
"""

from __future__ import annotations

import re

from collector.providers.common import redact

MAX_NOTE_LENGTH = 600
EMPTY_FETCH_NOTE = "Returned 0 articles."

# Response headers worth logging on a blocked fetch: which anti-bot/CDN
# vendor issued the block, and any back-off hint.
_BLOCK_DETAIL_HEADERS = (
    b"Server", b"Via", b"CF-RAY", b"cf-mitigated", b"Retry-After",
    b"WWW-Authenticate", b"X-Robots-Tag", b"Content-Type", b"X-Cache",
)


def describe_blocked_response(response) -> str:
    """Full detail for a refused response (for the log): the headers that
    identify the blocking vendor plus a short body preview."""
    headers = {}
    for name in _BLOCK_DETAIL_HEADERS:
        value = response.headers.get(name)
        if value is not None:
            headers[name.decode("ascii", "ignore")] = value.decode("utf-8", "ignore")
    try:
        body_preview = response.text[:300].strip().replace("\n", " ")
    except Exception:  # binary body: no preview
        body_preview = ""
    parts = [f"HTTP {response.status} for {response.url}."]
    if headers:
        parts.append(f"Headers: {headers}.")
    if body_preview:
        parts.append(f"Body preview: {body_preview!r}")
    return redact(" ".join(parts), limit=2000)


def clean_detail(value) -> str:
    """A note without response headers or HTML previews, bounded."""
    text = " ".join(str(value or "").split())
    text = re.split(r"\s+(?:Headers|Body preview):", text, maxsplit=1, flags=re.IGNORECASE)[0]
    return redact(text, limit=MAX_NOTE_LENGTH)


def _filter_breakdown(stats) -> str:
    stats = stats or {}
    parts = []
    labels = (
        ("duplicate", "duplicate"),
        ("content_filtered", "not an article"),
        ("date_filtered", "outside the project's dates"),
        ("item_errors", "could not be fetched"),
        ("rejected", "rejected by ingestion"),
    )
    for key, label in labels:
        count = int(stats.get(key) or 0)
        if count:
            parts.append(f"{count} {label}")
    return ", ".join(parts)


def build_fetch_note(note: dict | None, observations: int, stats=None) -> str | None:
    """Plain-language note for one source's row. A network block or HTTP
    error first, then the notes the collector recorded (a skipped provider,
    a provider failure, an unavailable channel...), then "Returned 0
    articles." with what was filtered out. None for a healthy source."""
    note = note or {}
    detail = "; ".join(clean_detail(text) for text in note.get("notes") or [] if text)
    status = note.get("http_status")
    if note.get("network_blocked"):
        base = (f"Blocked (HTTP {status}) - likely anti-bot protection against this server's network, "
                "not a problem with the source itself.")
        return clean_detail(f"{base} {detail}" if detail else base)
    if status and int(status) >= 400 and note.get("root_failed"):
        base = f"HTTP {status} - the source's page could not be fetched."
        return clean_detail(f"{base} {detail}" if detail else base)
    if detail:
        if not observations:
            breakdown = _filter_breakdown(stats)
            if breakdown:
                detail = f"{detail} ({breakdown})"
        return clean_detail(detail)
    if not observations:
        breakdown = _filter_breakdown(stats)
        return f"{EMPTY_FETCH_NOTE[:-1]} ({breakdown})." if breakdown else EMPTY_FETCH_NOTE
    return None
