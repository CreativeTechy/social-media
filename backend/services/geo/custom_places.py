"""Places an operator puts on the news map by hand.

The "Pick location" correction (place_corrections.py) normally places an
unplaced mention at a gazetteer place near where the operator clicked. When
the right place isn't in the gazetteer at all (a country that was never
imported, a hamlet neither GeoNames nor OSM lists), the operator can place
it exactly where they clicked instead: that creates a custom place here and
points the override at it.

Custom places are ordinary geo_places rows under one dataset of their own
(gazetteer.CUSTOM_DATASET_CODE), always active and never touched by a
country import, keyed "custom:<id>" - so the geocoder, the map, the place
search and the nearby lookup all see them with no special case. The country
comes from the map's own country outlines (offline), else the mention's
country hint; the parent is the nearest city or governorate, so the label
reads "Hay al-Matar, Khartoum" like any other neighborhood.
"""
from __future__ import annotations

from functools import lru_cache
import json
import logging
from pathlib import Path
import re
import uuid

import db
from services.geo import gazetteer, names
from services.geo.gazetteer import CUSTOM_DATASET_CODE, CUSTOM_KEY_PREFIX, Place, distance_km, is_custom_key
from services.geo.geocoder import clear_shared_geocoder, country_code

logger = logging.getLogger(__name__)

# The levels an operator may give a place (geo_places' check constraint
# allows these plus "country").
LEVELS = ("governorate", "district", "city", "village", "neighborhood")
MAX_NAME_LENGTH = 120
# A second "place it here" for the same name this close reuses the first.
_REUSE_KM = 2.0
# How far to look for the place's parent: a city for anything below city
# level, else a governorate.
_PARENT_CITY_KM = 25.0
_PARENT_GOVERNORATE_KM = 80.0
_OUTLINES = Path(__file__).resolve().parent / "data" / "middle-east-countries.geojson"
_ARABIC = re.compile(r"[؀-ۿ]")


class CustomPlaceError(ValueError):
    pass


# --- which country a point is in --------------------------------------------

@lru_cache(maxsize=1)
def _country_polygons() -> tuple:
    """((iso, rings), ...) - each country's polygons from the map's own
    outlines, rings as [(lon, lat), ...] (outer ring first, then holes)."""
    try:
        payload = json.loads(_OUTLINES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Couldn't read the country outlines; custom places take the hinted country.", exc_info=True)
        return ()
    countries = []
    for feature in payload.get("features") or []:
        iso = (feature.get("properties") or {}).get("iso")
        geometry = feature.get("geometry") or {}
        if not iso:
            continue
        polygons = geometry.get("coordinates") or []
        if geometry.get("type") == "Polygon":
            polygons = [polygons]
        elif geometry.get("type") != "MultiPolygon":
            continue
        rings = tuple(tuple(tuple((float(x), float(y)) for x, y, *_ in ring) for ring in polygon) for polygon in polygons)
        countries.append((iso, rings))
    return tuple(countries)


def _in_ring(lon: float, lat: float, ring) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def country_at(lat: float, lon: float) -> str | None:
    """The ISO code of the country outline containing the point, if any."""
    for iso, polygons in _country_polygons():
        for polygon in polygons:
            if polygon and _in_ring(lon, lat, polygon[0]) and not any(_in_ring(lon, lat, hole) for hole in polygon[1:]):
                return iso
    return None


# --- creating and removing ---------------------------------------------------

def _parent_for(level: str, lat: float, lon: float, country: str, around: list[Place]) -> str | None:
    """The nearest city (for a place below city level) or governorate the
    new place belongs to, in its own country."""
    wanted = [("city", _PARENT_CITY_KM), ("governorate", _PARENT_GOVERNORATE_KM)]
    if LEVELS.index(level) <= LEVELS.index("city"):
        wanted = [("governorate", _PARENT_GOVERNORATE_KM)] if level != "governorate" else []
    for parent_level, limit in wanted:
        candidates = [
            (distance_km(lat, lon, place.lat, place.lon), place.place_key)
            for place in around
            if place.level == parent_level and (not country or place.country_code == country)
        ]
        candidates = [item for item in candidates if item[0] <= limit]
        if candidates:
            return min(candidates)[1]
    return None


def _clear_caches() -> None:
    gazetteer.clear_cache()
    clear_shared_geocoder()


def _existing(name_key: str, lat: float, lon: float) -> Place | None:
    rows = db.fetch_all(
        f"""
        select {gazetteer._PLACE_COLUMNS}
        from geo_places
        where dataset_id = (select id from geo_gazetteer_datasets where country_code = %s and active = true)
        """,
        (CUSTOM_DATASET_CODE,),
    ) or []
    for row in rows:
        place = gazetteer._place_from_row(row)
        if name_key in place.name_keys() and distance_km(lat, lon, place.lat, place.lon) <= _REUSE_KM:
            return place
    return None


def create(*, name, lat, lon, level="city", country_hint=None, around: list[Place] | None = None) -> Place:
    """Add a place at (lat, lon) - or return the custom place already there
    under the same name. `around` is the gazetteer places near the point
    (place_corrections._places_around()), for its parent."""
    name = " ".join(str(name or "").split())
    if not name or not names.name_key(name):
        raise CustomPlaceError("Give the place a name.")
    if len(name) > MAX_NAME_LENGTH:
        raise CustomPlaceError(f"A place name can be at most {MAX_NAME_LENGTH} characters.")
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise CustomPlaceError("That point is not on the map.") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise CustomPlaceError("That point is not on the map.")
    level = str(level or "city").strip().lower()
    if level not in LEVELS:
        raise CustomPlaceError(f"Unknown kind of place: {level}.")

    existing = _existing(names.name_key(name), lat, lon)
    if existing:
        return existing

    country = country_at(lat, lon) or country_code(country_hint) or ""
    place = Place(
        place_key=f"{CUSTOM_KEY_PREFIX}{uuid.uuid4().hex[:16]}",
        level=level, name=name, country_code=country, lat=round(lat, 6), lon=round(lon, 6),
        name_ar=name if _ARABIC.search(name) else None,
        name_en=None if _ARABIC.search(name) else name,
        parent_key=_parent_for(level, lat, lon, country, around or []),
    )
    with db.transaction() as cur:
        cur.execute(
            """
            insert into geo_gazetteer_datasets (country_code, version, sources, license, checksum, place_count, active)
            values (%s, 'custom', '[{"kind": "operator"}]'::jsonb, 'Added by hand on the news map', 'custom', 0, true)
            on conflict (country_code, version) do update set active = true
            returning id
            """,
            (CUSTOM_DATASET_CODE,),
        )
        dataset_id = cur.fetchone()["id"]
        cur.execute(
            """
            insert into geo_places
                (dataset_id, place_key, level, name, name_ar, name_en, alt_names, country_code, parent_key, lat, lon)
            values (%s, %s, %s, %s, %s, %s, '{}', %s, %s, %s, %s)
            """,
            (dataset_id, place.place_key, place.level, place.name, place.name_ar, place.name_en,
             place.country_code, place.parent_key, place.lat, place.lon),
        )
        cur.execute(
            "update geo_gazetteer_datasets set place_count = (select count(*) from geo_places where dataset_id = %s) "
            "where id = %s",
            (dataset_id, dataset_id),
        )
    _clear_caches()
    logger.info("Custom place %s added (%s, %s) at %.4f,%.4f.", place.place_key, level, country or "no country", lat, lon)
    return place


def delete_if_unused(place_key) -> bool:
    """Remove a custom place no override points at any more (its correction
    was undone or replaced) - left in, its name would keep placing every
    mention of it there. Gazetteer places are never touched."""
    if not is_custom_key(place_key):
        return False
    row = db.fetch_one(
        """
        delete from geo_places
        where place_key = %s
          and dataset_id in (select id from geo_gazetteer_datasets where country_code = %s)
          and not exists (select 1 from geo_place_overrides where place_key = %s)
        returning dataset_id
        """,
        (place_key, CUSTOM_DATASET_CODE, place_key),
    )
    if not row:
        return False
    db.execute(
        "update geo_gazetteer_datasets set place_count = (select count(*) from geo_places where dataset_id = %s) "
        "where id = %s",
        (row["dataset_id"], row["dataset_id"]),
    )
    _clear_caches()
    logger.info("Custom place %s removed: no correction uses it any more.", place_key)
    return True
