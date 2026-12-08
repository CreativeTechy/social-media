"""Project-scoped analytics used by the intelligence dashboard and reports."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlparse
import logging

import config
from services.events.event_types import all_type_keys

logger = logging.getLogger(__name__)

VALID_SENTIMENTS = {"positive", "negative", "neutral", "mixed"}
PERIOD_DAYS = {"7d": 7, "30d": 30, "all": None}
EMOTION_AXES = ("joy", "trust", "anticipation", "anger", "disgust", "fear")
TONE_TO_EMOTION = {
    "positive": "joy",
    "enthusiastic": "joy",
    "humorous": "joy",
    "formal": "trust",
    "optimistic": "anticipation",
    "angry": "anger",
    "critical": "anger",
    "negative": "disgust",
    "sarcastic": "disgust",
    "concerned": "fear",
    "skeptical": "fear",
}


def compute_overall_tone(article_tone, writer_tone):
    """Mirror the article helper without importing the scraper-heavy module."""
    valid = set(TONE_TO_EMOTION) | {"neutral", "informal"}
    article = str(article_tone or "neutral").strip().lower()
    writer = str(writer_tone or "neutral").strip().lower()
    article = article if article in valid else "neutral"
    writer = writer if writer in valid else "neutral"
    if article == writer:
        return article
    if article == "neutral":
        return writer
    if writer == "neutral":
        return article
    return "mixed"


def _database_ready() -> bool:
    import config
    return bool(config.DATABASE_URL)


def normalize_period(period: str | None) -> str:
    return period if period in PERIOD_DAYS else "30d"


def period_start(period: str, now: datetime | None = None) -> datetime | None:
    days = PERIOD_DAYS[normalize_period(period)]
    if days is None:
        return None
    return (now or datetime.now(timezone.utc)) - timedelta(days=days)


def _parse_date(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def article_date(row: dict) -> datetime | None:
    """The date an article counts on in every period filter and time series.

    The parsed `published_at` when the row carries it; else the raw
    `published` read by `timestamps.parse_published` (Arabic, Hijri, RFC 2822
    and the rest - not just ISO). A `published` that was given but can't be
    read (an invalid day, a month-only or relative date) means *no* date, never
    the import date: substituting `created_at` there put every unreadable
    article on its upload day. Only an article that never had a publish date
    at all (an LLM split of a PDF) falls back to when it was added.
    """
    published_at = _parse_date(row.get("published_at"))
    if published_at is not None:
        return published_at
    raw = row.get("published")
    if raw is not None and str(raw).strip():
        from timestamps import parse_published

        parsed, _precision = parse_published(raw)
        return parsed
    return _parse_date(row.get("created_at"))


def filter_rows_for_period(rows: list[dict], period: str, now: datetime | None = None) -> list[dict]:
    start = period_start(period, now)
    if start is None:
        return rows
    return [row for row in rows if (date := article_date(row)) is not None and date >= start]


# "Documents" is where everything uploaded through the opinion monitor lands.
# The rest only appear for articles brought in by a JSONL import, which can
# carry real URLs from wherever they were originally collected.
PLATFORM_CATEGORIES = (
    "Documents",
    "Web",
    "X",
    "Reddit",
    "Telegram",
    "LinkedIn",
    "Threads",
    "Facebook",
    "Instagram",
)

PLATFORM_ALIASES = {
    "web": "Web",
    "rss": "Web",
    "keyword": "Web",
    "x": "X",
    "twitter": "X",
    "twitter/x": "X",
    "tweet": "X",
    "hashtag": "X",
    "username": "X",
    "reddit": "Reddit",
    "telegram": "Telegram",
    "linkedin": "LinkedIn",
    "threads": "Threads",
    "facebook": "Facebook",
    "instagram": "Instagram",
}

PLATFORM_HOSTS = (
    ("X", ("x.com", "twitter.com")),
    ("Reddit", ("reddit.com",)),
    ("Telegram", ("t.me", "telegram.me")),
    ("LinkedIn", ("linkedin.com",)),
    ("Threads", ("threads.net", "threads.com")),
    ("Facebook", ("facebook.com", "fb.com", "fb.watch")),
    ("Instagram", ("instagram.com",)),
)


DOCUMENT_URL_PREFIX = "document://"


def classify_platform(row: dict) -> str:
    if str(row.get("url") or "").startswith(DOCUMENT_URL_PREFIX):
        return "Documents"

    provenance = row.get("source_provenance")
    provenance = provenance if isinstance(provenance, dict) else {}
    explicit = (
        row.get("collection_platform")
        or row.get("platform")
        or provenance.get("collection_platform")
    )
    normalized = str(explicit or "").strip().lower()
    if normalized in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[normalized]

    values = [
        provenance.get("collection_source_url"),
        row.get("url"),
        row.get("source_url"),
        provenance.get("original_url"),
        row.get("source"),
    ]
    for value in values:
        text = str(value or "").strip().lower()
        try:
            host = urlparse(text if "://" in text else f"https://{text}").netloc.removeprefix("www.")
        except ValueError:
            # Imported provenance is operator-supplied metadata. One malformed
            # hint must not make the project's complete intelligence response
            # unavailable; later candidates may still identify the platform.
            continue
        for platform, domains in PLATFORM_HOSTS:
            if any(host == domain or host.endswith(f".{domain}") for domain in domains):
                return platform
    return "Web"


def net_sentiment(counts: Counter | dict, total: int | None = None) -> int:
    total = int(total if total is not None else sum(counts.values()))
    if total <= 0:
        return 0
    return round(((int(counts.get("positive", 0)) - int(counts.get("negative", 0))) / total) * 100)


def emotion_signature(rows: list[dict]) -> list[dict]:
    counts = Counter()
    for row in rows:
        tone = compute_overall_tone(row.get("article_tone"), row.get("writer_tone"))
        emotion = TONE_TO_EMOTION.get(tone)
        if emotion:
            counts[emotion] += 1
    mapped_total = sum(counts.values())
    return [
        {
            "axis": axis,
            "value": round((counts[axis] / mapped_total) * 100) if mapped_total else 0,
            "count": counts[axis],
        }
        for axis in EMOTION_AXES
    ]


def event_type_of(row: dict) -> str | None:
    """The kind of event an article reports (insight_json.event.type, see
    structured_extraction.normalize_event_type), or None when it reports no
    event or was analyzed before event types existed. Shared with
    evidence_links' `event_type` bucket so a chart count and the articles it
    opens agree."""
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return None
    event = insight.get("event") if isinstance(insight, dict) else None
    value = str(event.get("type") or "").strip().lower() if isinstance(event, dict) else ""
    return value if value in all_type_keys() else None


def event_type_series(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """(totals, over_time): how many articles report each kind of event,
    busiest first, and the same per publication day with every type present
    (zero-filled) - the "events by type over time" chart. Keyed on the
    article's own date like sentiment_over_time, so a point plus a type opens
    on the Articles page through the `date` + `event_type` buckets; an
    event's own event_date is often missing or month-only."""
    totals = Counter()
    daily = defaultdict(Counter)
    for row in rows:
        event_type = event_type_of(row)
        if not event_type:
            continue
        totals[event_type] += 1
        date = article_date(row)
        if date:
            daily[date.date().isoformat()][event_type] += 1
    order = all_type_keys()
    present = [event_type for event_type in order if totals[event_type]]
    totals_list = sorted(
        ({"type": event_type, "total": totals[event_type]} for event_type in present),
        key=lambda item: (-item["total"], order.index(item["type"])),
    )
    over_time = [
        {"date": date, "total": sum(values.values()), **{event_type: values[event_type] for event_type in present}}
        for date, values in sorted(daily.items())
    ]
    return totals_list, over_time


def count_configured_terms(rows: list[dict], hashtags=None, keywords=None) -> list[dict]:
    terms = []
    seen = set()
    for kind, values in (("hashtag", hashtags or []), ("keyword", keywords or [])):
        for raw in values if isinstance(values, list) else [values]:
            label = str(raw or "").strip()
            key = (kind, label.lower())
            if not label or key in seen:
                continue
            seen.add(key)
            normalized = label.lstrip("#") if kind == "hashtag" else label
            if not normalized:
                continue
            expression = rf"(?<!\w)#?{re.escape(normalized)}(?!\w)" if kind == "hashtag" else rf"(?<!\w){re.escape(normalized)}(?!\w)"
            mentions = sum(
                len(re.findall(expression, " ".join(str(row.get(field) or "") for field in ("title", "summary", "text")), re.IGNORECASE))
                for row in rows
            )
            terms.append({"term": f"#{normalized}" if kind == "hashtag" else label, "kind": kind, "mentions": mentions})
    return sorted(terms, key=lambda item: (-item["mentions"], item["term"].lower()))


def keyword_existence_over_time(
    rows: list[dict],
    keywords: list[str],
    source_url: str | None = None,
    all_keywords: bool = False,
) -> list[dict]:
    """Per-day counts of articles that contain each keyword at least once.

    When `all_keywords` is True, each day carries one count per keyword (for
    the "one series per keyword" view). Otherwise the keywords are combined
    into a single `matches` count per day, i.e. articles matching any of the
    given keywords, without double-counting an article against itself.
    """
    cleaned = []
    seen = set()
    for raw in keywords or []:
        label = str(raw or "").strip()
        if not label or label.lower() in seen:
            continue
        seen.add(label.lower())
        cleaned.append(label)
    if not cleaned:
        return []

    scoped_rows = rows
    if source_url:
        target = str(source_url).strip().lower()
        scoped_rows = [row for row in rows if str(row.get("source_url") or "").strip().lower() == target]

    patterns = {label: rf"(?<!\w){re.escape(label)}(?!\w)" for label in cleaned}
    daily = defaultdict(lambda: {label: 0 for label in cleaned})
    daily_any = defaultdict(int)
    for row in scoped_rows:
        date = article_date(row)
        if not date:
            continue
        key = date.date().isoformat()
        bucket = daily[key]
        daily_any.setdefault(key, 0)
        haystack = " ".join(str(row.get(field) or "") for field in ("title", "summary", "text"))
        matched_any = False
        for label in cleaned:
            if re.search(patterns[label], haystack, re.IGNORECASE):
                bucket[label] += 1
                matched_any = True
        if matched_any:
            daily_any[key] += 1

    dates = sorted(daily.keys())
    if all_keywords:
        return [{"date": date, **daily[date]} for date in dates]
    return [{"date": date, "matches": daily_any[date]} for date in dates]


def pipeline_discovery_series(runs: list[dict]) -> list[dict]:
    points = []
    previous = None
    for run in runs:
        discovered = max(0, int(run.get("articles_analyzed") or 0))
        if previous is None:
            change = None
        elif previous == 0:
            change = 0 if discovered == 0 else 100
        else:
            change = round(((discovered - previous) / previous) * 100)
        points.append({
            "run_id": run.get("id"),
            "sequence_number": run.get("sequence_number"),
            "completed_at": run.get("finished_at") or run.get("created_at"),
            "articles_discovered": discovered,
            "change_pct": change,
        })
        previous = discovered
    return points


def sentiment_by_run_series(runs: list[dict], counts_by_run: dict) -> list[dict]:
    """Per-run sentiment breakdown, aligned with pipeline_discovery_series'
    run ordering - lets the dashboard compare how sentiment mix varies from
    one pipeline run to the next, not just how many articles each found."""
    points = []
    for run in runs:
        run_id = run.get("id")
        counts = counts_by_run.get(run_id) or {}
        values = {key: int(counts.get(key, 0)) for key in VALID_SENTIMENTS}
        total = sum(values.values())
        points.append({
            "run_id": run_id,
            "sequence_number": run.get("sequence_number"),
            "completed_at": run.get("finished_at") or run.get("created_at"),
            "total": total,
            "net_sentiment": net_sentiment(values, total),
            **values,
        })
    return points


def _fetch_project_rows(project_id: int, run_id: str | None = None) -> list[dict]:
    if not _database_ready():
        return []
    import db
    if run_id:
        # From article_analyses, not `articles`: the article row only ever holds
        # the *latest* analysis, so reading it here would show every run the
        # newest run's conclusions. See services/articles/article_analyses.py.
        # A manually-excluded article is already left out of that snapshot -
        # see relevance_screening.project_relevance_snapshot_ids.
        from services.articles.article_analyses import fetch_run_article_rows
        return fetch_run_article_rows(project_id, run_id)
    # A manual "exclude" override must apply here too, not just to a run's
    # evidence snapshot - otherwise a reviewer's decision never affects the
    # main dashboard's totals for an article that was already analyzed
    # before the override was set (PR #66 review F002).
    return db.fetch_all(
        """
        select a.id, a.url, a.source, a.source_url, a.source_provenance,
               a.title, a.summary, a.text,
               a.sentiment, a.writer_tone, a.article_tone, a.region, a.gender, a.age_range, a.segment, a.insight_json,
               a.article_category, a.category,
               a.sentiment_status, a.classification_status, a.analysis_status,
               a.source_domain,
               a.published, a.published_at, a.created_at, a.pipeline_run_id, a.source_language
        from articles a
        join article_projects ap on ap.article_id = a.id
        where ap.project_id = %s
          and coalesce(ap.manual_relevance_override, '') != 'exclude'
        order by a.created_at asc
        """,
        (int(project_id),),
    )


def _fetch_pipeline_runs(project_id: int) -> list[dict]:
    if not _database_ready():
        return []
    import db
    # sequence_number is numbered over every analysis run for this project
    # (any status), matching list_pipeline_runs() - not just the successful,
    # finished ones selected below - so "Pipeline #N" means the same run
    # whether it's read off a chart here or off the run-picker tabs.
    return db.fetch_all(
        """
        select id, finished_at, created_at, articles_analyzed, sequence_number
        from (
            select id, finished_at, created_at, articles_analyzed, sequence_number
            from (
                select id, finished_at, created_at, articles_analyzed, status,
                       row_number() over (order by created_at asc) as sequence_number
                from pipeline_runs
                where project_id = %s and pipeline = 'analysis'
            ) numbered
            where status = 'success' and finished_at is not null
              and exists (select 1 from article_analyses an where an.run_id=numbered.id)
            order by finished_at desc
            limit 12
        ) latest
        order by finished_at asc
        """,
        (int(project_id),),
    )


def _fetch_sentiment_counts_by_run(project_id: int, run_ids: list) -> dict:
    ids = [run_id for run_id in run_ids if run_id]
    if not _database_ready() or not ids:
        return {}
    # Grouping `articles` by pipeline_run_id would credit every article to the
    # run that *first* analyzed it, so a later run comparing itself against an
    # earlier one always reported zero. The snapshots record what each run
    # actually concluded.
    from services.articles.article_analyses import sentiment_counts_by_run
    raw = sentiment_counts_by_run(project_id, ids)
    counts_by_run = defaultdict(dict)
    for run_key, sentiments in raw.items():
        for sentiment, total in sentiments.items():
            if sentiment in VALID_SENTIMENTS:
                counts_by_run[run_key][sentiment] = int(total or 0)
    return counts_by_run


def _documents_table(mode: str | None) -> str:
    # Competitor studies upload into their own table (see
    # competitor_documents_store.py) - reading project_documents for one
    # always reported zero documents.
    return "competitor_documents" if mode == "competitor" else "project_documents"


def _fetch_document_count(project_id: int, mode: str | None = None) -> int:
    """Documents uploaded to this project - the input side of the same story
    the article counts tell, and the closest thing this product has to the
    "how much is being watched" number a source count used to give."""
    if not _database_ready():
        return 0
    import db
    row = db.fetch_one(
        f"select count(*)::int as total from {_documents_table(mode)} where project_id = %s",
        (int(project_id),),
    )
    return int((row or {}).get("total") or 0)


def _fetch_documents_in_progress(project_id: int, mode: str | None = None) -> int:
    """Documents still being extracted or split into articles - the step
    before an article exists for analysis to pick up."""
    if not _database_ready():
        return 0
    import db
    try:
        row = db.fetch_one(
            f"""
            select count(*)::int as total from {_documents_table(mode)}
            where project_id = %s
              and (status in ('uploaded', 'processing') or articles_status in ('pending', 'generating'))
            """,
            (int(project_id),),
        )
    except Exception:
        logger.warning("_fetch_documents_in_progress() failed; using fallback", exc_info=True)
        return 0
    return int((row or {}).get("total") or 0)


def _fetch_coverage(project: dict, document_count: int) -> dict:
    """Project-wide (not period/run-scoped) counts of where the project's
    material is in the upload -> split -> analyze pipeline, so an empty
    dashboard can say *why* it is empty - nothing uploaded, analysis not
    finished yet, or just nothing in the selected range - instead of one
    generic "no data" message. `total` alone can't tell these apart: it counts
    every linked article, including ones still carrying DEFAULT_ENRICHMENT's
    neutral placeholders because no analysis has succeeded for them yet."""
    from services.articles.articles_query import get_analysis_status_counts
    from services.pipeline.pipeline_runs import get_active_run_for_project

    project_id = project["id"]
    counts = get_analysis_status_counts(project_id=project_id) if _database_ready() else {}
    active_run = get_active_run_for_project(project_id) if _database_ready() else None
    return {
        "documents": document_count,
        "documents_in_progress": _fetch_documents_in_progress(project_id, project.get("mode")),
        "articles": sum(counts.values()),
        "analyzed": counts.get("success", 0) + counts.get("partial", 0),
        "pending": counts.get("pending", 0) + counts.get("processing", 0),
        "failed": counts.get("failed", 0),
        "active_run": {
            "id": active_run.get("id"),
            "status": active_run.get("status"),
            "articles_selected": active_run.get("articles_selected"),
            "articles_analyzed": active_run.get("articles_analyzed"),
        } if active_run else None,
    }


def is_sentiment_assessed(row: dict) -> bool:
    """Whether a row has a real sentiment reading: its sentiment stage
    actually ran (not DEFAULT_ENRICHMENT's neutral placeholder). Rows from
    before per-stage statuses existed fall back to analysis_status. Only
    these count in sentiment figures (sentiment_bucket())."""
    return row.get("sentiment_status") in ("ran", "ran_via_llm") or (
        "sentiment_status" not in row and row.get("analysis_status") in (None, "success")
    )


def is_analyzed(row: dict) -> bool:
    """Whether a row counts toward the dashboard's aggregates at all: its
    sentiment was assessed, or its analysis succeeded without a sentiment
    label (no LLM gave a valid one - analysis/orchestrator.py's
    _NOT_ASSESSED). The latter still has its event, places, region and the
    rest, so it stays on the map, the Events page and every non-sentiment
    count; only the sentiment figures leave it out (sentiment_bucket()).
    Shared with evidence_links.matching_rows() so the articles a chart
    selection opens are exactly the ones it counted."""
    return is_sentiment_assessed(row) or row.get("analysis_status") == "success"


def _insight(row: dict) -> dict:
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return {}
    return insight if isinstance(insight, dict) else {}


def is_market_report(row: dict) -> bool:
    """A market/price data report (an exchange rate, a fuel price list, an
    index level...) - decided by analysis/news_sentiment.py and stored as
    insight_json.market_report. Articles analyzed before the flag existed
    read False until re-analyzed."""
    return _insight(row).get("market_report") is True


def market_reports_excluded() -> bool:
    """config.SENTIMENT_MARKET_REPORTS (the Settings page): whether market
    reports are left out of the sentiment figures. Read per call, so a change
    re-counts what is already stored."""
    return str(getattr(config, "SENTIMENT_MARKET_REPORTS", "exclude") or "exclude").strip().lower() != "include"


def excluded_market_report(row: dict) -> bool:
    """A market report the sentiment figures leave out - every `market_reports`
    count ("N market reports not counted") is a count of these, so with the
    setting on "include" they are all 0."""
    return market_reports_excluded() and is_market_report(row)


def sentiment_bucket(row: dict) -> str | None:
    """The sentiment an article counts under in every sentiment aggregate -
    the dashboard's breakdown, net sentiment, over-time and per-platform
    series, the demographic crosstabs, the news map, run comparisons, the
    summary PDF - and in the `sentiment` evidence bucket, so a slice and the
    Articles list it opens agree. None for a market report while
    SENTIMENT_MARKET_REPORTS is "exclude" (the default): it has no polarity of
    its own and would otherwise pile up as neutral, so it is counted
    separately (`market_reports`) and listed through has=market_report. The
    article itself keeps its label either way. Also None for an article with
    no sentiment reading (is_sentiment_assessed()): its stored label is only
    the neutral placeholder."""
    if not is_sentiment_assessed(row) or excluded_market_report(row):
        return None
    value = str(row.get("sentiment") or "").strip().lower()
    return value if value in VALID_SENTIMENTS else None


def pov_sentiment_bucket(row: dict, pov_key: str | None) -> str | None:
    """The sentiment an article counts under when the dashboard shows the
    project's point of view (services/projects/sentiment_pov.py): its stored
    insight_json.pov_sentiment label - only while that reading was judged from
    the project's current point of view (same pov_key). None otherwise: no
    point of view, analyzed before it was set, or under a different one - "not
    assessed from this view". Market reports count here whatever
    SENTIMENT_MARKET_REPORTS says: from a point of view they do have a
    direction (oil up is bad for an importer). Shared with
    evidence_links.matching_rows() (`sentiment_view=pov`)."""
    if not pov_key:
        return None
    reading = _insight(row).get("pov_sentiment")
    if not isinstance(reading, dict) or reading.get("pov_key") != pov_key:
        return None
    value = str(reading.get("label") or "").strip().lower()
    return value if value in VALID_SENTIMENTS else None


def _sentiment_figures(rows: list[dict], bucket, *, with_breakdowns: bool = False) -> dict:
    """Every sentiment figure the dashboard's sentiment cards show, counted
    with `bucket` (row -> sentiment or None = not counted): the breakdown and
    its denominator, net sentiment, sentiment over time and per platform, and
    the demographic crosstabs. `total` stays every article in both the
    over-time and platform series (the volume they also show)."""
    from services.articles.articles_analytics import _demographic_sentiment_breakdown

    counts = Counter()
    daily = defaultdict(lambda: Counter())
    platforms = defaultdict(lambda: Counter())
    for category in PLATFORM_CATEGORIES:
        platforms[category]  # seed so every known platform lists even with zero articles
    for row in rows:
        value = bucket(row)
        if value:
            counts[value] += 1
        date = article_date(row)
        if date:
            day = daily[date.date().isoformat()]
            day["total"] += 1
            if value:
                day[value] += 1
        platform = platforms[classify_platform(row)]
        platform["total"] += 1
        if value:
            platform[value] += 1
            platform["counted"] += 1
    sentiment = {key: int(counts[key]) for key in ("positive", "negative", "neutral", "mixed")}
    sentiment_total = sum(sentiment.values())
    return {
        **sentiment,
        "sentiment_total": sentiment_total,
        "not_counted": len(rows) - sentiment_total,
        "net_sentiment": net_sentiment(counts, sentiment_total),
        "sentiment_over_time": [
            {"date": date, "total": values["total"], **{key: values[key] for key in VALID_SENTIMENTS}}
            for date, values in sorted(daily.items())
        ],
        "platforms": [
            {
                "platform": platform, "total": values["total"], **{key: values[key] for key in VALID_SENTIMENTS},
                "sentiment_total": values["counted"],
                "net_sentiment": net_sentiment(values, values["counted"]),
            }
            for platform, values in sorted(platforms.items())
        ],
        # The general reading's crosstabs come from _topic_summary(); only
        # another reading (the point of view) asks for its own.
        "breakdowns": {
            f"{field}_breakdown": _demographic_sentiment_breakdown(rows, field, bucket=bucket)
            for field in ("region", "gender", "age_range", "segment")
        } if with_breakdowns else {},
    }


def _point_of_view_figures(rows: list[dict], pov: dict | None) -> dict | None:
    """The project's point of view and its sentiment figures (the dashboard's
    "From <name>'s view" toggle), or None when the project has none. `pov`
    comes in on the project dict (the route reads it), so this never reads
    the database itself."""
    if not pov or not pov.get("configured") or not pov.get("key"):
        return None
    figures = _sentiment_figures(rows, lambda row: pov_sentiment_bucket(row, pov["key"]), with_breakdowns=True)
    breakdowns = figures.pop("breakdowns")
    not_assessed = figures.pop("not_counted")
    return {
        "name_en": pov.get("name_en") or "",
        "name_ar": pov.get("name_ar") or "",
        "key": pov["key"],
        **figures,
        # Assessed articles with no reading from this point of view (analyzed
        # before it was set, or under another one) - re-analysis fills them in.
        "not_assessed": not_assessed,
        "insights": breakdowns,
    }


def get_project_intelligence(project: dict, period: str = "30d", run_id: str | None = None) -> dict:
    from services.articles.articles_analytics import _topic_summary
    from services.articles.articles_query import source_trust_summary_for_rows
    period = normalize_period(period)
    if run_id:
        all_rows = _fetch_project_rows(project["id"], run_id=run_id)
    else:
        all_rows = filter_rows_for_period(_fetch_project_rows(project["id"]), period)
    # Every analyzed article, including one analysis gave no sentiment label:
    # it counts everywhere but the sentiment figures (sentiment_bucket()).
    rows = [row for row in all_rows if is_analyzed(row)]
    sentiment_assessed = sum(1 for row in rows if is_sentiment_assessed(row))
    pipeline_runs = _fetch_pipeline_runs(project["id"])
    # Market reports stay in every count of articles; with
    # SENTIMENT_MARKET_REPORTS=exclude they are out of every sentiment count
    # (sentiment_bucket()), with their own tally.
    general = _sentiment_figures(rows, sentiment_bucket)
    market_reports = sum(1 for row in rows if excluded_market_report(row))
    market_by_platform = Counter(classify_platform(row) for row in rows if excluded_market_report(row))

    event_types, events_over_time = event_type_series(rows)
    document_count = _fetch_document_count(project["id"], project.get("mode"))
    return {
        "project_id": project["id"],
        "period": period,
        "run_id": run_id,
        "total": len(rows),
        "articles_total": len(all_rows),
        # `total` is the analyzed population every other count is over; these
        # two are about sentiment only ("Sentiment from N of M articles").
        "sentiment_assessed": sentiment_assessed,
        "sentiment_not_assessed": len(all_rows) - sentiment_assessed,
        **{key: general[key] for key in ("positive", "negative", "neutral", "mixed")},
        # The breakdown's own denominator: assessed articles minus market reports.
        "sentiment_total": general["sentiment_total"],
        "market_reports": market_reports,
        "net_sentiment": general["net_sentiment"],
        "document_count": document_count,
        "coverage": _fetch_coverage(project, document_count),
        "source_trust": source_trust_summary_for_rows(rows, project_id=project["id"]),
        "sentiment_over_time": general["sentiment_over_time"],
        "emotional_signature": emotion_signature(rows),
        "event_types": event_types,
        "events_by_type_over_time": events_over_time,
        "platforms": [
            {**item, "market_reports": market_by_platform[item["platform"]]} for item in general["platforms"]
        ],
        # The same sentiment figures from the project's point of view
        # (services/projects/sentiment_pov.py), or None when it has none.
        "point_of_view": _point_of_view_figures(rows, project.get("sentiment_pov")),
        "trending_terms": count_configured_terms(rows, project.get("hashtags"), project.get("keywords")),
        "pipeline_discovery": pipeline_discovery_series(pipeline_runs),
        "sentiment_by_pipeline_run": sentiment_by_run_series(
            pipeline_runs, _fetch_sentiment_counts_by_run(project["id"], [run.get("id") for run in pipeline_runs]),
        ),
        "insights": _topic_summary(rows),
    }


def get_project_keyword_existence(
    project: dict,
    period: str = "30d",
    source_url: str | None = None,
    keyword: str | None = None,
    run_id: str | None = None,
) -> dict:
    period = normalize_period(period)
    if run_id:
        rows = _fetch_project_rows(project["id"], run_id=run_id)
    else:
        rows = filter_rows_for_period(_fetch_project_rows(project["id"]), period)
    configured_keywords = [str(term).strip() for term in (project.get("keywords") or []) if str(term or "").strip()]

    normalized_keyword = str(keyword or "").strip()
    all_keywords = not normalized_keyword or normalized_keyword.lower() == "all"
    selected_keywords = (
        configured_keywords
        if all_keywords
        else [term for term in configured_keywords if term.lower() == normalized_keyword.lower()]
    )

    normalized_source = str(source_url or "").strip()
    scoped_source = None if not normalized_source or normalized_source.lower() == "all" else normalized_source

    return {
        "project_id": project["id"],
        "period": period,
        "run_id": run_id,
        "keywords": configured_keywords,
        "selected_keywords": selected_keywords,
        "all_keywords": all_keywords,
        "source_url": scoped_source,
        "series": keyword_existence_over_time(rows, selected_keywords, source_url=scoped_source, all_keywords=all_keywords),
    }
