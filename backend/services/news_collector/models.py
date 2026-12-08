"""Plain data carried between the news collector stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Candidate:
    """One search result, before anything has been fetched.

    `url` may still be a news.google.com redirect wrapper - decoding it costs
    a network round trip, so that only happens for candidates actually picked
    (fetcher.py). `origin` names the backend that found it ("google_news",
    "gdelt", "deepseek_search", "discovery:deepseek", ...).
    """

    id: int
    url: str
    title: str
    topic: str
    origin: str
    snippet: str = ""
    publisher: str = ""
    published_at: datetime | None = None
    query: str = ""
    authority: int | None = None
    # "exact" when the source gave a time, "day" when it only gave a date.
    date_precision: str = "exact"


@dataclass
class Event:
    """A development the triage step grouped one or more candidates into."""

    id: int
    topic: str
    summary: str
    importance: int
    candidate_ids: list[int]
    contested: bool = False


@dataclass
class FetchedPage:
    url: str
    title: str
    text: str
    published_at: datetime | None
    publisher: str
    origin: str
    date_precision: str = "exact"


@dataclass
class NewsCollectorItem:
    """A written, validated item ready to save, in final rank order."""

    rank: int
    topic: str
    title: str
    text: str
    source_url: str
    published_at: datetime | None
    origin: str
    kind: str = "news"
    date_precision: str = "exact"
    publisher: str = ""
    sources: list[FetchedPage] = field(default_factory=list)
