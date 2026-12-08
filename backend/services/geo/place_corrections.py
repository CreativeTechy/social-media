"""One-click corrections from the news map's "Not on the map" list.

An unplaced mention (map_data.build_map()'s `unplaced`) is either a real
place the gazetteer couldn't settle on - the operator clicks the map where
it is and picks one of the gazetteer places nearest the click - or not a
place at all. Both become a row in geo_place_overrides (migrations/0056),
the table the geocoder already consults first (Geocoder._override()), keyed
the same way it looks rows up: the mention's normalized name, its
normalized parent hint and its country hint. place_key null = "not a place".

Overrides are global, like the table itself: one fix applies to every
article, in every project, that wrote the name the same way. So after a
write, the stored mentions of every article naming it are re-resolved right
away (article_locations.reresolve(), no model call) rather than waiting for
someone's next re-resolve pass.
"""
from __future__ import annotations

import logging
import math

import db
from services.geo import article_locations, custom_places, gazetteer, names
from services.geo.geocoder import Geocoder, clear_shared_geocoder, country_code

logger = logging.getLogger(__name__)

NEARBY_LIMIT = 8
# How far around a click to look, widened once when nothing is that close
# (a click in open desert, or on the outline basemap at country zoom).
_NEARBY_RADII_KM = (30.0, 120.0)
# Candidates read per radius before ranking - the closest by a flat-earth
# distance, which is plenty to pick NEARBY_LIMIT from by the real one.
_NEARBY_CANDIDATES = 60
_KM_PER_DEGREE = 111.32


class CorrectionError(ValueError):
    pass


class CorrectionConflict(CorrectionError):
    """The correction changed (someone replaced it) since it was made, so
    undoing it would throw away their decision."""


# What a stored resolution records when an override decided it.
_OVERRIDE_METHODS = ("override", "override_not_a_place")


def override_key(mention, parent_hint=None, country_hint=None) -> tuple[str, str, str]:
    """(country_code, normalized_mention, normalized_parent) - exactly the
    key Geocoder._override() looks up first for this mention."""
    return (country_code(country_hint) or "", names.name_key(mention), names.name_key(parent_hint))


def rank_nearby(places: list[gazetteer.Place], lat: float, lon: float, *, mention=None,
                limit: int = NEARBY_LIMIT) -> list[tuple[gazetteer.Place, float, bool]]:
    """(place, distance_km, same_name) nearest first - except that places
    whose name matches the mention come before the rest, since a click
    near "Shumaila" most likely means the Shumaila right there."""
    mention_key = names.name_key(mention)
    ranked = []
    for place in places:
        distance = gazetteer.distance_km(lat, lon, place.lat, place.lon)
        same_name = bool(mention_key) and mention_key in place.name_keys()
        ranked.append((place, distance, same_name))
    ranked.sort(key=lambda item: (not item[2], item[1], item[0].place_key))
    return ranked[:limit]


def _places_around(lat: float, lon: float, radius_km: float) -> list[gazetteer.Place]:
    lat_span = radius_km / _KM_PER_DEGREE
    lon_scale = max(0.01, math.cos(math.radians(lat)))
    lon_span = radius_km / (_KM_PER_DEGREE * lon_scale)
    rows = db.fetch_all(
        f"""
        select {gazetteer._PLACE_COLUMNS}
        from geo_places
        where dataset_id in (select id from geo_gazetteer_datasets where active = true)
          and level <> 'country'
          and lat between %s and %s
          and lon between %s and %s
        order by power(lat - %s, 2) + power((lon - %s) * %s, 2)
        limit %s
        """,
        (lat - lat_span, lat + lat_span, lon - lon_span, lon + lon_span, lat, lon, lon_scale, _NEARBY_CANDIDATES),
    ) or []
    return [gazetteer._place_from_row(row) for row in rows]


def nearby_places(lat: float, lon: float, *, mention=None, locale: str = "en", limit: int = NEARBY_LIMIT) -> list[dict]:
    """The gazetteer places nearest a point clicked on the map, for the
    "Pick location" chooser. Empty without an imported gazetteer."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise CorrectionError("That point is not on the map.")
    if not article_locations.is_ready():
        return []
    places: list[gazetteer.Place] = []
    for radius in _NEARBY_RADII_KM:
        places = _places_around(lat, lon, radius)
        if places:
            break
    ranked = rank_nearby(places, lat, lon, mention=mention, limit=limit)
    labels = Geocoder(gazetteer.active_places_with_ancestors([place.place_key for place, _, _ in ranked]))
    return [
        {
            "place_key": place.place_key,
            "level": place.level,
            "country_code": place.country_code,
            "label": labels.display_label(labels.place(place.place_key) or place, locale),
            "lat": place.lat,
            "lon": place.lon,
            "distance_km": round(distance, 2),
            "same_name": same_name,
        }
        for place, distance, same_name in ranked
    ]


def _mention_article_ids(mention_key: str, project_id: int | None = None) -> set[int]:
    """Articles with a stored mention whose name folds to `mention_key` -
    one project's, or every project's. Grouped by the written text first,
    so name_key() runs once per distinct spelling, not once per mention."""
    scope, params = "", ()
    if project_id is not None:
        scope = "where article_id in (select article_id from article_projects where project_id = %s)"
        params = (int(project_id),)
    rows = db.fetch_all(
        f"select mention_text, array_agg(distinct article_id) as article_ids "
        f"from article_location_mentions {scope} group by mention_text",
        params,
    ) or []
    found: set[int] = set()
    for row in rows:
        if names.name_key(row.get("mention_text")) == mention_key:
            found.update(int(article_id) for article_id in row.get("article_ids") or [])
    return found


def _project_ids(article_ids: set[int]) -> list[int]:
    if not article_ids:
        return []
    rows = db.fetch_all(
        "select distinct project_id from article_projects where article_id = any(%s) order by project_id",
        (sorted(article_ids),),
    ) or []
    return [int(row["project_id"]) for row in rows]


def _version(value) -> str:
    """An override row's updated_at as the opaque token undo checks against."""
    return value.isoformat() if hasattr(value, "isoformat") else str(value or "")


def _articles_decided_by(article_ids, key: tuple[str, str, str]) -> int:
    """How many of `article_ids` have a mention this override key covers
    that an override now decides - the articles the correction actually
    moved, not every article that merely wrote the same name (one written
    with another country or parent hint is keyed differently)."""
    if not article_ids:
        return 0
    country, mention_key, parent_key = key
    rows = db.fetch_all(
        """
        select m.article_id, m.mention_text, m.parent_hint, m.country_hint
        from article_location_mentions m
        join article_location_resolutions r on r.mention_id = m.id
        where m.article_id = any(%s) and r.match_method = any(%s)
        """,
        (sorted(article_ids), list(_OVERRIDE_METHODS)),
    ) or []
    decided = set()
    for row in rows:
        if names.name_key(row.get("mention_text")) != mention_key:
            continue
        if country and (country_code(row.get("country_hint")) or "") != country:
            continue
        if parent_key and names.name_key(row.get("parent_hint")) != parent_key:
            continue
        decided.add(int(row["article_id"]))
    return len(decided)


def _reresolve_mention(mention_key: str, also=()) -> dict:
    """Re-resolve every article naming the mention, plus `also` (the
    articles that were resolved to a custom place just removed)."""
    clear_shared_geocoder()
    article_ids = _mention_article_ids(mention_key) | {int(article_id) for article_id in also or ()}
    result = article_locations.reresolve(article_ids=article_ids) if article_ids else {
        "mentions": 0, "resolved": 0, "unresolved": 0, "regions_updated": 0,
    }
    return {**result, "articles": len(article_ids), "article_ids": article_ids,
            "project_ids": _project_ids(article_ids)}


def _drop_custom_place(place_key) -> set[int]:
    """Remove a custom place no correction points at any more, and return
    every article with a mention resolved to it. Not only the corrected
    mention resolves there: once it exists, any mention can, by its name
    or with it as the parent hint. Those articles have to be re-resolved
    as well, or they keep a resolution to a place that no longer exists
    (unplaced on the map, yet still counted as located)."""
    if not gazetteer.is_custom_key(place_key) or not custom_places.delete_if_unused(place_key):
        return set()
    rows = db.fetch_all(
        """
        select distinct m.article_id
        from article_location_resolutions r
        join article_location_mentions m on m.id = r.mention_id
        where r.place_key = %s
        """,
        (str(place_key),),
    ) or []
    return {int(row["article_id"]) for row in rows}


def _custom_place(custom_place: dict, country_hint) -> str:
    """Create the place an operator put on the map by hand (or find the one
    already there) and return its key."""
    if not isinstance(custom_place, dict):
        raise CorrectionError("Invalid place.")
    try:
        lat, lon = float(custom_place.get("lat")), float(custom_place.get("lon"))
    except (TypeError, ValueError):
        raise CorrectionError("That point is not on the map.") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise CorrectionError("That point is not on the map.")
    try:
        place = custom_places.create(
            name=custom_place.get("name"), lat=lat, lon=lon, level=custom_place.get("level") or "city",
            country_hint=country_hint, around=_places_around(lat, lon, _NEARBY_RADII_KM[-1]),
        )
    except custom_places.CustomPlaceError as exc:
        raise CorrectionError(str(exc)) from None
    return place.place_key


def set_override(project_id: int, *, mention, parent_hint=None, country_hint=None, place_key=None,
                 custom_place: dict | None = None, user_id=None) -> dict:
    """Place `mention` (in `parent_hint`, `country_hint`) at `place_key`, or
    mark it not a place with place_key None. `custom_place` ({name, lat,
    lon, level}) instead places it at a new place of the operator's own,
    for a spot the gazetteer has nothing near (custom_places.py). The
    mention has to be one this project's articles actually wrote. `created`
    says whether this added a new override (which undo_override() can
    simply remove) rather than replacing an earlier decision."""
    country, mention_key, parent_key = override_key(mention, parent_hint, country_hint)
    if not mention_key:
        raise CorrectionError("Missing place name.")
    if not article_locations.is_ready():
        raise CorrectionError("No gazetteer has been imported yet.")
    if not _mention_article_ids(mention_key, project_id):
        raise CorrectionError("This project's articles don't name that place.")
    if custom_place:
        place_key = _custom_place(custom_place, country_hint)
    place = None
    if place_key:
        place_key = str(place_key).strip()
        found = gazetteer.active_places_with_ancestors([place_key])
        labels = Geocoder(found)
        place = labels.place(place_key)
        if place is None:
            raise CorrectionError("That place isn't in the gazetteer.")
    else:
        place_key = None
    previous = db.fetch_one(
        "select place_key from geo_place_overrides "
        "where country_code = %s and normalized_mention = %s and normalized_parent = %s",
        (country, mention_key, parent_key),
    ) or {}
    row = db.fetch_one(
        """
        insert into geo_place_overrides (country_code, normalized_mention, normalized_parent, place_key, note, reviewed_by)
        values (%s, %s, %s, %s, %s, %s)
        on conflict on constraint geo_place_overrides_key do update
           set place_key = excluded.place_key,
               note = excluded.note,
               reviewed_by = excluded.reviewed_by
        returning id, updated_at, (xmax = 0) as created
        """,
        (country, mention_key, parent_key, place_key, f"news map: {str(mention).strip()[:200]}", user_id),
    )
    # A hand-made place this correction replaced, and nothing else uses.
    orphaned: set[int] = set()
    if previous.get("place_key") and previous.get("place_key") != place_key:
        orphaned = _drop_custom_place(previous.get("place_key"))
    reresolved = _reresolve_mention(mention_key, also=orphaned)
    decided = _articles_decided_by(reresolved.pop("article_ids"), (country, mention_key, parent_key))
    logger.info("Place override %s set for %r (%s): %s; %d articles re-resolved, %d now decided by it.",
                row["id"], mention_key, country or "any country", place_key or "not a place",
                reresolved["articles"], decided)
    return {
        "override_id": int(row["id"]),
        "created": bool(row.get("created")),
        # Pass back to undo_override(): it only removes the override while it
        # still holds this decision.
        "version": _version(row.get("updated_at")),
        # Articles this correction now places (or marks not a place).
        "articles": decided,
        "place": None if place is None else {
            "place_key": place.place_key, "level": place.level, "country_code": place.country_code,
            "label": labels.display_label(place), "label_ar": labels.display_label(place, "ar"),
        },
        "reresolved": reresolved,
    }


def undo_override(override_id: int, project_id: int, version: str) -> dict | None:
    """Remove an override (the undo of a set_override() that created it)
    and re-resolve what it affected. Overrides are global, so this only
    removes one whose mention `project_id`'s articles actually wrote, and
    only while it still holds the decision `version` (set_override()'s
    answer) names - a correction someone has replaced since is theirs now
    (CorrectionConflict). None when there is no such override for this
    project."""
    row = db.fetch_one(
        "select normalized_mention from geo_place_overrides where id = %s",
        (int(override_id),),
    )
    if not row or not _mention_article_ids(row["normalized_mention"], project_id):
        return None
    deleted = db.fetch_one(
        "delete from geo_place_overrides where id = %s and updated_at = %s::timestamptz "
        "returning normalized_mention, place_key",
        (int(override_id), str(version)),
    ) if version else None
    if not deleted:
        raise CorrectionConflict("This correction was changed since it was made, so it can't be undone here.")
    # Before re-resolving: a hand-made place left in would keep placing the
    # mention there by name, and the undo would undo nothing.
    orphaned = _drop_custom_place(deleted.get("place_key"))
    reresolved = _reresolve_mention(deleted["normalized_mention"], also=orphaned)
    reresolved.pop("article_ids", None)
    return {"override_id": int(override_id), "reresolved": reresolved}
