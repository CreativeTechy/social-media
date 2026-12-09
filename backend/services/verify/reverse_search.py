"""Reverse image search: where else on the web does this picture appear?

Normalized output, whatever the vendor:

    {"provider": "...", "pages": [{"url", "title", "match": "full"|"partial"|"similar"}],
     "best_guess": [labels], "entities": [names], "error": str | None}

- Google Cloud Vision "Web Detection" accepts the image bytes, so it works
  for uploads and video keyframes alike.
- SerpApi's Google Lens engine needs a public image URL, so it can only run
  when the media came from a link (`IngestedMedia.source_url`).
"""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path

import requests

import config

logger = logging.getLogger(__name__)

VISION_URL = "https://vision.googleapis.com/v1/images:annotate"
SERPAPI_URL = "https://serpapi.com/search.json"
MAX_PAGES = 25


def _result(provider, pages=None, best_guess=None, entities=None, error=None):
    return {"provider": provider, "pages": pages or [], "best_guess": best_guess or [],
            "entities": entities or [], "error": error}


def parse_vision(payload: dict) -> dict:
    try:
        response = (payload.get("responses") or [{}])[0]
    except (AttributeError, IndexError):
        return _result("google_vision", error="Unexpected Vision response.")
    if response.get("error"):
        return _result("google_vision", error=response["error"].get("message"))
    web = response.get("webDetection") or {}
    pages = []
    for page in web.get("pagesWithMatchingImages") or []:
        url = page.get("url")
        if not url:
            continue
        match = "full" if page.get("fullMatchingImages") else "partial" if page.get("partialMatchingImages") else "similar"
        pages.append({"url": url, "title": _strip_tags(page.get("pageTitle") or ""), "match": match})
    best_guess = [b.get("label") for b in web.get("bestGuessLabels") or [] if b.get("label")]
    entities = [e.get("description") for e in web.get("webEntities") or [] if e.get("description") and (e.get("score") or 0) >= 0.5]
    return _result("google_vision", pages=pages[:MAX_PAGES], best_guess=best_guess, entities=entities[:10])


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()


def _vision(path: Path, _source_url: str | None) -> dict:
    body = {
        "requests": [{
            "image": {"content": base64.b64encode(path.read_bytes()).decode("ascii")},
            "features": [{"type": "WEB_DETECTION", "maxResults": 50}],
        }]
    }
    resp = requests.post(VISION_URL, params={"key": config.GOOGLE_VISION_API_KEY}, json=body, timeout=60)
    try:
        payload = resp.json()
    except ValueError:
        return _result("google_vision", error=f"HTTP {resp.status_code}")
    if not resp.ok:
        return _result("google_vision", error=(payload.get("error") or {}).get("message") or f"HTTP {resp.status_code}")
    return parse_vision(payload)


def parse_serpapi_lens(payload: dict) -> dict:
    if payload.get("error"):
        return _result("serpapi", error=payload["error"])
    pages = []
    for item in payload.get("visual_matches") or []:
        if item.get("link"):
            pages.append({"url": item["link"], "title": item.get("title") or "", "match": "similar",
                          "source": item.get("source")})
    for item in payload.get("exact_matches") or []:
        if item.get("link"):
            pages.insert(0, {"url": item["link"], "title": item.get("title") or "", "match": "full",
                             "source": item.get("source")})
    best_guess = [k.get("title") for k in payload.get("knowledge_graph") or [] if isinstance(k, dict) and k.get("title")]
    return _result("serpapi", pages=pages[:MAX_PAGES], best_guess=best_guess[:3])


def _serpapi(_path: Path, source_url: str | None) -> dict:
    if not source_url:
        return _result("serpapi", error="Google Lens search needs a public image URL; uploads can't be searched with this provider.")
    resp = requests.get(
        SERPAPI_URL,
        params={"engine": "google_lens", "url": source_url, "api_key": config.SERPAPI_API_KEY},
        timeout=60,
    )
    try:
        payload = resp.json()
    except ValueError:
        return _result("serpapi", error=f"HTTP {resp.status_code}")
    return parse_serpapi_lens(payload)


_PROVIDERS = {"google_vision": _vision, "serpapi": _serpapi}


def reverse_search(path: Path, source_url: str | None = None, provider: str | None = None) -> dict | None:
    """Run `provider` (google_vision | serpapi). None = no provider."""
    if not provider or provider not in _PROVIDERS:
        return None
    try:
        return _PROVIDERS[provider](path, source_url)
    except requests.RequestException as exc:
        logger.warning("Reverse search %s failed: %s", provider, exc.__class__.__name__)  # text can carry ?key=
        return _result(provider, error=f"Request failed: {exc.__class__.__name__}")


def merge(results: list[dict]) -> dict | None:
    """Combine per-keyframe searches, keeping each page once at its strongest match."""
    results = [r for r in results if r]
    if not results:
        return None
    rank = {"full": 0, "partial": 1, "similar": 2}
    pages: dict[str, dict] = {}
    for result in results:
        for page in result.get("pages") or []:
            current = pages.get(page["url"])
            if current is None or rank.get(page["match"], 3) < rank.get(current["match"], 3):
                pages[page["url"]] = page
    ordered = sorted(pages.values(), key=lambda p: rank.get(p["match"], 3))
    errors = [r["error"] for r in results if r.get("error")]
    best = []
    for r in results:
        for label in r.get("best_guess") or []:
            if label not in best:
                best.append(label)
    entities = []
    for r in results:
        for e in r.get("entities") or []:
            if e not in entities:
                entities.append(e)
    return _result(results[0]["provider"], pages=ordered[:MAX_PAGES], best_guess=best[:5], entities=entities[:10],
                   error=errors[0] if errors and not ordered else None)
