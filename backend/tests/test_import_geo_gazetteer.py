import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from test_geo_gazetteer import GULF_GEONAMES, GULF_OSM, YEMEN_GEONAMES, YEMEN_OSM

# Loaded from its file the way an operator runs it
# (`python scripts/import_geo_gazetteer.py`), same as test_import_iffy_dataset.
_SPEC = importlib.util.spec_from_file_location(
    "import_geo_gazetteer", Path(__file__).resolve().parents[1] / "scripts" / "import_geo_gazetteer.py"
)
import_geo_gazetteer = importlib.util.module_from_spec(_SPEC)
sys.modules["import_geo_gazetteer"] = import_geo_gazetteer
_SPEC.loader.exec_module(import_geo_gazetteer)


class ImportGeoGazetteerScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *argv, minimum_places=1):
        with patch.object(import_geo_gazetteer.migrate, "run", return_value=[]), \
             patch.object(import_geo_gazetteer, "MINIMUM_PLACES", minimum_places), \
             patch.object(import_geo_gazetteer, "import_places",
                          return_value={"country_code": "YE", "version": "ye-x"}) as mock_import:
            exit_code = import_geo_gazetteer.main(list(argv))
        return exit_code, mock_import

    def _write_zip(self, name, member, rows):
        path = self.dir / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(member, "".join(rows))
        return path

    def _write_geojson(self, name, payload):
        path = self.dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_a_combined_osm_extract_is_split_across_the_named_countries(self):
        sa = self._write_zip("SA.zip", "SA.txt", [row for row in GULF_GEONAMES if "\tSA\t" in row])
        ae = self._write_zip("AE.zip", "AE.txt", [row for row in GULF_GEONAMES if "\tAE\t" in row])
        osm = self._write_geojson("gcc-places.geojson", GULF_OSM)

        exit_code, mock_import = self._run("--country", "SA", "--country", "ae",
                                           "--geonames", str(sa), "--geonames", str(ae), "--osm", str(osm))

        self.assertEqual(exit_code, 0)
        imported = {call.args[0]: {place.place_key for place in call.args[1]} for call in mock_import.call_args_list}
        self.assertEqual(set(imported), {"AE", "SA"})
        self.assertIn("osm:n10", imported["SA"])
        self.assertIn("osm:n20", imported["AE"])
        self.assertNotIn("osm:n30", imported["SA"] | imported["AE"])
        ae_sources = next(call.kwargs["sources"] for call in mock_import.call_args_list if call.args[0] == "AE")
        self.assertEqual([(source["kind"], source["places"]) for source in ae_sources], [("geonames", 2), ("osm", 1)])

    def test_one_short_country_aborts_the_whole_run_before_anything_is_written(self):
        sa = self._write_zip("SA.zip", "SA.txt", [row for row in GULF_GEONAMES if "\tSA\t" in row])
        with patch.object(import_geo_gazetteer.migrate, "run") as mock_migrate, \
             patch.object(import_geo_gazetteer, "import_places") as mock_import:
            with self.assertRaises(ValueError):
                # AE has no places at all in this run.
                import_geo_gazetteer.main(["--country", "SA", "--country", "AE", "--geonames", str(sa)])
        mock_migrate.assert_not_called()
        mock_import.assert_not_called()

    def test_several_countries_with_only_osm_is_refused(self):
        osm = self._write_geojson("gcc-places.geojson", GULF_OSM)
        with self.assertRaises(SystemExit):
            self._run("--country", "SA", "--country", "AE", "--osm", str(osm))

    def test_one_country_with_only_osm_takes_that_country(self):
        osm = self._write_geojson("yemen-places.geojson", YEMEN_OSM)
        _, mock_import = self._run("--country", "YE", "--osm", str(osm))
        country, places = mock_import.call_args.args
        self.assertEqual(country, "YE")
        self.assertTrue(places and all(place.country_code == "YE" for place in places))

    def test_reads_a_geonames_zip_and_an_osm_export_and_imports_them_together(self):
        archive_path = self.dir / "YE.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("YE.txt", "".join(YEMEN_GEONAMES))
            archive.writestr("readme.txt", "GeoNames")
        osm_path = self.dir / "places.geojson"
        osm_path.write_text(json.dumps(YEMEN_OSM, ensure_ascii=False), encoding="utf-8")

        exit_code, mock_import = self._run("--country", "ye", "--geonames", str(archive_path), "--osm", str(osm_path))

        self.assertEqual(exit_code, 0)
        country, places = mock_import.call_args.args
        self.assertEqual(country, "YE")
        keys = {place.place_key for place in places}
        self.assertIn("geonames:71137", keys)
        self.assertIn("osm:n200", keys)
        sources = mock_import.call_args.kwargs["sources"]
        self.assertEqual([source["kind"] for source in sources], ["geonames", "osm"])

    def test_zip_for_the_wrong_country_is_rejected(self):
        archive_path = self.dir / "SA.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("SA.txt", "")
        with self.assertRaises(ValueError):
            self._run("--country", "YE", "--geonames", str(archive_path))

    def test_needs_at_least_one_source(self):
        with self.assertRaises(SystemExit):
            self._run("--country", "YE")


if __name__ == "__main__":
    unittest.main()
