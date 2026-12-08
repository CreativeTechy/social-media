"""GDELT DOC 2.0 search for the News Collector (opt-in: NEWS_COLLECTOR_GDELT).

The part of strata-scraper's scraper/gdelt.py the collector uses: one OR
query over a topic's English terms inside the briefing day's absolute UTC
window. Free and keyless, but rate limited (one request every few seconds),
so requests are spaced process-wide. Best-effort: any failure is [].

GDELT matches English terms against its machine translations of non-English
coverage, so no language filter is applied.
"""

from __future__ import annotations

import threading
import time
from datetime import timezone

import requests

GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
# GDELT states "one every 5 seconds" but has been observed 429-ing at exactly
# that spacing; keep a margin.
MIN_REQUEST_INTERVAL_SECONDS = 8.0
_last_request_at = 0.0
_throttle_lock = threading.Lock()


def _throttle():
    global _last_request_at
    with _throttle_lock:
        wait = MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def _quote(term) -> str:
    term = str(term or "").replace('"', "").strip()
    return f'"{term}"' if " " in term else term


def build_query(terms) -> str:
    if isinstance(terms, str):
        terms = [terms]
    parts = [_quote(term) for term in terms or [] if str(term or "").strip()]
    if len(parts) > 1:
        return "(" + " OR ".join(parts) + ")"
    return parts[0] if parts else ""


def _gdelt_datetime(value) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.strftime("%Y%m%d%H%M%S")


def gdelt_search(terms, *, max_records: int = 40, start=None, end=None) -> list[dict]:
    """[{"url", "title", "seendate", "domain"}] for any of `terms`."""
    query = build_query(terms)
    if not query:
        return []
    params = {
        "query": query,
        "mode": "artlist",
        "format": "json",
        "maxrecords": max(1, min(int(max_records), 250)),
        "sort": "hybridrel",
    }
    if start is not None:
        params["startdatetime"] = _gdelt_datetime(start)
    if end is not None:
        params["enddatetime"] = _gdelt_datetime(end)
    _throttle()
    try:
        resp = requests.get(
            GDELT_DOC_URL,
            params=params,
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return []
    results = []
    for item in (data or {}).get("articles") or []:
        link = (item.get("url") or "").strip()
        if link:
            results.append({
                "url": link,
                "title": item.get("title") or "",
                "seendate": item.get("seendate") or "",
                "domain": (item.get("domain") or "").strip().lower(),
            })
    return results
