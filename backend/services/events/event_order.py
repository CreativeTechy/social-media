"""The Events page's list order and search (dashboard/src/components/EventsPage.jsx).

The page lists event articles by the day the event happened
(evidence_links.article_event_day() - the event date, else the publish day),
which no SQL column holds, so `GET /api/articles?sort=event_date.desc`
orders the evidence match's ids here and pages them itself. The PDF export
(events_export.collect_events) uses the same helpers, so the page and its
PDF list the same articles in the same order.

The search (event_search_ids()) looks through everything the page shows or
the analysis says about an event, not only the article's text: the article
fields the Articles page searches, every value structured extraction stored
(what happened, its date, actors, claims, figures, stance, wording...), each
actor's canonical English/Arabic name, every place the article mentions -
as written and as the gazetteer names it (English, Arabic, and the city /
governorate / country it sits in) -, the title and "what happened" as the
page shows them translated, and event types by their label in the
interface language (which only the dashboard knows, so it sends the
matching keys). The Articles page's meaning match is added on top.
"""

from __future__ import annotations

import json
import logging

from analysis.location_extraction import ROLES as LOCATION_ROLES
from services.articles.articles_search import _keyword_terms, fold_search_text, search_results
from services.intelligence.intelligence import event_type_of

logger = logging.getLogger(__name__)

EVENT_DATE_SORT_FIELD = "event_date"
# The article columns searched, as the Articles page's search does.
_ROW_FIELDS = ("title", "summary", "text", "source", "source_url", "url", "author", "article_category", "category")


def order_by_event_day(article_ids, event_days: dict, *, descending: bool = True) -> list[int]:
    """`article_ids` by event day (ties: newest id first when descending),
    articles with no day at all last in either direction."""
    ids = [int(article_id) for article_id in article_ids]
    dated = [article_id for article_id in ids if event_days.get(article_id)]
    undated = [article_id for article_id in ids if not event_days.get(article_id)]
    dated.sort(key=lambda article_id: (event_days[article_id], article_id), reverse=descending)
    undated.sort(reverse=True)
    return dated + undated


def matching_search_ids(project_id: int, article_ids, search: str | None, search_in: str | None = "all") -> set[int] | None:
    """The ids among `article_ids` the Articles page's search matches - the
    same keyword (Arabic-folded) and meaning match - or None when there is
    nothing to search for. No closest-anyway fallback: a search here narrows
    the list, so nothing matched is an empty list."""
    if not (search or "").strip():
        return None
    ids = [int(article_id) for article_id in article_ids]
    if not ids:
        return set()
    rows, _total = search_results(
        search=search, project_id=project_id, article_ids=ids, search_in=search_in or "all",
        closest_fallback=False,
    )
    return {int(row["id"]) for row in rows if row.get("id") is not None}


def _insight(row: dict) -> dict:
    insight = row.get("insight_json")
    if isinstance(insight, str):
        try:
            insight = json.loads(insight)
        except ValueError:
            return {}
    return insight if isinstance(insight, dict) else {}


def _strings(value, out: list[str]) -> None:
    """Every string anywhere inside a stored analysis value."""
    if isinstance(value, str):
        if value.strip():
            out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _strings(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _strings(item, out)


def _actor_names(insight: dict, resolver) -> list[str]:
    names = []
    for item in insight.get("actors") or []:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        resolution = resolver.resolve(str(item["name"]).strip())
        if resolution is not None:
            names += [value for value in (resolution.label, resolution.name_en, resolution.name_ar) if value]
    return names


def _place_names(article_ids: list[int]) -> dict[int, list[str]]:
    """{article_id: names} for every place the article mentions (any role):
    as written, and as the gazetteer names the place and everything above
    it. A failed lookup only leaves places out of the search."""
    from services.geo import gazetteer, map_data

    try:
        mentions = map_data._mention_rows(article_ids, LOCATION_ROLES)
        places = {place.place_key: place for place in gazetteer.active_places_with_ancestors(
            {mention.get("place_key") for mention in mentions if mention.get("place_key")},
        )}
    except Exception:
        logger.warning("Reading place names for the events search failed; searching without them.", exc_info=True)
        return {}
    names: dict[int, list[str]] = {}
    for mention in mentions:
        found = names.setdefault(int(mention["article_id"]), [])
        found += [str(mention.get(key) or "") for key in ("mention_text", "parent_hint", "country_hint")]
        place, seen = places.get(mention.get("place_key")), set()
        while place is not None and place.place_key not in seen:
            seen.add(place.place_key)
            found += [value for value in (place.name, place.name_en, place.name_ar) if value]
            place = places.get(place.parent_key) if place.parent_key else None
    return names


def _translations(project_id: int, rows: list[dict], locale: str | None) -> dict[str, str]:
    """The title / "what happened" as the page shows them in `locale` (the
    translation cache useTranslatedLabels and the PDF fill)."""
    from services.i18n import label_translation

    texts = set()
    for row in rows:
        event = _insight(row).get("event")
        what = event.get("what") if isinstance(event, dict) else None
        texts.update({str(row.get("title") or "").strip(), str(what or "").strip()})
    texts.discard("")
    if not locale or not texts:
        return {}
    try:
        return label_translation._load_cached(int(project_id), locale, sorted(texts))
    except Exception:
        logger.warning("Reading cached translations for the events search failed; searching without them.", exc_info=True)
        return {}


def event_search_ids(project_id: int, rows: list[dict], search: str | None, *, locale: str | None = None,
                     event_types=(), semantic: bool = True) -> set[int] | None:
    """The ids among `rows` (evidence_links.matching_rows() rows) the Events
    page's search matches - see the module docstring for what it looks
    through - or None when there is nothing to search for. Every query word
    has to appear (Arabic-folded, like the Articles page), or the whole
    phrase; `event_types` are the event type keys whose label in the
    interface language matched (the dashboard's), counted as matches."""
    if not (search or "").strip():
        return None
    phrase, words = _keyword_terms(search)
    by_id = {int(row["id"]): row for row in rows if row.get("id") is not None}
    if not by_id:
        return set()
    wanted_types = {str(key).strip().lower() for key in event_types or () if str(key).strip()}
    found = {article_id for article_id, row in by_id.items() if wanted_types and event_type_of(row) in wanted_types}
    if phrase:
        from services.actors.resolver import shared_resolver

        resolver = shared_resolver()
        places = _place_names(list(by_id))
        translated = _translations(project_id, list(by_id.values()), locale)
        for article_id, row in by_id.items():
            if article_id in found:
                continue
            insight = _insight(row)
            parts = [str(row.get(name) or "") for name in _ROW_FIELDS]
            _strings(insight, parts)
            parts += _actor_names(insight, resolver)
            parts += places.get(article_id, [])
            event = insight.get("event") if isinstance(insight.get("event"), dict) else {}
            for text in (row.get("title"), event.get("what")):
                if str(text or "").strip() in translated:
                    parts.append(translated[str(text).strip()])
            blob = fold_search_text(" ".join(part for part in parts if part))
            if phrase in blob or (words and all(word in blob for word in words)):
                found.add(article_id)
    if semantic:
        # The Articles page's meaning match, over what the words missed.
        rest = [article_id for article_id in by_id if article_id not in found]
        if rest:
            try:
                found |= matching_search_ids(project_id, rest, search) or set()
            except Exception:
                logger.warning("The events search's meaning match failed; keeping the word matches.", exc_info=True)
    return found
