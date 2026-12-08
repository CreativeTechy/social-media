"""The structured side of AI Predictions' evidence (services/reports/predictions.py):
per-article context the summaries leave out, and coverage signals computed
in code over every usable article in scope rather than only the ones that
fit the prompt.

A local model reads 60 summaries poorly as a trend: it can't count, and it
never sees what the selection left out. So the counting happens here -
how many independent reports per week, how the sentiment mix moved, which
themes/actors/event sites are new, rising, steady, falling or gone quiet -
and the model is handed the result as facts to interpret.

Everything is counted per evidence group (near-identical coverage collapsed
by predictions.group_duplicates), never per article: the same story pasted
into five files is one report. A group belongs to a window when any of its
members was published in it; groups with no known publication date don't
take part in trends. The signals measure how much was *reported*, not how
often something actually happened, and the prompt says so.

Context lookups (certainty, event-site places, idea clusters) read the
current tables, not a run's frozen snapshot: they are per-article labels
recomputed after each run, and a run scope has no snapshot of them. Any of
them missing (table not migrated, no gazetteer, a failed read) just leaves
that dimension out.
"""

from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import config
import db
from services.actors.resolver import shared_resolver
from services.articles.store import _table_exists

logger = logging.getLogger(__name__)

# How far back the "recent" window reaches: as far as the forecast looks
# ahead, but never shorter than this - a 7-day comparison is mostly noise.
MIN_TREND_WINDOW_DAYS = 14
MAX_WEEKLY_BUCKETS = 12
MIN_WEEKLY_BUCKETS = 4
# Per dimension (themes/actors/places): the busiest few, and only those
# reported by at least this many independent groups across both windows.
SIGNAL_TOP_N = 8
SIGNAL_MIN_GROUPS = 2
SIGNAL_EXAMPLE_IDS = 3
# A change is "rising"/"falling" when it is both this many times larger and
# at least this many groups apart - 1 -> 2 is not a trend.
TREND_RATIO = 1.5
TREND_MIN_DELTA = 2

# Per evidence item, what the prompt shows beside the summary.
ITEM_MAX_ACTORS = 5
ITEM_MAX_CLAIMS = 3
ITEM_MAX_FIGURES = 4
ITEM_MAX_PLACES = 4
ITEM_MAX_THEMES = 4


def _published(row: dict) -> date | None:
    value = row.get("published")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _insight(row: dict) -> dict:
    value = row.get("insight_json")
    return value if isinstance(value, dict) else {}


# --- context lookups -------------------------------------------------------------


def _fetch_certainty(project_id: int, ids: list[int]) -> dict[int, str]:
    from services.articles.certainty import certainty_by_article
    return {article_id: label["level"] for article_id, label in certainty_by_article(project_id, ids).items()}


def _fetch_places(ids: list[int]) -> dict[int, list[dict]]:
    """article id -> [{key, label}] for its event sites, resolved ones by their
    stable place_key and display label, unresolved ones by their spelling."""
    if not _table_exists("article_location_mentions"):
        return {}
    from services.geo import gazetteer
    from services.geo.geocoder import Geocoder
    from services.geo.names import name_key
    rows = db.fetch_all(
        """
        select m.article_id, m.mention_text, m.parent_hint, r.place_key
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        left join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and m.role = 'event_site'
        order by m.article_id, m.id
        """,
        (ids,),
    ) or []
    geocoder = Geocoder(gazetteer.active_places_with_ancestors({r.get("place_key") for r in rows}))
    places: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        place = geocoder.place(row.get("place_key"))
        if place:
            key, label = place.place_key, geocoder.display_label(place)
        else:
            text = str(row.get("mention_text") or "").strip()
            parent = str(row.get("parent_hint") or "").strip()
            if not name_key(text):
                continue
            key = f"name:{name_key(text)}|{name_key(parent)}"
            label = f"{text}, {parent}" if parent else text
        entries = places[int(row["article_id"])]
        if all(entry["key"] != key for entry in entries):
            entries.append({"key": key, "label": label})
    return dict(places)


def _fetch_themes(project_id: int, ids: list[int]) -> dict[int, list[dict]]:
    """article id -> [{key, label}] for the project idea clusters it belongs to."""
    if not _table_exists("idea_clusters"):
        return {}
    rows = db.fetch_all(
        """
        select ica.article_id, ic.id, ic.idea
        from idea_cluster_articles ica
        join idea_clusters ic on ic.id = ica.idea_cluster_id
        where ic.project_id = %s and ica.article_id = any(%s)
        order by ica.article_id, ic.id
        """,
        (int(project_id), ids),
    ) or []
    themes: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        label = str(row.get("idea") or "").strip()
        if label:
            themes[int(row["article_id"])].append({"key": f"idea:{row['id']}", "label": label})
    return dict(themes)


def fetch_article_context(project_id: int, article_ids) -> dict:
    """{"certainty": {id: level}, "places": {id: [...]}, "themes": {id: [...]}}.
    Each lookup degrades to empty on its own, so a project with no gazetteer
    still gets certainty and themes."""
    ids = sorted({int(i) for i in article_ids or () if i is not None})
    context = {"certainty": {}, "places": {}, "themes": {}}
    if not ids or not config.DATABASE_URL:
        return context
    for key, fetch in (
        ("certainty", lambda: _fetch_certainty(project_id, ids)),
        ("places", lambda: _fetch_places(ids)),
        ("themes", lambda: _fetch_themes(project_id, ids)),
    ):
        try:
            context[key] = fetch() or {}
        except Exception:
            logger.warning("Prediction context lookup %r failed; leaving it out", key, exc_info=True)
    return context


# --- per-item structure ------------------------------------------------------------


def _actors(row: dict) -> list[dict]:
    """The row's extracted actors resolved against the actor registry
    (services/actors/), one entry per actor: "Hezbollah" and "حزب الله" in
    one article are one actor, and count as one across articles."""
    return shared_resolver().annotate(_insight(row).get("actors") or [])


def item_structure(group: dict, context: dict) -> dict:
    """What the prompt shows for one evidence group beyond its summary: the
    representative's own extracted news fields, plus the places and themes
    any member was tied to (members are near-identical reports, so their
    union is still one story)."""
    rep = group["rep"]
    insight = _insight(rep)
    rep_id = int(rep["id"])
    member_ids = [int(m["id"]) for m in group["members"]]

    def union(kind: str, limit: int) -> list[str]:
        labels, seen = [], set()
        for article_id in member_ids:
            for entry in context.get(kind, {}).get(article_id, []):
                if entry["key"] not in seen:
                    seen.add(entry["key"])
                    labels.append(entry["label"])
        return labels[:limit]

    event = insight.get("event") if isinstance(insight.get("event"), dict) else None
    stance = insight.get("stance") if isinstance(insight.get("stance"), dict) else None
    return {
        "event": ({"what": str(event.get("what") or ""), "event_date": str(event.get("event_date") or "")}
                  if event and event.get("what") else None),
        "actors": [{"name": a["label"], "key": a["actor_key"], "type": str(a.get("type") or ""),
                    "role": str(a.get("role") or "")}
                   for a in _actors(rep)][:ITEM_MAX_ACTORS],
        "claims": [{"claim": str(c.get("claim")), "attributed_to": str(c.get("attributed_to"))}
                   for c in (insight.get("claims") or [])
                   if isinstance(c, dict) and c.get("claim") and c.get("attributed_to")][:ITEM_MAX_CLAIMS],
        "figures": [{"label": str(f.get("label")), "value": str(f.get("value"))}
                    for f in (insight.get("figures") or [])
                    if isinstance(f, dict) and f.get("label") and f.get("value")][:ITEM_MAX_FIGURES],
        "stance": ({"target": str(stance.get("target") or ""), "position": str(stance.get("position"))}
                   if stance and stance.get("position") not in (None, "", "not_applicable") else None),
        "certainty": context.get("certainty", {}).get(rep_id),
        "places": union("places", ITEM_MAX_PLACES),
        "themes": union("themes", ITEM_MAX_THEMES),
    }


# --- coverage signals ---------------------------------------------------------------


def trend_window_days(horizon_days: int) -> int:
    return max(MIN_TREND_WINDOW_DAYS, int(horizon_days))


def trend_windows(anchor: date, window_days: int) -> dict:
    """The recent window (ending on `anchor`, inclusive) and the equally long
    window just before it - what every new/rising/falling label compares."""
    recent_start = anchor - timedelta(days=window_days - 1)
    prior_start = recent_start - timedelta(days=window_days)
    return {"recent_start": recent_start, "recent_end": anchor,
            "prior_start": prior_start, "prior_end": recent_start - timedelta(days=1)}


def _trend(recent: int, prior: int) -> str:
    if recent and not prior:
        return "new"
    if prior and not recent:
        return "quiet"
    if recent >= prior * TREND_RATIO and recent - prior >= TREND_MIN_DELTA:
        return "rising"
    if prior >= recent * TREND_RATIO and prior - recent >= TREND_MIN_DELTA:
        return "falling"
    return "steady"


def _group_dates(group: dict) -> list[date]:
    return [d for d in (_published(m) for m in group["members"]) if d]


def _dimension(groups: list[dict], keys_of, in_recent: list[bool], in_prior: list[bool],
               supplied_ids: set[int]) -> list[dict]:
    """The busiest keys of one dimension with recent/prior group counts, a
    trend label, and a few supplied evidence ids to cite (most recent first)."""
    labels: dict[str, Counter] = defaultdict(Counter)
    recent: Counter = Counter()
    prior: Counter = Counter()
    examples: dict[str, list[tuple]] = defaultdict(list)
    for index, group in enumerate(groups):
        if not (in_recent[index] or in_prior[index]):
            continue
        rep_id = int(group["rep"]["id"])
        latest = max(_group_dates(group))
        for key, label in keys_of(group):
            labels[key][label] += 1
            if in_recent[index]:
                recent[key] += 1
            if in_prior[index]:
                prior[key] += 1
            if rep_id in supplied_ids:
                examples[key].append((latest, rep_id))
    entries = []
    for key in labels:
        if recent[key] + prior[key] < SIGNAL_MIN_GROUPS:
            continue
        cited = sorted(set(examples[key]), reverse=True)[:SIGNAL_EXAMPLE_IDS]
        entries.append({
            "label": labels[key].most_common(1)[0][0],
            "recent": recent[key],
            "prior": prior[key],
            "trend": _trend(recent[key], prior[key]),
            "evidence_ids": [article_id for _, article_id in cited],
        })
    entries.sort(key=lambda e: (-(e["recent"] + e["prior"]), -e["recent"], e["label"]))
    return entries[:SIGNAL_TOP_N]


def _member_entries(group: dict, context: dict, kind: str) -> set[tuple[str, str]]:
    return {(entry["key"], entry["label"])
            for member in group["members"]
            for entry in context.get(kind, {}).get(int(member["id"]), [])}


def _actor_entries(group: dict) -> set[tuple[str, str]]:
    return {(actor["actor_key"], actor["label"]) for member in group["members"] for actor in _actors(member)}


def compute_signals(groups: list[dict], context: dict, *, anchor: date, horizon_days: int,
                    supplied_ids: set[int]) -> dict:
    """Coverage signals over every group in scope (see the module docstring)."""
    window = trend_window_days(horizon_days)
    bounds = trend_windows(anchor, window)
    recent_start, prior_start, prior_end = bounds["recent_start"], bounds["prior_start"], bounds["prior_end"]

    in_recent, in_prior, articles_recent, articles_prior = [], [], 0, 0
    sentiment_recent: Counter = Counter()
    sentiment_prior: Counter = Counter()
    for group in groups:
        dates = _group_dates(group)
        recent = any(recent_start <= d <= anchor for d in dates)
        prior = any(prior_start <= d <= prior_end for d in dates)
        in_recent.append(recent)
        in_prior.append(prior)
        articles_recent += sum(1 for d in dates if recent_start <= d <= anchor)
        articles_prior += sum(1 for d in dates if prior_start <= d <= prior_end)
        sentiment = str(group["rep"].get("sentiment") or "neutral").lower()
        if recent:
            sentiment_recent[sentiment] += 1
        if prior:
            sentiment_prior[sentiment] += 1

    weeks = min(MAX_WEEKLY_BUCKETS, max(MIN_WEEKLY_BUCKETS, math.ceil(2 * window / 7)))
    weekly = []
    for offset in range(weeks - 1, -1, -1):
        end = anchor - timedelta(days=7 * offset)
        start = end - timedelta(days=6)
        weekly.append({
            "week_start": start.isoformat(),
            "groups": sum(1 for g in groups if any(start <= d <= end for d in _group_dates(g))),
        })

    recent_total, prior_total = sum(in_recent), sum(in_prior)
    supplied_certainty = Counter(
        context.get("certainty", {}).get(int(g["rep"]["id"])) or "unassessed"
        for g in groups if int(g["rep"]["id"]) in supplied_ids
    )
    return {
        "window_days": window,
        "recent": {"start": recent_start.isoformat(), "end": anchor.isoformat()},
        "prior": {"start": prior_start.isoformat(), "end": prior_end.isoformat()},
        "volume": {
            "recent_groups": recent_total, "prior_groups": prior_total,
            "recent_articles": articles_recent, "prior_articles": articles_prior,
            "trend": _trend(recent_total, prior_total),
            "undated_groups": sum(1 for g in groups if not _group_dates(g)),
        },
        "weekly": weekly,
        "sentiment": {"recent": dict(sentiment_recent), "prior": dict(sentiment_prior)},
        "themes": _dimension(groups, lambda g: _member_entries(g, context, "themes"), in_recent, in_prior, supplied_ids),
        "actors": _dimension(groups, _actor_entries, in_recent, in_prior, supplied_ids),
        "places": _dimension(groups, lambda g: _member_entries(g, context, "places"), in_recent, in_prior, supplied_ids),
        "supplied_certainty": dict(supplied_certainty) if context.get("certainty") else {},
    }
