"""Search the active gazetteer by name - the Articles page's place filter
picker and the news map's "Pick location" search
(`GET /api/projects/{id}/places?q=`)."""

from __future__ import annotations

import db
from services.articles.store import _table_exists

PLACE_SEARCH_LIMIT = 20
# The levels worth filtering on as an area - a single landmark is too narrow,
# and every level above it can hold event sites.
PLACE_SEARCH_LEVELS = ("country", "governorate", "district", "city", "village", "neighborhood")


def search_places(query: str, limit: int = PLACE_SEARCH_LIMIT) -> list[dict]:
    """Gazetteer places whose English/Arabic/local name contains `query`,
    largest first. Empty with no gazetteer."""
    query = str(query or "").strip()
    if len(query) < 2 or not _table_exists("geo_places"):
        return []
    from services.geo import gazetteer
    from services.geo.geocoder import Geocoder
    pattern = f"%{query}%"
    rows = db.fetch_all(
        """
        select place_key, level, country_code
        from geo_places
        where dataset_id in (select id from geo_gazetteer_datasets where active = true)
          and level = any(%s)
          and (name ilike %s or name_en ilike %s or name_ar ilike %s)
        order by array_position(%s::text[], level), population desc nulls last, name
        limit %s
        """,
        (list(PLACE_SEARCH_LEVELS), pattern, pattern, pattern, list(PLACE_SEARCH_LEVELS), int(limit)),
    ) or []
    geocoder = Geocoder(gazetteer.active_places_with_ancestors([row["place_key"] for row in rows]))
    results = []
    for row in rows:
        place = geocoder.place(row["place_key"])
        if place:
            results.append({
                "place_key": place.place_key, "level": place.level, "country_code": place.country_code,
                "label": geocoder.display_label(place), "label_ar": geocoder.display_label(place, "ar"),
                # The news map's "Pick location" search flies to it.
                "lat": place.lat, "lon": place.lon,
            })
    return results
