"""Getting the media to check onto local disk.

Two entry points:

- `ingest_bytes()` - an uploaded file.
- `ingest_url()` - a pasted link. Network access, so only for a check that
  opted in to external providers with VERIFY_URL_FETCH_ENABLED on (the
  `use` gate, see providers.py). Resolved in order of how reliable the
  route is:
    1. an X/Twitter post, via fxtwitter's public API (VERIFY_FXTWITTER_ENABLED),
       which lists the post's photo/video URLs;
    2. a post on a known video platform, via yt-dlp (VERIFY_YTDLP_ENABLED,
       optional install);
    3. a direct image/video URL (the response itself is media);
    4. any other page, via its `og:video` / `og:image` / `twitter:image` tags.

The file type is sniffed from its bytes, never trusted from the extension
or Content-Type. Files are stored content-addressed by SHA-256 under
VERIFY_STORAGE_DIR (never served by path - only through a visibility-checked
route), so the same picture uploaded twice is stored (and, within
VERIFY_CACHE_DAYS, analyzed) once.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

import config
from ssrf_guard import UnsafeUrlError, check_url_is_safe

from . import net

logger = logging.getLogger(__name__)


class IngestError(Exception):
    """The input can't be turned into a checkable file. `message` is safe to
    show the user and is catalogued in api/error_codes.py."""


_IMAGE_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
              "image/bmp": "bmp", "image/tiff": "tiff"}
_VIDEO_EXT = {"video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm",
              "video/x-matroska": "mkv", "video/x-msvideo": "avi"}

# Hosts yt-dlp may be pointed at.
YTDLP_HOSTS = {
    "youtube.com", "youtu.be", "x.com", "twitter.com", "tiktok.com", "instagram.com",
    "facebook.com", "fb.watch", "reddit.com", "v.redd.it", "vimeo.com", "dailymotion.com",
    "threads.net", "threads.com", "t.me", "linkedin.com", "snapchat.com", "bsky.app",
}

# The only yt-dlp extractors loaded (regexes, full-matched against extractor
# names). The host allowlist alone is not enough: an extractor may hand back
# another URL to resolve - Reddit does exactly that for a link post, with
# whatever URL the post links to - and with every extractor loaded, yt-dlp's
# generic one would then fetch that URL (and follow its redirects) itself,
# outside ssrf_guard. Without the generic extractor, a hand-off to anywhere but
# these platforms finds no extractor and fails. `twitter:shortener` is left out
# for the same reason: it expands a t.co link by fetching it and following its
# redirects to wherever the link points, which is any host at all.
# GuardedYoutubeDL.extract_info also refuses any hand-off off the platform list.
YTDLP_EXTRACTORS = [
    r"youtube(:.+)?", r"twitter(?!:shortener$)(:.+)?", r"tiktok(:.+)?", r"vm\.tiktok", r"instagram(:.+)?",
    r"facebook(:.+)?", r"reddit(:.+)?", r"vimeo(:.+)?", r"dailymotion(:.+)?", r"telegram(:.+)?",
    r"linkedin(:.+)?", r"snapchat(:.+)?", r"bluesky(:.+)?",
]

YTDLP_MAX_HEIGHT = 720
YTDLP_DOWNLOAD_ATTEMPTS = 3

TWEET_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#]+)/status/(\d+)", re.I)


@dataclass
class IngestedMedia:
    sha256: str
    mime: str
    media_type: str  # image | video
    size_bytes: int
    path: Path
    filename: str = ""
    source_url: str | None = None  # the media file's own URL, when known (reverse search by URL)
    origin: dict = field(default_factory=dict)  # post the media was taken from: platform/url/text/author/posted_at


def max_bytes() -> int:
    return max(1, config.VERIFY_MAX_UPLOAD_MB) * 1024 * 1024


def sniff_mime(head: bytes) -> str | None:
    """Identify a supported image/video container from its first bytes."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video/x-msvideo"
    if head[:2] == b"BM":
        return "image/bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm" if b"webm" in head[:64] else "video/x-matroska"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return "video/quicktime"
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif"):
            return None  # HEIC/AVIF stills: not supported by the image pipeline
        return "video/mp4"
    return None


def media_type_of(mime: str) -> str | None:
    if mime in _IMAGE_EXT:
        return "image"
    if mime in _VIDEO_EXT:
        return "video"
    return None


def _store_path(sha256: str, mime: str) -> Path:
    ext = _IMAGE_EXT.get(mime) or _VIDEO_EXT.get(mime) or "bin"
    return Path(config.VERIFY_STORAGE_DIR) / sha256[:2] / f"{sha256}.{ext}"


def ingest_bytes(data: bytes, *, filename: str = "", source_url: str | None = None, origin: dict | None = None) -> IngestedMedia:
    if not data:
        raise IngestError("The file is empty.")
    if len(data) > max_bytes():
        raise IngestError(f"The file is larger than the {config.VERIFY_MAX_UPLOAD_MB}MB limit.")
    mime = sniff_mime(data[:64])
    media_type = media_type_of(mime) if mime else None
    if not media_type:
        raise IngestError("Unsupported file type. Upload a JPEG, PNG, WebP or GIF image, or an MP4, MOV, WebM or MKV video.")
    sha256 = hashlib.sha256(data).hexdigest()
    path = _store_path(sha256, mime)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    return IngestedMedia(sha256=sha256, mime=mime, media_type=media_type, size_bytes=len(data), path=path,
                         filename=filename, source_url=source_url, origin=origin or {})


# --- URL resolution ------------------------------------------------------------


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _host_in(url: str, hosts: set[str]) -> bool:
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in hosts)


def _try_direct(url: str, log) -> IngestedMedia | None:
    try:
        body, content_type, final_url = net.download_bytes(url, max_bytes=max_bytes(), timeout=40)
    except net.FetchTooLarge:
        raise IngestError(f"The file is larger than the {config.VERIFY_MAX_UPLOAD_MB}MB limit.")
    except UnsafeUrlError:
        raise
    except requests.RequestException as exc:
        log(f"Direct download failed: {exc}", code="direct_failed", error=str(exc)[:200])
        return None
    if sniff_mime(body[:64]) is None:
        return None  # an HTML page or an unsupported format - let the next resolver try
    return ingest_bytes(body, filename=Path(urlparse(final_url).path).name, source_url=final_url,
                        origin={"page_url": url})


def _try_fxtwitter(url: str, log) -> IngestedMedia | None:
    match = TWEET_RE.match(url)
    if not match:
        return None
    handle, tid = match.groups()
    try:
        resp = requests.get(f"https://api.fxtwitter.com/{handle}/status/{tid}",
                            headers={"User-Agent": config.VERIFY_HTTP_USER_AGENT}, timeout=15)
        tweet = ((resp.json() or {}).get("tweet") or {}) if resp.ok else {}
    except (requests.RequestException, ValueError) as exc:
        log(f"fxtwitter lookup failed: {exc}", code="fxtwitter_failed", error=str(exc)[:200])
        return None
    media = tweet.get("media") or {}
    candidates = [v.get("url") for v in media.get("videos") or [] if v.get("url")]
    candidates += [p.get("url") for p in media.get("photos") or [] if p.get("url")]
    if not candidates:
        log("The post has no photo or video attached.", code="no_media_in_post")
        return None
    origin = {
        "platform": "x",
        "post_url": tweet.get("url") or url,
        "text": tweet.get("text"),
        "author": (tweet.get("author") or {}).get("screen_name"),
        "posted_at": tweet.get("created_at"),
    }
    for candidate in candidates:
        found = _try_direct(candidate, log)
        if found:
            found.origin = origin
            return found
    return None


def _ytdlp_opts() -> dict:
    return {
        "allowed_extractors": YTDLP_EXTRACTORS,
        # Format selection only; the file itself is fetched by _download_ytdlp_format.
        "format": "b*",
        "noplaylist": True,
        "playlist_items": "1",
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 20,
    }


def check_ytdlp_target(url) -> None:
    """Refuse a URL yt-dlp is asked to resolve unless it is on a platform in
    YTDLP_HOSTS and passes ssrf_guard. Raises UnsafeUrlError.

    yt-dlp follows redirects inside one request without asking anyone, so the
    request-level check in `urlopen` only ever sees a request's first URL. This
    check stops a post from handing yt-dlp a third-party URL to resolve at all
    (a Reddit link post's target, say, or a t.co link that redirects anywhere).
    A non-URL reference (a bare video id, or a pseudo-URL like `facebook:123`)
    names no host: only a loaded platform extractor can match it, and that
    extractor builds its own platform URL, whose requests `urlopen` checks."""
    text = str(url or "")
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https") and not parsed.netloc and "//" not in text:
        return
    if parsed.scheme.lower() not in ("http", "https") or not _host_in(text, YTDLP_HOSTS):
        raise UnsafeUrlError(f"yt-dlp may only resolve links on supported platforms, not {_host(text) or text[:100]}")
    check_url_is_safe(text)


def _guarded_ytdlp_class(base):
    """yt-dlp's YoutubeDL restricted to the platforms in YTDLP_HOSTS, on top
    of YTDLP_EXTRACTORS:

    - every URL it is asked to resolve, including one an extractor hands
      back (`url`/`url_transparent` results, playlist entries), must pass
      check_ytdlp_target - yt-dlp routes all of those through extract_info;
    - every request it makes is checked by ssrf_guard first. Redirects inside
      one request are still followed by yt-dlp unchecked, which is why the two
      controls above keep its requests on the platforms' own hosts."""

    class GuardedYoutubeDL(base):
        def extract_info(self, url, *args, **kwargs):
            check_ytdlp_target(url)
            return super().extract_info(url, *args, **kwargs)

        def urlopen(self, req):
            target = req if isinstance(req, str) else (getattr(req, "url", None) or req.get_full_url())
            check_url_is_safe(target)
            return super().urlopen(req)

    return GuardedYoutubeDL


def _ytdlp_formats(info: dict) -> list[dict]:
    """Single-file http(s) video formats yt-dlp found, best first for frame
    analysis: the tallest at or under YTDLP_MAX_HEIGHT, then the smallest
    above it, mp4 preferred. Streaming manifests (HLS/DASH) are skipped - only
    a plain file can be downloaded through net.download_bytes."""
    usable = []
    for fmt in info.get("formats") or [info]:
        fmt_url = fmt.get("url")
        if not fmt_url:
            continue
        protocol = (fmt.get("protocol") or urlparse(fmt_url).scheme or "").lower()
        if protocol not in ("http", "https") or fmt.get("vcodec") == "none":
            continue
        if (fmt.get("ext") or "").lower() in ("m3u8", "mpd", "mhtml"):
            continue
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        if size and size > max_bytes():
            continue
        usable.append(fmt)

    def rank(fmt):
        height = fmt.get("height") or 0
        too_tall = height > YTDLP_MAX_HEIGHT
        return (too_tall, height if too_tall else -height, (fmt.get("ext") or "") != "mp4")

    return sorted(usable, key=rank)


def _download_ytdlp_format(formats: list[dict], log) -> bytes | None:
    for fmt in formats[:YTDLP_DOWNLOAD_ATTEMPTS]:
        try:
            body, _content_type, _final = net.download_bytes(
                fmt["url"], max_bytes=max_bytes(), timeout=60, headers=fmt.get("http_headers") or None)
        except net.FetchTooLarge:
            continue
        except (UnsafeUrlError, requests.RequestException) as exc:
            log(f"Direct download failed: {exc}", code="direct_failed", error=str(exc)[:200])
            continue
        if sniff_mime(body[:64]):
            return body
    return None


def _try_ytdlp(url: str, log) -> IngestedMedia | None:
    """Resolve a platform post to its media with yt-dlp - extraction only.
    yt-dlp never downloads the file: the chosen format's URL goes through
    net.download_bytes, so the bytes are fetched with every redirect hop
    checked by ssrf_guard, like every other fetch in Under Scope."""
    if not config.VERIFY_YTDLP_ENABLED or not _host_in(url, YTDLP_HOSTS):
        return None
    try:
        from yt_dlp import YoutubeDL  # optional dependency
    except ImportError:
        log("yt-dlp is not installed; skipping platform download.", code="ytdlp_missing")
        return None
    try:
        with _guarded_ytdlp_class(YoutubeDL)(_ytdlp_opts()) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception as exc:  # yt-dlp raises its own DownloadError hierarchy
        log(f"yt-dlp could not download this link: {str(exc)[:200]}", code="ytdlp_failed", error=str(exc)[:200])
        return None
    if info.get("entries") is not None:
        info = next((e for e in info.get("entries") or [] if e), {})
    body = _download_ytdlp_format(_ytdlp_formats(info), log)
    if body is None:
        log("yt-dlp found no downloadable media (it may exceed the size limit).", code="ytdlp_nothing")
        return None
    upload_date = info.get("upload_date")
    posted_at = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}" if upload_date and len(upload_date) == 8 else None
    origin = {
        "platform": (info.get("extractor_key") or "").lower() or _host(url),
        "post_url": info.get("webpage_url") or url,
        "text": info.get("description") or info.get("title"),
        "author": info.get("uploader") or info.get("channel"),
        "posted_at": posted_at,
    }
    mime = sniff_mime(body[:64])
    ext = _IMAGE_EXT.get(mime) or _VIDEO_EXT.get(mime) or "bin"
    return ingest_bytes(body, filename=f"media.{ext}", origin=origin)


_META_RE = re.compile(r"<meta\s+[^>]*>", re.I)
_ATTR_RE = re.compile(r'(\w[\w:-]*)\s*=\s*("([^"]*)"|\'([^\']*)\')', re.I)


def og_media_urls(html: str, base_url: str) -> list[str]:
    """`og:video`, then `og:image` / `twitter:image` URLs declared by a page."""
    found: dict[str, list[str]] = {"video": [], "image": []}
    for tag in _META_RE.findall(html or ""):
        attrs = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4)) for m in _ATTR_RE.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        content = (attrs.get("content") or "").strip()
        if not content:
            continue
        if key in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
            found["video"].append(urljoin(base_url, content))
        elif key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"):
            found["image"].append(urljoin(base_url, content))
    ordered = []
    for url in found["video"] + found["image"]:
        if url not in ordered:
            ordered.append(url)
    return ordered


def _try_og(url: str, log) -> IngestedMedia | None:
    html = net.fetch_html(url)
    if not html:
        return None
    for candidate in og_media_urls(html, url)[:4]:
        try:
            found = _try_direct(candidate, log)
        except UnsafeUrlError:
            continue
        if found:
            found.origin = {"page_url": url, **found.origin}
            return found
    return None


class LinkFetchNotAllowed(IngestError):
    """The check did not opt in to external providers, or the operator has not
    enabled fetching links."""


def ingest_url(url: str, log=lambda *_args, **_kwargs: None, *, use=None) -> IngestedMedia:
    """Resolve a pasted link to a stored file. `use` is the job's
    providers.ExternalUse: without its `url_fetch` permission nothing is
    fetched at all."""
    url = (url or "").strip()
    if not url:
        raise IngestError("Upload a file or paste a link to check.")
    if use is None or not use.allows("url_fetch"):
        raise LinkFetchNotAllowed("Checking a link needs external providers, which are not enabled for this check.")
    check_url_is_safe(url)  # raises UnsafeUrlError, mapped to a 400 by the router
    use.record("url_fetch")

    if TWEET_RE.match(url) and use.allows("fxtwitter"):
        use.record("fxtwitter")
        found = _try_fxtwitter(url, log)
        if found:
            return found
    if _host_in(url, YTDLP_HOSTS) and use.allows("ytdlp"):
        use.record("ytdlp")
        found = _try_ytdlp(url, log)
        if found:
            return found
    found = _try_direct(url, log)
    if found:
        return found
    found = _try_og(url, log)
    if found:
        return found
    raise IngestError("No image or video could be found at that link.")
