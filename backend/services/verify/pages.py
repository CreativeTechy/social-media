"""Fetch a web page and pull out what verification needs from it: title,
publisher, publish date and main text. Shared by provenance (when did this
page first show the picture?) and claim evidence (what does this page say?).

Only ever called for a check that opted in to external providers with
VERIFY_PAGE_FETCH_ENABLED on (jobs.py decides). trafilatura (installed with
the collector extras) extracts the main text when present; the backend image
does not ship it, so a plain-HTML fallback reads the title, the declared
publish date and the paragraph text instead.
"""

from __future__ import annotations

import html as html_lib
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from trusted_sources import is_trusted_domain

from . import net

MAX_TEXT_CHARS = 6000


def domain_of(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def parse_date(value) -> datetime | None:
    """Best-effort ISO/`YYYY-MM-DD`/GDELT `YYYYMMDDTHHMMSSZ` parse, UTC."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    for fmt in ("%Y%m%dT%H%M%SZ", "%a %b %d %H:%M:%S %z %Y"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def extract_page(url: str, html: str | None = None) -> dict:
    """{url, domain, trusted, title, sitename, author, date, text, ok}."""
    page = {"url": url, "domain": domain_of(url), "trusted": is_trusted_domain(url),
            "title": None, "sitename": None, "author": None, "date": None, "text": "", "ok": False}
    html = html if html is not None else net.fetch_html(url)
    if not html:
        return page
    try:
        from trafilatura import bare_extraction
    except ImportError:
        doc = plain_extraction(html)
    else:
        try:
            doc = bare_extraction(html, url=url, with_metadata=True, include_comments=False, favor_precision=True)
        except Exception:
            doc = None
    if doc is None:
        return page
    get = (lambda k: doc.get(k)) if isinstance(doc, dict) else (lambda k: getattr(doc, k, None))
    date = parse_date(get("date"))
    page.update(
        title=get("title"),
        sitename=get("sitename"),
        author=get("author"),
        date=date.date().isoformat() if date else None,
        text=(get("text") or "")[:MAX_TEXT_CHARS],
        ok=True,
    )
    return page


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_META_RE = re.compile(r"<meta\s+[^>]*>", re.I)
_ATTR_RE = re.compile(r'(\w[\w:-]*)\s*=\s*("([^"]*)"|\'([^\']*)\')', re.I)
_DROP_RE = re.compile(r"<(script|style|noscript|nav|header|footer|aside)\b.*?</\1\s*>", re.I | re.S)
_PARA_RE = re.compile(r"<p\b[^>]*>(.*?)</p\s*>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_DATE_KEYS = ("article:published_time", "og:published_time", "datepublished", "date", "pubdate", "dc.date")


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", fragment or ""))).strip()


def plain_extraction(html: str) -> dict | None:
    """Title, site name, declared publish date and paragraph text of a page,
    without trafilatura. None when nothing readable is there."""
    if not html:
        return None
    meta = {}
    for tag in _META_RE.findall(html):
        attrs = {m.group(1).lower(): (m.group(3) if m.group(3) is not None else m.group(4)) for m in _ATTR_RE.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key and attrs.get("content") and key not in meta:
            meta[key] = attrs["content"].strip()
    title_match = _TITLE_RE.search(html)
    title = meta.get("og:title") or (_clean(title_match.group(1)) if title_match else None)
    body = _DROP_RE.sub(" ", html)
    paragraphs = [text for text in (_clean(p) for p in _PARA_RE.findall(body)) if len(text) >= 30]
    text = "\n".join(paragraphs)
    if not title and not text:
        return None
    return {
        "title": title,
        "sitename": meta.get("og:site_name"),
        "author": meta.get("author"),
        "date": next((meta[key] for key in _DATE_KEYS if meta.get(key)), None),
        "text": text,
    }


def extract_pages(urls: list[str], max_workers: int = 6) -> list[dict]:
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(extract_page, urls))
