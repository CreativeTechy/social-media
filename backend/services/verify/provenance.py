"""Source Trace: turn reverse-search hits into "where did this first appear".

Reverse search only returns pages, not dates - so the strongest matches are
fetched and dated (pages.py - only with VERIFY_PAGE_FETCH_ENABLED for a check
that opted in; otherwise the hits stay undated), then ranked oldest first.
The oldest dated page with a full match is the *earliest known appearance*,
which is the closest the open web gets to "the real source". It is labelled
that way on purpose: an older copy may exist that no index has seen.

It also flags the most common misinformation pattern that AI detection alone
can't see - a real picture reposted long after (and about something other
than) the event it shows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import pages as pages_mod

MAX_PAGES_TO_FETCH = 10
# How much older than the post sharing it a picture must be to call it reused.
REUSE_THRESHOLD_DAYS = 7
# With no post date to compare against, "already online this long" is the flag.
PREVIOUSLY_PUBLISHED_DAYS = 30


def build_provenance(reverse: dict | None, *, origin: dict | None = None, now: datetime | None = None,
                     fetch=pages_mod.extract_pages) -> dict:
    now = now or datetime.now(timezone.utc)
    origin = origin or {}
    if not reverse:
        return {"available": False, "appearances": [], "earliest": None, "context_flag": None}
    hits = reverse.get("pages") or []
    rank = {"full": 0, "partial": 1, "similar": 2}
    candidates = sorted(hits, key=lambda p: rank.get(p.get("match"), 3))[:MAX_PAGES_TO_FETCH]
    fetched = {p["url"]: p for p in fetch([c["url"] for c in candidates])}

    appearances = []
    for hit in candidates:
        page = fetched.get(hit["url"]) or {}
        appearances.append({
            "url": hit["url"],
            "title": page.get("title") or hit.get("title") or "",
            "domain": page.get("domain") or pages_mod.domain_of(hit["url"]),
            "sitename": page.get("sitename"),
            "date": page.get("date"),
            "match": hit.get("match"),
            "trusted": bool(page.get("trusted")),
        })
    # Unfetched remainder still listed (undated) so the user sees every hit.
    seen = {a["url"] for a in appearances}
    for hit in hits:
        if hit["url"] not in seen:
            appearances.append({"url": hit["url"], "title": hit.get("title") or "", "domain": pages_mod.domain_of(hit["url"]),
                                "sitename": None, "date": None, "match": hit.get("match"), "trusted": False})

    dated = [a for a in appearances if a["date"] and a["match"] in ("full", "partial")]
    dated.sort(key=lambda a: (a["date"], 0 if a["trusted"] else 1))
    earliest = dated[0] if dated else None
    appearances.sort(key=lambda a: (a["date"] is None, a["date"] or "", rank.get(a["match"], 3)))

    return {
        "available": True,
        "provider": reverse.get("provider"),
        "error": reverse.get("error"),
        "best_guess": reverse.get("best_guess") or [],
        "entities": reverse.get("entities") or [],
        "appearances": appearances,
        "earliest": earliest,
        "trusted_appearances": [a for a in appearances if a["trusted"]][:5],
        "context_flag": context_flag(earliest, origin, now=now),
        "total_matches": len(hits),
    }


def context_flag(earliest: dict | None, origin: dict | None, *, now: datetime | None = None) -> dict | None:
    """Is this media older than the post sharing it? Depends on the post
    (`origin.posted_at`), not only on the file - so a result reused from an
    earlier check on the same bytes must have it recomputed for its own post."""
    if not earliest:
        return None
    now = now or datetime.now(timezone.utc)
    earliest_dt = pages_mod.parse_date(earliest.get("date"))
    posted_dt = pages_mod.parse_date((origin or {}).get("posted_at"))
    if posted_dt and earliest_dt and posted_dt - earliest_dt > timedelta(days=REUSE_THRESHOLD_DAYS):
        return {"type": "older_than_post", "days": (posted_dt - earliest_dt).days}
    if not posted_dt and earliest_dt and now - earliest_dt > timedelta(days=PREVIOUSLY_PUBLISHED_DAYS):
        return {"type": "previously_published", "days": (now - earliest_dt).days}
    return None
