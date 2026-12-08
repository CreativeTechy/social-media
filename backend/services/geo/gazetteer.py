"""The offline gazetteer: every named place a location mention can resolve
to, imported per country from files the operator supplies.

Two sources, because neither is enough alone at neighborhood level:
- GeoNames country dumps (download.geonames.org/export/dump/YE.zip, CC BY
  4.0): reliable admin hierarchy (governorate/district codes), populations,
  and many romanized + Arabic alternate names - but thin on neighborhoods.
- OSM place nodes exported to GeoJSON (ODbL), e.g. from a Geofabrik extract:
      osmium tags-filter yemen-latest.osm.pbf n/place -o places.osm.pbf
      osmium export places.osm.pbf --add-unique-id=type_id -o places.geojson
  dense suburb/neighbourhood/quarter coverage with name:ar / name:en tags,
  but no admin codes.

The running app never fetches either. scripts/import_geo_gazetteer.py reads
the local files, and import_places() stores them versioned per country
(geo_gazetteer_datasets/geo_places - migrations/0056_geo_locations.sql);
load_active_places() is all the geocoder ever reads.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import json
import math

import config
import db
from services.geo import names
import logging

logger = logging.getLogger(__name__)

LICENSES = {"geonames": "CC BY 4.0 (GeoNames)", "osm": "ODbL (OpenStreetMap contributors)"}

# Ordered from broadest to most specific - geocoder ranking and parent
# linking both read this order.
LEVELS = ("country", "governorate", "district", "city", "village", "neighborhood", "landmark")

_GEONAMES_ADMIN_LEVELS = {"PCLI": "country", "ADM1": "governorate", "ADM2": "district", "ADM3": "district"}
_GEONAMES_CITY_CODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLG"}
_GEONAMES_VILLAGE_CODES = {"PPLL", "PPLF", "PPLS"}
# Non-settlement features news names as places in their own right: "the
# port of Ras Isa", "Sanaa airport", "the Bab al-Mandab strait".
_GEONAMES_LANDMARK_CODES = {
    "STRT", "PRT", "AIRP", "AIRB", "AIRF", "ISL", "ISLS", "CAPE", "MILB", "DAM", "OILF", "OILR", "OILT",
}
# A plain PPL is anything from a hamlet to a large town; population is the
# only signal GeoNames gives for which.
_CITY_MIN_POPULATION = 5000

_OSM_PLACE_LEVELS = {
    "city": "city", "town": "city",
    "village": "village", "hamlet": "village", "isolated_dwelling": "village",
    "suburb": "neighborhood", "neighbourhood": "neighborhood", "quarter": "neighborhood",
    "borough": "neighborhood", "city_block": "neighborhood",
}

# How far a neighborhood / village may be from the city or governorate seat
# it gets attached to. A neighborhood further out than this from any city is
# left without a parent rather than attached to the wrong one.
_NEIGHBORHOOD_PARENT_KM = 25.0
_SETTLEMENT_GOVERNORATE_KM = 80.0
# _parent_city()'s distance scale, and the population assumed for a city
# GeoNames has no figure for.
_CITY_PULL_KM = 2.0
_UNKNOWN_CITY_POPULATION = 5000
# OSM and GeoNames often both list the same place - same name key, same
# kind of place, this close together - and two entries for one place would
# make every mention of it look ambiguous.
_DUPLICATE_KM = {"city": 8.0, "village": 2.0, "neighborhood": 1.5}
# An OSM place with no GeoNames place of any imported country this close
# is outside every country being imported (a combined extract spilling over
# a border, or a country left out of this run) and is dropped.
_OSM_COUNTRY_KM = 40.0
# import_places()' sanity floor - see its docstring.
MINIMUM_PLACES = 10


@dataclass
class Place:
    place_key: str
    level: str
    name: str
    country_code: str
    lat: float
    lon: float
    name_ar: str | None = None
    name_en: str | None = None
    alt_names: list[str] = field(default_factory=list)
    parent_key: str | None = None
    population: int | None = None
    # GeoNames admin1/admin2 codes - only used while linking parents at
    # import time, never stored.
    admin1: str | None = None
    admin2: str | None = None

    def all_names(self) -> list[str]:
        seen, result = set(), []
        for value in (self.name, self.name_en, self.name_ar, *self.alt_names):
            value = str(value or "").strip()
            if value and value not in seen:
                seen.add(value)
                result.append(value)
        return result

    def name_keys(self) -> set[str]:
        return {key for key in (names.name_key(value) for value in self.all_names()) if key}

    def skeleton_keys(self) -> set[str]:
        return {key for key in (names.skeleton_key(value) for value in self.all_names()) if key}

    def label(self, locale: str = "en") -> str:
        if locale == "ar" and self.name_ar:
            return self.name_ar
        return self.name_en or self.name


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


# --- parsing -------------------------------------------------------------

def _geonames_level(feature_class: str, feature_code: str, population: int) -> str | None:
    if feature_code in _GEONAMES_ADMIN_LEVELS:
        return _GEONAMES_ADMIN_LEVELS[feature_code]
    if feature_code in _GEONAMES_LANDMARK_CODES:
        return "landmark"
    if feature_class != "P":
        return None
    if feature_code == "PPLX":
        return "neighborhood"
    if feature_code in _GEONAMES_CITY_CODES:
        return "city"
    if feature_code in _GEONAMES_VILLAGE_CODES:
        return "village"
    if feature_code == "PPL":
        return "city" if population >= _CITY_MIN_POPULATION else "village"
    # PPLH/PPLQ/PPLW (historical, abandoned, destroyed) and the rest.
    return None


def _country_set(country_codes) -> set[str]:
    if isinstance(country_codes, str):
        country_codes = [country_codes]
    return {str(code).strip().upper() for code in country_codes if str(code).strip()}


def parse_geonames(lines, country_codes) -> list[Place]:
    """Places from a GeoNames country dump (the tab-separated YE.txt inside
    YE.zip, 19 columns). `country_codes` is one code or several; rows for
    other countries are skipped, so the worldwide allCountries.txt works
    too, just slower."""
    wanted = _country_set(country_codes)
    places = []
    for line in lines:
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        columns = line.rstrip("\n").split("\t")
        if len(columns) < 15 or columns[8].upper() not in wanted:
            continue
        country_code = columns[8].upper()
        try:
            lat, lon = float(columns[4]), float(columns[5])
        except ValueError:
            continue
        population = int(columns[14]) if columns[14].isdigit() else 0
        level = _geonames_level(columns[6], columns[7], population)
        if not level:
            continue
        alternates = [value for value in columns[3].split(",") if names.is_indexable_name(value)]
        places.append(Place(
            place_key=f"geonames:{columns[0]}",
            level=level,
            name=columns[1],
            name_en=columns[2] or columns[1],
            name_ar=names.arabic_label(alternates, prefer_prefix="محافظة" if level == "governorate" else None),
            alt_names=alternates,
            country_code=country_code,
            lat=lat,
            lon=lon,
            population=population or None,
            admin1=columns[10] or None,
            admin2=columns[11] or None,
        ))
    return places


def _osm_point(geometry: dict) -> tuple[float, float] | None:
    kind = (geometry or {}).get("type")
    coordinates = (geometry or {}).get("coordinates")
    if kind == "Point" and coordinates:
        return float(coordinates[1]), float(coordinates[0])
    if kind == "Polygon" and coordinates and coordinates[0]:
        ring = coordinates[0]
        return sum(point[1] for point in ring) / len(ring), sum(point[0] for point in ring) / len(ring)
    return None


def parse_osm_geojson(payload: dict, country_code: str = "") -> list[Place]:
    """Places from an `osmium export` GeoJSON of OSM place nodes. Tags are
    the feature's properties; its id is `@id`/`id` ("n123" with
    --add-unique-id=type_id). Without a `country_code` (a combined extract
    like Geofabrik's gcc-states) places come back with country_code "" for
    assign_osm_countries() to fill in."""
    country_code = (country_code or "").upper()
    places = []
    for feature in (payload or {}).get("features") or []:
        properties = feature.get("properties") or {}
        level = _OSM_PLACE_LEVELS.get(str(properties.get("place") or "").strip())
        name = str(properties.get("name") or properties.get("name:en") or properties.get("name:ar") or "").strip()
        point = _osm_point(feature.get("geometry"))
        if not level or not name or not point:
            continue
        osm_id = str(properties.get("@id") or feature.get("id") or "").strip()
        if not osm_id:
            continue
        alternates = [
            str(value).strip()
            for key, value in properties.items()
            if key in ("alt_name", "old_name", "official_name", "int_name") or key.startswith("name:") or key.startswith("alt_name:")
        ]
        alternates = [part.strip() for value in alternates for part in value.split(";")]
        population = str(properties.get("population") or "").replace(",", "")
        places.append(Place(
            place_key=f"osm:{osm_id}",
            level=level,
            name=name,
            name_en=str(properties.get("name:en") or "").strip() or None,
            name_ar=str(properties.get("name:ar") or "").strip() or (name if names.is_arabic_language(name) else None),
            alt_names=[value for value in alternates if names.is_indexable_name(value)],
            country_code=country_code,
            lat=point[0],
            lon=point[1],
            population=int(population) if population.isdigit() else None,
        ))
    return places


def parse_osm_pbf(path, country_code: str = "") -> list[Place]:
    """Places straight from an OpenStreetMap .osm.pbf extract (a Geofabrik
    download), without the osmium-tool export step: the place nodes are
    read with pyosmium and handed to parse_osm_geojson() as the same
    features `osmium export` would have written, so both inputs parse
    identically. pyosmium is imported here, not at module level - only the
    operator's import script ever needs it."""
    import osmium

    features = []
    wanted = set(_OSM_PLACE_LEVELS)
    for node in osmium.FileProcessor(str(path), osmium.osm.NODE).with_filter(osmium.filter.KeyFilter("place")):
        if node.tags.get("place") not in wanted or not node.location.valid():
            continue
        features.append({
            "type": "Feature",
            "id": f"n{node.id}",
            "geometry": {"type": "Point", "coordinates": [node.location.lon, node.location.lat]},
            "properties": {tag.k: tag.v for tag in node.tags},
        })
    return parse_osm_geojson({"features": features}, country_code)


# --- merging and parent linking --------------------------------------------

def _merge_duplicates(places: list[Place]) -> list[Place]:
    """Fold a later source's copy of a place into the first one seen (pass
    GeoNames first - it carries the admin codes linking needs), keeping the
    union of its names."""
    kept: list[Place] = []
    by_key: dict[tuple[str, str], list[Place]] = {}
    for place in places:
        limit = _DUPLICATE_KM.get(place.level)
        match = None
        if limit is not None:
            for key in place.name_keys():
                for other in by_key.get((place.level, key), []):
                    if distance_km(place.lat, place.lon, other.lat, other.lon) <= limit:
                        match = other
                        break
                if match:
                    break
        if match:
            match.alt_names = list(dict.fromkeys([*match.alt_names, *place.all_names()]))
            match.name_ar = match.name_ar or place.name_ar
            match.name_en = match.name_en or place.name_en
            match.population = match.population or place.population
            continue
        kept.append(place)
        for key in place.name_keys():
            by_key.setdefault((place.level, key), []).append(place)
    return kept


class _Grid:
    """Small fixed-size cells, searched in rings outward from the query
    point until no unsearched cell could hold anything closer. A country
    dump has ~100k villages - Yemen alone packs thousands into a single
    whole-degree cell - so scanning everything within reach takes minutes;
    stopping at the first ring that can't beat the best match takes
    seconds."""

    CELL_DEGREES = 0.1
    _KM_PER_DEGREE = 111.0

    def __init__(self, places: list[Place]):
        self._cells: dict[tuple[int, int], list[Place]] = {}
        for place in places:
            self._cells.setdefault(self._cell(place.lat, place.lon), []).append(place)

    def _cell(self, lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / self.CELL_DEGREES), math.floor(lon / self.CELL_DEGREES)

    def _ring(self, center: tuple[int, int], radius: int):
        row, col = center
        if radius == 0:
            yield center
            return
        for d_col in range(-radius, radius + 1):
            yield row - radius, col + d_col
            yield row + radius, col + d_col
        for d_row in range(-radius + 1, radius):
            yield row + d_row, col - radius
            yield row + d_row, col + radius

    def within(self, place: Place, limit_km: float) -> list[tuple[Place, float]]:
        """Every place within `limit_km`, with its distance."""
        cell_km = self.CELL_DEGREES * self._KM_PER_DEGREE * max(0.1, math.cos(math.radians(abs(place.lat) + 1)))
        center = self._cell(place.lat, place.lon)
        found = []
        for radius in range(int(limit_km / cell_km) + 2):
            for cell in self._ring(center, radius):
                for candidate in self._cells.get(cell, ()):
                    if candidate is place:
                        continue
                    distance = distance_km(place.lat, place.lon, candidate.lat, candidate.lon)
                    if distance <= limit_km:
                        found.append((candidate, distance))
        return found

    def nearest(self, place: Place, limit_km: float) -> Place | None:
        # A cell's narrowest side: longitude degrees shrink away from the
        # equator. Everything in ring r is at least (r - 1) of these away.
        cell_km = self.CELL_DEGREES * self._KM_PER_DEGREE * max(0.1, math.cos(math.radians(abs(place.lat) + 1)))
        max_radius = int(limit_km / cell_km) + 2
        center = self._cell(place.lat, place.lon)
        best, best_distance = None, limit_km
        for radius in range(max_radius + 1):
            if best is not None and (radius - 1) * cell_km > best_distance:
                break
            for cell in self._ring(center, radius):
                for candidate in self._cells.get(cell, ()):
                    if candidate is place:
                        continue
                    distance = distance_km(place.lat, place.lon, candidate.lat, candidate.lon)
                    if distance <= best_distance:
                        best, best_distance = candidate, distance
        return best


def _parent_city(place: Place, city_grid: _Grid) -> Place | None:
    """The city a neighborhood or landmark belongs to: the nearby city with
    the most pull, population over squared distance - not simply the
    nearest one, which next to a big city is often a small town of its own
    (Crater is closer to Sirah than to the middle of Aden). A city the
    place practically sits in still wins: _CITY_PULL_KM keeps the divisor
    near 1 that close."""
    best, best_pull = None, 0.0
    for city, distance in city_grid.within(place, _NEIGHBORHOOD_PARENT_KM):
        pull = (city.population or _UNKNOWN_CITY_POPULATION) / (1 + distance / _CITY_PULL_KM) ** 2
        if pull > best_pull:
            best, best_pull = city, pull
    return best


def link_parents(places: list[Place]) -> list[Place]:
    """Give every place the parent_key the geocoder walks for "Hadda, in
    Sanaa": district/city -> governorate by GeoNames admin1 code,
    neighborhood/landmark -> the city it belongs to (_parent_city), and
    anything still unlinked (OSM places have no admin codes) -> the
    governorate of its nearest linked settlement."""
    by_level = {level: [place for place in places if place.level == level] for level in LEVELS}
    country = by_level["country"][0] if by_level["country"] else None
    governorates = {place.admin1: place for place in by_level["governorate"] if place.admin1}
    districts = {(place.admin1, place.admin2): place for place in by_level["district"] if place.admin1 and place.admin2}

    for place in by_level["governorate"]:
        place.parent_key = country.place_key if country else None
    for place in [*by_level["district"], *by_level["city"], *by_level["village"]]:
        district = districts.get((place.admin1, place.admin2)) if place.level != "district" else None
        governorate = governorates.get(place.admin1)
        parent = district or governorate
        place.parent_key = parent.place_key if parent else None

    cities = by_level["city"]
    city_grid = _Grid(cities)
    for place in [*by_level["neighborhood"], *by_level["landmark"]]:
        city = _parent_city(place, city_grid)
        place.parent_key = city.place_key if city else None

    linked_grid = _Grid([place for place in [*cities, *by_level["village"]] if place.parent_key])
    # A landmark out of every city's reach (a strait, an oil field) still
    # gets a governorate; a neighborhood that far out is left unlinked
    # rather than attached to the wrong one.
    for place in [*cities, *by_level["village"], *by_level["landmark"]]:
        if place.parent_key:
            continue
        neighbor = linked_grid.nearest(place, _SETTLEMENT_GOVERNORATE_KM)
        if neighbor:
            place.parent_key = neighbor.parent_key
        elif country:
            place.parent_key = country.place_key
    return places


def build_places(geonames: list[Place], osm: list[Place]) -> list[Place]:
    return link_parents(_merge_duplicates([*geonames, *osm]))


def assign_osm_countries(osm: list[Place], geonames: list[Place],
                         limit_km: float = _OSM_COUNTRY_KM) -> tuple[list[Place], int]:
    """Give each OSM place the country of its nearest GeoNames place. OSM
    place nodes carry no country, and some Geofabrik extracts only exist
    combined (gcc-states, israel-and-palestine) - this is what lets one such
    file be imported for every country in it, without boundary polygons.
    It can be wrong only for places right on a border.

    Returns (the places that got a country, how many were dropped for
    having no GeoNames place within `limit_km` - i.e. they lie in a country
    that isn't being imported)."""
    grid = _Grid([place for place in geonames if place.level != "country"])
    assigned, dropped = [], 0
    for place in osm:
        nearest = grid.nearest(place, limit_km)
        if not nearest:
            dropped += 1
            continue
        place.country_code = nearest.country_code
        assigned.append(place)
    return assigned, dropped


def build_country_places(geonames: list[Place], osm: list[Place]) -> dict[str, list[Place]]:
    """{country_code: that country's merged, parent-linked places} - merging
    and parent linking run per country, so a city across a border is never
    merged with or made the parent of the other country's places."""
    countries = sorted({place.country_code for place in [*geonames, *osm] if place.country_code})
    return {
        country: build_places(
            [place for place in geonames if place.country_code == country],
            [place for place in osm if place.country_code == country],
        )
        for country in countries
    }


# --- storage -------------------------------------------------------------

def import_places(country_code: str, places: list[Place], *, sources: list[dict],
                  minimum_places: int = MINIMUM_PLACES) -> dict:
    """Validate, version and activate one country's gazetteer - called only
    from scripts/import_geo_gazetteer.py, never from the running app.
    `minimum_places` is a sanity floor so a wrong or truncated file fails
    loudly instead of blanking out that country's map."""
    country_code = country_code.upper()
    if len(places) < minimum_places:
        raise ValueError(
            f"Gazetteer for {country_code} contains {len(places)} places; expected at least {minimum_places}."
        )
    rows = sorted(
        (
            {
                "place_key": place.place_key, "level": place.level, "name": place.name,
                "name_ar": place.name_ar, "name_en": place.name_en, "alt_names": place.alt_names,
                "parent_key": place.parent_key, "lat": round(place.lat, 6), "lon": round(place.lon, 6),
                "population": place.population,
            }
            for place in places
        ),
        key=lambda row: row["place_key"],
    )
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    checksum = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    version = f"{country_code.lower()}-{checksum[:12]}"
    license_text = "; ".join(sorted({LICENSES[source["kind"]] for source in sources if source.get("kind") in LICENSES}))

    with db.transaction() as cur:
        cur.execute("update geo_gazetteer_datasets set active = false where country_code = %s", (country_code,))
        cur.execute(
            """
            insert into geo_gazetteer_datasets
                (country_code, version, sources, license, checksum, place_count, active)
            values (%s, %s, %s::jsonb, %s, %s, %s, true)
            on conflict (country_code, version) do update
               set sources = excluded.sources,
                   license = excluded.license,
                   checksum = excluded.checksum,
                   place_count = excluded.place_count,
                   imported_at = now(),
                   active = true
            returning id
            """,
            (country_code, version, json.dumps(sources), license_text, checksum, len(rows)),
        )
        dataset_id = cur.fetchone()["id"]
        cur.execute("delete from geo_places where dataset_id = %s", (dataset_id,))
        cur.executemany(
            """
            insert into geo_places
                (dataset_id, place_key, level, name, name_ar, name_en, alt_names,
                 country_code, parent_key, lat, lon, population)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    dataset_id, row["place_key"], row["level"], row["name"], row["name_ar"],
                    row["name_en"], row["alt_names"], country_code, row["parent_key"],
                    row["lat"], row["lon"], row["population"],
                )
                for row in rows
            ],
        )

    clear_cache()
    counts = {level: sum(1 for row in rows if row["level"] == level) for level in LEVELS}
    return {"country_code": country_code, "version": version, "places_imported": len(rows), "by_level": counts}


def active_datasets() -> list[dict]:
    """[{id, country_code, version}] for every country with an active
    gazetteer. Never cached - a single indexed read - so an import run from
    the operator's script process shows up here without a restart, same as
    iffy_dataset._active_ratings()."""
    if not config.DATABASE_URL:
        return []
    try:
        return db.fetch_all(
            "select id, country_code, version from geo_gazetteer_datasets where active = true order by country_code"
        ) or []
    except Exception:
        logger.warning("active_datasets() failed; using fallback", exc_info=True)
        return []


# Places an operator put on the map by hand (services/geo/custom_places.py)
# live in geo_places too, under one always-active dataset of their own. Its
# country_code is no ISO code, so no country import ever deactivates it, and
# each place keeps its real country in geo_places.country_code.
CUSTOM_DATASET_CODE = "CUSTOM"
CUSTOM_KEY_PREFIX = "custom:"


def is_custom_key(place_key) -> bool:
    return str(place_key or "").startswith(CUSTOM_KEY_PREFIX)


_PLACE_COLUMNS = (
    "place_key, level, name, name_ar, name_en, alt_names, country_code, parent_key, lat, lon, population"
)


@lru_cache(maxsize=64)
def _places_for_dataset(dataset_id: int) -> tuple[Place, ...]:
    try:
        rows = db.fetch_all(f"select {_PLACE_COLUMNS} from geo_places where dataset_id = %s", (dataset_id,))
    except Exception:
        logger.warning("_places_for_dataset() failed; using fallback", exc_info=True)
        return ()
    return tuple(_place_from_row(row) for row in rows or [])


def _place_from_row(row: dict) -> Place:
    return Place(
        place_key=row["place_key"], level=row["level"], name=row["name"],
        name_ar=row.get("name_ar"), name_en=row.get("name_en"), alt_names=list(row.get("alt_names") or []),
        country_code=row["country_code"], parent_key=row.get("parent_key"),
        lat=float(row["lat"]), lon=float(row["lon"]), population=row.get("population"),
    )


def active_places_with_ancestors(place_keys) -> list[Place]:
    """The active places with these keys, plus every ancestor up their
    parent chain - enough for Geocoder.place()/display_label() over places
    already resolved, without loading and name-indexing the whole gazetteer
    (seconds per process at country scale; the news map needs a handful).
    One indexed read per hierarchy level; a parent_key cycle ends because a
    key is never asked for twice."""
    if not config.DATABASE_URL:
        return []
    found: dict[str, Place] = {}
    asked: set[str] = set()
    wanted = {str(key) for key in place_keys or () if key}
    while wanted:
        asked |= wanted
        try:
            rows = db.fetch_all(
                f"select {_PLACE_COLUMNS} from geo_places "
                "where place_key = any(%s) "
                "and dataset_id in (select id from geo_gazetteer_datasets where active = true)",
                (sorted(wanted),),
            ) or []
        except Exception:
            logger.warning("active_places_with_ancestors() failed; using fallback", exc_info=True)
            break
        for row in rows:
            found.setdefault(row["place_key"], _place_from_row(row))
        wanted = {place.parent_key for place in found.values() if place.parent_key} - asked
    return list(found.values())


def load_active_places() -> tuple[list[dict], list[Place]]:
    """(the active datasets, every place in them). Cached per dataset id, so
    a refreshed country is a cache miss while the others stay warm."""
    datasets = active_datasets()
    places: list[Place] = []
    for dataset in datasets:
        places.extend(_places_for_dataset(dataset["id"]))
    return datasets, places


def clear_cache():
    _places_for_dataset.cache_clear()
