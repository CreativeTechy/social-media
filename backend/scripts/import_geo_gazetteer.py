#!/usr/bin/env python3
"""Import offline gazetteers from local GeoNames / OSM files, one or more
countries per run.

Operator-run tooling, never called by the running app - see
services/geo/gazetteer.py's module docstring for where the files come from.
Unlike scripts/import_iffy_dataset.py this never downloads anything: the
operator fetches the files once and points this at them - or runs
scripts/setup_geo_data.py, which downloads them and calls this.

Usage (from backend/):
    # one country
    python scripts/import_geo_gazetteer.py --country YE --geonames YE.zip --osm yemen-latest.osm.pbf

    # a combined OSM extract (Geofabrik's gcc-states): every OSM place is
    # assigned to the country of its nearest GeoNames place
    python scripts/import_geo_gazetteer.py --country SA --country AE --country OM \\
        --country QA --country BH --country KW \\
        --geonames SA.zip --geonames AE.zip --geonames OM.zip \\
        --geonames QA.zip --geonames BH.zip --geonames KW.zip \\
        --osm gcc-states-latest.osm.pbf

Each country is versioned and activated separately; countries not named in
this run and operator overrides (geo_place_overrides) are untouched.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import sys
import zipfile

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402,F401 - loads backend/.env before migration/database access
import migrate  # noqa: E402
from services.geo.gazetteer import (  # noqa: E402
    MINIMUM_PLACES,
    assign_osm_countries,
    build_country_places,
    import_places,
    parse_geonames,
    parse_osm_geojson,
    parse_osm_pbf,
)


def _read_osm(path: Path):
    """OSM place nodes from a Geofabrik .osm.pbf (read directly) or an
    `osmium export` GeoJSON."""
    if path.name.lower().endswith(".pbf"):
        return parse_osm_pbf(path)
    return parse_osm_geojson(json.loads(path.read_text(encoding="utf-8")))


def _geonames_lines(path: Path, countries: list[str]) -> list[str]:
    if path.suffix.lower() != ".zip":
        with path.open(encoding="utf-8") as handle:
            return list(handle)
    with zipfile.ZipFile(path) as archive:
        wanted = {f"{country}.txt" for country in countries} | {"allCountries.txt"}
        members = [member for member in archive.namelist() if member in wanted]
        if not members:
            raise ValueError(f"{path.name} has no dump for {', '.join(countries)} - is it the right file?")
        lines = []
        for member in members:
            with archive.open(member) as handle:
                lines.extend(io.TextIOWrapper(handle, encoding="utf-8"))
        return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Import offline gazetteers into Postgres.")
    parser.add_argument("--country", required=True, action="append",
                        help="ISO 3166-1 alpha-2 code, e.g. YE; repeatable.")
    parser.add_argument("--geonames", type=Path, action="append", default=[],
                        help="GeoNames dump (YE.zip, YE.txt or allCountries.zip); repeatable.")
    parser.add_argument("--osm", type=Path, action="append", default=[],
                        help="OSM extract: a Geofabrik .osm.pbf, or an osmium-exported GeoJSON; repeatable.")
    args = parser.parse_args(argv)
    countries = sorted({code.strip().upper() for code in args.country if code.strip()})
    if not args.geonames and not args.osm:
        parser.error("give at least one of --geonames / --osm")
    if args.osm and not args.geonames and len(countries) > 1:
        parser.error("several --country values need --geonames to tell OSM places apart by country")

    geonames_places, sources = [], {country: [] for country in countries}
    for path in args.geonames:
        parsed = parse_geonames(_geonames_lines(path, countries), countries)
        geonames_places.extend(parsed)
        for country in countries:
            count = sum(1 for place in parsed if place.country_code == country)
            if count:
                sources[country].append({"kind": "geonames", "file": path.name, "places": count})

    osm_places, osm_dropped = [], 0
    for path in args.osm:
        parsed = _read_osm(path)
        if geonames_places:
            parsed, dropped = assign_osm_countries(parsed, geonames_places)
            osm_dropped += dropped
        else:
            for place in parsed:
                place.country_code = countries[0]
        osm_places.extend(parsed)
        for country in countries:
            count = sum(1 for place in parsed if place.country_code == country)
            if count:
                sources[country].append({"kind": "osm", "file": path.name, "places": count})

    by_country = build_country_places(geonames_places, osm_places)
    # Checked for every country up front: import_places() commits one
    # country at a time, so a bad file for the last one would otherwise
    # leave the earlier ones already swapped in.
    short = [f"{country} ({len(by_country.get(country, []))})" for country in countries
             if len(by_country.get(country, [])) < MINIMUM_PLACES]
    if short:
        raise ValueError(f"Too few places to import for: {', '.join(short)}; nothing was imported.")
    applied = migrate.run()
    results = [
        import_places(country, by_country.get(country, []), sources=sources[country])
        for country in countries
    ]
    if applied:
        print("Applied migrations: " + ", ".join(applied))
    print(json.dumps({"imported": results, "osm_places_outside_imported_countries": osm_dropped},
                     indent=2, sort_keys=True))
    print("Attribution: GeoNames (CC BY 4.0) and/or OpenStreetMap contributors (ODbL).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
