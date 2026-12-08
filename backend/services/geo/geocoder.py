"""Resolve a place mention ("Hadda", parent hint "Sanaa", country hint
"Yemen") to one gazetteer place - offline, against gazetteer.py's locally
imported places only.

Neighborhood names repeat across a region (there is a "Rawdah" in most Gulf
cities), so a name alone is often not enough: resolution goes top-down when
the mention carries a parent hint (find the parent, then the name inside
it), and declines to guess between equally plausible far-apart places
rather than putting a point in the wrong city. A mention that doesn't
resolve still comes back as a Resolution (place None, with the reason in
`method`) so it can be listed as unplaced and corrected, not dropped.

Pure once constructed: Geocoder(places, overrides) is what the tests build
directly; Geocoder.load() reads both from the database.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

import config
import db
from services.competitors.countries import COUNTRIES, resolve_country_alias
from services.competitors.country_names_ar import resolve_arabic_country
from services.geo import gazetteer, names
from services.geo.gazetteer import LEVELS, Place, distance_km
import logging

logger = logging.getLogger(__name__)

# Which kind of place a bare name most likely means when several match:
# "Sanaa" is the city before the governorate of the same name, and a named
# city before a same-named village or neighborhood somewhere else.
_AMBIGUITY_PREFERENCE = ("city", "governorate", "district", "landmark", "village", "neighborhood", "country")

# Candidates this close to the top-ranked one are the same place at
# different levels (Sanaa the city, Sanaa the governorate), not a conflict.
_SAME_PLACE_KM = 50.0
# How close a candidate must be to a parent-hint place to count as inside
# it when the stored parent chain doesn't say so (the gazetteer links a
# neighborhood to the city with the most pull nearby, which isn't always the
# one a journalist names). Governorates and countries count only through the
# parent chain: a radius big enough to cover a governorate takes in the
# neighboring cities' same-named neighborhoods too.
_INSIDE_KM = {"city": 30.0, "district": 40.0, "village": 10.0, "landmark": 10.0}
# A populous city wins a bare-name tie against far-away namesakes only by
# this margin - "Aden" the port city over a village called Aden.
_DOMINANT_POPULATION_RATIO = 10
# ...and with high confidence when it is a major city: "Sanaa" in a news
# story is the capital, not one of the dozens of villages called Sanaa.
_MAJOR_CITY_POPULATION = 100_000

CONFIDENCE = {
    "override": 1.0,
    "exact_in_parent": 0.9,
    "exact_in_parent_ambiguous": 0.75,
    "exact": 0.8,
    "same_place_levels": 0.75,
    "dominant_city": 0.75,
    "ambiguous_best": 0.55,
    "parent_fallback": 0.4,
}
# Matched only on the consonant skeleton (names.skeleton_key) - a different
# romanization of the same name, or a different name that happens to share
# its consonants.
_FUZZY_FACTOR = 0.8
# Matched only on a leading part of the mention, inside its parent.
_PARTIAL_FACTOR = 0.75
# A match found only by leaving the hinted country behind is less certain.
_OUTSIDE_HINTED_COUNTRY_FACTOR = 0.8


@dataclass(frozen=True)
class Resolution:
    place: Place | None
    method: str
    confidence: float

    @property
    def place_key(self) -> str | None:
        return self.place.place_key if self.place else None


_COUNTRY_CODES_BY_NAME = {name.lower(): code for code, name in COUNTRIES.items()}


def country_code(hint) -> str | None:
    """An ISO alpha-2 code for a country hint in English, Arabic, or as a
    code / common alias - None when it isn't recognizably a country."""
    text = str(hint or "").strip()
    if not text:
        return None
    if len(text) == 2 and text.upper() in COUNTRIES:
        return text.upper()
    return _COUNTRY_CODES_BY_NAME.get(text.lower()) or resolve_country_alias(text) or resolve_arabic_country(text)


def _rank(place: Place) -> tuple[int, int]:
    return (_AMBIGUITY_PREFERENCE.index(place.level), -(place.population or 0))


class Geocoder:
    def __init__(self, places: list[Place], overrides: dict[tuple[str, str, str], str | None] | None = None,
                 dataset_ids: dict[str, int] | None = None):
        self._by_key = {place.place_key: place for place in places}
        self._by_name: dict[str, list[Place]] = {}
        self._by_skeleton: dict[str, list[Place]] = {}
        for place in places:
            for key in place.name_keys():
                self._by_name.setdefault(key, []).append(place)
            for key in place.skeleton_keys():
                self._by_skeleton.setdefault(key, []).append(place)
        self._overrides = dict(overrides or {})
        # {country_code: active dataset id} - what a stored resolution
        # records as the gazetteer version it was resolved against.
        self.dataset_ids = dict(dataset_ids or {})

    @classmethod
    def load(cls) -> "Geocoder":
        datasets, places = gazetteer.load_active_places()
        return cls(
            places,
            _load_overrides() if datasets else {},
            {dataset["country_code"]: dataset["id"] for dataset in datasets},
        )

    def dataset_id_for(self, place: Place | None) -> int | None:
        if not place:
            return None
        if gazetteer.is_custom_key(place.place_key):
            return self.dataset_ids.get(gazetteer.CUSTOM_DATASET_CODE)
        return self.dataset_ids.get(place.country_code)

    @property
    def is_empty(self) -> bool:
        return not self._by_key

    def place(self, place_key: str | None) -> Place | None:
        return self._by_key.get(place_key) if place_key else None

    def ancestors(self, place: Place) -> list[Place]:
        chain, seen = [], {place.place_key}
        current = self.place(place.parent_key)
        while current and current.place_key not in seen:
            chain.append(current)
            seen.add(current.place_key)
            current = self.place(current.parent_key)
        return chain

    def display_label(self, place: Place, locale: str = "en") -> str:
        """"Hadda, Sanaa" - a place below city level plus the city it is in
        (or, failing that, its governorate), which is what makes a
        neighborhood name recognizable on a map. Cities, governorates and
        countries stand alone."""
        label = place.label(locale)
        if place.level in ("neighborhood", "village", "district", "landmark"):
            ancestors = self.ancestors(place)
            for level in ("city", "governorate"):
                for ancestor in ancestors:
                    if ancestor.level == level and ancestor.label(locale) != label:
                        separator = "، " if locale == "ar" else ", "
                        return f"{label}{separator}{ancestor.label(locale)}"
        return label

    def resolve(self, mention, parent_hint=None, country_hint=None) -> Resolution:
        mention_key = names.name_key(mention)
        if not mention_key:
            return Resolution(None, "empty", 0.0)
        parent_key = names.name_key(parent_hint)
        country = country_code(country_hint)

        overridden = self._override(country, mention_key, parent_key)
        if overridden is not None:
            return overridden

        exact = self._by_name.get(mention_key, [])
        fuzzy = [place for place in self._by_skeleton.get(names.skeleton_key(mention), []) if place not in exact]
        if country:
            exact_in = [place for place in exact if place.country_code == country]
            fuzzy_in = [place for place in fuzzy if place.country_code == country]
            if not exact_in and not fuzzy_in and (exact or fuzzy):
                resolution = self._resolve_candidates(exact, fuzzy, parent_key, None, mention_key)
                if resolution.place:
                    return Resolution(resolution.place, resolution.method,
                                      round(resolution.confidence * _OUTSIDE_HINTED_COUNTRY_FACTOR, 3))
                return resolution
            exact, fuzzy = exact_in, fuzzy_in
        return self._resolve_candidates(exact, fuzzy, parent_key, country, mention_key)

    def _override(self, country, mention_key, parent_key) -> Resolution | None:
        for key in ((country or "", mention_key, parent_key), (country or "", mention_key, ""),
                    ("", mention_key, parent_key), ("", mention_key, "")):
            if key not in self._overrides:
                continue
            place_key = self._overrides[key]
            if place_key is None:
                return Resolution(None, "override_not_a_place", CONFIDENCE["override"])
            place = self.place(place_key)
            # A place a gazetteer refresh dropped falls through to normal
            # resolution rather than silently resolving to nothing.
            if place:
                return Resolution(place, "override", CONFIDENCE["override"])
        return None

    def _parents(self, parent_key: str, country: str | None) -> list[Place]:
        """The places the parent hint may mean, most plausible first. When
        the hint settles on its own ("Sanaa" -> the capital), only that
        place and its same-place siblings (Sanaa governorate) are parents -
        so a village elsewhere that happens to be called Sanaa can't pull
        in its own neighborhoods. Otherwise every candidate, in
        ambiguity-preference order."""
        if not parent_key:
            return []
        parents = [place for place in self._by_name.get(parent_key, []) if place.level != "neighborhood"]
        if country:
            parents = [place for place in parents if place.country_code == country] or parents
        if not parents:
            return []
        settled = self._bare(parents, fuzzy=False).place
        if settled:
            parents = [place for place in parents
                       if place is settled or distance_km(place.lat, place.lon, settled.lat, settled.lon) <= _SAME_PLACE_KM]
        return sorted(parents, key=_rank)

    def _inside(self, place: Place, parent: Place) -> bool:
        if place.place_key == parent.place_key:
            return False
        if any(ancestor.place_key == parent.place_key for ancestor in self.ancestors(place)):
            return True
        limit = _INSIDE_KM.get(parent.level)
        return limit is not None and LEVELS.index(place.level) > LEVELS.index(parent.level) \
            and distance_km(place.lat, place.lon, parent.lat, parent.lon) <= limit

    def _pick_inside(self, inside: list[Place], parent: Place, prefix: str, factor: float) -> Resolution:
        if len(inside) == 1:
            return Resolution(inside[0], f"{prefix}_in_parent", round(CONFIDENCE["exact_in_parent"] * factor, 3))

        # Several inside the parent: one the gazetteer links to that parent
        # first, then the most specific ("Hadda" the neighborhood over the
        # district named after it), then the nearest to the parent.
        def key(place):
            linked = any(ancestor.place_key == parent.place_key for ancestor in self.ancestors(place))
            return (not linked, -LEVELS.index(place.level),
                    distance_km(place.lat, place.lon, parent.lat, parent.lon))

        return Resolution(sorted(inside, key=key)[0], f"{prefix}_in_parent_ambiguous",
                          round(CONFIDENCE["exact_in_parent_ambiguous"] * factor, 3))

    def _resolve_candidates(self, exact: list[Place], fuzzy: list[Place], parent_key: str,
                            country: str | None, mention_key: str = "") -> Resolution:
        parents = self._parents(parent_key, country)
        if parents:
            # Exact names before skeleton matches, the most plausible parent
            # first: the first parent anything is found inside decides.
            for candidates, prefix, factor in ((exact, "exact", 1.0), (fuzzy, "fuzzy", _FUZZY_FACTOR)):
                for parent in parents:
                    inside = [place for place in candidates if self._inside(place, parent)]
                    if inside:
                        return self._pick_inside(inside, parent, prefix, factor)
            # A mention that ran on past the name ("صالة بسماع" - "Salah"
            # plus the next word of the sentence): its longest leading part
            # that names a place inside the parent.
            tokens = mention_key.split()
            for size in range(len(tokens) - 1, 0, -1):
                shorter = " ".join(tokens[:size])
                if len(shorter.replace(" ", "")) < 3:
                    break
                candidates = [place for place in self._by_name.get(shorter, [])
                              if not country or place.country_code == country]
                for parent in parents:
                    inside = [place for place in candidates if self._inside(place, parent)]
                    if inside:
                        return self._pick_inside(inside, parent, "partial", _PARTIAL_FACTOR)
            # The name isn't in the gazetteer inside that parent (common for
            # small neighborhoods): place it at the parent, flagged as such,
            # instead of at a same-named place elsewhere.
            return Resolution(parents[0], "parent_fallback", CONFIDENCE["parent_fallback"])

        if exact:
            return self._bare(exact, fuzzy=False)
        if fuzzy:
            return self._bare(fuzzy, fuzzy=True)
        return Resolution(None, "no_match", 0.0)

    def _bare(self, candidates: list[Place], *, fuzzy: bool) -> Resolution:
        """A name with no parent to place it in."""
        prefix, factor = ("fuzzy_", _FUZZY_FACTOR) if fuzzy else ("", 1.0)

        def result(place, method):
            return Resolution(place, f"{prefix}{method}", round(CONFIDENCE[method] * factor, 3))

        if len(candidates) == 1:
            return result(candidates[0], "exact")
        ranked = sorted(candidates, key=_rank)
        top = ranked[0]
        if all(distance_km(top.lat, top.lon, place.lat, place.lon) <= _SAME_PLACE_KM for place in ranked[1:]):
            return result(top, "same_place_levels")
        near = [place for place in ranked if distance_km(top.lat, top.lon, place.lat, place.lon) <= _SAME_PLACE_KM]
        far = [place for place in ranked if place not in near]
        # Weighed as a cluster: Sa'dah the city has 52k people, but it is the
        # seat of the 838k governorate of the same name - together they
        # outweigh a far-off district called As Saddah.
        weight = max((place.population or 0) for place in near)
        if top.level in ("city", "governorate", "country") and weight and \
                weight >= _DOMINANT_POPULATION_RATIO * max((place.population or 0) for place in far):
            if top.level == "city" and weight >= _MAJOR_CITY_POPULATION:
                return result(top, "dominant_city")
            return result(top, "ambiguous_best")
        return Resolution(None, f"{prefix}ambiguous", 0.0)


_shared_lock = threading.Lock()
# Held for a whole build, so a caller arriving mid-build (an analysis run
# while warm_shared_geocoder() is still indexing) waits for that build
# instead of starting a second one.
_build_lock = threading.Lock()
_shared: dict = {"signature": None, "geocoder": None}


def _signature() -> tuple | None:
    """What a cached Geocoder was built from: the active dataset ids plus
    the overrides table's size and latest edit. Two cheap reads, re-checked
    on every shared_geocoder() call, so an import or an override made from
    another process shows up without a restart."""
    if not config.DATABASE_URL:
        return None
    datasets = gazetteer.active_datasets()
    try:
        row = db.fetch_one("select count(*) as n, max(updated_at) as latest from geo_place_overrides") or {}
    except Exception:
        logger.warning("_signature() failed; using fallback", exc_info=True)
        row = {}
    return (tuple(sorted(dataset["id"] for dataset in datasets)), row.get("n"), str(row.get("latest")))


def shared_geocoder() -> Geocoder:
    """A Geocoder reused across calls while nothing it was built from has
    changed - building one indexes every name of every place in the region,
    far too slow to repeat per article in an analysis run."""
    signature = _signature()

    def cached():
        with _shared_lock:
            if _shared["geocoder"] is not None and _shared["signature"] == signature:
                return _shared["geocoder"]
        return None

    geocoder = cached()
    if geocoder is not None:
        return geocoder
    with _build_lock:
        geocoder = cached()
        if geocoder is not None:
            return geocoder
        geocoder = Geocoder.load()
        with _shared_lock:
            _shared.update(signature=signature, geocoder=geocoder)
    return geocoder


def warm_shared_geocoder() -> threading.Thread | None:
    """Builds shared_geocoder() in a background thread, so the first
    analysis run, re-resolve or backfill after a restart doesn't pay for
    indexing the whole gazetteer. Nothing to do without one imported."""
    if not config.DATABASE_URL or not gazetteer.active_datasets():
        return None

    def build():
        started = time.monotonic()
        try:
            geocoder = shared_geocoder()
        except Exception:
            logger.warning("Warming the shared geocoder failed; it builds on first use instead.", exc_info=True)
            return
        logger.info("Shared geocoder ready: %d places in %.1fs.", len(geocoder._by_key), time.monotonic() - started)

    thread = threading.Thread(target=build, name="geocoder-warmup", daemon=True)
    thread.start()
    return thread


def clear_shared_geocoder() -> None:
    with _shared_lock:
        _shared.update(signature=None, geocoder=None)


def _load_overrides() -> dict[tuple[str, str, str], str | None]:
    if not config.DATABASE_URL:
        return {}
    try:
        rows = db.fetch_all(
            "select country_code, normalized_mention, normalized_parent, place_key from geo_place_overrides"
        )
    except Exception:
        logger.warning("_load_overrides() failed; using fallback", exc_info=True)
        return {}
    return {
        (row.get("country_code") or "", row["normalized_mention"], row.get("normalized_parent") or ""): row.get("place_key")
        for row in rows or []
    }
