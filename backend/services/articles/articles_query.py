"""Base read access to the articles table: filtering, paging, sorting, the
idea-cluster and per-article-analysis lookups, and the JSONL export's wider
column selection.

This is the layer articles_search.py (ranking/scoring) and
articles_analytics.py (rollups) both build on; it must not import either -
articles_store.py is what composes all three back into one browsing API.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
from urllib.parse import urlparse

import config
import db
from analysis.normalize import demographic_bucket
from services.actors.resolver import shared_resolver
from services.articles.source_trust import TIERS as TRUST_TIERS
from services.articles.source_trust import resolve_many as resolve_source_trust
from services.articles import source_profile
from services.intelligence.intelligence import market_reports_excluded
from services.projects.projects_store import list_article_ids_for_project
import logging

logger = logging.getLogger(__name__)

# project_document_articles._materialize() writes this scheme onto every
# article.url that has no real one (an LLM split of an uploaded document);
# a JSONL-imported record's own url rides through unchanged instead. This is
# the one place that turns that per-article distinction into "the source" a
# human would recognize - see list_project_sources() below.
SYNTHETIC_SOURCE_PREFIX = "document://"

ARTICLES_SELECT = (
    "id,url,source,source_url,title,author,published,published_at,published_precision,text,fetched_at,summary,"
    "sentiment,relevance_score,category,article_category,writer_tone,article_tone,region,gender,age_range,segment,verified,"
    "sentiment_status,classification_status,analysis_status,"
    "insight_json,analysis_model,"
    "analysis_prompt_version,analyzed_at,organizations,entities,topics,key_points,"
    "risks,opportunities,brands,car_models,embedding_json,embedding_model,embedding_source,embedded_at,created_at,"
    "source_language,source_language_confidence,source_run_snapshot,source_provenance"
)


@lru_cache(maxsize=1)
def _export_select():
    """The wider column list used by the JSONL export.

    ARTICLES_SELECT is tuned for the dashboard's article cards and omits a lot
    of what the row actually stores (sentiment_score, the per-stage confidences
    and model names, published_at/precision, analysis_status, ...). The upsert
    behind the import endpoint writes *every* mutable column from `excluded`,
    so exporting the narrow list and re-importing it would null those out.
    Selecting exactly what the upsert writes keeps export -> import lossless.

    Also unions in ARTICLES_SELECT itself: `segment` (and any other future
    dashboard-list field) is derived/written outside the upsert - see
    store.py's _replace_article_children(), which sets it from the
    per-article-opinion majority vote rather than from ARTICLE_MUTABLE_FIELDS
    - so it would otherwise be visible on every article card yet silently
    absent from the export. Whatever the dashboard shows for an article, the
    export must be able to carry too.

    Built from the live table rather than hardcoded so a database that hasn't
    had every migration applied yet exports the columns it does have instead of
    failing the whole query on one missing name. stored_article_fields() only
    filters ARTICLE_MUTABLE_FIELDS this way (the upsert's own write-set), so
    the names unioned in above from ARTICLES_SELECT - `segment` included -
    are filtered again here, against _article_table_columns() directly
    (the raw column list, not ARTICLE_MUTABLE_FIELDS-shaped), so a
    pre-migration column named here the same way still comes back empty
    (an unreachable/errored connection) rather than partially filtered - in
    which case every candidate name is kept, matching stored_article_fields()'s
    own "can't check, so trust everything" fallback."""
    from services.articles.store import _article_table_columns, stored_article_fields

    fields = ["id", *stored_article_fields(), *ARTICLES_SELECT.split(","), "created_at"]
    live_columns = _article_table_columns()
    seen = set()
    ordered = []
    for field in fields:
        if field in seen:
            continue
        if live_columns and field not in live_columns:
            continue
        seen.add(field)
        ordered.append(field)
    return ",".join(ordered)


VALID_TONES = {
    "neutral",
    "positive",
    "enthusiastic",
    "optimistic",
    "critical",
    "skeptical",
    "negative",
    "concerned",
    "angry",
    "sarcastic",
    "humorous",
    "formal",
    "informal",
}

SORTABLE_COLUMNS = {
    "published",
    "relevance_score",
    "created_at",
    "title",
    "source",
    "category",
    "sentiment",
}

MAX_LIMIT = 100
# Page size for internal readers that walk the whole result set (export,
# search scan, stats). Distinct from MAX_LIMIT, which caps what one *API*
# response may return and must not silently cap a bulk read: a loop that asks
# _fetch_articles for more than its ceiling gets a short page back and reads
# that as "no more rows", stopping at MAX_LIMIT. Bulk callers therefore pass
# max_limit=BULK_PAGE_SIZE so the page they ask for is the page they get.
BULK_PAGE_SIZE = 500
DEFAULT_LIMIT = 24
DEFAULT_SORT = "published.desc"


def _normalize_text(value: str | None) -> str:
    return (value or "").strip()


def _normalize_sentiment(value: str | None) -> str:
    return _normalize_text(value).lower()


def _normalize_category(value: str | None) -> str:
    return _normalize_text(value).lower()


def _normalize_article_category(value: str | None) -> str:
    return _normalize_text(value).lower() or "general_article"


def _normalize_tone(value: str | None) -> str:
    tone = _normalize_text(value).lower()
    return tone if tone in VALID_TONES else "neutral"


def _normalize_date_bound(value: str | None) -> str:
    """Validate a date/datetime filter bound before it reaches SQL.

    An invalid value is dropped (treated as "no bound") rather than sent to
    Postgres, so a bad query param can't blow up the request or silently
    zero out a report - it just falls back to unfiltered for that bound.
    """
    text = _normalize_text(value)
    if not text:
        return ""
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return text


def _is_date_only(value: str) -> bool:
    """True for a `YYYY-MM-DD` bound (what a date input sends), as opposed to
    a full timestamp."""
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return len(value) == 10


def _normalize_limit(value, default=DEFAULT_LIMIT, max_limit=MAX_LIMIT):
    try:
        limit = int(value)
    except Exception:
        logger.debug("_normalize_limit(): ignored error, using fallback", exc_info=True)
        limit = default
    return max(1, min(limit, max_limit))


def _normalize_offset(value):
    try:
        offset = int(value)
    except Exception:
        logger.debug("_normalize_offset(): ignored error, using fallback", exc_info=True)
        offset = 0
    return max(0, offset)


def _normalize_sort(value: str | None):
    raw = _normalize_text(value) or DEFAULT_SORT
    direction = "desc"
    field = raw

    if raw.startswith("-"):
        field = raw[1:]
        direction = "desc"
    elif "." in raw:
        parts = raw.split(".", 1)
        field = parts[0]
        direction = parts[1] if parts[1] in {"asc", "desc"} else "desc"
    elif raw.endswith("_asc"):
        field = raw[:-4]
        direction = "asc"
    elif raw.endswith("_desc"):
        field = raw[:-5]
        direction = "desc"

    if field not in SORTABLE_COLUMNS:
        field = "published"

    return field, direction


def _order_sql(field, direction):
    """ORDER BY for a normalized sort. "published" sorts on the parsed
    `published_at` - `published` is the date as text, which sorts "3 نوفمبر"
    after "2026-12-01" - with undated articles last either way; `id` breaks
    ties so offset pages never repeat or skip a row."""
    tie_break = "" if field == "id" else f", id {direction}"
    if field == "published":
        return f"published_at {direction} nulls last{tie_break}"
    return f"{field} {direction}{tie_break}"


def _real_source_host(url: str) -> str:
    """The "real source" grouping key for one article's own `url` - shared by
    list_project_sources() (which shows it as a label) and
    list_article_ids_for_source_host() (which matches against it), so the two
    can't drift apart. `urlparse` can't find a hostname in a scheme-less URL
    (e.g. "example.com/a", common in hand-typed or JSONL-imported data), in
    which case the whole URL stands in as its own grouping key - same
    fallback list_project_sources always used, now shared instead of
    duplicated with a narrower one that never matched it."""
    return (urlparse(url).hostname or url).lower()


def real_source_url(url, provenance=None) -> str:
    """The link an article's real source is grouped by: its own `url` when
    that is real, else the record's `source_provenance.original_url` (a JSONL
    record's link, or the wizard's "Original publisher URL"), else its
    `collection_source_url` - where records.py files a record whose only link
    was a `source_url` field. "" when there is none (an LLM split with no
    publisher), which leaves the article in its document's group."""
    url = str(url or "").strip()
    if url and not url.startswith(SYNTHETIC_SOURCE_PREFIX):
        return url
    provenance = provenance if isinstance(provenance, dict) else {}
    for value in (provenance.get("original_url"), provenance.get("collection_source_url")):
        text = str(value or "").strip()
        if text and not text.startswith(SYNTHETIC_SOURCE_PREFIX):
            return text
    return ""


def source_group_identity(url, source, source_url, provenance=None):
    """(key, type, label, link) for one article row's source group - shared
    by list_project_sources() (the Sources tab) and list_project_source_keys()
    (validating a trust-tier write - see source_trust.py - targets a source
    this project can actually see), so the two can't drift apart. Also how the
    Export Summary PDF (services/reports/report_data.py) looks up the same
    tier the Sources tab shows for an article's source. Pass the row's
    `source_provenance`: without it an imported record whose `url` is
    synthetic groups under its uploaded file instead of its outlet."""
    url = real_source_url(url, provenance)
    is_real = bool(url)
    if is_real:
        host = _real_source_host(url)
        return f"real:{host}", "real", host, f"https://{host}"
    source_url = source_url or ""
    return f"document:{source_url}", "document", (source or "Uploaded document"), (source_url or None)


def list_article_ids_for_source_host(project_id, host):
    """Article ids, scoped to `project_id`, whose own `url` (a "real" source -
    see SYNTHETIC_SOURCE_PREFIX) resolves to this hostname - the query-side
    counterpart to list_project_sources()'s "real" grouping below, used by the
    Articles page's source filter. Hostname isn't a stored column (it's
    derived from `url` the same way list_project_sources derives it), so
    matching it means reading each candidate row rather than an indexed
    lookup - bounded to one project's articles, same as list_project_sources."""
    host_value = (host or "").strip().lower()
    if not project_id or not host_value or not config.DATABASE_URL:
        return []
    article_ids = list_article_ids_for_project(project_id)
    if not article_ids:
        return []
    try:
        rows = db.fetch_all("select id, url, source_provenance from articles where id = any(%s)", (article_ids,))
    except Exception:
        logger.warning("list_article_ids_for_source_host() failed; using fallback", exc_info=True)
        return []
    matches = []
    for row in rows:
        url = real_source_url(row.get("url"), row.get("source_provenance"))
        if not url:
            continue
        if _real_source_host(url) == host_value:
            matches.append(row["id"])
    return matches


# Spellings analysis.figure_counts.fold() (what articles_search folds the
# query and the article text with) treats as one character, keyed by the
# folded character: alef forms, ى/ي, ة/ه, Arabic-Indic/Persian digits, the
# Arabic decimal/thousands/list separators. Tashkeel and tatweel are dropped
# by the fold, so they may appear after any character in the raw text.
_SPELLING_VARIANTS = {
    "ا": "اأإآ", "ي": "يى", "ه": "هة", ".": ".٫", ",": ",٬،",
    **{str(d): f"{d}{chr(0x0660 + d)}{chr(0x06F0 + d)}" for d in range(10)},
}
_DROPPED_MARKS = "[" + chr(0x064B) + "-" + chr(0x0652) + chr(0x0670) + chr(0x0640) + "]*"
# fold() also drops a thousands separator between digits ("1,200" -> "1200"),
# after first turning the Arabic thousands separator (U+066C) and Arabic
# comma (U+060C) into "," - so "١٬٢٠٠" and "١٠،٠٠٠" fold to 1200 / 10000 too.
_DIGIT_SEPARATOR = "[, " + chr(0x00A0) + chr(0x202F) + chr(0x066C) + chr(0x060C) + "]?"


def _variant_pattern(folded: str) -> str:
    """A Postgres regex matching, in raw lowercased text, every spelling
    that folds to `folded`. A superset is fine (articles_search re-checks
    every candidate with the real fold); missing one is not. Much cheaper
    than folding every article's text in SQL - translate() over multibyte
    text is the slow part."""
    parts = []
    for char in folded:
        variants = _SPELLING_VARIANTS.get(char)
        if variants:
            parts.append("[" + variants + "]")
        elif char.isalnum():
            parts.append(char)
        else:
            parts.append("\\" + char)
        parts.append(_DROPPED_MARKS)
        if char.isdigit():
            parts.append(_DIGIT_SEPARATOR)
    return "".join(parts)


def _needs_variants(folded: str) -> bool:
    return any(char in _SPELLING_VARIANTS or not char.isascii() for char in folded)


# The text a search looks through, per field - articles_search._article_search_blob()'s columns.
_SEARCH_BLOB_SQL = {
    "title": "coalesce(title, '')",
    "body": "coalesce(text, '')",
    "all": (
        "concat_ws(' ', nullif(btrim(title), ''), nullif(btrim(summary), ''), nullif(btrim(text), ''), "
        "nullif(btrim(source), ''), nullif(btrim(source_url), ''), nullif(btrim(author), ''), "
        "nullif(btrim(insight_json ->> 'topic'), ''), nullif(btrim(insight_json ->> 'summary'), ''), "
        "nullif(btrim(article_category), ''), nullif(btrim(category), ''))"
    ),
}


def _keyword_clause(keyword, field, or_ids):
    """(sql, params) for "the `field` text contains every query word, folded"
    - `keyword` is (folded phrase, [folded words]) - or the row is one of
    `or_ids` (the semantic half's candidates). A query with no word longer
    than one character is matched as a whole phrase. Plain ASCII words take a
    substring test; anything fold() could spell differently, a regex of its
    variants (_variant_pattern)."""
    phrase, words = keyword
    terms = words or [phrase]
    blob = f"lower({_SEARCH_BLOB_SQL.get(field, _SEARCH_BLOB_SQL['all'])})"
    tests, params = [], []
    for term in terms:
        if _needs_variants(term):
            tests.append("f.b ~ %s")
            params.append(_variant_pattern(term))
        else:
            tests.append("strpos(f.b, %s) > 0")
            params.append(term)
    sql = f"exists (select 1 from (select {blob} as b) f where {' and '.join(tests)})"
    if or_ids:
        sql = f"({sql} or id = any(%s))"
        params.append(list(or_ids))
    return sql, params


def _where_parts(search=None, sentiment=None, category=None, project_id=None, date_from=None, date_to=None, source_url=None, source_host=None, source_host_ids=None, added_from=None, added_to=None, status=None, article_ids=None, keyword=None, keyword_field="all", keyword_or_ids=None):
    clauses = []
    params = []

    if keyword is not None:
        keyword_sql, keyword_params = _keyword_clause(keyword, keyword_field, keyword_or_ids)
        clauses.append(keyword_sql)
        params.extend(keyword_params)

    # An explicit id set (a dashboard evidence link - see
    # services/intelligence/evidence_links.py) narrows everything else below; an
    # empty set means "nothing matched", not "no restriction".
    if article_ids is not None:
        if not article_ids:
            clauses.append("id = -1")
        else:
            clauses.append("id = any(%s)")
            params.append(list(article_ids))

    term = _normalize_text(search)
    if term:
        escaped = term.replace(",", " ").replace("%", "").replace("*", "")
        pattern = f"%{escaped}%"
        clauses.append(
            "("
            "title ilike %s or summary ilike %s or text ilike %s or "
            "source ilike %s or source_url ilike %s or author ilike %s"
            ")"
        )
        params.extend([pattern] * 6)

    sentiment_value = _normalize_sentiment(sentiment)
    if sentiment_value and sentiment_value != "all":
        clauses.append("sentiment = %s")
        params.append(sentiment_value)
        clauses.append("sentiment_status in ('ran', 'ran_via_llm')")

    status_value = _normalize_text(status).lower()
    if status_value == "pending":
        clauses.append("analysis_status in ('pending', 'processing')")
    elif status_value == "failed":
        clauses.append("(analysis_status in ('failed', 'partial') or sentiment_status = 'failed')")
    elif status_value == "not_assessed":
        clauses.append(
            "analysis_status = 'success' and "
            "(sentiment_status is null or sentiment_status = 'skipped_model_unavailable')"
        )
    elif status_value in {"assessed", "success"}:
        clauses.append("analysis_status = 'success' and sentiment_status in ('ran', 'ran_via_llm')")

    category_value = _normalize_category(category)
    if category_value and category_value != "all":
        clauses.append("category = %s")
        params.append(category_value)

    if project_id is not None:
        project_article_ids = list_article_ids_for_project(project_id)
        if not project_article_ids:
            clauses.append("id = -1")
        else:
            clauses.append("id = any(%s)")
            params.append(project_article_ids)

    source_url_value = _normalize_text(source_url)
    if source_url_value:
        clauses.append("lower(source_url) = %s")
        params.append(source_url_value.lower())

    # A caller that already resolved source_host to ids (see
    # list_article_ids_for_source_host's docstring on why that resolution
    # isn't a cheap indexed lookup) passes them in directly via
    # source_host_ids so a multi-page reader doesn't redo that full-project
    # scan on every page - see articles_search._fetch_all_articles and
    # articles_store.export_articles.
    if source_host_ids is not None:
        matching_ids = source_host_ids
        if not matching_ids:
            clauses.append("id = -1")
        else:
            clauses.append("id = any(%s)")
            params.append(matching_ids)
    else:
        source_host_value = _normalize_text(source_host)
        if source_host_value:
            matching_ids = list_article_ids_for_source_host(project_id, source_host_value)
            if not matching_ids:
                clauses.append("id = -1")
            else:
                clauses.append("id = any(%s)")
                params.append(matching_ids)

    # Same rule as intelligence.article_date(): the parsed date, and the
    # import date only for an article that never had a publish date.
    article_date_sql = "coalesce(published_at, case when nullif(btrim(published), '') is null then created_at end)"
    date_from_value = _normalize_date_bound(date_from)
    if date_from_value:
        clauses.append(f"{article_date_sql} >= %s")
        params.append(date_from_value)

    date_to_value = _normalize_date_bound(date_to)
    if date_to_value:
        clauses.append(f"{article_date_sql} <= %s")
        params.append(date_to_value)

    # "Added" = when the article entered this app (`created_at`). Not
    # `fetched_at`: that was the removed scraper's crawl time, and nothing in
    # this fork writes it, so filtering on it hid every uploaded article.
    added_from_value = _normalize_date_bound(added_from)
    if added_from_value:
        clauses.append("created_at >= %s")
        params.append(added_from_value)

    added_to_value = _normalize_date_bound(added_to)
    if added_to_value:
        if _is_date_only(added_to_value):
            # A bare date is inclusive of that whole day - `<= '2026-11-17'`
            # would stop at midnight and drop everything added that day.
            clauses.append("created_at < %s::date + 1")
        else:
            clauses.append("created_at <= %s")
        params.append(added_to_value)

    if clauses:
        return " where " + " and ".join(clauses), params
    return "", params


def keyword_match_ids(keyword, keyword_field="all", keyword_or_ids=None, *, limit, order=DEFAULT_SORT, **filters) -> list[int]:
    """Ids of every article within `filters` whose folded text matches
    `keyword` (or is one of `keyword_or_ids`), in `order`, at most `limit`.
    One pass over the text and no text sent back - the search then reads
    only these rows (articles_search.search_results)."""
    if not config.DATABASE_URL:
        return []
    field, direction = _normalize_sort(order)
    where_sql, params = _where_parts(keyword=keyword, keyword_field=keyword_field, keyword_or_ids=keyword_or_ids, **filters)
    try:
        rows = db.fetch_all(
            f"select id from articles {where_sql} order by {_order_sql(field, direction)} limit %s",
            (*params, int(limit)),
        ) or []
    except Exception:
        logger.warning("keyword_match_ids() failed; using fallback", exc_info=True)
        return []
    return [int(row["id"]) for row in rows]


def _fetch_articles(limit=None, offset=None, search=None, sentiment=None, category=None, project_id=None, order="published.desc", select=ARTICLES_SELECT, date_from=None, date_to=None, source_url=None, source_host=None, source_host_ids=None, added_from=None, added_to=None, status=None, max_limit=MAX_LIMIT, article_ids=None):
    if not config.DATABASE_URL:
        return [], 0

    field, direction = _normalize_sort(order)
    limit = _normalize_limit(limit, max_limit=max_limit)
    offset = _normalize_offset(offset)
    where_sql, params = _where_parts(
        search=search,
        sentiment=sentiment,
        category=category,
        project_id=project_id,
        date_from=date_from,
        date_to=date_to,
        source_url=source_url,
        source_host=source_host,
        source_host_ids=source_host_ids,
        added_from=added_from,
        added_to=added_to,
        article_ids=article_ids,
        status=status,
    )

    try:
        rows = db.fetch_all(
            f"""
            select {select}
            from articles
            {where_sql}
            order by {_order_sql(field, direction)}
            limit %s offset %s
            """,
            (*params, limit, offset),
        )
        count_row = db.fetch_one(
            f"""
            select count(*)::int as total
            from articles
            {where_sql}
            """,
            tuple(params),
        )
        total = int((count_row or {}).get("total") or len(rows))
        return rows, total
    except Exception:
        logger.warning("_fetch_articles() failed; using fallback", exc_info=True)
        return [], 0


def _project_similarity_scores(project_id):
    """{article_id: score} for one project, or {} when there is nothing to
    attach. Split out so a streaming reader can look them up once up front
    instead of per page."""
    from services.projects.projects_store import list_article_similarity_scores_for_project

    if project_id is None:
        return {}
    return list_article_similarity_scores_for_project(project_id) or {}


def _apply_similarity_scores(rows, scores):
    if not scores:
        return rows
    for row in rows:
        try:
            article_id = int(row.get("id"))
        except Exception:
            logger.debug("_apply_similarity_scores(): ignored error, using fallback", exc_info=True)
            continue
        if article_id in scores:
            row["project_similarity_score"] = scores[article_id]
    return rows


def _attach_project_similarity_scores(rows, project_id):
    if project_id is None or not rows:
        return rows
    return _apply_similarity_scores(rows, _project_similarity_scores(project_id))


def list_idea_clusters_for_project(project_id, limit=50, offset=0):
    """Paginated cross-article idea clusters for a project (see schema.sql's
    idea_clusters/idea_cluster_articles - the persisted, cross-run
    counterpart to analysis/aggregation.py's per-run in-memory rollup).

    Returns the empty page shape for a falsy project_id or on a database
    that hasn't had schema.sql re-run yet (idea_clusters doesn't exist),
    same defensive style as the rest of this module's DB calls.
    """
    limit = _normalize_limit(limit, default=50)
    offset = _normalize_offset(offset)
    empty = {"clusters": [], "total": 0, "limit": limit, "offset": offset}
    if not project_id or not config.DATABASE_URL:
        return empty
    try:
        rows = db.fetch_all(
            """
            select id, idea, type, category, frequency_estimate, first_seen_at, last_seen_at
            from idea_clusters
            where project_id = %s
            order by frequency_estimate desc, last_seen_at desc
            limit %s offset %s
            """,
            (int(project_id), limit, offset),
        )
        count_row = db.fetch_one(
            "select count(*)::int as total from idea_clusters where project_id = %s",
            (int(project_id),),
        )
    except Exception:
        logger.warning("list_idea_clusters_for_project() failed; using fallback", exc_info=True)
        return empty
    return {"clusters": rows, "total": int((count_row or {}).get("total") or 0), "limit": limit, "offset": offset}


def list_articles_for_idea_cluster(cluster_id, project_id, limit=10, offset=0):
    """Representative source articles for one idea cluster, scoped to the
    project it belongs to (so a cluster from a project the caller can't see
    can't be browsed by guessing its id). Returns None - distinct from the
    empty page shape - when the cluster doesn't exist or isn't in that
    project, so the caller can 404 instead of showing an empty result."""
    limit = _normalize_limit(limit, default=10, max_limit=500)
    offset = _normalize_offset(offset)
    if not config.DATABASE_URL:
        return None
    try:
        cluster = db.fetch_one(
            "select id from idea_clusters where id = %s and project_id = %s",
            (int(cluster_id), int(project_id)),
        )
        if not cluster:
            return None
        rows = db.fetch_all(
            """
            select a.id, a.url, a.title, a.source, a.published, a.summary, a.sentiment, a.pipeline_run_id
            from articles a
            join idea_cluster_articles ica on ica.article_id = a.id
            where ica.idea_cluster_id = %s
            order by a.published_at desc nulls last, a.created_at desc
            limit %s offset %s
            """,
            (int(cluster_id), limit, offset),
        )
        count_row = db.fetch_one(
            "select count(*)::int as total from idea_cluster_articles where idea_cluster_id = %s",
            (int(cluster_id),),
        )
    except Exception:
        logger.warning("list_articles_for_idea_cluster() failed; using fallback", exc_info=True)
        return None
    return {"articles": rows, "total": int((count_row or {}).get("total") or 0), "limit": limit, "offset": offset}


def list_project_sources(project_id, limit=20, offset=0):
    """Every distinct place this project's articles came from, grouped the
    way a human would recognize "source" rather than the way the schema
    stores it: `articles.source`/`source_url` always point at the uploaded
    document (see project_document_articles._materialize()'s own comment),
    even for a JSONL-imported article whose `url` is a real, distinct page.
    So a real source is grouped by that article's own `url` (by hostname -
    the same real outlet publishes many articles, but each has its own
    page), and a document-sourced article groups by its document's
    synthetic source_url, same as every other document-scoped view
    (ArticlesPage's source filter).

    Each group carries a capped preview of its own articles (newest first)
    rather than requiring a second request per source - project article
    counts here are small enough that this stays cheap, and it sidesteps
    needing a by-hostname filter that nothing else in the app has.

    Grouping needs every one of the project's articles regardless of page,
    so `limit`/`offset` page the resulting *source groups*, not the article
    query - the Sources tab's pagination, not a per-article one.

    Returns {"sources": [], "total": 0, "limit": limit, "offset": offset}
    for a falsy project_id or a database that hasn't had schema.sql re-run
    yet, same defensive style as the rest of this module.
    """
    ARTICLES_PER_SOURCE_PREVIEW = 20
    limit = _normalize_limit(limit, default=20, max_limit=200)
    offset = _normalize_offset(offset)
    empty_page = {"sources": [], "total": 0, "total_articles": 0, "limit": limit, "offset": offset, "alignment_options": []}
    if not project_id or not config.DATABASE_URL:
        return empty_page
    try:
        rows = db.fetch_all(
            """
            select a.id, a.title, a.url, a.source, a.source_url, a.source_provenance, a.published_at
            from articles a
            join article_projects ap on ap.article_id = a.id
            where ap.project_id = %s
            """,
            (int(project_id),),
        )
    except Exception:
        logger.warning("list_project_sources() failed; using fallback", exc_info=True)
        return empty_page

    def published_sort_key(article):
        value = article.get("published_at")
        if value is None:
            return float("-inf")
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return float("-inf")
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.timestamp()
        return float("-inf")

    groups: dict[str, dict] = {}
    for row in rows:
        url = real_source_url(row.get("url"), row.get("source_provenance"))
        key, source_type, label, link = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )
        is_real = source_type == "real"

        group = groups.setdefault(key, {
            "key": key,
            "type": source_type,
            "label": label,
            "url": link,
            "article_count": 0,
            "latest_published_at": None,
            "articles": [],
        })
        group["article_count"] += 1
        published_at = row.get("published_at")
        if published_at and published_sort_key({"published_at": published_at}) > published_sort_key(
            {"published_at": group["latest_published_at"]}
        ):
            group["latest_published_at"] = published_at
        if len(group["articles"]) < ARTICLES_PER_SOURCE_PREVIEW:
            group["articles"].append({
                "id": row["id"],
                "title": row.get("title"),
                "url": url if is_real else None,
                "published_at": published_at,
            })

    sources = list(groups.values())
    for group in sources:
        group["articles"].sort(key=published_sort_key, reverse=True)
    sources.sort(key=lambda g: (-g["article_count"], g["label"] or "", g["key"]))
    total = len(sources)
    total_articles = len(rows)
    page = sources[offset:offset + limit]

    # Trust tier is attached here, not stored on the group above, so the
    # Sources tab's one existing request still gets it - see source_trust.py.
    # Resolved for just this page (bounded by `limit`), not every group, same
    # "small enough to stay cheap" reasoning this function already documents.
    if page:
        trust_by_key = resolve_source_trust(page, project_id=int(project_id))
        # Owner type / home country / alignment (source_profile.py), the
        # same way and on the same groups as the trust tier.
        profile_by_key = source_profile.resolve_many(page, project_id=int(project_id))
        for group in page:
            group["trust"] = trust_by_key.get(group["key"])
            group["profile"] = profile_by_key.get(group["key"]) or source_profile.empty_profile()

    return {
        "sources": page, "total": total, "total_articles": total_articles, "limit": limit, "offset": offset,
        # Alignment labels already in use across every one of this project's
        # groups, not just this page - the editor's suggestions.
        "alignment_options": source_profile.alignment_labels(list(groups)) if sources else [],
    }


def list_project_source_keys(project_id) -> dict[str, dict]:
    """{key: {"type": ..., "label": ...}} for every source group this
    project's articles currently group into - the same grouping
    list_project_sources() uses, without the per-source article previews.

    Used to validate a source_key an operator is setting a trust tier for
    actually belongs to a source this project can see, before source_trust
    (a global table - see its own module) accepts the write: a user who can
    only see this project must not blind-write a tier for another project's
    document, or invent a "real:" host they have never actually seen in
    their own data.
    """
    if not project_id or not config.DATABASE_URL:
        return {}
    article_ids = list_article_ids_for_project(project_id)
    if not article_ids:
        return {}
    try:
        rows = db.fetch_all(
            "select url, source, source_url, source_provenance from articles where id = any(%s)",
            (article_ids,),
        )
    except Exception:
        logger.warning("list_project_source_keys() failed; using fallback", exc_info=True)
        return {}
    keys: dict[str, dict] = {}
    for row in rows or []:
        key, source_type, label, _link = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )
        keys[key] = {"type": source_type, "label": label}
    return keys


def _resolve_group_tiers(groups: dict[str, dict], project_id=None) -> dict[str, str]:
    """{source_key: tier} for already-built source groups, anything the
    resolver doesn't know (or an unknown tier value) falling back to
    'unknown'."""
    if not groups:
        return {}
    # Same "no DB, nothing to resolve" short-circuit as list_project_sources()'s
    # other DB-backed helpers - every group falls back to 'unknown' rather than
    # attempting a connection, so an unconfigured/unreachable DATABASE_URL fails
    # fast instead of blocking the whole intelligence response on a pool timeout.
    trust_by_key = resolve_source_trust(list(groups.values()), project_id=int(project_id) if project_id is not None else None) if config.DATABASE_URL else {}
    resolved = {}
    for key in groups:
        tier = (trust_by_key.get(key) or {}).get("tier") or "unknown"
        resolved[key] = tier if tier in TRUST_TIERS else "unknown"
    return resolved


def trust_tier_by_source_key(rows: list[dict], project_id=None) -> dict[str, str]:
    """{source_key: tier} for every source group `rows` produce - the per-group
    half of source_trust_summary_for_rows(), shared with the dashboard's
    evidence links (services/intelligence/evidence_links.py) so "Trusted: 12
    articles" and the 12 articles that link opens resolve tiers identically."""
    groups: dict[str, dict] = {}
    for row in rows or []:
        key, source_type, label, _link = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )
        groups.setdefault(key, {"key": key, "type": source_type, "label": label})
    return _resolve_group_tiers(groups, project_id)


def source_trust_summary_for_rows(rows: list[dict], project_id=None) -> dict:
    """Project-wide trust-tier breakdown, counted over `rows` (each needing
    at least `url`/`source`/`source_url` - the same shape
    _fetch_project_rows() already selects for the dashboard, so the caller
    doesn't need a second query). Unlike list_project_sources()'s `trust`
    field, this resolves every source group the rows produce, not just one
    page - the whole point is a project-wide aggregate, not a Sources-tab
    listing.

    Returns {"tiers": {tier: {"sources": n, "articles": n}, ...},
    "total_sources": n, "total_articles": n, "trusted_pct": float | None}.
    `trusted_pct` is the share of *articles* (not sources) whose source is
    'trusted' - None when there are no articles to divide by, so the
    dashboard can show "no data" instead of a misleading 0%.
    """
    groups: dict[str, dict] = {}
    for row in rows or []:
        key, source_type, label, _link = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )
        group = groups.setdefault(key, {"key": key, "type": source_type, "label": label, "article_count": 0})
        group["article_count"] += 1

    tiers = {tier: {"sources": 0, "articles": 0} for tier in TRUST_TIERS}
    tier_by_key = _resolve_group_tiers(groups, project_id)
    for group in groups.values():
        tier = tier_by_key[group["key"]]
        tiers[tier]["sources"] += 1
        tiers[tier]["articles"] += group["article_count"]

    total_sources = len(groups)
    total_articles = sum(group["article_count"] for group in groups.values())
    trusted_pct = round(tiers["trusted"]["articles"] / total_articles * 100, 1) if total_articles else None

    return {
        "tiers": tiers,
        "total_sources": total_sources,
        "total_articles": total_articles,
        "trusted_pct": trusted_pct,
    }


def get_analysis_status_counts(project_id=None, project_ids=None):
    """Counts grouped by user-visible assessment state.

    A row is only ``success`` when sentiment actually ran; the historical
    success + model-less placeholder is reported as ``not_assessed``.
    `project_ids` (a caller's visible projects; None = no restriction) bounds
    an unscoped count to articles linked to any of them.
    """
    if not config.DATABASE_URL:
        return {}
    try:
        if project_id is None and project_ids is not None:
            rows = db.fetch_all(
                """
                select case
                         when a.analysis_status in ('pending', 'processing') then a.analysis_status
                         when a.analysis_status in ('failed', 'partial') or a.sentiment_status = 'failed' then 'failed'
                         when a.sentiment_status in ('ran', 'ran_via_llm') then 'success'
                         else 'not_assessed'
                       end as analysis_status, count(*)::int as total
                from articles a
                where exists (select 1 from article_projects ap
                              where ap.article_id = a.id and ap.project_id = any(%s))
                group by 1
                """,
                ([int(p) for p in project_ids],),
            )
        elif project_id is not None:
            rows = db.fetch_all(
                """
                select case
                         when a.analysis_status in ('pending', 'processing') then a.analysis_status
                         when a.analysis_status in ('failed', 'partial') or a.sentiment_status = 'failed' then 'failed'
                         when a.sentiment_status in ('ran', 'ran_via_llm') then 'success'
                         else 'not_assessed'
                       end as analysis_status, count(*)::int as total
                from articles a
                join article_projects ap on ap.article_id = a.id
                where ap.project_id = %s
                group by 1
                """,
                (int(project_id),),
            )
        else:
            rows = db.fetch_all(
                """select case
                         when analysis_status in ('pending', 'processing') then analysis_status
                         when analysis_status in ('failed', 'partial') or sentiment_status = 'failed' then 'failed'
                         when sentiment_status in ('ran', 'ran_via_llm') then 'success'
                         else 'not_assessed'
                       end as analysis_status, count(*)::int as total
                   from articles group by 1"""
            )
        return {(row.get("analysis_status") or "unknown"): int(row.get("total") or 0) for row in rows or []}
    except Exception:
        logger.warning("get_analysis_status_counts() failed; using fallback", exc_info=True)
        return {}


def list_analysis_errors(project_id=None, limit=24, offset=0, project_ids=None):
    """Paginated list of articles whose most recent analysis run failed
    (analysis_status = 'failed'), with the stored analysis_error. Empty page
    on a database that hasn't had schema.sql re-run yet."""
    limit = _normalize_limit(limit)
    offset = _normalize_offset(offset)
    empty = {"errors": [], "total": 0, "limit": limit, "offset": offset}
    if not config.DATABASE_URL:
        return empty

    where = "where a.analysis_status = 'failed'"
    params = []
    if project_id is not None:
        where += " and exists (select 1 from article_projects ap where ap.article_id = a.id and ap.project_id = %s)"
        params.append(int(project_id))
    elif project_ids is not None:
        where += " and exists (select 1 from article_projects ap where ap.article_id = a.id and ap.project_id = any(%s))"
        params.append([int(p) for p in project_ids])

    try:
        rows = db.fetch_all(
            f"""
            select a.id, a.url, a.title, a.source, a.published, a.analysis_error,
                   a.analysis_attempt_count, a.analysis_started_at, a.analysis_finished_at
            from articles a
            {where}
            order by a.analysis_finished_at desc nulls last
            limit %s offset %s
            """,
            (*params, limit, offset),
        )
        count_row = db.fetch_one(f"select count(*)::int as total from articles a {where}", tuple(params))
    except Exception:
        logger.warning("list_analysis_errors() failed; using fallback", exc_info=True)
        return empty
    return {"errors": rows, "total": int((count_row or {}).get("total") or 0), "limit": limit, "offset": offset}


_ARTICLE_ANALYSIS_BASE_COLUMNS = (
    "id", "url", "title", "source", "author", "published", "text", "sentiment", "article_category",
    "writer_tone", "article_tone", "region", "insight_json", "analyzed_at", "analysis_model",
    "analysis_prompt_version",
)

_ARTICLE_ANALYSIS_METADATA_COLUMNS = (
    "sentiment_score", "sentiment_low_confidence", "sentiment_model",
    "sentiment_status",
    "category_confidence", "writer_tone_confidence", "article_tone_confidence",
    "region_confidence",
    "classification_model", "classification_status",
    "category_status", "writer_tone_status", "article_tone_status",
    "extraction_model", "analysis_pipeline_version",
    "source_language", "source_language_confidence", "embedding_dimensions",
    "source_domain", "source_provenance",
    "analysis_status", "analysis_error", "analysis_started_at", "analysis_finished_at",
    "analysis_attempt_count", "reprocess_requested_at",
)


@lru_cache(maxsize=1)
def _live_articles_columns():
    if not config.DATABASE_URL:
        return frozenset()
    try:
        rows = db.fetch_all(
            """
            select column_name from information_schema.columns
            where table_schema = 'public' and table_name = 'articles'
            """
        )
        return frozenset(row.get("column_name") for row in rows or [] if row.get("column_name"))
    except Exception:
        logger.warning("_live_articles_columns() failed; using fallback", exc_info=True)
        return frozenset()


def _article_analysis_select_columns():
    live = _live_articles_columns()
    metadata_columns = [c for c in _ARTICLE_ANALYSIS_METADATA_COLUMNS if c in live] if live else []
    return list(_ARTICLE_ANALYSIS_BASE_COLUMNS) + metadata_columns


def _classification_substage_ran(row: dict, status_key: str) -> bool:
    """Whether one specific classification sub-stage (category/writer_tone/
    article_tone) actually produced a result, not just whether *any* of the
    three did - classification_status is an OR across all three independent
    classify_* calls (see analysis/orchestrator.py's _combined_stage_outcome),
    so it can read "ran" while this particular sub-stage fell back. Falls
    back to the combined flag when the per-stage column isn't there yet
    (older row/database predating its migration)."""
    if status_key in row:
        return row.get(status_key) == "ran"
    return row.get("classification_status") == "ran" or "classification_status" not in row


def _shape_article_analysis(row: dict) -> dict:
    """Normalize one articles row into the analysis-detail response shape -
    the single source of truth for what GET .../analysis returns, so a
    malformed insight_json (wrong type, not a dict) never leaks through as
    if it were real content."""
    insight = row.get("insight_json") if isinstance(row.get("insight_json"), dict) else {}
    writer_tone = _normalize_tone(row.get("writer_tone"))
    article_tone = _normalize_tone(row.get("article_tone"))
    from services.articles.articles_analytics import compute_overall_tone

    return {
        "article_id": row.get("id"),
        "url": row.get("url"),
        "title": row.get("title"),
        "source": row.get("source"),
        "publisher_url": real_source_url(row.get("url"), row.get("source_provenance")) or None,
        "author": row.get("author"),
        "published": row.get("published"),
        "text": row.get("text"),
        "sentiment": _normalize_sentiment(row.get("sentiment")) or "neutral",
        "sentiment_status": row.get("sentiment_status"),
        # Why the LLM chose that sentiment ("" when it didn't, or before the
        # field existed), and whether this is a market/price report - kept
        # out of the sentiment aggregates (intelligence.sentiment_bucket()).
        "sentiment_reason": _normalize_text(insight.get("sentiment_reason")),
        "market_report": insight.get("market_report") is True,
        # The reading from the article's project's point of view
        # (services/projects/sentiment_pov.py): {label, reason, pov_name,
        # pov_key}, or None when it was analyzed without one.
        "pov_sentiment": insight.get("pov_sentiment") if isinstance(insight.get("pov_sentiment"), dict) else None,
        # Whether SENTIMENT_MARKET_REPORTS currently leaves it out of those
        # aggregates (False with "include"), so the article page doesn't claim
        # a report isn't counted when it is.
        "market_report_excluded": insight.get("market_report") is True and market_reports_excluded(),
        "classification_status": row.get("classification_status"),
        "category_status": row.get("category_status"),
        "writer_tone_status": row.get("writer_tone_status"),
        "article_tone_status": row.get("article_tone_status"),
        "article_category": _normalize_article_category(row.get("article_category")),
        "writer_tone": writer_tone,
        "article_tone": article_tone,
        "overall_tone": compute_overall_tone(article_tone, writer_tone),
        "region": demographic_bucket("region", row.get("region")),
        "summary": _normalize_text(insight.get("summary")),
        # {target, position} toward the project's subject, or None for an
        # article analyzed before stance existed.
        "stance": insight.get("stance") if isinstance(insight.get("stance"), dict) else None,
        # News fields (structured_extraction.py); empty for an article
        # analyzed before they existed.
        "event": insight.get("event") if isinstance(insight.get("event"), dict) else None,
        # Resolved against the actor registry (services/actors/): `name` as
        # written, plus actor_key/label/name_en/name_ar for the canonical one.
        "actors": shared_resolver().annotate(insight.get("actors")),
        "claims": insight.get("claims") if isinstance(insight.get("claims"), list) else [],
        "figures": insight.get("figures") if isinstance(insight.get("figures"), list) else [],
        "wording": insight.get("wording") if isinstance(insight.get("wording"), list) else [],
        "upcoming": insight.get("upcoming") if isinstance(insight.get("upcoming"), list) else [],
        "insight_json": insight,
        "analysis_status": row.get("analysis_status") or "success",
        "analysis_error": row.get("analysis_error"),
        "analyzed_at": row.get("analyzed_at"),
        "analysis_model": row.get("analysis_model"),
        "analysis_pipeline_version": row.get("analysis_pipeline_version") or row.get("analysis_prompt_version"),
        "confidence": {
            "sentiment": row.get("sentiment_score")
            if row.get("sentiment_status") == "ran" or "sentiment_status" not in row else None,
            "sentiment_low_confidence": bool(row.get("sentiment_low_confidence")),
            "category": row.get("category_confidence")
            if _classification_substage_ran(row, "category_status") else None,
            "writer_tone": row.get("writer_tone_confidence")
            if _classification_substage_ran(row, "writer_tone_status") else None,
            "article_tone": row.get("article_tone_confidence")
            if _classification_substage_ran(row, "article_tone_status") else None,
            "region": row.get("region_confidence"),
        },
        "source_language": row.get("source_language"),
        "source_language_confidence": row.get("source_language_confidence"),
        "models": {
            "sentiment": row.get("sentiment_model"),
            "classification": row.get("classification_model"),
            "extraction": row.get("extraction_model"),
        },
        "processing": {
            "attempt_count": row.get("analysis_attempt_count"),
            "started_at": row.get("analysis_started_at"),
            "finished_at": row.get("analysis_finished_at"),
            "reprocess_requested_at": row.get("reprocess_requested_at"),
        },
    }


def list_projects_for_article(article_id) -> list[dict]:
    """The projects one article is currently linked to (via article_projects)
    - what the Article Detail page's "Remove from project" action needs to
    know which project(s) removal would even apply to, since the same
    article row can be shared across several projects."""
    if not config.DATABASE_URL:
        return []
    try:
        rows = db.fetch_all(
            """
            select p.id, p.name
            from article_projects ap
            join projects p on p.id = ap.project_id
            where ap.article_id = %s
            order by p.name
            """,
            (int(article_id),),
        )
        return [{"id": row["id"], "name": row["name"]} for row in rows]
    except Exception:
        logger.warning("list_projects_for_article() failed; using fallback", exc_info=True)
        return []


def get_article_analysis(article_id):
    """Full analysis detail for one article - the response shape GET
    /api/articles/{id}/analysis returns. None if the article doesn't exist
    (or the database is unreachable), so the route can 404 rather than
    return a half-filled body."""
    if not config.DATABASE_URL:
        return None
    columns = _article_analysis_select_columns()
    try:
        row = db.fetch_one(
            f"select {', '.join(columns)} from articles where id = %s",
            (int(article_id),),
        )
    except Exception:
        logger.warning("get_article_analysis() failed; using fallback", exc_info=True)
        return None
    if not row:
        return None
    analysis = _shape_article_analysis(row)
    analysis["projects"] = list_projects_for_article(article_id)
    return analysis
