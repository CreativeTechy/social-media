"""Per-type URL derivation and validation for collection sources.

Ported from strata-scraper's services/sources/sources_store.py (the
`_derive_*_url` helpers and `_upsert_payload`) and app/core/settings.py
(`_infer_source_type`/`_resolve_source_type`). A source's stored URL encodes
everything its collector needs - a `keyword` is a Google News RSS search
URL, a `reddit` source's kind (subreddit/user/search) is its URL shape, a
Facebook vanity URL picked as a profile carries an `fb_kind=profile` marker -
so the spider reads the kind back off the URL and nothing else.

`prepare(payload, existing=None)` is what sources_store.create_source /
update_source call: it turns what an operator typed (a URL, `@handle`,
`r/name`, a bare term + a kind) into the canonical URL and type, and checks
`settings`. Invalid input raises ValueError with a stable code
(`source_url_required`, `source_type_invalid`, `source_url_invalid`,
`source_<type>_invalid`, `source_kind_invalid`, `source_settings_invalid`,
`source_settings_invalid:<key>`), which collection_api answers as 400.

Nothing here touches the network.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, quote_plus, urlparse

SOURCE_TYPES = (
    "rss", "web", "keyword", "hashtag", "username", "social",
    "tweet", "reddit", "telegram", "facebook", "instagram", "linkedin", "threads",
)

# Types whose URL is derived from a term the operator chose the type for;
# never re-typed from the URL.
TERM_SOURCE_TYPES = {"keyword", "hashtag", "username"}
# Types whose URL shape alone determines them: a URL of one of these entered
# under another type is stored as the type it actually is.
PLATFORM_TYPES = {"reddit", "telegram", "linkedin", "threads", "facebook", "instagram", "tweet", "hashtag", "username"}

REDDIT_KINDS = {"subreddit", "user", "search", "subreddit_search"}
LINKEDIN_KINDS = {"company", "profile", "search"}
THREADS_KINDS = {"profile", "search"}
FACEBOOK_KINDS = {"page", "group", "profile", "search"}
INSTAGRAM_KINDS = {"profile", "hashtag", "search"}
KINDS = {
    "reddit": REDDIT_KINDS,
    "linkedin": LINKEDIN_KINDS,
    "threads": THREADS_KINDS,
    "facebook": FACEBOOK_KINDS,
    "instagram": INSTAGRAM_KINDS,
}

KEYWORD_PROVIDERS = ("google_news", "gdelt", "apify")
MAX_ITEMS_LIMIT = 1000

TWEET_STATUS_RE = re.compile(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status/(\d+)")
_INSTAGRAM_RESERVED = {"explore", "accounts", "direct", "stories", "reels", "reel", "p", "tv"}
_X_RESERVED = {"hashtag", "search", "i", "home", "explore", "settings", "messages", "notifications", "intent", "share"}


def _is_http(text: str) -> bool:
    return bool(re.match(r"^https?://", text or "", re.I))


def _host(url: str) -> str:
    return (urlparse((url or "").strip()).netloc or "").lower().removeprefix("www.")


# --- Type inference (strata-scraper's config._infer_source_type) -------------

def _looks_like_feed_url(url: str) -> bool:
    url = (url or "").strip().lower()
    return any(token in url for token in ("/feed", "/rss", "/atom", ".xml", ".rss", ".rdf", "?feed="))


def infer_source_type(url: str) -> str:
    """Best guess from a URL's own shape; platforms without a dedicated
    collector (TikTok, YouTube, ...) are plain `web` pages."""
    host = _host(url)
    if host == "news.google.com" and "/rss/search" in (urlparse(url).path or ""):
        return "keyword"
    if _looks_like_feed_url(url):
        return "rss"
    if host == "reddit.com" or host.endswith(".reddit.com"):
        return "reddit"
    if host in {"t.me", "telegram.me"}:
        return "telegram"
    if host == "linkedin.com" or host.endswith(".linkedin.com"):
        return "linkedin"
    if host in {"threads.com", "threads.net"}:
        return "threads"
    if host.removeprefix("m.") in {"facebook.com", "fb.com"}:
        return "facebook"
    if host == "instagram.com":
        return "instagram"
    if TWEET_STATUS_RE.search(url or ""):
        return "tweet"
    if host in {"x.com", "twitter.com"}:
        path = (urlparse(url).path or "").rstrip("/").lower()
        return "hashtag" if path.startswith("/hashtag/") else "username"
    return "web"


def resolve_source_type(source_type: str, url: str) -> str:
    """The type to store/collect as (strata-scraper's _resolve_source_type):
    term types are trusted, a legacy `social` (or unknown) type is inferred,
    and any other pick whose URL is really a dedicated platform's becomes
    that platform."""
    source_type = (source_type or "").strip().lower()
    inferred = infer_source_type(url)
    if source_type in TERM_SOURCE_TYPES:
        return source_type
    if source_type in SOURCE_TYPES and source_type != "social":
        if inferred in PLATFORM_TYPES and inferred != source_type:
            return inferred
        return source_type
    return inferred or "web"


# --- Derivation ----------------------------------------------------------------

def derive_term_url(source_type: str, term: str) -> str:
    text = (term or "").strip()
    if not text:
        return ""
    if source_type == "username":
        handle = re.sub(r"[^A-Za-z0-9_]", "", text.lstrip("@").split("/", 1)[0].strip())
        return f"https://x.com/{handle}" if handle else ""
    if source_type == "hashtag":
        tag = re.sub(r"[^A-Za-z0-9_]", "", text.lstrip("#").strip())
        return f"https://x.com/hashtag/{tag}" if tag else ""
    if source_type == "keyword":
        # The RSS search endpoint, never the HTML search UI (a consent
        # interstitial when fetched by a crawler).
        return f"https://news.google.com/rss/search?q={quote_plus(text)}"
    return ""


def _derive_keyword_url(text: str) -> str:
    if not _is_http(text):
        return derive_term_url("keyword", text)
    parsed = urlparse(text)
    if _host(text) != "news.google.com":
        return ""
    term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
    return derive_term_url("keyword", term) if term else ""


def _derive_hashtag_url(text: str) -> str:
    if not _is_http(text):
        return derive_term_url("hashtag", text)
    if _host(text) not in {"x.com", "twitter.com"}:
        return ""
    path = (urlparse(text).path or "").rstrip("/")
    if not path.lower().startswith("/hashtag/"):
        return ""
    return derive_term_url("hashtag", path.split("/", 2)[2])


def _derive_username_url(text: str) -> str:
    if not _is_http(text):
        return derive_term_url("username", text)
    if _host(text) not in {"x.com", "twitter.com"}:
        return ""
    segment = (urlparse(text).path or "").strip("/").split("/", 1)[0]
    if not segment or segment.lower() in _X_RESERVED:
        return ""
    return derive_term_url("username", segment)


def derive_tweet_url(term: str) -> str:
    match = TWEET_STATUS_RE.search((term or "").strip())
    if not match:
        return ""
    handle, tweet_id = match.groups()
    return f"https://x.com/{handle}/status/{tweet_id}"


def derive_reddit_url(term: str, kind: str | None = None) -> str:
    """A reddit.com URL, `r/`/`u/` short form, or a bare term + kind, as a
    canonical reddit.com URL. `subreddit_search` (a keyword scoped to one
    subreddit) folds the subreddit into the search `q` with Reddit's own
    `subreddit:` operator."""
    text = (term or "").strip()
    if not text:
        return ""
    if _is_http(text):
        parsed = urlparse(text)
        host = _host(text)
        if host != "reddit.com" and not host.endswith(".reddit.com"):
            return ""
        path = (parsed.path or "").rstrip("/")
        scoped = re.match(r"^/r/([A-Za-z0-9_]+)/search$", path, re.I)
        if scoped:
            query_term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            if not query_term:
                return ""
            return f"https://www.reddit.com/search?q={quote_plus(f'subreddit:{scoped.group(1)} {query_term}')}"
        if path.startswith("/search"):
            query_term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            return f"https://www.reddit.com/search?q={quote_plus(query_term)}" if query_term else ""
        return f"https://www.reddit.com{path}" if path else ""

    kind = (kind or "").strip().lower()
    if kind not in REDDIT_KINDS:
        kind = "subreddit"
    stripped = text.lstrip("/")
    if kind == "subreddit_search":
        match = re.match(r"^(?:r/)?([A-Za-z0-9_]+)\s+(.+)$", stripped, re.I)
        if not match:
            return ""
        sub = re.sub(r"[^A-Za-z0-9_]", "", match.group(1))
        query_term = match.group(2).strip()
        if not sub or not query_term:
            return ""
        return f"https://www.reddit.com/search?q={quote_plus(f'subreddit:{sub} {query_term}')}"
    lowered = stripped.lower()
    if lowered.startswith("r/"):
        sub = re.sub(r"[^A-Za-z0-9_]", "", stripped[2:])
        return f"https://www.reddit.com/r/{sub}" if sub else ""
    for prefix in ("u/", "user/"):
        if lowered.startswith(prefix):
            handle = re.sub(r"[^A-Za-z0-9_-]", "", stripped[len(prefix):])
            return f"https://www.reddit.com/user/{handle}" if handle else ""
    if kind == "user":
        handle = re.sub(r"[^A-Za-z0-9_-]", "", stripped)
        return f"https://www.reddit.com/user/{handle}" if handle else ""
    if kind == "search":
        return f"https://www.reddit.com/search?q={quote_plus(text)}"
    sub = re.sub(r"[^A-Za-z0-9_]", "", stripped)
    return f"https://www.reddit.com/r/{sub}" if sub else ""


def derive_telegram_url(term: str) -> str:
    """`https://t.me/channel`, `t.me/s/channel`, `@channel` or `channel` as
    the `https://t.me/s/<channel>` preview URL."""
    text = (term or "").strip()
    if not text:
        return ""
    if _is_http(text):
        if _host(text) not in {"t.me", "telegram.me"}:
            return ""
        parts = [p for p in urlparse(text).path.split("/") if p]
        if not parts:
            return ""
        channel = parts[1] if parts[0].lower() == "s" and len(parts) > 1 else parts[0]
    else:
        channel = text.lstrip("@").strip()
    channel = re.sub(r"[^A-Za-z0-9_]", "", channel)
    return f"https://t.me/s/{channel}" if channel else ""


def derive_linkedin_url(term: str, kind: str | None = None) -> str:
    text = (term or "").strip()
    if not text:
        return ""
    if _is_http(text):
        parsed = urlparse(text)
        if _host(text) != "linkedin.com":
            return ""
        path = (parsed.path or "").rstrip("/")
        if path.startswith("/search/results/content"):
            query_term = (parse_qs(parsed.query).get("keywords") or [""])[0].strip()
            return f"https://www.linkedin.com/search/results/content/?keywords={quote_plus(query_term)}" if query_term else ""
        if path.startswith("/company/") or path.startswith("/in/"):
            return f"https://www.linkedin.com{path}"
        return ""
    kind = (kind or "").strip().lower()
    if kind not in LINKEDIN_KINDS:
        kind = "company"
    if kind == "search":
        return f"https://www.linkedin.com/search/results/content/?keywords={quote_plus(text)}"
    slug = re.sub(r"[^A-Za-z0-9_\-]", "", text.lstrip("/"))
    if not slug:
        return ""
    return f"https://www.linkedin.com/{'in' if kind == 'profile' else 'company'}/{slug}"


def derive_threads_url(term: str, kind: str | None = None) -> str:
    text = (term or "").strip()
    if not text:
        return ""
    if _is_http(text):
        parsed = urlparse(text)
        if _host(text) not in {"threads.com", "threads.net"}:
            return ""
        path = (parsed.path or "").rstrip("/")
        if path.startswith("/search"):
            query_term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            return f"https://www.threads.com/search?q={quote_plus(query_term)}" if query_term else ""
        if path.startswith("/@"):
            return f"https://www.threads.com{path}"
        return ""
    kind = (kind or "").strip().lower()
    if kind not in THREADS_KINDS:
        kind = "profile"
    if kind == "search":
        return f"https://www.threads.com/search?q={quote_plus(text)}"
    handle = re.sub(r"[^A-Za-z0-9_.]", "", text.lstrip("@").lstrip("/"))
    return f"https://www.threads.com/@{handle}" if handle else ""


def derive_facebook_url(term: str, kind: str | None = None) -> str:
    """A facebook.com/fb.com URL or a bare slug/phrase + kind as a canonical
    facebook.com URL. A bare vanity URL is a page unless the operator picked
    "profile", which is recorded as an `fb_kind=profile` marker."""
    text = (term or "").strip()
    if not text:
        return ""
    kind = (kind or "").strip().lower()
    if _is_http(text):
        parsed = urlparse(text)
        if _host(text).removeprefix("m.") not in {"facebook.com", "fb.com"}:
            return ""
        path = (parsed.path or "").rstrip("/")
        if path.startswith("/groups/") or path.startswith("/share/g/"):
            return f"https://www.facebook.com{path}"
        if path.startswith("/search"):
            query_term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            return f"https://www.facebook.com/search/top/?q={quote_plus(query_term)}" if query_term else ""
        if path == "/profile.php":
            fb_id = re.sub(r"[^0-9]", "", (parse_qs(parsed.query).get("id") or [""])[0])
            return f"https://www.facebook.com/profile.php?id={fb_id}" if fb_id else ""
        if path.startswith("/people/"):
            return f"https://www.facebook.com{path}"
        if not path:
            return ""
        marked = (parse_qs(parsed.query).get("fb_kind") or [""])[0].strip().lower() == "profile"
        return f"https://www.facebook.com{path}?fb_kind=profile" if kind == "profile" or marked else f"https://www.facebook.com{path}"
    if kind not in FACEBOOK_KINDS:
        kind = "page"
    if kind == "search":
        return f"https://www.facebook.com/search/top/?q={quote_plus(text)}"
    if kind == "group":
        slug = re.sub(r"[^A-Za-z0-9_.]", "", text.lstrip("/"))
        return f"https://www.facebook.com/groups/{slug}" if slug else ""
    slug = re.sub(r"[^A-Za-z0-9_.]", "", text.lstrip("@").lstrip("/"))
    if not slug:
        return ""
    return f"https://www.facebook.com/{slug}?fb_kind=profile" if kind == "profile" else f"https://www.facebook.com/{slug}"


def derive_instagram_url(term: str, kind: str | None = None) -> str:
    text = (term or "").strip()
    if not text:
        return ""
    if _is_http(text):
        parsed = urlparse(text)
        if _host(text) != "instagram.com":
            return ""
        path = (parsed.path or "").rstrip("/")
        if path.startswith("/explore/tags/"):
            return f"https://www.instagram.com{path}/"
        if path.startswith("/explore/search/"):
            query_term = (parse_qs(parsed.query).get("q") or [""])[0].strip()
            return f"https://www.instagram.com/explore/search/keyword/?q={quote_plus(query_term)}" if query_term else ""
        segment = path.strip("/").split("/", 1)[0].lower()
        if not segment or segment in _INSTAGRAM_RESERVED:
            return ""
        return f"https://www.instagram.com/{segment}/"
    kind = (kind or "").strip().lower()
    if kind not in INSTAGRAM_KINDS:
        kind = "profile"
    if kind == "search":
        return f"https://www.instagram.com/explore/search/keyword/?q={quote_plus(text)}"
    if kind == "hashtag":
        tag = re.sub(r"[^A-Za-z0-9_]", "", text.lstrip("#").lstrip("/"))
        return f"https://www.instagram.com/explore/tags/{tag}/" if tag else ""
    handle = re.sub(r"[^A-Za-z0-9_.]", "", text.lstrip("@").lstrip("/"))
    return f"https://www.instagram.com/{handle}/" if handle else ""


def _derive(source_type: str, text: str, kind: str | None) -> str:
    if source_type in ("rss", "web"):
        parsed = urlparse(text)
        if not _is_http(text) or not parsed.netloc:
            raise ValueError("source_url_invalid")
        return text
    derivers = {
        "keyword": lambda: _derive_keyword_url(text),
        "hashtag": lambda: _derive_hashtag_url(text),
        "username": lambda: _derive_username_url(text),
        "tweet": lambda: derive_tweet_url(text),
        "reddit": lambda: derive_reddit_url(text, kind),
        "telegram": lambda: derive_telegram_url(text),
        "linkedin": lambda: derive_linkedin_url(text, kind),
        "threads": lambda: derive_threads_url(text, kind),
        "facebook": lambda: derive_facebook_url(text, kind),
        "instagram": lambda: derive_instagram_url(text, kind),
    }
    url = derivers[source_type]()
    if not url:
        raise ValueError(f"source_{source_type}_invalid")
    return url


def normalize_source(source_type: str, raw: str, name: str | None = None, kind: str | None = None) -> tuple[str, str]:
    """(canonical url, type) for what an operator entered. `raw` may be a URL
    or a term; a term type falls back to `name` when `raw` is empty."""
    source_type = (source_type or "rss").strip().lower()
    if source_type not in SOURCE_TYPES:
        raise ValueError("source_type_invalid")
    text = str(raw or "").strip()
    if not text and source_type in TERM_SOURCE_TYPES:
        text = str(name or "").strip()
    if not text:
        raise ValueError("source_url_required")
    if kind is not None and str(kind).strip():
        kind = str(kind).strip().lower()
        if source_type in KINDS and kind not in KINDS[source_type]:
            raise ValueError("source_kind_invalid")
    if source_type == "social":
        if not _is_http(text):
            raise ValueError("source_url_invalid")
        source_type = resolve_source_type("social", text)
    elif _is_http(text):
        resolved = resolve_source_type(source_type, text)
        if resolved != source_type:
            source_type, kind = resolved, None
    return _derive(source_type, text, kind), source_type


# --- Settings --------------------------------------------------------------------

def validate_settings(source_type: str, settings) -> dict:
    """Check the provider settings a source may carry; unknown keys pass
    through untouched. Known keys:

    * `max_items` (every type): this source's own item cap, 1..1000 (the
      deployment's COLLECTION_MAX_ITEMS_PER_SOURCE still applies on top);
    * `kind` (reddit/linkedin/threads/facebook/instagram): the kind a bare
      term was entered as;
    * `providers` (keyword): which of google_news/gdelt/apify to use;
    * `gdelt_countries` (ISO 3166-1 alpha-2) / `gdelt_languages` (keyword).
    """
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("source_settings_invalid")
    out = dict(settings)
    if "max_items" in out and out["max_items"] is not None:
        value = out["max_items"]
        if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdigit():
            raise ValueError("source_settings_invalid:max_items")
        value = int(str(value).strip())
        if not 1 <= value <= MAX_ITEMS_LIMIT:
            raise ValueError("source_settings_invalid:max_items")
        out["max_items"] = value
    if out.get("kind") not in (None, ""):
        kind = str(out["kind"]).strip().lower()
        if source_type not in KINDS or kind not in KINDS[source_type]:
            raise ValueError("source_settings_invalid:kind")
        out["kind"] = kind
    if "providers" in out and out["providers"] is not None:
        providers = out["providers"]
        if (source_type != "keyword" or not isinstance(providers, list) or not providers
                or any(p not in KEYWORD_PROVIDERS for p in providers)):
            raise ValueError("source_settings_invalid:providers")
        out["providers"] = [p for p in KEYWORD_PROVIDERS if p in providers]
    if "gdelt_countries" in out and out["gdelt_countries"] is not None:
        countries = out["gdelt_countries"]
        if (not isinstance(countries, list)
                or any(not re.fullmatch(r"[A-Za-z]{2}", str(c or "")) for c in countries)):
            raise ValueError("source_settings_invalid:gdelt_countries")
        out["gdelt_countries"] = [str(c).upper() for c in countries]
    if "gdelt_languages" in out and out["gdelt_languages"] is not None:
        languages = out["gdelt_languages"]
        if not isinstance(languages, list) or any(not re.fullmatch(r"[a-z]+", str(l or "").lower()) for l in languages):
            raise ValueError("source_settings_invalid:gdelt_languages")
        out["gdelt_languages"] = [str(l).lower() for l in languages]
    return out


_KIND_KEYS = tuple(f"{t}_kind" for t in KINDS) + ("kind",)


def prepare(payload: dict, existing: dict | None = None) -> dict:
    """`payload` with `url`, `source_type` and `settings` normalized and
    validated (see the module docstring). For an update, `existing` is the
    stored source; a payload that changes none of url/type/settings/kind is
    returned unchanged."""
    payload = dict(payload or {})
    touches = any(key in payload for key in ("url", "source_type", "settings", *_KIND_KEYS))
    if existing is not None and not touches:
        return payload
    existing = existing or {}
    source_type = payload.get("source_type") if "source_type" in payload else existing.get("source_type")
    source_type = str(source_type or "rss").strip().lower()
    raw = payload.get("url") if "url" in payload else existing.get("url")
    name = payload.get("name") if "name" in payload else existing.get("name")
    settings = payload.get("settings") if "settings" in payload else existing.get("settings")
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("source_settings_invalid")
    settings = dict(settings or {})
    kind = payload.get(f"{source_type}_kind") or payload.get("kind") or settings.get("kind")
    url, resolved_type = normalize_source(source_type, raw, name, kind)
    if kind and resolved_type in KINDS and str(kind).strip().lower() in KINDS[resolved_type]:
        settings["kind"] = str(kind).strip().lower()
    else:
        settings.pop("kind", None)
    settings = validate_settings(resolved_type, settings)
    payload["url"] = url
    payload["source_type"] = resolved_type
    if "settings" in payload or settings != dict(existing.get("settings") or {}):
        payload["settings"] = settings
    for key in _KIND_KEYS:
        payload.pop(key, None)
    return payload


# --- Read-back helpers for the collector ---------------------------------------

def keyword_term(url: str, name: str | None = None) -> str:
    if _host(url) == "news.google.com":
        term = (parse_qs(urlparse(url).query).get("q") or [""])[0].strip()
        if term:
            return term
    return str(name or "").strip()


def hashtag_term(url: str, name: str | None = None) -> str:
    path = (urlparse(url or "").path or "").rstrip("/")
    if "/hashtag/" in path:
        return path.rsplit("/hashtag/", 1)[-1].strip("/")
    return str(name or "").strip().lstrip("#")
