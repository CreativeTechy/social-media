"""Builds the single report-data snapshot every section of the Reports page's
Export Summary PDF is rendered from (services/reports/pdf_renderer.py) and
that the run comparison's selected-run side reuses - one query, one set of
counts/percentages, so the PDF can never show a different total or sentiment
mix than the numbers it derived them from.

Deliberately separate from services/intelligence/intelligence.py: that module
feeds the live Reports page (StatsOverview.jsx) and several of its callers
(the dashboard, keyword existence) need a different row shape than this does
(relevance_score/analysis_status/topics/key_points, absent from
intelligence._fetch_project_rows' column list). Extending that shared query
for one PDF-only need would touch every other reader of it for no benefit -
see article_analyses.fetch_run_article_rows, which already got the same
additive columns for exactly this reason.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import config
import db
from llm_client import LLMError
from services.articles import source_trust
from services.articles.certainty import certainty_by_article
from services.articles.article_analyses import fetch_run_article_rows
from services.articles.articles_query import source_group_identity
from services.articles.idea_comparisons import (
    generate_idea_comparisons,
    has_run_generation_attempt,
    list_idea_comparisons,
)
from services.intelligence.intelligence import (
    VALID_SENTIMENTS,
    article_date,
    filter_rows_for_period,
    excluded_market_report,
    net_sentiment,
    normalize_period,
    sentiment_bucket,
)
from services.intelligence.trend_summary import generate_trend_summary
from services.articles.idea_comparison_translation import translate_texts
from services.projects.project_name_translations import localize_project_names

logger = logging.getLogger(__name__)

SHORT_SUMMARY_MAX_CHARS = 280

# analysis_status values that mean "has a real, non-placeholder analysis" -
# see schema.sql's articles_analysis_status_check. 'partial' is intentionally
# excluded from the analyzed/sentiment bucket even though it's not a total
# failure: structured extraction only partially completed, so trusting its
# sentiment the same as a clean 'success' would risk exactly the "neutral
# placeholder counted as a real reading" this requirement calls out.
ANALYZED_STATUSES = {"success"}
PENDING_STATUSES = {"pending", "processing"}
FAILED_STATUSES = {"failed", "partial"}


def report_timezone() -> ZoneInfo:
    try:
        return ZoneInfo(config.REPORT_TIMEZONE)
    except Exception:
        logger.warning("report_timezone() failed; using fallback", exc_info=True)
        return ZoneInfo("UTC")


# An uploaded file's name, never an outlet's - a publisher field holding one
# (an export of this app re-imported, whose `source` was itself a filename)
# is skipped like the document's own filename.
_UPLOAD_FILENAME = re.compile(
    r"\.(jsonl?|ndjson|pdf|docx?|txt|md|csv|html?|rtf|odt|png|jpe?g|tiff?|bmp|gif|webp)$",
    re.IGNORECASE,
)


def _source_label(row: dict) -> str:
    """The outlet an article actually came from, not the file it was uploaded
    in: every article's `source` is the uploaded document's filename (see
    project_document_articles.py), so a JSONL record's own publisher, then the
    host of its real URL (store._resolved_publisher_url()'s order), come
    first. `collection_source_url` counts too: a record whose only link is a
    `source_url` field (records.py files it there, not as the article's url)
    still names its outlet. The filename is only the fallback - an LLM split
    of a PDF has no other source to show."""
    provenance = row.get("source_provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    publisher = str(provenance.get("publisher") or "").strip()
    if publisher and not _UPLOAD_FILENAME.search(publisher):
        return publisher
    for candidate in (provenance.get("original_url"), row.get("url"),
                      provenance.get("collection_source_url"), row.get("source_url")):
        text = str(candidate or "").strip()
        if not text or text.startswith("document://"):
            continue
        try:
            host = urlparse(text if "://" in text else f"https://{text}").hostname or ""
        except ValueError:
            continue
        if host:
            return host[4:] if host.startswith("www.") else host
    source = str(row.get("source") or "").strip()
    return source or "Unknown source"

def _short_summary(row: dict) -> str:
    text = str(row.get("summary") or "").strip()
    if len(text) <= SHORT_SUMMARY_MAX_CHARS:
        return text
    return text[:SHORT_SUMMARY_MAX_CHARS].rsplit(" ", 1)[0] + "..."


def _fetch_period_rows(project_id: int) -> list[dict]:
    """Every article in the project, regardless of analysis_status - the
    report's total/pending/failed counts need the whole population, not just
    the successfully analyzed subset filter_rows_for_period narrows later."""
    return db.fetch_all(
        """
        select a.id, a.url, a.source, a.source_url, a.source_provenance, a.title, a.summary,
               a.sentiment, a.relevance_score, a.analysis_status,
               a.sentiment_status, a.classification_status,
               a.topics, a.key_points, a.insight_json,
               a.published, a.published_at, a.created_at
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s
        """,
        (int(project_id),),
    ) or []


def _status_counts(rows: list[dict]) -> dict:
    counts = Counter(str(row.get("analysis_status") or "pending").lower() for row in rows)
    return {
        "total": len(rows),
        "analyzed": sum(counts[s] for s in ANALYZED_STATUSES),
        "pending": counts.get("pending", 0),
        "processing": counts.get("processing", 0),
        "failed": counts.get("failed", 0),
        "partial": counts.get("partial", 0),
    }


def _sentiment_breakdown(analyzed_rows: list[dict]) -> dict:
    """Only ever called with analysis_status=='success' rows - a pending or
    failed article's `sentiment` column still holds DEFAULT_ENRICHMENT's
    'neutral' placeholder (see analysis_defaults.py), which must not be
    counted as a real reading."""
    # Market reports are analyzed but under no sentiment (sentiment_bucket()),
    # so the shares are over the rest - the same as the dashboard's breakdown.
    counts = Counter(value for value in map(sentiment_bucket, analyzed_rows) if value)
    total = sum(counts.values())
    result = {}
    for key in ("positive", "negative", "neutral", "mixed"):
        count = int(counts.get(key, 0))
        result[key] = {"count": count, "pct": round((count / total) * 100, 1) if total else 0.0}
    result["net_sentiment"] = net_sentiment(counts, total)
    # The shares' own base (analyzed minus market reports), so the PDF can say
    # what the percentages are of and how many reports it left out.
    result["sentiment_total"] = total
    result["analyzed_total"] = len(analyzed_rows)
    result["market_reports"] = sum(1 for row in analyzed_rows if excluded_market_report(row))
    return result


def _rank_key(row: dict, fallback: bool):
    if fallback:
        date = article_date(row) or datetime.min.replace(tzinfo=timezone.utc)
        return (date, int(row.get("id") or 0))
    score = row.get("relevance_score")
    score = float(score) if score is not None else float("-inf")
    date = article_date(row) or datetime.min.replace(tzinfo=timezone.utc)
    return (score, date, int(row.get("id") or 0))


def _top_articles(analyzed_rows: list[dict], limit: int) -> tuple[list[dict], bool]:
    """Rank by relevance_score (desc), tie-broken by published date (desc,
    missing dates sort last) then article id (desc) for a fully deterministic
    order. Falls back to plain recency when relevance_score is missing on
    every candidate - a project whose analysis pipeline never populated it
    still gets a "top articles" section instead of an arbitrary one, clearly
    labeled per-article so the PDF can disclose it rather than passing it off
    as a real relevance ranking."""
    if not analyzed_rows:
        return [], False

    has_scores = any(row.get("relevance_score") is not None for row in analyzed_rows)
    ordered = sorted(analyzed_rows, key=lambda row: _rank_key(row, fallback=not has_scores), reverse=True)
    top = ordered[:limit]

    articles = []
    for rank, row in enumerate(top, start=1):
        score = row.get("relevance_score")
        published = article_date(row)
        articles.append({
            "rank": rank,
            "article_id": row.get("id"),
            "title": str(row.get("title") or "").strip() or "(untitled)",
            "short_summary": _short_summary(row),
            "sentiment": str(row.get("sentiment") or "neutral").lower(),
            "source": _source_label(row),
            "reference": f"/articles/{row.get('id')}",
            "relevance_score": float(score) if score is not None else None,
            "ranking_method": "relevance_score" if has_scores else "fallback_recency",
            "published_at": published.isoformat() if published else None,
        })
    return articles, not has_scores


def _source_articles(rows: list[dict]) -> list[dict]:
    """id, title (or the short summary when there is no title) and published
    date for every in-scope article, ordered by id like source_article_ids.
    Only the real `published` value counts as the date here - unlike
    article_date()'s created_at fallback, an upload time is not a
    publication date."""
    articles = []
    for row in sorted((r for r in rows if r.get("id") is not None), key=lambda r: int(r["id"])):
        published = article_date({"published": row.get("published")})
        articles.append({
            "id": int(row["id"]),
            "title": str(row.get("title") or "").strip(),
            "short_summary": _short_summary(row),
            "published_at": published.isoformat() if published else None,
        })
    return articles


def _source_tiers(project_id: int, rows: list[dict]) -> dict:
    """article id -> {tier, is_default}, resolved exactly the way the Sources
    tab resolves it (same grouping key via source_group_identity, same
    override/default order via source_trust.resolve_many), so the PDF never
    shows a different tier than the page an operator sets it on. Only the
    tier itself is carried - an override's free-text reason can name another
    engagement, and a PDF gets forwarded far more readily than a page view.
    One resolve for every row rather than one per article."""
    groups: dict[str, dict] = {}
    article_keys: dict = {}
    for row in rows:
        key, source_type, label, _link = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )
        groups.setdefault(key, {"key": key, "type": source_type, "label": label})
        article_keys[row.get("id")] = key
    try:
        resolved = source_trust.resolve_many(list(groups.values()), project_id=project_id)
    except Exception:
        logger.exception("Report source trust-tier lookup failed")
        resolved = {}
    result = {}
    for article_id, key in article_keys.items():
        entry = resolved.get(key) or {}
        tier = entry.get("tier") if entry.get("tier") in source_trust.TIERS else "unknown"
        result[article_id] = {"tier": tier, "is_default": bool(entry.get("is_default", True))}
    return result


def _fetch_article_identities(article_ids: list) -> dict:
    ids = sorted({int(i) for i in article_ids if i is not None})
    if not ids:
        return {}
    rows = db.fetch_all(
        "select id, url, source, source_url, source_provenance from articles where id = any(%s)",
        (ids,),
    ) or []
    return {row["id"]: row for row in rows}


def _idea_comparisons(project_id: int, run_id: str | None) -> dict:
    """The cross-source idea comparisons (services/articles/idea_comparisons.py)
    for the report's scope, each source's stated value surfaced as that
    source's claim, with the source's trust tier beside it.

    Reads the cache the same way /idea-comparisons does, including its lazy
    first-view generation for a run scope - an export is often the first
    time a given run's comparisons are ever asked for. The project-wide
    cache has no period filter of its own (idea clusters are cumulative), so
    a period-scoped report says so rather than implying they were cut to the
    period. An LLM failure degrades this section to whatever was already
    cached plus a disclosed error, the same as the executive summary."""
    comparisons: list[dict] = []
    error = None
    try:
        comparisons = list_idea_comparisons(project_id, run_id=run_id)
        if run_id and not has_run_generation_attempt(project_id, run_id):
            generate_idea_comparisons(project_id, run_id=run_id)
            comparisons = list_idea_comparisons(project_id, run_id=run_id)
    except LLMError as e:
        logger.warning("Report idea comparison generation failed (%s): %s", e.code, e.detail or e)
        error = e.user_message
    except Exception:
        logger.exception("Report idea comparisons failed unexpectedly")
        error = "Something went wrong while loading idea comparisons."

    article_ids = [s.get("article_id") for c in comparisons for s in (c.get("sources") or [])]
    try:
        identities = _fetch_article_identities(article_ids)
    except Exception:
        logger.exception("Report idea comparison source lookup failed")
        identities = {}
    tiers = _source_tiers(project_id, list(identities.values()))

    items = []
    for comparison in comparisons:
        claims = []
        for source in comparison.get("sources") or []:
            article_id = source.get("article_id")
            identity = identities.get(article_id)
            claims.append({
                "source": _source_label(identity) if identity else (source.get("source_label") or "Unknown source"),
                "source_tier": tiers.get(article_id) or {"tier": "unknown", "is_default": True},
                "claim": str(source.get("value") or "").strip() or None,
                "article_id": article_id,
                "title": str(source.get("title") or "").strip() or "(untitled)",
                "reference": f"/articles/{article_id}" if article_id is not None else "",
            })
        items.append({
            "idea": comparison.get("idea") or "",
            "type": comparison.get("type"),
            "diverges": bool(comparison.get("diverges")),
            "summary": comparison.get("summary"),
            "claims": claims,
        })

    return {"items": items, "error": error, "project_wide": run_id is None}


def _localize_idea_comparisons(items: list[dict], *, project_id: int, locale: str, progress=None) -> None:
    """Renders each comparison's idea, summary, claims and article titles into
    `locale` in place - display-only, like the top articles. Shares
    translate_texts' per-text cache with the dashboard's idea comparison
    cards, so a comparison already viewed in that language costs nothing. A
    string that fails to translate keeps its original text."""
    texts = [item.get("idea") for item in items] + [item.get("summary") for item in items]
    for item in items:
        for claim in item.get("claims") or []:
            texts += [claim.get("claim"), claim.get("title") if claim.get("title") != "(untitled)" else None]
    translations = translate_texts(texts, project_id=project_id, locale=locale, progress=progress)
    if not translations:
        return

    def tr(value):
        return translations.get(str(value).strip(), value) if value else value

    for item in items:
        item["idea"] = tr(item.get("idea"))
        item["summary"] = tr(item.get("summary"))
        for claim in item.get("claims") or []:
            claim["claim"] = tr(claim.get("claim"))
            claim["title"] = tr(claim.get("title"))


def _stale_executive_summary(cached: dict | None, rows: list[dict]) -> bool:
    """Whether the cached trend summary predates the newest analysis in
    scope - i.e. an article was (re)analyzed after the cached paragraph was
    written, so its "article_count matched" cache is stale even though the
    count itself may not have changed (a reanalysis can change sentiment/
    content without changing how many articles are in scope)."""
    if not cached or not cached.get("cached"):
        return False
    generated_at = cached.get("generated_at")
    if not generated_at:
        return True
    try:
        cached_at = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    if not cached_at.tzinfo:
        cached_at = cached_at.replace(tzinfo=timezone.utc)
    newest = None
    for row in rows:
        candidate = article_date(row)
        if candidate and (newest is None or candidate > newest):
            newest = candidate
    return bool(newest and newest > cached_at)


def _scope_label(scope_type: str, period: str | None, run: dict | None, tz: ZoneInfo) -> tuple[str, str]:
    """(analysis_date_label, run_label)."""
    if scope_type == "run" and run:
        sequence = run.get("sequence_number")
        when = run.get("finished_at") or run.get("created_at")
        run_label = f"Pipeline #{sequence}" if sequence else "Analysis run"
        when_label = when.astimezone(tz).strftime("%b %d, %Y") if isinstance(when, datetime) else "unknown date"
        return f"{run_label} - {when_label}", run_label
    period_labels = {"7d": "Last 7 days", "30d": "Last 30 days", "all": "All time"}
    today = datetime.now(tz).strftime("%b %d, %Y")
    label = period_labels.get(normalize_period(period), "Last 30 days")
    return f"{label} (through {today})", None


def _safe_generate_trend_summary(
    project: dict, period: str, run_id: str | None, force: bool = False, locale: str | None = None,
) -> dict:
    """generate_trend_summary() calls out to the configured LLM with no
    internal error handling of its own (main.py's /trend-summary route wraps
    it in exactly this try/except) - a provider outage is the most common
    failure mode for a local model (see CLAUDE.md), and it must degrade the
    executive-summary section of the PDF, not take down the whole export the
    way an unguarded call here used to. Shaped like generate_trend_summary's
    own return value, with `error`/`error_code` added on failure."""
    try:
        return generate_trend_summary(project, period, run_id=run_id, force=force, locale=locale)
    except LLMError as e:
        logger.warning("Report executive summary generation failed (%s): %s", e.code, e.detail or e)
        return {"summary": None, "cached": False, "error": e.user_message, "error_code": e.code}
    except Exception:
        logger.exception("Report executive summary generation failed unexpectedly")
        return {
            "summary": None, "cached": False,
            "error": "Something went wrong while generating the executive summary.",
            "error_code": "llm_provider_error",
        }


def build_report_data(
    project: dict, period: str | None = None, run: dict | None = None, locale: str | None = None,
    localize_source_articles: bool = True, progress=None,
) -> dict:
    """`run`, when given, is the already-fetched-and-ownership-validated
    pipeline_runs row (see main.py's endpoint) - this function trusts it
    belongs to `project` rather than re-checking. `localize_source_articles`
    can be turned off when the PDF's article list isn't being exported, so a
    non-default-locale export doesn't translate every in-scope article for
    nothing.

    `progress(stage, done=None, total=None)`, when given, is told which step
    is running (summary_export_jobs.py's stage keys) so the export dialog can
    say what it is waiting on; translation steps also pass how many texts
    are done out of how many actually need the model."""
    def report(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    report("collecting")
    tz = report_timezone()
    project_id = project["id"]
    scope_type = "run" if run else "period"

    if scope_type == "run":
        all_rows = fetch_run_article_rows(project_id, run["id"])
        in_scope_rows = all_rows
    else:
        all_rows = _fetch_period_rows(project_id)
        in_scope_rows = filter_rows_for_period(all_rows, normalize_period(period))

    analyzed_rows = [row for row in in_scope_rows if str(row.get("analysis_status") or "").lower() in ANALYZED_STATUSES]
    sentiment_rows = [
        row for row in analyzed_rows
        if row.get("sentiment_status") in ("ran", "ran_via_llm") or "sentiment_status" not in row
    ]

    analysis_date_label, run_label = _scope_label(scope_type, period, run, tz)

    summary_period = normalize_period(period or "30d")
    summary_run_id = run["id"] if run else None

    report("executive_summary")
    # Staleness is judged on the canonical (default-locale) summary, never on
    # a localized rendering of it: a localized result's `cached`/`generated_at`
    # describe the translation, not the summary it was translated from, so
    # checking those would let a translation of an out-of-date canonical
    # paragraph read as fresh.
    cached_summary = _safe_generate_trend_summary(project, summary_period, run_id=summary_run_id)
    if _stale_executive_summary(cached_summary, analyzed_rows):
        refreshed = _safe_generate_trend_summary(project, summary_period, run_id=summary_run_id, force=True)
        # Keep the stale-but-real paragraph rather than discarding it for
        # nothing at all when the forced refresh itself fails (e.g. the same
        # LLM outage that made the first call above return an error too).
        if refreshed.get("summary") is not None:
            cached_summary = refreshed

    if (locale or config.DEFAULT_LOCALE) != config.DEFAULT_LOCALE and cached_summary.get("summary"):
        # Rendered from the canonical row settled above - a refresh there
        # changes its updated_at, which invalidates any older localized copy.
        localized = _safe_generate_trend_summary(project, summary_period, run_id=summary_run_id, locale=locale)
        if localized.get("summary") is not None:
            cached_summary = localized
        else:
            cached_summary = {**cached_summary, "locale": config.DEFAULT_LOCALE, "locale_fallback": True}

    top_articles, fallback_used = _top_articles(analyzed_rows, config.REPORT_TOP_ARTICLES_LIMIT)
    top_ids = {item["article_id"] for item in top_articles}
    tiers = _source_tiers(project_id, [row for row in analyzed_rows if row.get("id") in top_ids])
    try:
        certainty = certainty_by_article(project_id, list(top_ids))
    except Exception:
        logger.warning("Report certainty lookup failed", exc_info=True)
        certainty = {}
    for item in top_articles:
        item["source_tier"] = tiers.get(item["article_id"]) or {"tier": "unknown", "is_default": True}
        item["certainty"] = (certainty.get(item["article_id"]) or {}).get("level")

    if (locale or config.DEFAULT_LOCALE) != config.DEFAULT_LOCALE and top_articles:
        # Display-only, like the project name below: the article rows stay
        # canonical, the report just shows title/summary in its language. A
        # string that fails to translate keeps its original text.
        texts = [t for item in top_articles for t in (item["title"], item["short_summary"])]
        translations = translate_texts(
            texts, project_id=project_id, locale=locale,
            progress=lambda done, total: report("translating_top_articles", done, total),
        )
        for item in top_articles:
            item["title"] = translations.get(item["title"].strip(), item["title"])
            item["short_summary"] = translations.get(item["short_summary"].strip(), item["short_summary"])

    source_articles = _source_articles(in_scope_rows)
    if (locale or config.DEFAULT_LOCALE) != config.DEFAULT_LOCALE and localize_source_articles and source_articles:
        # Only the text the list actually shows (the title, or the summary of
        # an untitled article) - shares translate_texts' per-text cache with
        # the top articles above, so repeat exports only pay for new articles.
        texts = [item["title"] or item["short_summary"] for item in source_articles]
        translations = translate_texts(
            texts, project_id=project_id, locale=locale,
            progress=lambda done, total: report("translating_article_list", done, total),
        )
        for item in source_articles:
            key = "title" if item["title"] else "short_summary"
            item[key] = translations.get(item[key].strip(), item[key])

    report("idea_comparisons")
    idea_comparisons = _idea_comparisons(project_id, run["id"] if run else None)
    if (locale or config.DEFAULT_LOCALE) != config.DEFAULT_LOCALE and idea_comparisons["items"]:
        _localize_idea_comparisons(
            idea_comparisons["items"], project_id=project_id, locale=locale,
            progress=lambda done, total: report("translating_idea_comparisons", done, total),
        )

    project_name = project.get("name") or f"Project {project_id}"
    if (locale or config.DEFAULT_LOCALE) != config.DEFAULT_LOCALE and project.get("name"):
        # Display-only: the PDF/report header shows the name in the report's language.
        project_name = localize_project_names([project], locale=locale)[0]["display_name"] or project_name

    return {
        "project": {"id": project_id, "name": project_name},
        "scope": {
            "type": scope_type,
            "period": normalize_period(period) if scope_type == "period" else None,
            "run_id": run["id"] if run else None,
            "run_label": run_label,
            "run_sequence_number": run.get("sequence_number") if run else None,
            "run_date": (
                (run.get("finished_at") or run.get("created_at")).astimezone(tz).date().isoformat()
                if run and isinstance(run.get("finished_at") or run.get("created_at"), datetime) else None
            ),
            "through_date": datetime.now(tz).date().isoformat() if scope_type == "period" else None,
            "analysis_date_label": analysis_date_label,
            "timezone": config.REPORT_TIMEZONE,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counts": _status_counts(in_scope_rows),
        "sentiment": {
            **_sentiment_breakdown(sentiment_rows),
            "articles_total": len(in_scope_rows),
            "not_assessed": len(in_scope_rows) - len(sentiment_rows),
        },
        "executive_summary": {
            "text": (cached_summary or {}).get("summary"),
            "cached": bool((cached_summary or {}).get("cached")),
            "error": (cached_summary or {}).get("error"),
            "locale": (cached_summary or {}).get("locale"),
            "locale_fallback": bool((cached_summary or {}).get("locale_fallback")),
        },
        # Every in-scope article id the counts/sentiment above were computed
        # from, so the exported PDF can name exactly what it was built on.
        "source_article_ids": sorted(
            int(row["id"]) for row in in_scope_rows if row.get("id") is not None
        ),
        # The same articles with what the PDF's optional closing list shows
        # for each, rendered into `locale` like top_articles.
        "source_articles": source_articles,
        "top_articles": top_articles,
        "top_articles_fallback_used": fallback_used,
        "idea_comparisons": idea_comparisons,
        # Internal only - consumed by the last-run comparison, not rendered
        # directly (see pdf_renderer.py's contract, which only takes the
        # public keys above plus a separately-built `comparison` dict).
        "_analyzed_rows": analyzed_rows,
    }
