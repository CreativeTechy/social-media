"""The news map: where a project's articles say things happened, as points
the dashboard can draw.

Scope and filters are the dashboard's own (period or run_id, plus any chart
bucket), resolved through evidence_links.matching_rows() - the same rows and
bucketing the dashboard counts - and a point's article_count is exactly what
evidence_links' `place` bucket lists on the Articles page when it is clicked.

One point per resolved place. Mentions that only reached a place through
parent_fallback (a neighborhood the gazetteer doesn't know, placed at its
city) are counted on the city's point but flagged, so the map can show the
point as approximate when that is all it has, and the names they wrote are
kept (`approximate_names`) so the map can say what the approximation stands
for ("placed at Sanaa: 3 articles name Shumaila"). `precision="exact"` leaves
those fallback mentions out altogether, here and in the `place` evidence
bucket (`place_precision=exact`), so a point's count and its "View all" list
stay the same population. Mentions that resolved to no place are returned as
`unplaced` for the correction list (services/geo/place_corrections.py).
"""
from __future__ import annotations

from collections import Counter, defaultdict

import db
from analysis.location_extraction import ROLES
from services.geo import article_locations
from services.geo import gazetteer, names
from services.geo.geocoder import Geocoder, country_code
from services.incidents import incidents as project_incidents
from services.intelligence import evidence_links
from services.intelligence.intelligence import sentiment_bucket

DEFAULT_ROLES = ("event_site",)
APPROXIMATE_METHODS = frozenset({"parent_fallback"})
# Methods that mean "deliberately not a place", which must not show up in
# the unplaced list asking to be fixed.
_NOT_A_PLACE_METHODS = frozenset({"override_not_a_place"})

_TOP_ARTICLES = 3
# Incidents listed per point (services/incidents), busiest here first.
_MAX_POINT_INCIDENTS = 5
_MAX_UNPLACED = 50
# Articles shown per unplaced mention, newest first - enough to judge from
# context whether it is a place and where.
_UNPLACED_SAMPLE_ARTICLES = 3
# Fallback names listed per point, busiest first.
_MAX_APPROXIMATE_NAMES = 10
# The dashboard's own sentiment buckets (intelligence.get_project_intelligence):
# a value outside them is counted in none, there as here.
_SENTIMENTS = ("positive", "negative", "neutral", "mixed")


def parse_roles(raw) -> tuple[str, ...]:
    """"event_site,mentioned" -> ("event_site", "mentioned"); "all" -> every
    role; blank -> DEFAULT_ROLES. Unknown roles are dropped, and a value
    with nothing valid left falls back to DEFAULT_ROLES."""
    text = str(raw or "").strip().lower()
    if text == "all":
        return ROLES
    roles = tuple(role for role in ROLES if role in {part.strip() for part in text.split(",")})
    return roles or DEFAULT_ROLES


def parse_precision(raw) -> str:
    """"exact" -> only mentions resolved to the place itself; anything else
    -> "all" (approximate fallbacks included, the default)."""
    return "exact" if str(raw or "").strip().lower() == "exact" else "all"


def _precision_clause(precision: str) -> tuple[str, tuple]:
    if parse_precision(precision) != "exact":
        return "", ()
    return " and coalesce(r.match_method, '') <> all(%s)", (sorted(APPROXIMATE_METHODS),)


def _mention_rows(article_ids: list[int], roles: tuple[str, ...]) -> list[dict]:
    if not article_ids:
        return []
    return db.fetch_all(
        """
        select m.article_id, m.mention_text, m.parent_hint, m.country_hint, m.role, m.snippet,
               r.place_key, r.match_method, r.confidence
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        left join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and m.role = any(%s)
        order by m.article_id, m.id
        """,
        (list(article_ids), list(roles)),
    ) or []


def article_ids_at_place(article_ids: list[int], place_key: str, roles: tuple[str, ...],
                         precision: str = "all") -> set[int]:
    """Which of `article_ids` have a mention in `roles` resolved to
    `place_key` - evidence_links' `place` bucket. Mentions of an article
    whose locations were invalidated (its text changed) don't count, and
    with `precision="exact"` neither do parent fallbacks."""
    if not article_ids or not place_key:
        return set()
    clause, extra = _precision_clause(precision)
    rows = db.fetch_all(
        f"""
        select distinct m.article_id
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and m.role = any(%s) and r.place_key = %s{clause}
        """,
        (list(article_ids), list(roles), place_key, *extra),
    ) or []
    return {int(row["article_id"]) for row in rows}


def _resolved_places(article_ids: list[int], roles: tuple[str, ...], precision: str = "all") -> list[dict]:
    if not article_ids:
        return []
    clause, extra = _precision_clause(precision)
    return db.fetch_all(
        f"""
        select distinct m.article_id, r.place_key
        from article_location_mentions m
        join articles a on a.id = m.article_id and a.locations_extracted_at is not null
        join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and m.role = any(%s) and r.place_key is not null{clause}
        """,
        (list(article_ids), list(roles), *extra),
    ) or []


def article_ids_within_place(article_ids: list[int], place_key: str, roles: tuple[str, ...],
                             precision: str = "all") -> set[int]:
    """Which of `article_ids` have a mention in `roles` resolved to
    `place_key` or to any place under it (a neighborhood of a picked city, a
    city of a picked governorate) - the Articles page's place filter, where
    the reader picks an area rather than a map point."""
    if not article_ids or not place_key:
        return set()
    rows = _resolved_places(article_ids, roles, precision)
    places = {place.place_key: place for place in gazetteer.active_places_with_ancestors({row["place_key"] for row in rows})}
    inside: dict[str, bool] = {}

    def is_inside(key: str) -> bool:
        if key not in inside:
            current, seen = key, set()
            found = False
            while current and current not in seen:
                if current == place_key:
                    found = True
                    break
                seen.add(current)
                place = places.get(current)
                current = place.parent_key if place else None
            inside[key] = found
        return inside[key]

    return {int(row["article_id"]) for row in rows if is_inside(str(row["place_key"]))}


def article_ids_located(article_ids: list[int], roles: tuple[str, ...] = ("event_site",)) -> set[int]:
    """Which of `article_ids` have at least one mention in `roles` resolved
    to a gazetteer place - i.e. show up on the news map."""
    return {int(row["article_id"]) for row in _resolved_places(article_ids, roles)}


def _sentiment(row: dict) -> str | None:
    # intelligence.sentiment_bucket(): a market report counts under no
    # sentiment, as on the dashboard and in the `sentiment` evidence bucket.
    value = sentiment_bucket(row)
    return value if value in _SENTIMENTS else None


def _own_sentiment(row: dict) -> str | None:
    value = str(row.get("sentiment") or "").strip().lower()
    return value if value in _SENTIMENTS else None


# A place at one of these levels is listed under the city it is in, the way
# display_label() names it ("Hadda, Sanaa").
_INSIDE_A_CITY = frozenset({"neighborhood", "landmark"})


def _city_of(geocoder, place, locale: str) -> tuple[str | None, str | None]:
    """(place_key, label) of the city a point is grouped under in the map's
    places list: the place itself when it is a city, its nearest city
    ancestor when it is a neighborhood/landmark, else (None, None)."""
    if place.level == "city":
        return place.place_key, place.label(locale)
    if place.level in _INSIDE_A_CITY:
        for ancestor in geocoder.ancestors(place):
            if ancestor.level == "city":
                return ancestor.place_key, ancestor.label(locale)
    return None, None


def _event_type(row: dict) -> str | None:
    from services.intelligence.intelligence import event_type_of

    return event_type_of(row)


def dominant_event_type(counts) -> str | None:
    """The event type most of a point's articles report - what its map icon
    shows. Ties go to the alphabetically first key (the dashboard's
    mapTimeline.js breaks them the same way); None when none reports one."""
    ranked = sorted(((count, key) for key, count in (counts or {}).items() if count > 0), key=lambda item: (-item[0], item[1]))
    return ranked[0][1] if ranked else None


def _article_date(row: dict):
    from services.intelligence.intelligence import article_date

    return article_date(row)


def _point_incidents(article_ids, incident_of: dict[int, dict]) -> list[dict]:
    """The incidents this point's articles are part of: each with how many
    of them are at this point (`articles_here`) beside its full size."""
    here: dict[str, int] = Counter()
    summaries: dict[str, dict] = {}
    for article_id in article_ids:
        incident = incident_of.get(article_id)
        if incident:
            here[incident["incident_key"]] += 1
            summaries[incident["incident_key"]] = incident
    ordered = sorted(here, key=lambda key: (-here[key], -summaries[key]["article_count"], key))
    return [
        {
            "incident_key": key,
            "title": summaries[key]["title"],
            "article_count": summaries[key]["article_count"],
            "independent_sources": summaries[key]["independent_sources"],
            "certainty": summaries[key]["certainty"]["level"],
            "has_conflicts": summaries[key]["has_conflicts"],
            "event_date_start": summaries[key]["event_date_start"],
            "articles_here": here[key],
        }
        for key in ordered[:_MAX_POINT_INCIDENTS]
    ]


def build_map(rows: list[dict], mentions: list[dict], geocoder, *, locale: str = "en",
              article_limit: int | None = _TOP_ARTICLES, incident_of: dict[int, dict] | None = None) -> dict:
    """Pure aggregation, given the scoped article rows and their mentions.
    `article_limit` caps each point's `top_articles` (newest first); None
    lists every article, which the PDF export's per-country tables need.
    `incident_of` (article id -> incident summary) adds each point's
    `incidents`."""
    by_id = {int(row["id"]): row for row in rows if row.get("id") is not None}
    article_days = {article_id: evidence_links.article_day(row) for article_id, row in by_id.items()}
    article_event_types = {article_id: _event_type(row) for article_id, row in by_id.items()}
    points: dict[str, dict] = {}
    point_articles: dict[str, dict[int, dict]] = defaultdict(dict)
    unplaced: dict[tuple[str, str, str], dict] = {}

    for mention in mentions:
        article_id = int(mention["article_id"])
        article = by_id.get(article_id)
        if article is None:
            continue
        place = geocoder.place(mention.get("place_key"))
        if place is None:
            method = mention.get("match_method") or "unresolved"
            if method in _NOT_A_PLACE_METHODS:
                continue
            # The country hint is part of the key because it is part of the
            # override a correction writes (place_corrections.override_key):
            # one row, one override, covering exactly the articles listed.
            raw_country = str(mention.get("country_hint") or "").strip()
            key = (str(mention.get("mention_text") or "").strip(), str(mention.get("parent_hint") or "").strip(),
                   country_code(raw_country) or raw_country.casefold())
            entry = unplaced.setdefault(key, {
                "mention": key[0], "parent_hint": key[1] or None,
                "country_hint": mention.get("country_hint"), "method": method, "article_ids": set(),
                "role": mention.get("role"), "snippet": None,
            })
            entry["article_ids"].add(article_id)
            # The sentence the article named it in: the first one any
            # article gave.
            if not entry["snippet"] and mention.get("snippet"):
                entry["snippet"] = mention.get("snippet")
            continue

        point = points.get(place.place_key)
        if point is None:
            city_key, city_label = _city_of(geocoder, place, locale)
            point = points[place.place_key] = {
                "place_key": place.place_key,
                "label": geocoder.display_label(place, locale),
                "name": place.label(locale),
                "level": place.level,
                "country_code": place.country_code,
                "city_key": city_key,
                "city_label": city_label,
                "lat": place.lat,
                "lon": place.lon,
                "mention_count": 0,
                "confidence": 0.0,
            }
        point["mention_count"] += 1
        point["confidence"] = max(point["confidence"], float(mention.get("confidence") or 0))
        approximate = mention.get("match_method") in APPROXIMATE_METHODS
        # The name the article actually wrote, which the gazetteer doesn't
        # know - what "approximate" stands for at this point.
        fallback_name = str(mention.get("mention_text") or "").strip() if approximate else ""
        seen = point_articles[place.place_key].get(article_id)
        if seen is None:
            point_articles[place.place_key][article_id] = {
                "approximate": approximate, "snippet": mention.get("snippet"), "role": mention.get("role"),
                "fallback_names": [fallback_name] if fallback_name else [],
            }
        else:
            # One precise mention is enough for the article to count as
            # precisely placed here.
            seen["approximate"] = seen["approximate"] and approximate
            if fallback_name and fallback_name not in seen["fallback_names"]:
                seen["fallback_names"].append(fallback_name)
            if not seen.get("snippet") and mention.get("snippet"):
                seen["snippet"] = mention.get("snippet")

    result_points = []
    for place_key, point in points.items():
        articles = point_articles[place_key]
        sentiments = Counter(value for value in (_sentiment(by_id[article_id]) for article_id in articles) if value)
        approximate_count = sum(1 for info in articles.values() if info["approximate"])
        event_types = Counter(value for value in (article_event_types[article_id] for article_id in articles) if value)
        ordered = sorted(
            articles,
            key=lambda article_id: (_article_date(by_id[article_id]) is not None,
                                    _article_date(by_id[article_id]) or 0),
            reverse=True,
        )
        # The timeline's raw material: this point's articles per calendar
        # day (the `date` bucket's own day), so the dashboard can scrub and
        # play the map back without a request per frame. An article sits on
        # exactly one day, so any window's count is the sum of its days.
        daily: dict[str, dict] = {}
        approximate_names = _NameCounter()
        for article_id, info in articles.items():
            names_here = approximate_names.add(_fallback_names(info))
            day = article_days.get(article_id)
            if day is None:
                continue
            entry = daily.setdefault(day, {"count": 0, "approximate": 0, "sentiment": dict.fromkeys(_SENTIMENTS, 0)})
            entry["count"] += 1
            entry["approximate"] += 1 if info["approximate"] else 0
            if names_here:
                day_names = entry.setdefault("approximate_names", {})
                for name in names_here:
                    day_names[name] = day_names.get(name, 0) + 1
            sentiment = _sentiment(by_id[article_id])
            if sentiment:
                entry["sentiment"][sentiment] += 1
            event_type = article_event_types.get(article_id)
            if event_type:
                day_types = entry.setdefault("event_types", {})
                day_types[event_type] = day_types.get(event_type, 0) + 1
        result_points.append({
            **point,
            "daily": dict(sorted(daily.items())),
            "confidence": round(point["confidence"], 3),
            "article_count": len(articles),
            "approximate_count": approximate_count,
            # Every article here only reached this place by falling back
            # from a neighborhood the gazetteer doesn't know.
            "approximate": approximate_count == len(articles),
            # The unknown places those approximate articles named, with how
            # many articles named each: [{name, article_count}].
            "approximate_names": approximate_names.top(_MAX_APPROXIMATE_NAMES),
            "sentiment": {name: sentiments.get(name, 0) for name in _SENTIMENTS},
            # Ties go to the earlier bucket in _SENTIMENTS; None when no
            # article here has a counted sentiment.
            "dominant_sentiment": max(_SENTIMENTS, key=lambda name: (sentiments.get(name, 0), -_SENTIMENTS.index(name)))
            if sentiments else None,
            # Articles here per reported event type (structured extraction's
            # event.type), and the busiest one - the point's map icon.
            "event_types": dict(sorted(event_types.items(), key=lambda item: (-item[1], item[0]))),
            "dominant_event_type": dominant_event_type(event_types),
            "top_articles": [
                {
                    "id": article_id,
                    "title": by_id[article_id].get("title"),
                    "published": by_id[article_id].get("published"),
                    "day": article_days.get(article_id),
                    # The article's own label - only the counts leave market reports out.
                    "sentiment": _own_sentiment(by_id[article_id]),
                    "snippet": articles[article_id].get("snippet"),
                    "role": articles[article_id].get("role"),
                    "event_type": article_event_types.get(article_id),
                }
                for article_id in (ordered if article_limit is None else ordered[:article_limit])
            ],
            "incidents": _point_incidents(ordered, incident_of or {}),
        })
    result_points.sort(key=lambda point: (-point["article_count"], point["label"]))

    def newest_first(article_ids):
        return sorted(
            article_ids,
            key=lambda article_id: (_article_date(by_id[article_id]) is not None,
                                    _article_date(by_id[article_id]) or 0, article_id),
            reverse=True,
        )

    unplaced_ranked = sorted(unplaced.values(), key=lambda entry: (-len(entry["article_ids"]), entry["mention"]))
    unplaced_list = [
        {
            **{key: value for key, value in entry.items() if key != "article_ids"},
            "article_count": len(entry["article_ids"]),
            "articles": [
                {"id": article_id, "title": by_id[article_id].get("title"), "published": by_id[article_id].get("published")}
                for article_id in newest_first(entry["article_ids"])[:_UNPLACED_SAMPLE_ARTICLES]
            ],
        }
        for entry in unplaced_ranked[:_MAX_UNPLACED]
    ]

    articles_with_points = {article_id for articles in point_articles.values() for article_id in articles}
    day_counts = Counter(article_days[article_id] for article_id in articles_with_points if article_days.get(article_id))
    return {
        # Placed articles per day across the whole map (the slider's
        # histogram), and how many placed articles have no date at all and
        # so never appear on it.
        "timeline": {
            "start": min(day_counts) if day_counts else None,
            "end": max(day_counts) if day_counts else None,
            "days": dict(sorted(day_counts.items())),
            "undated": sum(1 for article_id in articles_with_points if not article_days.get(article_id)),
        },
        "points": result_points,
        "unplaced": unplaced_list,
        "summary": {
            "articles_in_scope": len(by_id),
            "articles_located": sum(1 for row in by_id.values() if row.get("locations_extracted_at")),
            "articles_with_points": len(articles_with_points),
            "points": len(result_points),
            "mentions_placed": sum(point["mention_count"] for point in result_points),
            "mentions_unplaced": sum(entry["article_count"] for entry in unplaced_list),
            # Before the list's cap, so the dashboard can say it shows only
            # the busiest _MAX_UNPLACED.
            "unplaced_total": len(unplaced_ranked),
        },
    }


def _fallback_names(info: dict) -> list[str]:
    """The fallback names an article counts toward at its point - none once
    a precise mention placed it there anyway."""
    return (info.get("fallback_names") or []) if info.get("approximate") else []


class _NameCounter:
    """Articles per written name, spellings that fold to the same
    names.name_key() counted together under the first one seen."""

    def __init__(self):
        self._counts: Counter = Counter()
        self._shown: dict[str, str] = {}

    def add(self, written: list[str]) -> list[str]:
        """Counts one article's names; returns them as shown (deduplicated),
        so the per-day counts use the same spelling as the total."""
        shown = []
        for name in written:
            key = names.name_key(name) or name.casefold()
            label = self._shown.setdefault(key, name)
            if label not in shown:
                shown.append(label)
                self._counts[key] += 1
        return shown

    def top(self, limit: int) -> list[dict]:
        ordered = sorted(self._counts, key=lambda key: (-self._counts[key], self._shown[key]))
        return [{"name": self._shown[key], "article_count": self._counts[key]} for key in ordered[:limit]]


def _located_at(article_ids: list[int]) -> dict[int, object]:
    if not article_ids:
        return {}
    rows = db.fetch_all(
        "select id, locations_extracted_at from articles where id = any(%s)",
        (list(article_ids),),
    ) or []
    return {int(row["id"]): row.get("locations_extracted_at") for row in rows}


def get_project_map(project_id: int, *, period: str | None = None, run_id: str | None = None,
                    filters: dict | None = None, roles=None, locale: str = "en",
                    article_limit: int | None = _TOP_ARTICLES, precision: str = "all") -> dict:
    roles = parse_roles(roles) if not isinstance(roles, tuple) else roles
    precision = parse_precision(precision)
    ready = article_locations.is_ready()
    rows = evidence_links.matching_rows(project_id, period=period, run_id=run_id, filters=filters)
    article_ids = [int(row["id"]) for row in rows if row.get("id") is not None]
    # locations_extracted_at lives on the article, not in a run's snapshot -
    # read it separately so the "not located yet" count is right in run
    # scope too.
    located = _located_at(article_ids)
    rows = [{**row, "locations_extracted_at": located.get(int(row["id"]))} for row in rows if row.get("id") is not None]
    mentions = _mention_rows(article_ids, roles) if ready else []
    if precision == "exact":
        mentions = [mention for mention in mentions if mention.get("match_method") not in APPROXIMATE_METHODS]
    incident_of = project_incidents.incidents_for_articles(project_id, article_ids) if mentions else {}
    result = build_map(rows, mentions, _places_geocoder(mentions) if ready else _EmptyGeocoder(), locale=locale,
                       article_limit=article_limit, incident_of=incident_of)
    result["roles"] = list(roles)
    result["precision"] = precision
    result["gazetteer_ready"] = ready
    return result


def _places_geocoder(mentions: list[dict]) -> Geocoder:
    """A Geocoder over just the places these mentions resolved to and their
    ancestors - all build_map() needs (place() and display_label()). The
    mentions are already resolved, so nothing here matches names: building
    shared_geocoder() instead would index the whole gazetteer, seconds on a
    cold process, to draw a handful of points."""
    return Geocoder(gazetteer.active_places_with_ancestors({mention.get("place_key") for mention in mentions}))


class _EmptyGeocoder:
    def place(self, place_key):
        return None
