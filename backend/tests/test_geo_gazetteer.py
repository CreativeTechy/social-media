import os
from contextlib import contextmanager
import threading
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.geo import gazetteer, names
from services.geo import geocoder as geocoder_module
from services.geo.geocoder import Geocoder, country_code


def geonames_row(geonameid, name, lat, lon, fclass, fcode, admin1="", admin2="", population=0,
                 alternates="", country="YE"):
    """One line of a GeoNames country dump, 19 tab-separated columns."""
    columns = [
        str(geonameid), name, name, alternates, str(lat), str(lon), fclass, fcode, country, "",
        admin1, admin2, "", "", str(population), "", "", "Asia/Aden", "2024-01-01",
    ]
    return "\t".join(columns) + "\n"


YEMEN_GEONAMES = [
    geonames_row(69543, "Yemen", 15.5, 47.5, "A", "PCLI", population=28000000, alternates="اليمن,Republic of Yemen"),
    geonames_row(6201193, "Amanat al Asimah", 15.35, 44.2, "A", "ADM1", admin1="26", alternates="أمانة العاصمة"),
    geonames_row(71334, "Sanaa", 15.65, 44.0, "A", "ADM1", admin1="25", alternates="Sana'a Governorate,محافظة صنعاء"),
    geonames_row(415187, "Aden", 12.9, 45.0, "A", "ADM1", admin1="02", alternates="محافظة عدن"),
    geonames_row(71137, "Sanaa", 15.3547, 44.2067, "P", "PPLC", admin1="26", population=1937451,
                 alternates="Sana'a,Sana,صنعاء,SAH"),
    geonames_row(415189, "Aden", 12.7794, 45.0367, "P", "PPLA", admin1="02", population=550602, alternates="عدن"),
    geonames_row(900001, "Hadda", 13.9, 44.1, "P", "PPL", admin1="11", population=300),
    geonames_row(900002, "Aden", 14.2, 43.6, "P", "PPL", admin1="11", population=120),
    geonames_row(900003, "Old Hamlet", 14.0, 44.0, "P", "PPLQ", admin1="11"),
    geonames_row(900004, "Riyadh", 24.68, 46.72, "P", "PPLC", admin1="10", population=4205961, country="SA"),
]

YEMEN_OSM = {
    "type": "FeatureCollection",
    "features": [
        # The same Sanaa GeoNames already has - must merge, not duplicate.
        {"type": "Feature", "id": "n100", "geometry": {"type": "Point", "coordinates": [44.21, 15.35]},
         "properties": {"place": "city", "name": "صنعاء", "name:en": "Sanaa", "name:ar": "صنعاء", "alt_name": "Sana'a City"}},
        {"type": "Feature", "id": "n200", "geometry": {"type": "Point", "coordinates": [44.186, 15.315]},
         "properties": {"place": "suburb", "name": "حدة", "name:en": "Haddah", "name:ar": "حدة"}},
        {"type": "Feature", "id": "n300", "geometry": {"type": "Point", "coordinates": [44.21, 15.43]},
         "properties": {"place": "neighbourhood", "name": "الروضة", "name:en": "Ar Rawdah"}},
        {"type": "Feature", "id": "n400", "geometry": {"type": "Point", "coordinates": [44.10, 15.50]},
         "properties": {"place": "locality", "name": "Not a settlement"}},
        {"type": "Feature", "id": "n500", "geometry": {"type": "Point", "coordinates": [44.10, 15.50]},
         "properties": {"place": "suburb"}},
        # Far from every city: no parent rather than the wrong one.
        {"type": "Feature", "id": "n600", "geometry": {"type": "Point", "coordinates": [48.5, 16.5]},
         "properties": {"place": "quarter", "name": "Remote Quarter"}},
    ],
}

SAUDI_PLACES = [
    gazetteer.Place("geonames:108410", "city", "Riyadh", "SA", 24.6877, 46.7219, name_ar="الرياض", population=4205961),
    gazetteer.Place("osm:n900", "neighborhood", "الروضة", "SA", 24.73, 46.77, name_en="Al Rawdah",
                    parent_key="geonames:108410"),
]


def build_yemen():
    return gazetteer.build_places(
        gazetteer.parse_geonames(YEMEN_GEONAMES, "YE"),
        gazetteer.parse_osm_geojson(YEMEN_OSM, "YE"),
    )


def by_key(places):
    return {place.place_key: place for place in places}


class NameKeyTests(unittest.TestCase):
    def test_romanizations_of_sanaa_share_a_key(self):
        keys = {names.name_key(value) for value in ("Sanaa", "Sana'a", "Sana", "Ṣanʿāʾ", "SANAA")}
        self.assertEqual(keys, {"sana"})

    def test_latin_article_hyphens_and_trailing_h_are_folded(self):
        self.assertEqual(names.name_key("Al-Rawdah"), names.name_key("Ar Rawda"))
        self.assertEqual(names.name_key("Haddah"), names.name_key("Hadda"))

    def test_arabic_article_diacritics_and_generic_words_are_folded(self):
        self.assertEqual(names.name_key("الرَّوْضَة"), names.name_key("حي الروضة"))
        self.assertEqual(names.name_key("العاصمة صنعاء"), names.name_key("صنعاء"))

    def test_generic_words_are_dropped_only_when_something_else_remains(self):
        self.assertEqual(names.name_key("the capital, Sanaa"), "sana")
        self.assertEqual(names.name_key("Haddah district"), names.name_key("Hadda"))
        self.assertEqual(names.name_key("City"), "city")

    def test_blank_input_has_no_key(self):
        self.assertEqual(names.name_key(None), "")
        self.assertEqual(names.name_key("  - "), "")

    def test_indexable_names_skip_codes_and_other_scripts(self):
        self.assertTrue(names.is_indexable_name("Sana'a"))
        self.assertTrue(names.is_indexable_name("صنعاء"))
        self.assertFalse(names.is_indexable_name("SAH"))
        self.assertFalse(names.is_indexable_name("Сана"))
        self.assertFalse(names.is_indexable_name("x"))


class ParseGeonamesTests(unittest.TestCase):
    def setUp(self):
        self.places = by_key(gazetteer.parse_geonames(YEMEN_GEONAMES, "YE"))

    def test_feature_codes_map_to_levels(self):
        self.assertEqual(self.places["geonames:69543"].level, "country")
        self.assertEqual(self.places["geonames:71334"].level, "governorate")
        self.assertEqual(self.places["geonames:71137"].level, "city")
        self.assertEqual(self.places["geonames:900001"].level, "village")

    def test_abandoned_places_and_other_countries_are_skipped(self):
        self.assertNotIn("geonames:900003", self.places)
        self.assertNotIn("geonames:900004", self.places)

    def test_arabic_alternate_becomes_name_ar_and_codes_are_not_indexed(self):
        sanaa = self.places["geonames:71137"]
        self.assertEqual(sanaa.name_ar, "صنعاء")
        self.assertNotIn("SAH", sanaa.alt_names)
        self.assertEqual(sanaa.population, 1937451)

    def test_bytes_lines_from_a_zip_member_parse_too(self):
        places = gazetteer.parse_geonames([line.encode("utf-8") for line in YEMEN_GEONAMES], "ye")
        self.assertEqual(len(places), len(self.places))


class ParseOsmTests(unittest.TestCase):
    def setUp(self):
        self.places = by_key(gazetteer.parse_osm_geojson(YEMEN_OSM, "YE"))

    def test_place_tags_map_to_levels_and_unknown_or_unnamed_are_skipped(self):
        self.assertEqual(self.places["osm:n200"].level, "neighborhood")
        self.assertEqual(self.places["osm:n300"].level, "neighborhood")
        self.assertEqual(self.places["osm:n100"].level, "city")
        self.assertNotIn("osm:n400", self.places)
        self.assertNotIn("osm:n500", self.places)

    def test_geojson_coordinates_are_lon_lat(self):
        hadda = self.places["osm:n200"]
        self.assertAlmostEqual(hadda.lat, 15.315)
        self.assertAlmostEqual(hadda.lon, 44.186)

    def test_arabic_name_falls_back_to_an_arabic_primary_name(self):
        self.assertEqual(self.places["osm:n300"].name_ar, "الروضة")
        self.assertEqual(self.places["osm:n200"].name_en, "Haddah")

    def test_at_id_property_is_used_when_present(self):
        payload = {"features": [{"geometry": {"type": "Point", "coordinates": [1, 2]},
                                 "properties": {"@id": "n7", "place": "town", "name": "X Town"}}]}
        self.assertEqual(gazetteer.parse_osm_geojson(payload, "YE")[0].place_key, "osm:n7")


class ParseOsmPbfTests(unittest.TestCase):
    def test_reads_place_nodes_straight_from_a_pbf_like_the_geojson_path(self):
        try:
            import osmium
        except ImportError:
            self.skipTest("pyosmium not installed")
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "places.osm.pbf"
            writer = osmium.SimpleWriter(str(path))
            try:
                writer.add_node(osmium.osm.mutable.Node(id=200, location=(44.186, 15.315),
                                                        tags={"place": "suburb", "name": "حدة", "name:en": "Haddah"}))
                writer.add_node(osmium.osm.mutable.Node(id=300, location=(44.21, 15.43), tags={"amenity": "cafe", "name": "Cafe"}))
                writer.add_node(osmium.osm.mutable.Node(id=400, location=(44.1, 15.5), tags={"place": "locality", "name": "Field"}))
            finally:
                writer.close()
            places = gazetteer.parse_osm_pbf(path, "YE")

        self.assertEqual([place.place_key for place in places], ["osm:n200"])
        hadda = places[0]
        self.assertEqual((hadda.level, hadda.name_ar, hadda.name_en, hadda.country_code), ("neighborhood", "حدة", "Haddah", "YE"))
        self.assertAlmostEqual(hadda.lat, 15.315, places=5)


class BuildPlacesTests(unittest.TestCase):
    def setUp(self):
        self.places = by_key(build_yemen())

    def test_osm_copy_of_a_geonames_city_is_merged_into_it(self):
        self.assertNotIn("osm:n100", self.places)
        self.assertIn("Sana'a City", self.places["geonames:71137"].alt_names)

    def test_cities_link_to_their_governorate_by_admin1(self):
        self.assertEqual(self.places["geonames:71137"].parent_key, "geonames:6201193")
        self.assertEqual(self.places["geonames:6201193"].parent_key, "geonames:69543")

    def test_neighborhoods_link_to_the_nearest_city(self):
        self.assertEqual(self.places["osm:n200"].parent_key, "geonames:71137")
        self.assertEqual(self.places["osm:n300"].parent_key, "geonames:71137")

    def test_a_neighborhood_far_from_every_city_has_no_parent(self):
        self.assertIsNone(self.places["osm:n600"].parent_key)

    def test_unlinked_osm_settlement_inherits_its_neighbors_governorate(self):
        places = gazetteer.build_places(
            gazetteer.parse_geonames(YEMEN_GEONAMES, "YE"),
            [gazetteer.Place("osm:n700", "village", "Bani Hushaysh", "YE", 15.40, 44.30)],
        )
        self.assertEqual(by_key(places)["osm:n700"].parent_key, "geonames:6201193")


GULF_GEONAMES = [
    geonames_row(108410, "Riyadh", 24.6877, 46.7219, "P", "PPLC", admin1="10", population=4205961, country="SA"),
    geonames_row(105343, "Riyadh Region", 24.0, 45.5, "A", "ADM1", admin1="10", country="SA"),
    geonames_row(292223, "Dubai", 25.0772, 55.3093, "P", "PPLA", admin1="03", population=3478300, country="AE"),
    geonames_row(292224, "Dubai Emirate", 25.0, 55.3, "A", "ADM1", admin1="03", country="AE"),
]

# One combined extract the way Geofabrik ships gcc-states: no country on
# any feature.
GULF_OSM = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "id": "n10", "geometry": {"type": "Point", "coordinates": [46.77, 24.73]},
         "properties": {"place": "suburb", "name": "الروضة", "name:en": "Al Rawdah"}},
        {"type": "Feature", "id": "n20", "geometry": {"type": "Point", "coordinates": [55.27, 25.20]},
         "properties": {"place": "suburb", "name": "Al Rawdah"}},
        # Muscat - inside the extract, but Oman isn't part of this import.
        {"type": "Feature", "id": "n30", "geometry": {"type": "Point", "coordinates": [58.4, 23.6]},
         "properties": {"place": "suburb", "name": "Ruwi"}},
    ],
}


class CombinedExtractTests(unittest.TestCase):
    def setUp(self):
        self.geonames = gazetteer.parse_geonames(GULF_GEONAMES, ["SA", "AE"])
        self.osm = gazetteer.parse_osm_geojson(GULF_OSM)

    def test_parse_geonames_takes_several_countries(self):
        self.assertEqual({place.country_code for place in self.geonames}, {"SA", "AE"})
        self.assertEqual(gazetteer.parse_geonames(GULF_GEONAMES, "ae")[0].country_code, "AE")

    def test_osm_places_without_a_country_get_their_nearest_geonames_country(self):
        self.assertEqual({place.country_code for place in self.osm}, {""})
        assigned, dropped = gazetteer.assign_osm_countries(self.osm, self.geonames)
        self.assertEqual({place.place_key: place.country_code for place in assigned},
                         {"osm:n10": "SA", "osm:n20": "AE"})
        self.assertEqual(dropped, 1)

    def test_country_assignment_ignores_country_centroids(self):
        # A country row's point is a centroid, often far from any real
        # place - it must not pull border-area places into that country.
        geonames = [*self.geonames, gazetteer.Place("geonames:286963", "country", "Oman", "OM", 23.6, 58.4)]
        _, dropped = gazetteer.assign_osm_countries(self.osm, geonames)
        self.assertEqual(dropped, 1)

    def test_each_country_is_merged_and_linked_on_its_own(self):
        assigned, _ = gazetteer.assign_osm_countries(self.osm, self.geonames)
        by_country = gazetteer.build_country_places(self.geonames, assigned)
        self.assertEqual(set(by_country), {"SA", "AE"})
        places = by_key([*by_country["SA"], *by_country["AE"]])
        self.assertEqual(places["osm:n10"].parent_key, "geonames:108410")
        self.assertEqual(places["osm:n20"].parent_key, "geonames:292223")
        self.assertTrue(all(place.country_code == "AE" for place in by_country["AE"]))

    def test_geocoder_tells_the_two_rawdahs_apart_after_a_combined_import(self):
        assigned, _ = gazetteer.assign_osm_countries(self.osm, self.geonames)
        by_country = gazetteer.build_country_places(self.geonames, assigned)
        geocoder = Geocoder([place for places in by_country.values() for place in places])
        self.assertEqual(geocoder.resolve("Rawdah", parent_hint="Dubai").place_key, "osm:n20")
        self.assertEqual(geocoder.resolve("Rawdah", country_hint="Saudi Arabia").place_key, "osm:n10")


class FakeCursor:
    def __init__(self):
        self.executed = []
        self.many = []

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))

    def fetchone(self):
        return {"id": 42}

    def executemany(self, query, rows):
        self.many.append((" ".join(query.split()), list(rows)))


class ImportPlacesTests(unittest.TestCase):
    def test_too_few_places_fails_loudly_without_touching_the_database(self):
        with patch("services.geo.gazetteer.db.transaction") as mock_transaction:
            with self.assertRaises(ValueError):
                gazetteer.import_places("YE", build_yemen()[:2], sources=[])
        mock_transaction.assert_not_called()

    def test_import_deactivates_only_that_country_and_writes_every_place(self):
        cursor = FakeCursor()

        @contextmanager
        def transaction():
            yield cursor

        places = build_yemen()
        with patch("services.geo.gazetteer.db.transaction", transaction):
            result = gazetteer.import_places("ye", places, sources=[{"kind": "geonames"}, {"kind": "osm"}],
                                             minimum_places=1)

        deactivate_query, deactivate_params = cursor.executed[0]
        self.assertIn("set active = false where country_code = %s", deactivate_query)
        self.assertEqual(deactivate_params, ("YE",))
        self.assertEqual(len(cursor.many[0][1]), len(places))
        self.assertEqual(result["places_imported"], len(places))
        self.assertTrue(result["version"].startswith("ye-"))
        self.assertEqual(result["by_level"]["neighborhood"], 3)
        insert_params = cursor.executed[1][1]
        self.assertIn("ODbL", insert_params[3])
        self.assertIn("GeoNames", insert_params[3])

    def test_same_places_produce_the_same_version(self):
        cursor = FakeCursor()

        @contextmanager
        def transaction():
            yield cursor

        with patch("services.geo.gazetteer.db.transaction", transaction):
            first = gazetteer.import_places("YE", build_yemen(), sources=[], minimum_places=1)
            second = gazetteer.import_places("YE", build_yemen(), sources=[], minimum_places=1)
        self.assertEqual(first["version"], second["version"])


class LoadActivePlacesTests(unittest.TestCase):
    def setUp(self):
        gazetteer.clear_cache()

    def tearDown(self):
        gazetteer.clear_cache()

    def test_no_database_configured_loads_nothing(self):
        with patch("services.geo.gazetteer.config.DATABASE_URL", ""), \
             patch("services.geo.gazetteer.db.fetch_all") as mock_fetch_all:
            self.assertEqual(gazetteer.load_active_places(), ([], []))
        mock_fetch_all.assert_not_called()

    def test_places_are_cached_per_dataset_id(self):
        row = {"place_key": "geonames:1", "level": "city", "name": "Sanaa", "name_ar": None, "name_en": "Sanaa",
               "alt_names": ["Sana'a"], "country_code": "YE", "parent_key": None, "lat": 15.3, "lon": 44.2,
               "population": 1}
        fetch_all = MagicMock(side_effect=lambda query, params=None: (
            [{"id": 7, "country_code": "YE", "version": "ye-1"}] if "geo_gazetteer_datasets" in query else [row]
        ))
        with patch("services.geo.gazetteer.config.DATABASE_URL", "postgresql://x"), \
             patch("services.geo.gazetteer.db.fetch_all", fetch_all):
            _, first = gazetteer.load_active_places()
            _, second = gazetteer.load_active_places()
        self.assertEqual([place.name for place in first], ["Sanaa"])
        self.assertEqual(first, second)
        place_queries = [call for call in fetch_all.call_args_list if "from geo_places" in call.args[0]]
        self.assertEqual(len(place_queries), 1)


class ActivePlacesWithAncestorsTests(unittest.TestCase):
    """What the news map reads instead of the whole indexed gazetteer."""

    def _fake_fetch_all(self, places):
        rows = {
            place.place_key: {
                "place_key": place.place_key, "level": place.level, "name": place.name, "name_ar": place.name_ar,
                "name_en": place.name_en, "alt_names": place.alt_names, "country_code": place.country_code,
                "parent_key": place.parent_key, "lat": place.lat, "lon": place.lon, "population": place.population,
            }
            for place in places
        }
        return MagicMock(side_effect=lambda query, params=None: [rows[key] for key in params[0] if key in rows])

    def test_fetches_the_places_and_their_parent_chain_only(self):
        places = build_yemen()
        fetch_all = self._fake_fetch_all(places)
        with patch("services.geo.gazetteer.config.DATABASE_URL", "postgresql://x"),              patch("services.geo.gazetteer.db.fetch_all", fetch_all):
            found = gazetteer.active_places_with_ancestors({"osm:n200", None})
        geocoder = Geocoder(found)
        hadda = geocoder.place("osm:n200")
        self.assertEqual(geocoder.display_label(hadda), Geocoder(places).display_label(hadda))
        expected = {"osm:n200", *(ancestor.place_key for ancestor in Geocoder(places).ancestors(hadda))}
        self.assertEqual({place.place_key for place in found}, expected)
        self.assertLess(len(found), len(places))
        for call in fetch_all.call_args_list:
            self.assertIn("active = true", call.args[0])

    def test_a_parent_cycle_ends(self):
        a = gazetteer.Place("k:a", "neighborhood", "A", "YE", 1.0, 1.0, parent_key="k:b")
        b = gazetteer.Place("k:b", "city", "B", "YE", 1.0, 1.0, parent_key="k:a")
        fetch_all = self._fake_fetch_all([a, b])
        with patch("services.geo.gazetteer.config.DATABASE_URL", "postgresql://x"),              patch("services.geo.gazetteer.db.fetch_all", fetch_all):
            found = gazetteer.active_places_with_ancestors(["k:a"])
        self.assertEqual({place.place_key for place in found}, {"k:a", "k:b"})
        self.assertEqual(fetch_all.call_count, 2)

    def test_no_keys_no_query(self):
        with patch("services.geo.gazetteer.config.DATABASE_URL", "postgresql://x"),              patch("services.geo.gazetteer.db.fetch_all") as fetch_all:
            self.assertEqual(gazetteer.active_places_with_ancestors(set()), [])
        fetch_all.assert_not_called()


class SharedGeocoderTests(unittest.TestCase):
    def setUp(self):
        geocoder_module.clear_shared_geocoder()
        self.addCleanup(geocoder_module.clear_shared_geocoder)

    def test_concurrent_first_callers_share_one_build(self):
        started = threading.Event()
        release = threading.Event()

        def slow_load():
            started.set()
            release.wait(5)
            return Geocoder(build_yemen())

        with patch.object(geocoder_module, "_signature", return_value=("sig",)),              patch.object(geocoder_module.Geocoder, "load", side_effect=slow_load) as load:
            results = []
            first = threading.Thread(target=lambda: results.append(geocoder_module.shared_geocoder()))
            first.start()
            started.wait(5)
            second = threading.Thread(target=lambda: results.append(geocoder_module.shared_geocoder()))
            second.start()
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(load.call_count, 1)
        self.assertIs(results[0], results[1])

    def test_warm_up_builds_in_the_background(self):
        with patch.object(geocoder_module.config, "DATABASE_URL", "postgresql://x"),              patch.object(geocoder_module.gazetteer, "active_datasets", return_value=[{"id": 1}]),              patch.object(geocoder_module, "_signature", return_value=("sig",)),              patch.object(geocoder_module.Geocoder, "load", return_value=Geocoder(build_yemen())) as load:
            thread = geocoder_module.warm_shared_geocoder()
            thread.join(5)
            self.assertEqual(load.call_count, 1)
            geocoder_module.shared_geocoder()
        self.assertEqual(load.call_count, 1)

    def test_warm_up_skips_without_a_gazetteer(self):
        with patch.object(geocoder_module.config, "DATABASE_URL", "postgresql://x"),              patch.object(geocoder_module.gazetteer, "active_datasets", return_value=[]):
            self.assertIsNone(geocoder_module.warm_shared_geocoder())


class GeocoderTests(unittest.TestCase):
    def setUp(self):
        self.places = [*build_yemen(), *SAUDI_PLACES]
        self.geocoder = Geocoder(self.places)

    def test_bare_capital_resolves_to_the_city_not_its_namesake_governorate(self):
        resolution = self.geocoder.resolve("the capital, Sanaa")
        self.assertEqual(resolution.place_key, "geonames:71137")

    def test_arabic_mention_resolves_too(self):
        self.assertEqual(self.geocoder.resolve("صنعاء").place_key, "geonames:71137")

    def test_neighborhood_resolves_inside_its_parent_city(self):
        resolution = self.geocoder.resolve("Hadda", parent_hint="Sanaa", country_hint="Yemen")
        self.assertEqual(resolution.place_key, "osm:n200")
        self.assertEqual(resolution.method, "exact_in_parent")
        self.assertGreaterEqual(resolution.confidence, 0.9)

    def test_neighborhood_named_in_arabic_resolves_inside_its_parent(self):
        resolution = self.geocoder.resolve("حي حدة", parent_hint="صنعاء", country_hint="اليمن")
        self.assertEqual(resolution.place_key, "osm:n200")

    def test_bare_neighborhood_name_with_far_apart_namesakes_is_left_unresolved(self):
        resolution = self.geocoder.resolve("Hadda")
        self.assertIsNone(resolution.place)
        self.assertEqual(resolution.method, "ambiguous")

    def test_same_name_in_two_countries_is_told_apart_by_parent(self):
        self.assertEqual(self.geocoder.resolve("Al Rawdah", parent_hint="Riyadh").place_key, "osm:n900")
        self.assertEqual(self.geocoder.resolve("Al Rawdah", parent_hint="Sanaa").place_key, "osm:n300")

    def test_same_name_in_two_countries_is_told_apart_by_country(self):
        self.assertEqual(self.geocoder.resolve("Rawdah", country_hint="Saudi Arabia").place_key, "osm:n900")
        self.assertEqual(self.geocoder.resolve("Rawdah", country_hint="YE").place_key, "osm:n300")

    def test_unknown_neighborhood_falls_back_to_its_parent_city(self):
        resolution = self.geocoder.resolve("Shumaila", parent_hint="Sanaa")
        self.assertEqual(resolution.place_key, "geonames:71137")
        self.assertEqual(resolution.method, "parent_fallback")
        self.assertLess(resolution.confidence, 0.5)

    def test_populous_city_wins_over_a_far_away_tiny_namesake(self):
        resolution = self.geocoder.resolve("Aden")
        self.assertEqual(resolution.place_key, "geonames:415189")
        # 550k people: a major city, so a confident pick, not a guess.
        self.assertEqual(resolution.method, "dominant_city")
        self.assertEqual(resolution.confidence, 0.75)

    def test_match_only_outside_the_hinted_country_is_discounted(self):
        resolution = self.geocoder.resolve("Riyadh", country_hint="Yemen")
        self.assertEqual(resolution.place_key, "geonames:108410")
        self.assertLess(resolution.confidence, 0.8)

    def test_unknown_name_is_unresolved_not_dropped(self):
        resolution = self.geocoder.resolve("Atlantis")
        self.assertIsNone(resolution.place)
        self.assertEqual(resolution.method, "no_match")
        self.assertEqual(self.geocoder.resolve("  ").method, "empty")

    def test_operator_override_wins(self):
        geocoder = Geocoder(self.places, {("YE", names.name_key("Hadda"), ""): "geonames:900001"})
        resolution = geocoder.resolve("Hadda", country_hint="Yemen")
        self.assertEqual(resolution.place_key, "geonames:900001")
        self.assertEqual(resolution.method, "override")

    def test_override_can_mark_a_mention_as_not_a_place(self):
        geocoder = Geocoder(self.places, {("", names.name_key("Aden"), ""): None})
        resolution = geocoder.resolve("Aden")
        self.assertIsNone(resolution.place)
        self.assertEqual(resolution.method, "override_not_a_place")

    def test_override_to_a_place_a_refresh_dropped_falls_through(self):
        geocoder = Geocoder(self.places, {("", names.name_key("Sanaa"), ""): "geonames:gone"})
        self.assertEqual(geocoder.resolve("Sanaa").place_key, "geonames:71137")

    def test_display_label_names_the_parent_city(self):
        hadda = self.geocoder.place("osm:n200")
        self.assertEqual(self.geocoder.display_label(hadda), "Haddah, Sanaa")
        self.assertEqual(self.geocoder.display_label(hadda, "ar"), "حدة، صنعاء")
        self.assertEqual(self.geocoder.display_label(self.geocoder.place("geonames:69543")), "Yemen")

    def test_empty_gazetteer(self):
        geocoder = Geocoder([])
        self.assertTrue(geocoder.is_empty)
        self.assertEqual(geocoder.resolve("Sanaa").method, "no_match")


class RealDataRegressionTests(unittest.TestCase):
    """Cases the first run against the real Yemen GeoNames + OSM data got
    wrong, reduced to fixtures with the same shape."""

    def place(self, key, level, name, lat, lon, **kwargs):
        return gazetteer.Place(key, level, name, "YE", lat, lon, **kwargs)

    def test_persian_and_half_romanized_alternates_are_not_arabic_labels(self):
        self.assertFalse(names.is_arabic_language("استان حدیده"))
        self.assertFalse(names.is_arabic_language("استان تعز"))
        self.assertFalse(names.is_arabic_language("alhdydہ"))
        self.assertFalse(names.is_indexable_name("alhdydہ"))
        self.assertTrue(names.is_arabic_language("الحديدة"))
        self.assertEqual(names.arabic_label(["استان تعز", "تعز", "محافظة تعز"], prefer_prefix="محافظة"), "محافظة تعز")
        row = geonames_row(70222, "Taiz", 13.5, 44.0, "A", "ADM1", admin1="23", alternates="استان تعز,محافظة تعز,Ta'izz")
        self.assertEqual(gazetteer.parse_geonames([row], "YE")[0].name_ar, "محافظة تعز")

    def test_skeleton_keys_bridge_romanizations_but_not_short_names(self):
        self.assertEqual(names.skeleton_key("Khor Maksar"), names.skeleton_key("Khawr Maksar"))
        self.assertEqual(names.skeleton_key("Al-Mansoura"), names.skeleton_key("Al Mansurah"))
        self.assertEqual(names.skeleton_key("Sheikh Othman"), names.skeleton_key("Ash Shaykh `Uthman"))
        self.assertEqual(names.skeleton_key("Al-Tahrir"), "")

    def test_straits_ports_and_airports_are_landmarks(self):
        rows = [geonames_row(1, "Bab el Mandeb", 12.6, 43.4, "H", "STRT"),
                geonames_row(2, "Ras Isa Port", 15.2, 42.6, "S", "PRT"),
                geonames_row(3, "Some Wadi", 15.0, 44.0, "H", "WAD")]
        self.assertEqual([place.level for place in gazetteer.parse_geonames(rows, "YE")], ["landmark", "landmark"])

    def test_neighborhood_belongs_to_the_big_city_not_a_nearer_small_town(self):
        aden = self.place("geonames:415189", "city", "Aden", 12.780, 45.039, population=550602)
        sirah = self.place("geonames:2", "city", "Sirah", 12.777, 45.048, population=6000)
        crater = self.place("osm:n1", "neighborhood", "Crater", 12.777, 45.042)
        gazetteer.link_parents([aden, sirah, crater])
        self.assertEqual(crater.parent_key, aden.place_key)

    def test_a_same_named_governorate_does_not_widen_the_parent(self):
        # "Sanaa" is the capital and the governorate around it; a Hadda 60 km
        # away inside the governorate is not "Hadda in Sanaa".
        capital = self.place("geonames:71137", "city", "Sanaa", 15.355, 44.206, population=1937451)
        governorate = self.place("geonames:71334", "governorate", "Sanaa", 15.65, 44.0, population=919000)
        far_hadda = self.place("geonames:3", "neighborhood", "Hadda", 14.794, 44.295, parent_key="geonames:9")
        geocoder = Geocoder([capital, governorate, far_hadda])
        resolution = geocoder.resolve("Hadda", parent_hint="Sanaa")
        self.assertEqual((resolution.place_key, resolution.method), (capital.place_key, "parent_fallback"))

    def test_a_different_romanization_resolves_inside_the_parent(self):
        aden = self.place("geonames:415189", "city", "Aden", 12.780, 45.039, population=550602)
        khawr = self.place("osm:n2", "neighborhood", "Khawr Maksar", 12.812, 45.036, parent_key=aden.place_key)
        resolution = Geocoder([aden, khawr]).resolve("Khor Maksar", parent_hint="Aden")
        self.assertEqual((resolution.place_key, resolution.method), ("osm:n2", "fuzzy_in_parent"))
        self.assertAlmostEqual(resolution.confidence, 0.72)

    def test_a_mention_that_ran_on_past_the_name_matches_its_leading_part(self):
        taiz = self.place("geonames:70225", "city", "Taiz", 13.58, 44.02, population=615222, name_ar="تعز")
        salah = self.place("geonames:71209", "village", "Salah", 13.561, 44.044, name_ar="صالة", parent_key=taiz.place_key)
        resolution = Geocoder([taiz, salah]).resolve("صالة بسماع", parent_hint="تعز")
        self.assertEqual((resolution.place_key, resolution.method), ("geonames:71209", "partial_in_parent"))

    def test_a_city_is_weighed_with_its_same_named_governorate(self):
        city = self.place("geonames:71334", "city", "Sa'dah", 16.94, 43.76, population=51870)
        governorate = self.place("geonames:71333", "governorate", "Sa'dah", 17.06, 43.91, population=838000)
        far_district = self.place("geonames:5", "district", "As Saddah", 14.17, 44.38, population=82502)
        resolution = Geocoder([city, governorate, far_district]).resolve("Saada")
        self.assertEqual((resolution.place_key, resolution.method), (city.place_key, "dominant_city"))


class LevelConstraintTests(unittest.TestCase):
    def test_the_database_accepts_every_level_the_gazetteer_produces(self):
        """The latest migration that (re)defines geo_places_level_check must
        list exactly gazetteer.LEVELS - a level added in Python only fails
        every import that produces it (0057 exists because of exactly that)."""
        import re
        from pathlib import Path

        migrations = sorted((Path(__file__).resolve().parents[1] / "migrations").glob("*.sql"))
        definitions = []
        for path in migrations:
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"level in \(([^)]*)\)", text):
                definitions.append((path.name, match.group(1)))
        self.assertTrue(definitions)
        name, latest = definitions[-1]
        allowed = set(re.findall(r"'([a-z_]+)'", latest))
        self.assertEqual(allowed, set(gazetteer.LEVELS), name)


class CountryCodeTests(unittest.TestCase):
    def test_codes_names_and_arabic(self):
        self.assertEqual(country_code("ye"), "YE")
        self.assertEqual(country_code("Yemen"), "YE")
        self.assertEqual(country_code("اليمن"), "YE")
        self.assertIsNone(country_code("Narnia"))
        self.assertIsNone(country_code(None))


if __name__ == "__main__":
    unittest.main()
