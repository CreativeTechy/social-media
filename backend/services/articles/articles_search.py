"""Keyword + semantic ranking over the article corpus.

`search_results()` is the entry point articles_store.py's list_articles()/
export_articles() call when a search term is present; `_fetch_all_articles`
is this module's own bounded bulk-scan reader (built on
articles_query._fetch_articles) rather than a generic pagination helper -
SEARCH_SCAN_LIMIT is a hard ceiling on how much of the corpus one search ever
ranks in memory, and nothing outside this module needs an unbounded scan.
"""

from __future__ import annotations

import re

import config
from analysis.figure_counts import fold
from embeddings import cosine_similarity, get_embedding
from services.articles.articles_query import (
    ARTICLES_SELECT,
    DEFAULT_SORT,
    _fetch_articles,
    _normalize_text,
    keyword_match_ids,
    list_article_ids_for_source_host,
)

# How many of the newest in-scope articles the semantic half of an
# "everything" search ranks by embedding. Keyword matches are not bounded by
# it: the database finds every one (articles_query._keyword_clause), up to
# KEYWORD_MATCH_LIMIT, which only guards memory against a one-letter query
# over a huge project.
SEARCH_SCAN_LIMIT = 1000
KEYWORD_MATCH_LIMIT = 20000

# Where a search looks: everything (keywords + semantic similarity), or one
# field with keywords only - a semantic match says nothing about which field
# the words were in.
SEARCH_FIELDS = ("all", "title", "body")


def normalize_search_field(value) -> str:
    value = _normalize_text(value).lower()
    return value if value in SEARCH_FIELDS else "all"


def fold_search_text(text) -> str:
    """Query and article text folded the same way, so a search matches across
    Arabic spelling variation (diacritics, tatweel, alef forms, ى/ي, ة/ه) and
    Arabic-Indic digits, as well as case."""
    return fold(_normalize_text(text))


def _fetch_all_articles(search=None, sentiment=None, category=None, project_id=None, *, select=ARTICLES_SELECT, order=DEFAULT_SORT, limit=SEARCH_SCAN_LIMIT, date_from=None, date_to=None, source_url=None, source_host=None, added_from=None, added_to=None, status=None, article_ids=None, max_rows=SEARCH_SCAN_LIMIT):
    if not config.DATABASE_URL:
        return []

    rows = []
    page_size = 500
    offset = 0
    limit = max(1, min(int(limit or max_rows), max_rows))

    # Resolved once up front rather than inside the loop below: source_host
    # has no index to filter on, so resolving it is a full scan of the
    # project's articles (see list_article_ids_for_source_host) - paying
    # that cost again on every page of this scan would turn one search into
    # several full-project scans.
    source_host_ids = None
    if project_id is not None and _normalize_text(source_host):
        source_host_ids = list_article_ids_for_source_host(project_id, source_host)

    while len(rows) < limit:
        want = min(page_size, limit - len(rows))
        batch, _ = _fetch_articles(
            limit=want,
            offset=offset,
            search=search,
            sentiment=sentiment,
            category=category,
            project_id=project_id,
            order=order,
            select=select,
            date_from=date_from,
            date_to=date_to,
            source_url=source_url,
            source_host=source_host,
            source_host_ids=source_host_ids,
            added_from=added_from,
            added_to=added_to,
            status=status,
            max_limit=page_size,
            article_ids=article_ids,
        )
        if not batch:
            break
        rows.extend(batch)
        # A page shorter than the one asked for is the end of the result set -
        # compare against `want`, not page_size, since the final page is
        # deliberately trimmed to the remaining budget.
        if len(batch) < want:
            break
        offset += len(batch)

    return rows[:limit]


def _search_query_embedding(search: str):
    text = _normalize_text(search)
    if not text:
        return []

    embedding = get_embedding(text, role="query")
    if not embedding:
        return []
    vector = embedding.get("embedding_json") or []
    return vector if isinstance(vector, list) else []


def _article_search_blob(row: dict, field: str = "all") -> str:
    if field == "title":
        return fold_search_text(row.get("title"))
    if field == "body":
        return fold_search_text(row.get("text"))
    insight = row.get("insight_json") if isinstance(row.get("insight_json"), dict) else {}
    parts = [
        row.get("title"),
        row.get("summary"),
        row.get("text"),
        row.get("source"),
        row.get("source_url"),
        row.get("author"),
        insight.get("topic"),
        insight.get("summary"),
        row.get("article_category"),
        row.get("category"),
    ]
    return fold_search_text(" ".join(_normalize_text(value) for value in parts if _normalize_text(value)))


def _semantic_score(row: dict, query_embedding) -> float:
    candidate_embedding = row.get("embedding_json") or []
    if not (query_embedding and isinstance(candidate_embedding, list) and candidate_embedding):
        return 0.0
    return max(0.0, cosine_similarity(query_embedding, candidate_embedding))


def _semantic_floor(scores: list[float]) -> float:
    """The score a meaning match has to reach for this query over these
    candidates: SEARCH_SEMANTIC_MATCH_THRESHOLD, and also
    SEARCH_SEMANTIC_MIN_MARGIN above the query's median similarity to them
    (see config). The median is the query's background level - gibberish is
    about as close to every article as to its closest one."""
    threshold = config.SEARCH_SEMANTIC_MATCH_THRESHOLD
    margin = config.SEARCH_SEMANTIC_MIN_MARGIN
    scored = sorted(score for score in scores if score > 0)
    if len(scored) < max(1, config.SEARCH_SEMANTIC_BASELINE_MIN_ROWS):
        return threshold + margin
    middle = len(scored) // 2
    median = scored[middle] if len(scored) % 2 else (scored[middle - 1] + scored[middle]) / 2
    return max(threshold, median + margin)


def _score_search_row(row: dict, search: str, query_embedding: list[float] | None = None, field: str = "all",
                      keyword_candidate: bool = True, *, semantic_score: float | None = None,
                      semantic_floor: float | None = None):
    """(score, matched). `keyword_candidate=False` says the database already
    found no keyword match in this row (it is here only as a semantic
    candidate), so its text isn't folded again. `semantic_score` when already
    computed; `semantic_floor` is what it must reach to count as a match on
    its own (_semantic_floor(); default: the fixed threshold)."""
    search_text = fold_search_text(search)
    if not search_text:
        return 0.0, False

    blob = _article_search_blob(row, field) if keyword_candidate else ""
    if not blob and not (query_embedding and field == "all"):
        return 0.0, False

    tokens = [token for token in re.split(r"\W+", search_text) if len(token) > 1]
    keyword_hits = sum(1 for token in tokens if token in blob)
    exact_phrase_hit = search_text in blob
    keyword_score = 0.0
    if tokens:
        keyword_score = min(1.0, keyword_hits / len(tokens))
    elif exact_phrase_hit:
        keyword_score = 1.0

    if not (query_embedding and field == "all"):
        semantic_score = 0.0
    elif semantic_score is None:
        semantic_score = _semantic_score(row, query_embedding)
    if semantic_floor is None:
        semantic_floor = config.SEARCH_SEMANTIC_MATCH_THRESHOLD

    score = max(keyword_score, semantic_score)
    if exact_phrase_hit:
        score = min(1.0, score + 0.1)
    elif keyword_score and semantic_score:
        score = min(1.0, (keyword_score * 0.45) + (semantic_score * 0.55))

    # Every token has to hit, not just one - a query like "Stellantis battery"
    # must not match every article merely because "Stellantis" (the brand
    # name in this project's every title) is present on its own.
    keyword_match = bool(tokens) and keyword_hits == len(tokens)
    matched = exact_phrase_hit or keyword_match or (semantic_score > 0 and semantic_score >= semantic_floor)
    return score, matched


def _rank_search_rows(rows, search: str, field: str = "all", *, query_embedding=None, keyword_ids=None,
                      closest_fallback=True):
    """`keyword_ids`: the rows the database found a keyword match in (None =
    every row may hold one); `query_embedding` when already computed.
    `closest_fallback=False` drops the closest-anyway fallback: nothing
    matched is nothing found (a search that filters a list, not ranks it)."""
    ranked_rows, matched_rows, _ = _rank_search_rows_detail(
        rows, search, field, query_embedding=query_embedding, keyword_ids=keyword_ids,
        closest_fallback=closest_fallback,
    )
    return ranked_rows, matched_rows


def _rank_search_rows_detail(rows, search: str, field: str = "all", *, query_embedding=None, keyword_ids=None,
                             closest_fallback=True, baseline_rows=None):
    """_rank_search_rows() plus whether the rows are the closest-anyway
    fallback (nothing actually matched) rather than matches.
    `baseline_rows`: the rows the semantic floor's median is measured over
    (None = `rows` themselves). A filtered search passes the unfiltered
    scan here, so narrowing the list can't raise the bar a match must clear."""
    search_text = _normalize_text(search)
    field = normalize_search_field(field)
    if not search_text or not rows:
        return rows, [], False

    if query_embedding is None:
        query_embedding = _search_query_embedding(search_text) if field == "all" else []
    use_semantic = bool(query_embedding) and field == "all"
    semantic_scores = [_semantic_score(row, query_embedding) if use_semantic else 0.0 for row in rows]
    if baseline_rows is None:
        baseline_scores = semantic_scores
    else:
        baseline_scores = [_semantic_score(row, query_embedding) if use_semantic else 0.0 for row in baseline_rows]
    semantic_floor = _semantic_floor(baseline_scores)
    ranked = []
    matched_rows = []
    for index, row in enumerate(rows):
        candidate = keyword_ids is None or row.get("id") in keyword_ids
        score, matched = _score_search_row(
            row, search_text, query_embedding, field, keyword_candidate=candidate,
            semantic_score=semantic_scores[index], semantic_floor=semantic_floor,
        )
        ranked.append((score, matched, index, row))
        if matched:
            matched_rows.append(row)

    ranked_rows = [
        row
        for score, matched, index, row in sorted(
            ranked,
            key=lambda item: (
                -item[0],
                item[2],
            ),
        )
        if matched
    ]
    # The closest-anyway fallback ranks by meaning; without a query embedding
    # (no embedding model, or a search inside one field) every score would be
    # zero and it would just list the newest articles, so nothing found is
    # nothing found.
    if not ranked_rows and field == "all" and query_embedding and closest_fallback:
        ranked_rows = [row for _, _, _, row in sorted(ranked, key=lambda item: (-item[0], item[2]))[:50]]
        matched_rows = ranked_rows
        return ranked_rows, matched_rows, bool(ranked_rows)
    return ranked_rows, matched_rows, False


def _keyword_terms(search):
    """(folded phrase, folded words) - what _score_search_row() matches on."""
    phrase = fold_search_text(search)
    return phrase, [token for token in re.split(r"\W+", phrase) if len(token) > 1]


def _narrows(filters: dict) -> bool:
    """Whether any filter beyond the project narrows the searched articles."""
    return any(
        value not in (None, "") for key, value in filters.items() if key != "project_id"
    )


def _semantic_baseline_rows(filters: dict, rows=None, scan_ids=None):
    """The rows every search measures its semantic floor against: the
    project's newest unfiltered scan (ids + embeddings only), whatever the
    filters or keyword hits. A filtered search reads it separately; an
    unfiltered one already holds it - `scan_ids` (the semantic candidates)
    picked out of `rows`, which also carry the keyword hits. None when the
    candidates are exactly that scan. Without one fixed population, a topical
    filter (an event type, a place) or a crowd of on-topic keyword hits lifts
    the median, so a filtered search would stop being a subset of the
    unfiltered one."""
    if _narrows(filters):
        return _fetch_all_articles(project_id=filters.get("project_id"), select="id, embedding_json", order=DEFAULT_SORT)
    if scan_ids is None:
        return None
    scan = set(scan_ids)
    return [row for row in rows or [] if row.get("id") in scan]


def search_results(search=None, sentiment=None, category=None, project_id=None, date_from=None, date_to=None, source_url=None, source_host=None, added_from=None, added_to=None, status=None, select=ARTICLES_SELECT, article_ids=None, search_in="all", closest_fallback=True):
    """(rows, total). See search_results_detail() for whether the rows are
    real matches or only the closest-anyway fallback."""
    rows, total, _ = search_results_detail(
        search=search, sentiment=sentiment, category=category, project_id=project_id, date_from=date_from,
        date_to=date_to, source_url=source_url, source_host=source_host, added_from=added_from, added_to=added_to,
        status=status, select=select, article_ids=article_ids, search_in=search_in, closest_fallback=closest_fallback,
    )
    return rows, total


def search_results_detail(search=None, sentiment=None, category=None, project_id=None, date_from=None, date_to=None, source_url=None, source_host=None, added_from=None, added_to=None, status=None, select=ARTICLES_SELECT, article_ids=None, search_in="all", closest_fallback=True):
    """(rows, total, closest_fallback_used): the third is True when nothing
    matched and the rows are only the articles closest in meaning, so the
    caller can say so instead of presenting them as matches."""
    field = normalize_search_field(search_in)
    keyword = _keyword_terms(search)
    filters = dict(
        sentiment=sentiment, category=category, project_id=project_id, date_from=date_from, date_to=date_to,
        source_url=source_url, source_host=source_host, added_from=added_from, added_to=added_to,
        article_ids=article_ids, status=status,
    )
    if not keyword[0]:
        # Nothing left to match on (no search, or punctuation/diacritics
        # only): a field search finds nothing; otherwise rank the newest scan.
        if field != "all":
            return [], 0, False
        keyword = None

    # Semantic candidates (the newest in-scope articles) only when there is a
    # query embedding to rank them with - with no embedding model they could
    # never match, and folding their text is most of a search's cost.
    query_embedding = _search_query_embedding(search) if field == "all" else []
    semantic_ids = None
    if keyword is not None and query_embedding:
        semantic_ids = [row["id"] for row in _fetch_all_articles(**filters, select="id", order=DEFAULT_SORT)]

    keyword_ids = None
    if keyword is None:
        rows = _fetch_all_articles(**filters, select=select, order=DEFAULT_SORT)
    else:
        source_host_value = _normalize_text(source_host)
        id_filters = dict(filters, source_host=None)
        if project_id is not None and source_host_value:
            id_filters["source_host_ids"] = list_article_ids_for_source_host(project_id, source_host_value)
        keyword_ids = keyword_match_ids(keyword, field, None, limit=KEYWORD_MATCH_LIMIT, order=DEFAULT_SORT, **id_filters)
        candidate_ids = list(dict.fromkeys([*keyword_ids, *(semantic_ids or [])]))
        # Every other filter is already applied to these ids.
        rows = _fetch_all_articles(
            select=select, order=DEFAULT_SORT, article_ids=candidate_ids,
            limit=KEYWORD_MATCH_LIMIT, max_rows=KEYWORD_MATCH_LIMIT,
        ) if candidate_ids else []
        keyword_ids = set(keyword_ids)
    ranked_rows, _matched_rows, used_fallback = _rank_search_rows_detail(
        rows, search, search_in, query_embedding=query_embedding, keyword_ids=keyword_ids,
        closest_fallback=closest_fallback,
        baseline_rows=_semantic_baseline_rows(filters, rows, semantic_ids) if rows and query_embedding else None,
    )
    return ranked_rows, len(ranked_rows), used_fallback
