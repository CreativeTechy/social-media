"""Evidence links: the articles behind one dashboard number or chart selection.

Every figure on the intelligence dashboard (get_project_intelligence()) is a
count over one project's rows in one scope - a period window over the live
`articles` rows, or one analysis run's snapshots - bucketed by a dimension
(sentiment, news category, platform, language, a demographic column, trust
tier, emotion, day, a source alignment, a wording choice or an alert). resolve_evidence() picks out exactly the rows that count covered, using
the same row source and the same bucketing functions, so the Articles page a
selection opens on lists the same articles the chart counted - not a
re-derivation that drifts from it (e.g. a run-scoped "negative" read off each
article's *latest* sentiment instead of what that run concluded).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import db

from analysis.normalize import demographic_bucket, normalize_category
from services.intelligence import intelligence
from services.intelligence.intelligence import (
    TONE_TO_EMOTION,
    article_date,
    classify_platform,
    event_type_of,
    compute_overall_tone,
    filter_rows_for_period,
    normalize_period,
)

# The query params a selection can carry, in the order they are applied.
# `sentiment` is also an ordinary Articles-page filter; inside an evidence
# scope it is resolved here instead, because a run-scoped sentiment has to be
# read off that run's snapshot rather than off the article row.
DIMENSIONS = (
    "sentiment", "category", "platform", "language", "region", "gender", "age_range", "segment", "trust", "emotion", "date",
    # The kind of event the article reports (insight_json.event.type).
    "event_type",
    # Like `date`, but on the day the reported event happened (article_event_day()):
    # the Events page's period, matching how the Incidents page dates incidents.
    "event_date",
    # A news-map point (services/geo/map_data.py): the place_key, and which
    # mention roles the map was showing - "event_site" unless it says
    # otherwise, same default as the map itself.
    "place", "place_roles",
    # `place_scope=within`: the place or anywhere under it in the gazetteer
    # (the Articles page's place picker) rather than that exact point.
    "place_scope",
    # `place_precision=exact`: only articles placed there exactly, not the
    # ones that reached it by falling back from an unknown neighborhood -
    # the news map's "Only exact matches" view.
    "place_precision",
    # The wording comparison (services/intelligence/wording_comparison.py):
    # the source's alignment group, a wording concept, and one term in it.
    "alignment", "wording", "wording_term",
    # A resolved actor_key (services/actors/), so every spelling counts.
    "actor",
    # An idea cluster - "idea:<id>" or a bare id.
    "theme",
    # Comma-separated HAS_FLAGS, each optionally prefixed "-" for "doesn't".
    "has",
    # `sentiment_view=pov`: `sentiment` is the project's point-of-view
    # reading (intelligence.pov_sentiment_bucket()) instead of the general
    # one - the dashboard's "From <name>'s view" toggle. "general" (or unset)
    # is the general reading.
    "sentiment_view",
)

SENTIMENT_VIEWS = ("general", "pov")

# What `has` can ask about: an article reports an event, gives casualty
# figures (killed/injured), belongs to an incident, has an event site on
# the news map, or is a market/price report (kept out of sentiment counts -
# intelligence.sentiment_bucket()).
HAS_FLAGS = ("event", "casualties", "incident", "located", "market_report")

# Filters that read only what an article has before analysis runs - its
# published date, its source's trust tier and outlet alignment - so an
# unscoped selection of nothing else also covers not-yet-assessed articles
# (see includes_unassessed()).
ANALYSIS_INDEPENDENT_DIMENSIONS = frozenset({"date", "trust", "alignment"})
CASUALTY_KINDS = frozenset({"killed", "injured"})


def parse_has(value) -> list[tuple[str, bool]] | None:
    """[(flag, wanted)] for a `has` value ("event,-located"); None when any
    part is not a known flag, so a typo can't silently match everything."""
    parsed = []
    for part in _clean(value).split(","):
        part = part.strip().lower()
        if not part:
            continue
        wanted = not part.startswith("-")
        flag = part.lstrip("-")
        if flag not in HAS_FLAGS:
            return None
        parsed.append((flag, wanted))
    return parsed


def parse_theme(value) -> int | None:
    """The idea cluster id in "idea:12" / "12", or None."""
    text = _clean(value).removeprefix("idea:")
    return int(text) if text.isdigit() else None

# `event_type=any`: every article that reports an event of some type (the
# Events page's "all types") - never a type key itself, since keys are
# validated against the built-in and custom types.
EVENT_TYPE_ANY = "any"

# Analysis fields a run's snapshot carries (see
# article_analyses.fetch_run_article_rows). Overlaid onto the article rows the
# Articles page lists in run scope, so a card shows what that run concluded -
# the thing the selection was counted on - rather than the latest analysis.
SNAPSHOT_FIELDS = (
    "summary", "sentiment", "writer_tone", "article_tone",
    "region", "gender", "age_range", "segment",
    "insight_json", "source_language", "relevance_score", "topics", "key_points",
    "sentiment_status", "classification_status",
)


_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class EvidenceMatch:
    article_ids: list[int]
    # {article_id: {field: value}} - only in run scope, see SNAPSHOT_FIELDS.
    snapshots: dict[int, dict] = field(default_factory=dict)
    # {article_id: article_event_day()} and {article_id: row} - only when
    # asked for (the Events page's event-date sort and search).
    event_days: dict[int, str | None] = field(default_factory=dict)
    rows: dict[int, dict] = field(default_factory=dict)


def _clean(value) -> str:
    return str(value or "").strip()


def _bucket_text(column, value) -> str:
    # Same bucketing as articles_analytics._demographic_sentiment_breakdown.
    return demographic_bucket(column, value)


def _language(row) -> str:
    # Same as articles_analytics._source_language_counts.
    return _clean(row.get("source_language")).lower() or "unknown"


def article_category(row) -> str:
    """The news type an article is shown with (ArticleRow.jsx reads
    article_category, then category) - the news map's category filter."""
    return normalize_category(row.get("article_category") or row.get("category"))


def _emotion(row) -> str | None:
    return TONE_TO_EMOTION.get(compute_overall_tone(row.get("article_tone"), row.get("writer_tone")))


def article_day(row) -> str | None:
    """The calendar day (YYYY-MM-DD) an article counts on - the `date`
    bucket, the dashboard's sentiment-over-time and the news map's timeline."""
    date = article_date(row)
    return date.date().isoformat() if date else None


def article_event_day(row) -> str | None:
    """The calendar day (YYYY-MM-DD) the event an article reports happened -
    the `event_date` bucket. insight_json.event.event_date when it gives a
    full day, else the article's own day (article_day()); the same rule
    incidents.event_day() dates incidents by, so the Events and Incidents
    pages' periods agree."""
    from services.incidents.incidents import event_day

    published = article_date(row)
    day, _exact = event_day(_insight_of(row).get("event"), published)
    return day.isoformat() if day else None


def parse_day_range(value) -> tuple[str, str] | None:
    """The `date` bucket: one day ("2026-11-04") or an inclusive range
    ("2026-11-01..2026-11-07", the news map's playback window). ISO day
    strings compare correctly as text. None when it is neither."""
    text = _clean(value)
    start, sep, end = text.partition("..")
    start, end = start.strip()[:10], (end.strip()[:10] if sep else start.strip()[:10])
    if not _ISO_DAY.fullmatch(start) or not _ISO_DAY.fullmatch(end):
        return None
    return (start, end) if start <= end else (end, start)


def _trust_tiers(rows: list[dict], project_id: int) -> dict[int, str]:
    from services.articles.articles_query import source_group_identity, trust_tier_by_source_key

    tier_by_key = trust_tier_by_source_key(rows, project_id=project_id)
    tiers = {}
    for row in rows:
        key = source_group_identity(
            row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
        )[0]
        tiers[row.get("id")] = tier_by_key.get(key, "unknown")
    return tiers


def _insight_of(row) -> dict:
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return {}
    return insight if isinstance(insight, dict) else {}


def article_actor_keys(row, resolver) -> set[str]:
    """Every resolved actor_key an article's insight_json.actors names."""
    keys = set()
    for item in _insight_of(row).get("actors") or []:
        if isinstance(item, dict):
            resolution = resolver.resolve(str(item.get("name") or "").strip())
            if resolution is not None:
                keys.add(resolution.actor_key)
    return keys


def has_casualties(row) -> bool:
    """Whether an article gives a killed/injured figure (incidents/figures.py
    reads the kind, from structured extraction's own `kind` or the label)."""
    from services.incidents.figures import read_figure

    for item in _insight_of(row).get("figures") or []:
        figure = read_figure(item)
        if figure and figure.get("kind") in CASUALTY_KINDS:
            return True
    return False


def _theme_article_ids(project_id: int, cluster_id: int) -> set[int]:
    rows = db.fetch_all(
        """
        select distinct ica.article_id
        from idea_cluster_articles ica
        join idea_clusters c on c.id = ica.idea_cluster_id
        where c.id = %s and c.project_id = %s
        """,
        (int(cluster_id), int(project_id)),
    ) or []
    return {int(row["article_id"]) for row in rows}


def _project_pov_key(project_id: int) -> str:
    """The project's current sentiment point of view key, "" when it has none."""
    from services.projects.sentiment_pov import get_pov

    return get_pov(project_id).get("key") or ""


def _incident_article_ids(project_id: int, article_ids: list[int]) -> set[int]:
    rows = db.fetch_all(
        "select article_id from incident_articles where project_id = %s and article_id = any(%s)",
        (int(project_id), list(article_ids)),
    ) or []
    return {int(row["article_id"]) for row in rows}


def normalize_filters(raw: dict) -> dict:
    """Drops blank values so "no selection" and "empty selection" can't differ."""
    return {name: _clean(raw.get(name)) for name in DIMENSIONS if _clean(raw.get(name))}


def includes_unassessed(filters: dict, period: str | None = None, run_id: str | None = None) -> bool:
    """Whether a selection also covers articles analysis hasn't assessed yet:
    only an unscoped one (the Articles page's own filters - every dashboard
    chart link carries a period or run) that asks nothing but what the
    article's source and date already say. Anything analysis decides (a
    sentiment, a language, an event...) only exists once it has run."""
    if period or run_id:
        return False
    return set(normalize_filters(filters or {})) <= ANALYSIS_INDEPENDENT_DIMENSIONS


def matching_rows(project_id: int, period: str | None = None, run_id: str | None = None,
                  filters: dict | None = None, *, include_unassessed: bool = False) -> list[dict]:
    """The rows one dashboard selection counted - in run scope, that run's
    snapshot rows. What resolve_evidence() takes the ids of, and what the
    news map (services/geo/map_data.py) aggregates over, so a map point and
    the Articles page it opens count the same articles.

    Scope mirrors get_project_intelligence(): a run_id wins over period (the
    dashboard's run tab replaces its date tabs rather than narrowing them).
    Unlike that function, a missing period means no date window rather than
    its 30-day default - a link that names no scope must not invent one.

    `include_unassessed` keeps articles analysis hasn't assessed yet when
    includes_unassessed() says the selection can judge them (the Articles
    page's published-date/trust/alignment filters, which must not hide an
    upload still waiting for Run analysis).
    """
    filters = normalize_filters(filters or {})
    if run_id:
        rows = intelligence._fetch_project_rows(project_id, run_id=run_id)
    else:
        rows = intelligence._fetch_project_rows(project_id)
        if period:
            rows = filter_rows_for_period(rows, normalize_period(period))
    # Same population the dashboard aggregates over: articles still carrying
    # the not-yet-assessed placeholder are listed on the Articles page's own
    # status filter, not behind a chart bucket that never counted them.
    # An article analyzed without a sentiment label is still in that
    # population (intelligence.is_analyzed()) - it is only out of the
    # sentiment slices.
    if not (include_unassessed and includes_unassessed(filters, period, run_id)):
        rows = [row for row in rows if intelligence.is_analyzed(row)]

    # Each check binds its wanted value as a default argument - a plain
    # closure over one reused local would compare every check against the
    # last filter's value.
    checks = []
    if "sentiment" in filters and filters.get("sentiment_view", "").lower() == "pov":
        # The point-of-view reading, judged from the project's current point
        # of view - a project without one has no such slice.
        pov_key = _project_pov_key(project_id)
        checks.append(lambda row, wanted=filters["sentiment"].lower(), key=pov_key:
                      bool(key) and intelligence.pov_sentiment_bucket(row, key) == wanted)
    elif "sentiment" in filters and (period or run_id):
        # A dashboard slice (every chart link carries a period or run):
        # sentiment_bucket(), so a market report is in no sentiment slice.
        checks.append(lambda row, wanted=filters["sentiment"].lower(): intelligence.sentiment_bucket(row) == wanted)
    elif "sentiment" in filters:
        # The Articles page's own sentiment filter next to its other filters
        # (date, event type, has=...): the article's stored label, exactly as
        # the plain sentiment column filter reads it on its own
        # (articles_query._where_parts()), so adding another filter never
        # drops a market report that "Neutral" alone lists.
        checks.append(lambda row, wanted=filters["sentiment"].lower():
                      intelligence.is_sentiment_assessed(row) and _clean(row.get("sentiment")).lower() == wanted)
    if "category" in filters:
        checks.append(lambda row, wanted=filters["category"].lower(): article_category(row) == wanted)
    if "platform" in filters:
        checks.append(lambda row, wanted=filters["platform"].lower(): classify_platform(row).lower() == wanted)
    if "language" in filters:
        checks.append(lambda row, wanted=filters["language"].lower(): _language(row) == wanted)
    for column in ("region", "gender", "age_range", "segment"):
        if column in filters:
            checks.append(lambda row, column=column, wanted=filters[column]: _bucket_text(column, row.get(column)) == wanted)
    if "emotion" in filters:
        checks.append(lambda row, wanted=filters["emotion"].lower(): _emotion(row) == wanted)
    if "date" in filters:
        span = parse_day_range(filters["date"])
        if span is None:
            checks.append(lambda row: False)
        else:
            checks.append(lambda row, start=span[0], end=span[1]: (day := article_day(row)) is not None and start <= day <= end)
    if "event_date" in filters:
        span = parse_day_range(filters["event_date"])
        if span is None:
            checks.append(lambda row: False)
        else:
            checks.append(lambda row, start=span[0], end=span[1]:
                          (day := article_event_day(row)) is not None and start <= day <= end)
    if "event_type" in filters:
        if filters["event_type"].lower() == EVENT_TYPE_ANY:
            checks.append(lambda row: event_type_of(row) is not None)
        else:
            checks.append(lambda row, wanted=filters["event_type"].lower(): event_type_of(row) == wanted)

    if "wording" in filters:
        from services.actors.resolver import shared_resolver
        from services.intelligence.wording_comparison import article_wording, fold_term

        resolver = shared_resolver()
        wanted_term = fold_term(filters.get("wording_term")) if filters.get("wording_term") else None

        def _uses_wording(row, concept=filters["wording"]):
            found = article_wording(row, resolver).get(concept)
            return bool(found) and (wanted_term is None or wanted_term in found["terms"])

        checks.append(_uses_wording)

    if "actor" in filters:
        from services.actors.resolver import shared_resolver

        actor_resolver = shared_resolver()
        checks.append(lambda row, wanted=filters["actor"]: wanted in article_actor_keys(row, actor_resolver))

    # An unknown flag matches nothing rather than being ignored.
    has_flags = parse_has(filters["has"]) if "has" in filters else []
    if has_flags is None:
        checks.append(lambda row: False)
        has_flags = []
    for flag, wanted in has_flags:
        if flag == "event":
            checks.append(lambda row, wanted=wanted: (event_type_of(row) is not None) == wanted)
        elif flag == "casualties":
            checks.append(lambda row, wanted=wanted: has_casualties(row) == wanted)
        elif flag == "market_report":
            checks.append(lambda row, wanted=wanted: intelligence.is_market_report(row) == wanted)

    if "theme" in filters:
        cluster_id = parse_theme(filters["theme"])
        if cluster_id is None:
            checks.append(lambda row: False)
        else:
            in_theme = _theme_article_ids(project_id, cluster_id)
            checks.append(lambda row: row.get("id") is not None and int(row["id"]) in in_theme)

    matched = [row for row in rows if all(check(row) for check in checks)]
    # Incident membership and map placement are database lookups, over the
    # survivors only.
    for flag, wanted in has_flags:
        if flag not in ("incident", "located") or not matched:
            continue
        ids = [int(row["id"]) for row in matched if row.get("id") is not None]
        if flag == "incident":
            found = _incident_article_ids(project_id, ids)
        else:
            from services.geo.map_data import article_ids_located

            found = article_ids_located(ids)
        matched = [row for row in matched if row.get("id") is not None and (int(row["id"]) in found) == wanted]
    # Trust is resolved last and only over what survived the cheap checks - it
    # is the one dimension that needs a database lookup.
    if "trust" in filters and matched:
        wanted = filters["trust"].lower()
        tiers = _trust_tiers(matched, project_id)
        matched = [row for row in matched if tiers.get(row.get("id")) == wanted]
    # Same: an alignment is the source's profile, a database lookup.
    if "alignment" in filters and matched:
        from services.intelligence.wording_comparison import alignment_by_article

        wanted = filters["alignment"]
        groups = alignment_by_article(matched, project_id)
        matched = [row for row in matched if groups.get(row.get("id"), ("",))[0] == wanted]
    # Same: a place is a database lookup over the survivors.
    if "place" in filters and matched:
        from services.geo.map_data import article_ids_at_place, article_ids_within_place, parse_roles

        lookup = article_ids_within_place if filters.get("place_scope", "").lower() == "within" else article_ids_at_place
        at_place = lookup(
            [int(row["id"]) for row in matched if row.get("id") is not None],
            filters["place"], parse_roles(filters.get("place_roles")),
            precision=filters.get("place_precision", ""),
        )
        matched = [row for row in matched if row.get("id") is not None and int(row["id"]) in at_place]
    return matched


def resolve_evidence(project_id: int, period: str | None = None, run_id: str | None = None, filters: dict | None = None,
                     *, include_unassessed: bool = False, with_event_days: bool = False) -> EvidenceMatch:
    """The ids of the articles one dashboard selection counted - see
    matching_rows() for how scope and filters apply."""
    matched = matching_rows(project_id, period=period, run_id=run_id, filters=filters,
                            include_unassessed=include_unassessed)
    ids = []
    snapshots = {}
    event_days = {}
    rows_by_id = {}
    for row in matched:
        try:
            article_id = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        ids.append(article_id)
        if run_id:
            snapshots[article_id] = {name: row.get(name) for name in SNAPSHOT_FIELDS if name in row}
        if with_event_days:
            event_days[article_id] = article_event_day(row)
            rows_by_id[article_id] = row
    return EvidenceMatch(article_ids=ids, snapshots=snapshots, event_days=event_days, rows=rows_by_id)


def overlay_snapshots(rows: list[dict], match: EvidenceMatch | None, run_id: str | None) -> list[dict]:
    """Replaces each listed row's analysis fields with its run snapshot, and
    marks which run they came from so the page can say so."""
    if not match or not run_id:
        return rows
    for row in rows:
        try:
            snapshot = match.snapshots.get(int(row.get("id")))
        except (TypeError, ValueError):
            snapshot = None
        if snapshot:
            row.update(snapshot)
            row["analysis_run_id"] = run_id
    return rows
