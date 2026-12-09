"""Evidence-based channel finding for one competitor.

Ported from strata-scraper's services/competitors/channel_finder.py. A
competitor's LinkedIn, Threads, Facebook, Instagram and X handles come from
something observable, in decreasing order of trust:

1. **The competitor's own website** - a company's homepage/contact page nearly
   always links its official profiles (`website_social_channels`). Confidence 1.0.
2. **Web search** - one `site:` query per platform, keeping only hits whose
   profile URL actually looks like a brand profile and whose handle or snippet
   matches the company name (`search_social_channels`). A handle that matches
   the name is `valid`; a hit that only matches in its title/snippet is
   `pending` so a person confirms it before it is collected.
3. **X handles are existence-checked** against fxtwitter's user endpoint
   (`verify_x_handle`) - x.com itself answers 200 for any handle to a
   logged-out client, so a plain reachability probe proves nothing.

Online, and each tier opt-in (see config's "Online competitor workflow"
block): every HTTP request goes through services/projects/project_discovery_web
(SSRF-checked on every redirect hop, size-capped, one stubbable seam), the
website is fetched only with PROJECT_DISCOVERY_RESOLVE_URLS on, and fxtwitter
is asked only with PROJECT_DISCOVERY_VERIFY_X_HANDLES on. The only things sent
anywhere are the competitor's name and website. A failed fetch or search just
yields fewer candidates, never an exception.
"""

from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import config
from services.projects import project_discovery_web as web

SOCIAL_PLATFORMS = ("x", "linkedin", "facebook", "instagram", "threads")
# Platforms whose handle is never taken from the model's memory; they come
# from the website or web search only.
SEARCH_ONLY_PLATFORMS = ("linkedin", "facebook", "instagram", "threads")

# Site: query per platform. LinkedIn is limited to company pages - a personal
# /in/ profile is not the brand's channel.
_SEARCH_SITE = {
    "x": "x.com",
    "linkedin": "linkedin.com/company",
    "facebook": "facebook.com",
    "instagram": "instagram.com",
    "threads": "threads.com",
}

_PAGE_PATHS = ("", "/contact", "/about", "/contact-us")

_X_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_FB_HANDLE = re.compile(r"^[A-Za-z0-9.\-]{3,80}$")
_IG_HANDLE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_THREADS_HANDLE = re.compile(r"^@[A-Za-z0-9._]{1,30}$")
_SLUG = re.compile(r"^[A-Za-z0-9\-_%.]{2,100}$")

_X_RESERVED = {
    "share", "intent", "home", "i", "search", "hashtag", "explore", "login",
    "signup", "settings", "privacy", "tos", "about", "messages", "notifications",
    "compose", "widgets", "download", "status", "who_to_follow",
}
_FB_RESERVED = {
    "sharer", "sharer.php", "share", "share.php", "dialog", "plugins", "tr", "login",
    "policies", "privacy", "help", "groups", "events", "watch", "marketplace",
    "gaming", "hashtag", "pages", "public", "profile.php", "people", "photo",
    "photos", "video", "videos", "reel", "reels", "stories", "story.php",
    "permalink.php", "l.php", "ads", "business", "about", "legal", "careers",
    "recover", "home.php", "search", "settings", "friends", "fundraisers",
}
_IG_RESERVED = {
    "p", "reel", "reels", "explore", "accounts", "stories", "tv", "direct",
    "about", "legal", "developer", "web", "directory", "privacy", "press",
}


def _host(url: str) -> str:
    host = urlparse(str(url or "").strip()).netloc.lower().split("@")[-1].split(":")[0]
    for prefix in ("www.", "m.", "mobile.", "web.", "mbasic."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host


def classify_social_url(url: str) -> tuple[str, str, str] | None:
    """`(platform, canonical_url, handle)` when `url` is a brand-profile URL on a
    platform this app can collect, else None. Posts, share/intent links and
    platform chrome pages are rejected - only the profile itself qualifies.
    """
    raw = str(url or "").strip()
    if not raw:
        return None
    full = raw if "//" in raw else f"https://{raw}"
    parsed = urlparse(full)
    host = _host(full)
    segments = [s for s in parsed.path.split("/") if s]
    if not host or not segments:
        return None
    first = segments[0]

    if host in {"x.com", "twitter.com"}:
        if len(segments) != 1 or first.lower() in _X_RESERVED or not _X_HANDLE.match(first):
            return None
        return "x", f"https://x.com/{first}", first

    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        if first != "company" or len(segments) < 2 or not _SLUG.match(segments[1]):
            return None
        return "linkedin", f"https://www.linkedin.com/company/{segments[1]}", segments[1]

    if host in {"facebook.com", "fb.com"}:
        if len(segments) != 1 or first.lower() in _FB_RESERVED or not _FB_HANDLE.match(first):
            return None
        return "facebook", f"https://www.facebook.com/{first}", first

    if host == "instagram.com":
        if len(segments) != 1 or first.lower() in _IG_RESERVED or not _IG_HANDLE.match(first):
            return None
        return "instagram", f"https://www.instagram.com/{first}", first

    if host in {"threads.com", "threads.net"}:
        if len(segments) != 1 or not _THREADS_HANDLE.match(first):
            return None
        return "threads", f"https://www.threads.com/{first}", first.lstrip("@")

    return None


# --------------------------------------------------------------------------- #
# Name matching
# --------------------------------------------------------------------------- #

def _compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", str(text or "").casefold())


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", str(text or "").casefold()))


def domain_stem(website: str | None) -> str:
    """`mcdonalds` for `https://www.mcdonalds.co.uk/` - the brand part of a domain."""
    host = _host(website or "")
    parts = [p for p in host.split(".") if p]
    if len(parts) < 2:
        return _compact(parts[0]) if parts else ""
    index = -3 if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "gov", "edu"} else -2
    return _compact(parts[index])


def name_match_strength(
    names: list[str], handle: str, title: str = "", snippet: str = "", stem: str = "",
) -> int:
    """2 = the handle itself matches the company name (or its domain), 1 = only the
    surrounding title/snippet mentions the company, 0 = no evidence it's theirs."""
    handle_c = _compact(handle)
    text_tokens = _tokens(f"{title} {snippet}")

    def text_overlap(label: str) -> bool:
        tokens = _tokens(label)
        return bool(tokens) and len(tokens & text_tokens) >= max(1, (len(tokens) + 1) // 2)

    labels = [n for n in names if n]
    for label in labels:
        label_c = _compact(label)
        if not label_c or not handle_c or len(label_c) < 3:
            continue
        contained = label_c in handle_c or (len(handle_c) >= 4 and handle_c in label_c)
        # A short brand inside a much longer handle ("apple" in "applebees")
        # needs the page text to agree before it counts as a strong match.
        if contained and (abs(len(handle_c) - len(label_c)) <= 6 or text_overlap(label)):
            return 2
    if stem and len(stem) >= 4 and handle_c and stem in handle_c:
        return 2
    return 1 if any(text_overlap(label) for label in labels) else 0


# --------------------------------------------------------------------------- #
# 1. The competitor's own website
# --------------------------------------------------------------------------- #

def _fetch_html(url: str) -> str:
    """A page's HTML through the SSRF-guarded discovery fetch; "" when URL
    fetching is off, the URL is unsafe, or anything fails."""
    if not url or not config.PROJECT_DISCOVERY_RESOLVE_URLS:
        return ""
    return web.fetch_page_html(url)


_URL_IN_HTML = re.compile(r"https?://[^\s\"'<>\\)]+", re.IGNORECASE)


def social_links_in_html(html: str) -> Counter:
    """Brand-profile URLs found anywhere in a page (hrefs, JSON-LD `sameAs`, ...),
    counted so a link repeated in header and footer outranks a one-off mention."""
    found: Counter = Counter()
    for match in _URL_IN_HTML.findall((html or "").replace("\\/", "/")):
        classified = classify_social_url(match.split("#")[0].split("?")[0].rstrip("/.,;"))
        if classified:
            found[classified] += 1
    return found


def website_social_channels(website: str | None, names: list[str], log=None, fetch=None) -> list[dict]:
    """Official profiles linked from the company's own site. `names` are the
    company's known names, used only to decide whether a *second* profile on one
    platform (beyond the most-linked one) is plausibly theirs too.
    """
    log = log or (lambda _msg: None)
    fetch = fetch or _fetch_html
    site = str(website or "").strip()
    if not site:
        return []
    if "//" not in site:
        site = f"https://{site}"
    base = site.rstrip("/")

    counts: Counter = Counter()
    for suffix in _PAGE_PATHS:
        counts.update(social_links_in_html(fetch(base + suffix)))
        # Homepage first; only fetch the contact/about pages while a platform
        # is still missing.
        if {key[0] for key in counts} >= set(SOCIAL_PLATFORMS):
            break

    stem = domain_stem(site)
    channels: list[dict] = []
    for platform in SOCIAL_PLATFORMS:
        ranked = sorted(
            ((count, key) for key, count in counts.items() if key[0] == platform),
            key=lambda item: -item[0],
        )
        for position, (_count, (_p, url, handle)) in enumerate(ranked):
            if position and not name_match_strength(names, handle, stem=stem):
                continue
            channels.append({
                "platform": platform, "url": url, "handle": handle, "confidence": 1.0,
                "origin": "website", "validation_status": "valid",
                "validation_reason": "Linked from the company's own website.",
            })
    if channels:
        log(f"{names[0] if names else site}: found {len(channels)} social profile"
            f"{'' if len(channels) == 1 else 's'} linked from the company website.")
    return channels


# --------------------------------------------------------------------------- #
# 2. Web search, one query per platform
# --------------------------------------------------------------------------- #

def search_social_channels(
    names: list[str], website: str | None, search, log=None,
    platforms: tuple[str, ...] = SOCIAL_PLATFORMS,
) -> list[dict]:
    """Profiles found by a `site:` search per platform. `search(query)` returns
    `[{url, title, snippet}]`. A handle matching the company name is `valid`; a
    hit matching only in its title/snippet is `pending` for a person to confirm.
    """
    log = log or (lambda _msg: None)
    primary = names[0] if names else ""
    if not primary:
        return []
    stem = domain_stem(website)
    queries = {platform: f"{primary} site:{_SEARCH_SITE[platform]}" for platform in platforms}
    with ThreadPoolExecutor(max_workers=max(1, len(queries))) as pool:
        futures = {platform: pool.submit(search, query) for platform, query in queries.items()}

    channels: list[dict] = []
    for platform, future in futures.items():
        try:
            results = future.result() or []
        except Exception:
            results = []
        scored: list[tuple[int, int, dict, str, str]] = []
        for rank, hit in enumerate(results):
            classified = classify_social_url(hit.get("url") or "")
            if not classified or classified[0] != platform:
                continue
            _p, url, handle = classified
            strength = name_match_strength(
                names, handle, hit.get("title") or "", hit.get("snippet") or "", stem
            )
            if strength:
                scored.append((-strength, rank, hit, url, handle))
        scored.sort(key=lambda item: (item[0], item[1]))
        for neg_strength, _rank, _hit, url, handle in scored[:2]:
            strong = neg_strength == -2
            channels.append({
                "platform": platform, "url": url, "handle": handle,
                "confidence": 0.8 if strong else 0.5,
                "origin": "search",
                "validation_status": "valid" if strong else "pending",
                "validation_reason": (
                    "Found by web search; the handle matches the company name."
                    if strong else
                    "Found by web search, but the handle does not clearly match the company name - confirm before tracking."
                ),
            })
    log(f"{primary}: web search found {len(channels)} candidate social profile"
        f"{'' if len(channels) == 1 else 's'}.")
    return channels


# --------------------------------------------------------------------------- #
# 3. X handle existence
# --------------------------------------------------------------------------- #

def verify_x_handle(handle: str, names: list[str], stem: str = "") -> dict:
    """Ask fxtwitter whether `handle` is a real account.

    `{"state": "ok" | "missing" | "unknown", "name_match": bool}` - `missing` is a
    definite 404 (drop it); `unknown` is a network/API failure or the check
    being switched off (PROJECT_DISCOVERY_VERIFY_X_HANDLES), which says
    nothing about the account.
    """
    handle = str(handle or "").lstrip("@")
    if not _X_HANDLE.match(handle):
        return {"state": "missing", "name_match": False}
    if not config.PROJECT_DISCOVERY_VERIFY_X_HANDLES:
        return {"state": "unknown", "name_match": False}
    try:
        resp = web._get(web.FXTWITTER_URL.format(handle=handle), timeout=12)
    except Exception:
        return {"state": "unknown", "name_match": False}
    if resp.status_code == 404:
        return {"state": "missing", "name_match": False}
    if not resp.ok:
        return {"state": "unknown", "name_match": False}
    try:
        user = (resp.json() or {}).get("user") or {}
    except ValueError:
        return {"state": "unknown", "name_match": False}
    if not user:
        return {"state": "missing", "name_match": False}
    strength = name_match_strength(
        names, str(user.get("screen_name") or handle),
        str(user.get("name") or ""), str(user.get("description") or ""), stem,
    )
    return {"state": "ok", "name_match": strength >= 1}
