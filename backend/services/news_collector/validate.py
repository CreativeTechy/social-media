"""Final checks every news collector item has to pass before it is saved.

The original ChatGPT prompt spent a whole section on `source_url` rules
because the model wrote the URL. Here the URL comes from our own fetch, so
these checks are a backstop: the URL must be one this run actually fetched,
https, and a specific page rather than a homepage. The written text is
checked for language, length, and stray links.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from services.news_collector.language import text_matches_output_language
from services.news_collector.steps import MAX_WORDS, MIN_WORDS

# Some slack around the 60-120 words the writer is asked for: a 50-word or
# 140-word summary is still a good item, a 10-word or 300-word one is not.
WORD_FLOOR = MIN_WORDS - 20
WORD_CEILING = MAX_WORDS + 30
MAX_TITLE_CHARS = 220
_FORBIDDEN_URL_CHARS = set(" \t\r\n[]()<>\"'`")
_LINK_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
_MARKDOWN_RE = re.compile(r"\[[^\]]*\]\([^)]*\)|^#+\s|\*\*", re.MULTILINE)


def source_url_problems(url, fetched_urls: set[str]) -> list[str]:
    if not isinstance(url, str) or not url:
        return ["source_url is missing"]
    problems = []
    if not url.startswith("https://"):
        problems.append("source_url is not https")
    if any(ch in _FORBIDDEN_URL_CHARS for ch in url):
        problems.append("source_url contains whitespace, brackets, or quotes")
    parsed = urlparse(url)
    if not parsed.netloc:
        problems.append("source_url has no host")
    if (parsed.path or "/").strip("/") == "" and not parsed.query:
        problems.append("source_url is a homepage")
    if url not in fetched_urls:
        problems.append("source_url was not fetched by this run")
    return problems


def written_problems(written, language: str, *, min_words: int = MIN_WORDS, max_words: int = MAX_WORDS) -> list[str]:
    if not isinstance(written, dict):
        return ["no usable JSON object"]
    word_floor = max(1, min_words - (MIN_WORDS - WORD_FLOOR))
    word_ceiling = max_words + (WORD_CEILING - MAX_WORDS)
    title = written.get("title") or ""
    text = written.get("text") or ""
    problems = []
    if not title:
        problems.append("title is empty")
    elif len(title) > MAX_TITLE_CHARS:
        problems.append("title is too long")
    words = len(text.split())
    if words < word_floor:
        problems.append(f"text has {words} words, needs at least {min_words}")
    elif words > word_ceiling:
        problems.append(f"text has {words} words, must be at most {max_words}")
    if title and text and not text_matches_output_language({"title": title, "text": text}, language):
        problems.append("title or text is not written in the requested language")
    if _LINK_RE.search(title) or _LINK_RE.search(text):
        problems.append("contains a URL")
    if _MARKDOWN_RE.search(title) or _MARKDOWN_RE.search(text):
        problems.append("contains markdown")
    return problems
