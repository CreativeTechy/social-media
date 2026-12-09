"""SSRF-safe HTTP fetching for Under Scope.

Only reached when a check opted in to external providers and the operator
enabled fetching (see providers.py). A user pastes a URL and this app
fetches it (and whatever pages a reverse image search turns up) - so every
hop is checked by ssrf_guard, redirects included: `requests` would
otherwise follow a public URL's 302 to an internal address without asking.
"""

from __future__ import annotations

from urllib.parse import urljoin

import requests

import config
from ssrf_guard import UnsafeUrlError, check_url_is_safe

MAX_REDIRECTS = 5


class FetchTooLarge(Exception):
    """The response body exceeded the caller's byte limit."""


def safe_get(url: str, *, timeout: float = 20, stream: bool = False, headers: dict | None = None):
    """GET `url`, following up to MAX_REDIRECTS redirects, each one checked
    against ssrf_guard. Returns the final `requests.Response`. Raises
    UnsafeUrlError for a blocked hop and requests exceptions for network errors."""
    merged = {"User-Agent": config.VERIFY_HTTP_USER_AGENT, "Accept-Language": "en,ar;q=0.8"}
    merged.update(headers or {})
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        check_url_is_safe(current)
        resp = requests.get(current, timeout=timeout, stream=stream, headers=merged, allow_redirects=False)
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                raise requests.HTTPError(f"Redirect without a Location header from {current}")
            current = urljoin(current, location)
            continue
        return resp
    raise UnsafeUrlError("Too many redirects.")


def download_bytes(url: str, *, max_bytes: int, timeout: float = 30, headers: dict | None = None) -> tuple[bytes, str, str]:
    """Download `url` into memory, refusing anything over `max_bytes`.
    Returns (body, content_type, final_url)."""
    resp = safe_get(url, timeout=timeout, stream=True, headers=headers)
    try:
        resp.raise_for_status()
        declared = resp.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise FetchTooLarge(f"{declared} bytes")
        chunks, total = [], 0
        for chunk in resp.iter_content(64 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise FetchTooLarge(f">{max_bytes} bytes")
            chunks.append(chunk)
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return b"".join(chunks), content_type, resp.url
    finally:
        resp.close()


def fetch_html(url: str, *, timeout: float = 15, max_bytes: int = 3 * 1024 * 1024) -> str | None:
    """Best-effort page fetch for evidence/provenance. None on any failure."""
    try:
        body, content_type, _ = download_bytes(url, max_bytes=max_bytes, timeout=timeout)
    except (UnsafeUrlError, FetchTooLarge, requests.RequestException, ValueError, OSError):
        return None
    if content_type and "html" not in content_type and "xml" not in content_type and "text" not in content_type:
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("latin-1", errors="replace")
