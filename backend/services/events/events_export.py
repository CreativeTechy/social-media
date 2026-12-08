"""The Events page's PDF export (dashboard/src/components/EventsPage.jsx).

What the page shows, in the reader's language: the event articles its
filters list (event type - or every classified event -, a `date` range over
the day the event happened, a search, and optionally one place picked on the
map), latest event first, each with its event type, what happened, where (the
event sites it was placed at) and its event day;
plus the map of those event sites. Rows come from
evidence_links.matching_rows() and the map from map_data.get_project_map(),
exactly the two calls the page makes, so the PDF and the page agree.

Article titles, the "what happened" text and place names the gazetteer only
has in one script are written however the source wrote them; they are put
into `locale` through incidents/translation.translate_texts() - the same
per-project cache the dashboard's useTranslatedLabels fills, so the PDF
shows the wording the page showed. Bounded like the incidents export: a text
past the budget keeps its wording, and the PDF says how many did.
"""

from __future__ import annotations

import json
import logging

from services.events import event_order
from services.geo import map_data
from services.incidents import translation
from services.intelligence import evidence_links
from services.intelligence.intelligence import event_type_of

logger = logging.getLogger(__name__)

# Articles listed in one PDF, newest first; the header says when more matched.
EXPORT_MAX_ARTICLES = 1000
# The mention role the page maps (where the event happened).
ROLES = "event_site"
# The page's open custom-range bounds (dashboard/src/lib/events.js).
OPEN_START = "0001-01-01"
OPEN_END = "9999-12-31"


def date_bounds(date_bucket: str | None) -> tuple[str | None, str | None]:
    """(from, to) of a `date` bucket for display, None for an open end."""
    span = evidence_links.parse_day_range(date_bucket) if date_bucket else None
    if not span:
        return None, None
    start, end = span
    return (None if start == OPEN_START else start), (None if end == OPEN_END else end)


def event_type_counts(project_id: int, date: str | None = None) -> list[dict]:
    """[{type, total}]: the event types the project's articles actually
    report (whose event day falls in the `date` range, when given -
    evidence_links.article_event_day()), busiest first - the
    Events page's event type dropdown. Counted over the same rows the page
    lists with `event_type=<type>`, so each count is that list's total."""
    filters = {"event_type": evidence_links.EVENT_TYPE_ANY}
    if date:
        filters["event_date"] = date
    totals: dict[str, int] = {}
    for row in evidence_links.matching_rows(project_id, filters=filters):
        kind = event_type_of(row)
        if kind:
            totals[kind] = totals.get(kind, 0) + 1
    return [{"type": kind, "total": total} for kind, total in sorted(totals.items(), key=lambda item: (-item[1], item[0]))]


def _event(row: dict) -> dict:
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return {}
    event = insight.get("event") if isinstance(insight, dict) else None
    return event if isinstance(event, dict) else {}


def collect_events(project_id: int, filters: dict, locale: str) -> dict:
    """{"articles", "total", "map", "place_label"} for the export.
    `filters`: event_type (a key, or "any"), date (the range, matched
    against each article's event day), search (the list's search box,
    event_order.event_search_ids(), with search_event_types), place."""
    row_filters = {"event_type": filters.get("event_type") or evidence_links.EVENT_TYPE_ANY}
    if filters.get("date"):
        row_filters["event_date"] = filters["date"]
    map_filters = dict(row_filters)
    if filters.get("place"):
        row_filters.update(place=filters["place"], place_roles=ROLES)

    rows = evidence_links.matching_rows(project_id, filters=row_filters)
    found = event_order.event_search_ids(
        project_id, rows, filters.get("search"), locale=locale, event_types=filters.get("search_event_types") or (),
    )
    if found is not None:
        rows = [row for row in rows if row.get("id") is not None and int(row["id"]) in found]
    # Latest event first, like the page's list (sort=event_date.desc).
    by_id = {int(row["id"]): row for row in rows if row.get("id") is not None}
    order = event_order.order_by_event_day(
        by_id, {article_id: evidence_links.article_event_day(row) for article_id, row in by_id.items()},
    )
    rows = [by_id[article_id] for article_id in order]

    # The map is the page's map: every event site in scope, not narrowed to
    # the picked place. A failure only leaves the map out.
    try:
        project_map = map_data.get_project_map(
            project_id, filters=map_filters, roles=ROLES, locale=locale, article_limit=None,
        )
    except Exception:
        logger.warning("Loading the events map for project %s's PDF failed; leaving it out.", project_id, exc_info=True)
        project_map = None

    places_of: dict[int, list[str]] = {}
    place_label = None
    for point in (project_map or {}).get("points") or []:
        label = point.get("label") or point.get("name")
        if filters.get("place") and point.get("place_key") == filters["place"]:
            place_label = label
        for article in point.get("top_articles") or []:
            try:
                article_id = int(article.get("id"))
            except (TypeError, ValueError):
                continue
            places = places_of.setdefault(article_id, [])
            if label and label not in places:
                places.append(label)

    articles = []
    for row in rows[:EXPORT_MAX_ARTICLES]:
        article_id = int(row["id"])
        event = _event(row)
        articles.append({
            "id": article_id,
            "title": str(row.get("title") or "").strip(),
            "what": str(event.get("what") or "").strip(),
            "event_type": event_type_of(row),
            "day": evidence_links.article_event_day(row),
            "sentiment": row.get("sentiment"),
            "places": places_of.get(article_id, []),
        })
    return {"articles": articles, "total": len(rows), "map": project_map, "place_label": place_label}


def localize_events(project_id: int, export: dict, locale: str, progress=None) -> dict:
    """Rewrites, in place, `export`'s displayed source texts into `locale`:
    each article's `title`, `what` and `places`, and `place_label`. Titles
    and place names go first, "what happened" after. Returns
    {"translated": n, "untranslated": n} over the texts that needed it."""
    articles = export.get("articles") or []
    first = [article["title"] for article in articles]
    first += [place for article in articles for place in article["places"]]
    if export.get("place_label"):
        first.append(export["place_label"])
    then = [article["what"] for article in articles]

    translations, foreign = translation.translate_texts(project_id, first, then, locale, progress=progress)
    if not foreign:
        return {"translated": 0, "untranslated": 0}

    def shown(text):
        key = str(text or "").strip()
        return translations.get(key, text) if key else text

    for article in articles:
        article["title"] = shown(article["title"])
        article["what"] = shown(article["what"])
        article["places"] = [shown(place) for place in article["places"]]
    if export.get("place_label"):
        export["place_label"] = shown(export["place_label"])
    untranslated = translation.count_untranslated(translations, foreign)
    return {"translated": len(foreign) - untranslated, "untranslated": untranslated}
