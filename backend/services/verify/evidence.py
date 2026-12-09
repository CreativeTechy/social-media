"""Evidence retrieval for Claim Check.

Each provider returns evidence items in one shape:

    {"id": "e3", "type": "fact_check"|"local_article"|"news"|"web",
     "url", "title", "domain", "date", "snippet", "text", "trusted",
     "rating"?, "publisher"?, "article_id"?}

Order of trust, and of retrieval:

1. Published fact-checks (Google Fact Check Tools API, ClaimReview) -
   external, needs the check's opt-in.
2. This app's own articles (`local_articles`) - ALWAYS local, and only
   articles linked to a project the requester can see (or to the check's
   own project when one was picked). There is no full-text index in this
   product, so it is a folded keyword match (Arabic spelling variants
   included) ranked by how many of the query's words an article contains.
3. GDELT news search and SerpApi web search - external, opt-in.

External hits are read in full (pages.py) only with VERIFY_PAGE_FETCH_ENABLED;
otherwise the judge sees the search snippet alone, because it may only cite
text we actually hold.
"""

from __future__ import annotations

import logging
import re

import requests

import config
import db
from analysis.figure_counts import fold

from . import pages as pages_mod

logger = logging.getLogger(__name__)

FACTCHECK_URL = "https://factchecktools.googleapis.com/v1alpha1/claims:search"
SERPAPI_URL = "https://serpapi.com/search.json"

MAX_FETCHED_PAGES = 6
LOCAL_TEXT_CHARS = pages_mod.MAX_TEXT_CHARS
MAX_QUERY_WORDS = 8
MIN_WORD_CHARS = 3

# Words too common to say anything about a match (English + Arabic).
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "was", "were", "are", "has", "have", "had",
    "not", "but", "its", "his", "her", "their", "they", "them", "been", "into", "over", "after",
    "about", "said", "says", "will", "would", "who", "what", "when", "where", "which", "than",
    "في", "من", "على", "إلى", "الى", "عن", "مع", "أن", "ان", "إن", "التي", "الذي", "هذا", "هذه",
    "كان", "كانت", "قد", "لم", "لا", "ما", "او", "أو", "ثم", "بعد", "قبل", "حتى", "عند",
}
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


# --- external: fact checks ----------------------------------------------------


def fact_checks(query: str, language: str | None = None, limit: int = 6) -> list[dict]:
    if not config.GOOGLE_FACTCHECK_API_KEY or not query:
        return []
    params = {"query": query[:300], "key": config.GOOGLE_FACTCHECK_API_KEY, "pageSize": limit}
    if language:
        params["languageCode"] = language
    try:
        resp = requests.get(FACTCHECK_URL, params=params, timeout=20)
        payload = resp.json() if resp.ok else {}
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Fact Check API failed: %s", exc.__class__.__name__)
        return []
    return parse_fact_checks(payload)[:limit]


def parse_fact_checks(payload: dict) -> list[dict]:
    items = []
    for claim in (payload or {}).get("claims") or []:
        for review in claim.get("claimReview") or []:
            url = review.get("url")
            if not url:
                continue
            publisher = (review.get("publisher") or {}).get("name") or (review.get("publisher") or {}).get("site")
            items.append({
                "type": "fact_check",
                "url": url,
                "title": review.get("title") or claim.get("text") or "",
                "domain": pages_mod.domain_of(url),
                "date": (review.get("reviewDate") or claim.get("claimDate") or "")[:10] or None,
                "snippet": claim.get("text") or "",
                "text": f"Claim: {claim.get('text') or ''}\nClaimant: {claim.get('claimant') or 'unknown'}\n"
                        f"Rating by {publisher or 'fact-checker'}: {review.get('textualRating') or ''}",
                "rating": review.get("textualRating"),
                "publisher": publisher,
                "trusted": True,
            })
    return items


# --- local corpus -----------------------------------------------------------------


def query_words(query: str) -> list[str]:
    """Distinct folded content words of `query`, longest first (the most
    specific), at most MAX_QUERY_WORDS."""
    words = []
    for word in _WORD_RE.findall(fold(query or "")):
        if len(word) < MIN_WORD_CHARS or word in _STOPWORDS or word.isdigit() and len(word) < 4:
            continue
        if word not in words:
            words.append(word)
    return sorted(words, key=len, reverse=True)[:MAX_QUERY_WORDS]


def _word_condition(word: str) -> tuple[str, object]:
    """SQL testing one folded word against an article's lowercased title +
    text, and its parameter. ASCII words are a plain substring; a word fold()
    could spell differently (Arabic) matches every spelling through the same
    regex the Articles search uses."""
    if word.isascii():
        return "strpos(lower(coalesce(a.title, '') || ' ' || coalesce(a.text, '')), %s) > 0", word
    from services.articles.articles_query import _variant_pattern

    return "lower(coalesce(a.title, '') || ' ' || coalesce(a.text, '')) ~ %s", _variant_pattern(word)


def local_articles(query: str, *, project_ids: list[int] | None, limit: int = 5) -> list[dict]:
    """Articles linked to one of `project_ids` that share words with `query`,
    best match first. `project_ids` None = every project (a full-access
    requester); an empty list = no articles at all."""
    if not query or not config.DATABASE_URL:
        return []
    if project_ids is not None and not project_ids:
        return []
    words = query_words(query)
    if not words:
        return []
    conditions = [_word_condition(word) for word in words]
    score_sql = " + ".join(f"(case when {sql} then 1 else 0 end)" for sql, _ in conditions)
    score_params = [param for _, param in conditions]
    need = 1 if len(words) == 1 else 2
    scope_sql, scope_params = "", []
    if project_ids is not None:
        scope_sql = ("and exists (select 1 from article_projects ap where ap.article_id = a.id "
                     "and ap.project_id = any(%s))")
        scope_params = [list(project_ids)]
    try:
        rows = db.fetch_all(
            f"""
            select * from (
                select a.id, a.url, a.title, a.source, a.published, a.published_at,
                       left(a.text, {int(LOCAL_TEXT_CHARS)}) as text,
                       ({score_sql}) as score
                from articles a
                where true {scope_sql}
            ) matched
            where score >= %s
            order by score desc, published_at desc nulls last, id desc
            limit %s
            """,
            tuple(score_params + scope_params + [need, int(limit)]),
        )
    except Exception:
        logger.warning("Local-article evidence search failed", exc_info=True)
        return []
    items = []
    for row in rows or []:
        date = pages_mod.parse_date(row.get("published_at") or row.get("published"))
        url = row.get("url") or ""
        items.append({
            "type": "local_article",
            "article_id": row.get("id"),
            "url": url,
            "title": row.get("title") or "",
            "domain": pages_mod.domain_of(url),
            "date": date.date().isoformat() if date else None,
            "snippet": (row.get("text") or "")[:280],
            "text": row.get("text") or "",
            "trusted": pages_mod.is_trusted_domain(url),
            "publisher": row.get("source"),
        })
    return items


# --- external: news / web ---------------------------------------------------------


def gdelt_hits(query: str, limit: int = 6) -> list[dict]:
    from services.news_collector.gdelt import gdelt_search

    hits = []
    for item in gdelt_search([query], max_records=limit) or []:
        date = pages_mod.parse_date(item.get("seendate"))
        hits.append({"type": "news", "url": item["url"], "title": item.get("title") or "",
                     "domain": item.get("domain") or pages_mod.domain_of(item["url"]),
                     "date": date.date().isoformat() if date else None, "snippet": item.get("title") or ""})
    return hits


def web_hits(query: str, language: str | None = None, limit: int = 6) -> list[dict]:
    if not config.SERPAPI_API_KEY:
        return []
    params = {"engine": "google", "q": query[:300], "api_key": config.SERPAPI_API_KEY, "num": limit}
    if language:
        params["hl"] = language
    try:
        resp = requests.get(SERPAPI_URL, params=params, timeout=30)
        payload = resp.json() if resp.ok else {}
    except (requests.RequestException, ValueError) as exc:
        logger.warning("SerpApi web search failed: %s", exc.__class__.__name__)
        return []
    return parse_web_hits(payload)[:limit]


def parse_web_hits(payload: dict) -> list[dict]:
    hits = []
    for item in (payload or {}).get("organic_results") or []:
        if item.get("link"):
            hits.append({"type": "web", "url": item["link"], "title": item.get("title") or "",
                         "domain": pages_mod.domain_of(item["link"]), "date": None,
                         "snippet": item.get("snippet") or ""})
    return hits


# --- gather -----------------------------------------------------------------------


def gather(queries: list[str], *, use, project_ids: list[int] | None, language: str | None = None,
           log=lambda *_args, **_kwargs: None, fetch=pages_mod.extract_pages) -> list[dict]:
    """Run every allowed provider over `queries`, dedupe by URL, read the best
    external hits when allowed, and number everything e1, e2, ... for
    citation. `use` is the job's providers.ExternalUse; `project_ids` the
    requester's visible scope for the local corpus."""
    queries = [q.strip() for q in queries if q and q.strip()][:3]
    items: list[dict] = []
    seen: set[str] = set()

    def add(batch):
        for item in batch:
            key = item.get("url") or f"article:{item.get('article_id')}"
            if key not in seen:
                seen.add(key)
                items.append(item)

    if use.allows("google_factcheck") and queries:
        use.record("google_factcheck", len(queries))
        for query in queries:
            add(fact_checks(query, language))
        found = sum(1 for i in items if i["type"] == "fact_check")
        log(f"Fact-checks found: {found}", code="fact_checks_found", total=found)

    for query in queries:
        add(local_articles(query, project_ids=project_ids))
    found = sum(1 for i in items if i["type"] == "local_article")
    log(f"Matching articles in your projects: {found}", code="articles_found", total=found)

    remote: list[dict] = []
    remote_queries = queries[:2]
    if use.allows("serpapi_web") and remote_queries:
        use.record("serpapi_web", len(remote_queries))
        for query in remote_queries:
            remote.extend(web_hits(query, language))
    if use.allows("gdelt") and remote_queries:
        use.record("gdelt", len(remote_queries))
        for query in remote_queries:
            remote.extend(gdelt_hits(query))
    remote = [r for r in remote if r["url"] not in seen]
    # Trusted publishers first, so the limited fetch budget goes to them.
    remote.sort(key=lambda r: 0 if pages_mod.is_trusted_domain(r["url"]) else 1)
    unique, urls = [], set()
    for hit in remote:
        if hit["url"] not in urls:
            urls.add(hit["url"])
            unique.append(hit)
    to_read = unique[:MAX_FETCHED_PAGES]
    fetched = {}
    if to_read and use.allows("page_fetch"):
        use.record("page_fetch", len(to_read))
        log(f"Reading {len(to_read)} news/web pages", code="reading_pages", total=len(to_read))
        fetched = {p["url"]: p for p in fetch([h["url"] for h in to_read])}
    for hit in to_read:
        page = fetched.get(hit["url"]) or {}
        if page.get("text"):
            add([{**hit,
                  "title": page.get("title") or hit["title"],
                  "date": page.get("date") or hit.get("date"),
                  "text": page["text"],
                  "trusted": bool(page.get("trusted")),
                  "publisher": page.get("sitename")}])
        elif hit.get("snippet"):
            # Not read: the judge may cite the search snippet itself, nothing more.
            add([{**hit, "text": hit["snippet"]}])

    for index, item in enumerate(items, start=1):
        item["id"] = f"e{index}"
        item.setdefault("trusted", pages_mod.is_trusted_domain(item["url"]))
    return items
