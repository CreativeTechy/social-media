import importlib.util
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

os.environ.setdefault("OPENAI_API_KEY", "test-key")

# Loaded from its file the way an operator runs it, same as
# test_import_geo_gazetteer.py.
_SPEC = importlib.util.spec_from_file_location(
    "setup_geo_data", Path(__file__).resolve().parents[1] / "scripts" / "setup_geo_data.py"
)
setup_geo_data = importlib.util.module_from_spec(_SPEC)
sys.modules["setup_geo_data"] = setup_geo_data
_SPEC.loader.exec_module(setup_geo_data)


def fake_response(body=b"", headers=None, json_data=None):
    response = MagicMock()
    response.headers = headers or {"Content-Length": str(len(body))}
    response.content = body
    response.iter_content.return_value = [body[i:i + 4] for i in range(0, len(body), 4)]
    response.json.return_value = json_data
    response.raise_for_status.return_value = None
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


class PlanTests(unittest.TestCase):
    def test_all_countries_by_default_and_unknown_codes_refused(self):
        self.assertEqual(setup_geo_data.parse_countries(None), sorted(setup_geo_data.COUNTRIES))
        self.assertEqual(setup_geo_data.parse_countries(" ye , sa,YE"), ["SA", "YE"])
        with self.assertRaises(ValueError):
            setup_geo_data.parse_countries("YE,FR")

    def test_sudan_is_supported(self):
        self.assertEqual(setup_geo_data.plan_groups(["SD"]), {"africa/sudan": ["SD"]})

    def test_every_supported_country_has_a_map_outline(self):
        # The PDF's maps draw over this file (the dashboard's public/map/ copy
        # is the same), so a gazetteer country without an outline would place
        # its articles on a blank map.
        import json
        outlines = Path(setup_geo_data.BACKEND_DIR) / "services" / "geo" / "data" / "middle-east-countries.geojson"
        codes = {feature["properties"].get("iso") for feature in json.loads(outlines.read_text(encoding="utf-8"))["features"]}
        self.assertEqual(sorted(set(setup_geo_data.COUNTRIES) - codes), [])

    def test_countries_sharing_an_extract_are_one_group(self):
        groups = setup_geo_data.plan_groups(["SA", "AE", "YE", "PS"])
        self.assertEqual(groups, {
            "asia/gcc-states": ["AE", "SA"],
            "asia/israel-and-palestine": ["PS"],
            "asia/yemen": ["YE"],
        })


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_streams_to_a_part_file_then_renames(self):
        session = MagicMock()
        session.get.return_value = fake_response(b"0123456789")
        dest = setup_geo_data.download(session, "https://x/YE.zip", self.dir / "YE.zip")
        self.assertEqual(dest.read_bytes(), b"0123456789")
        self.assertFalse((self.dir / "YE.zip.part").exists())

    def test_cached_file_is_reused_unless_refresh(self):
        (self.dir / "YE.zip").write_bytes(b"old")
        session = MagicMock()
        session.get.return_value = fake_response(b"new")
        setup_geo_data.download(session, "https://x/YE.zip", self.dir / "YE.zip")
        session.get.assert_not_called()
        setup_geo_data.download(session, "https://x/YE.zip", self.dir / "YE.zip", refresh=True)
        self.assertEqual((self.dir / "YE.zip").read_bytes(), b"new")

    def test_a_short_download_is_discarded_not_trusted(self):
        session = MagicMock()
        session.get.return_value = fake_response(b"0123", headers={"Content-Length": "10"})
        with self.assertRaises(IOError):
            setup_geo_data.download(session, "https://x/YE.zip", self.dir / "YE.zip")
        self.assertFalse((self.dir / "YE.zip").exists())
        self.assertFalse((self.dir / "YE.zip.part").exists())


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fonts_copies_only_the_wanted_stacks_and_never_escapes(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("basemaps-assets-main/fonts/Noto Sans Regular/0-255.pbf", b"glyphs")
            archive.writestr("basemaps-assets-main/fonts/Noto Sans Regular/1536-1791.pbf", b"arabic")
            archive.writestr("basemaps-assets-main/fonts/Noto Sans Devanagari Regular v1/0-255.pbf", b"other")
            archive.writestr("basemaps-assets-main/sprites/v4/light.json", b"{}")
            archive.writestr("basemaps-assets-main/fonts/../../evil.pbf", b"x")
            archive.writestr("/abs/fonts/Noto Sans Regular/x.pbf", b"x")
        written = setup_geo_data.extract_fonts(buffer.getvalue(), self.dir / "fonts")
        self.assertEqual(written, 2)
        self.assertEqual(sorted(path.name for path in (self.dir / "fonts").iterdir()), ["Noto Sans Regular"])
        self.assertEqual((self.dir / "fonts" / "Noto Sans Regular" / "1536-1791.pbf").read_bytes(), b"arabic")
        self.assertFalse((self.dir / "evil.pbf").exists())

    def test_rtl_plugin_is_the_single_named_member(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, data in (("package/dist/mapbox-gl-rtl-text.js", b"plugin"), ("package/README.md", b"readme")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        dest = setup_geo_data.extract_rtl_plugin(buffer.getvalue(), self.dir / "mapbox-gl-rtl-text.js")
        self.assertEqual(dest.read_bytes(), b"plugin")


class PmtilesTests(unittest.TestCase):
    ASSETS = [
        "go-pmtiles-1.31.2_Darwin_arm64.zip", "go-pmtiles-1.31.2_Darwin_x86_64.zip",
        "go-pmtiles_1.31.2_Linux_arm64.tar.gz", "go-pmtiles_1.31.2_Linux_x86_64.tar.gz",
        "go-pmtiles_1.31.2_Windows_arm64.zip", "go-pmtiles_1.31.2_Windows_x86_64.zip",
    ]

    def test_picks_the_asset_for_the_platform(self):
        pick = setup_geo_data.pmtiles_asset_name
        self.assertEqual(pick(self.ASSETS, "Linux", "x86_64"), "go-pmtiles_1.31.2_Linux_x86_64.tar.gz")
        self.assertEqual(pick(self.ASSETS, "Linux", "aarch64"), "go-pmtiles_1.31.2_Linux_arm64.tar.gz")
        self.assertEqual(pick(self.ASSETS, "Windows", "AMD64"), "go-pmtiles_1.31.2_Windows_x86_64.zip")
        self.assertEqual(pick(self.ASSETS, "Darwin", "arm64"), "go-pmtiles-1.31.2_Darwin_arm64.zip")
        self.assertIsNone(pick(self.ASSETS, "FreeBSD", "x86_64"))

    def test_latest_build_is_the_last_pmtiles_key(self):
        session = MagicMock()
        session.get.return_value = fake_response(json_data=[
            {"key": "20261020.pmtiles"}, {"key": "20261021.pmtiles"}, {"key": "notes.txt"},
        ])
        self.assertEqual(setup_geo_data.latest_protomaps_build(session), "20261021.pmtiles")


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        patchers = [
            patch.object(setup_geo_data, "DOWNLOAD_DIR", root / "geo-downloads"),
            patch.object(setup_geo_data, "TILES_DIR", root / "map-tiles"),
            patch.object(setup_geo_data, "download", side_effect=lambda session, url, dest, refresh=False: dest),
            patch.object(setup_geo_data.subprocess, "run"),
        ]
        self.mocks = [patcher.start() for patcher in patchers]
        for patcher in patchers:
            self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.run_mock = self.mocks[3]

    def test_one_import_per_extract_with_every_country_it_covers(self):
        self.assertEqual(setup_geo_data.main(["--countries", "YE,SA,AE"]), 0)
        commands = [call.args[0] for call in self.run_mock.call_args_list]
        self.assertEqual(len(commands), 2)
        gcc = next(command for command in commands if any("gcc-states" in part for part in command))
        self.assertEqual([gcc[i + 1] for i, part in enumerate(gcc) if part == "--country"], ["AE", "SA"])
        self.assertEqual(sum(part == "--geonames" for part in gcc), 2)
        self.assertTrue(gcc[1].endswith("import_geo_gazetteer.py"))
        self.assertTrue(all(call.kwargs.get("check") for call in self.run_mock.call_args_list))

    def test_dry_run_downloads_and_imports_nothing(self):
        with patch.object(setup_geo_data, "remote_size", return_value=1024):
            self.assertEqual(setup_geo_data.main(["--dry-run", "--countries", "YE", "--tiles"]), 0)
        self.mocks[2].assert_not_called()
        self.run_mock.assert_not_called()

    def test_tiles_only_skips_the_gazetteer(self):
        with patch.object(setup_geo_data, "setup_tiles") as mock_tiles:
            setup_geo_data.main(["--tiles-only", "--maxzoom", "12"])
        self.run_mock.assert_not_called()
        self.assertEqual(mock_tiles.call_args.kwargs["maxzoom"], 12)

    def test_bad_arguments(self):
        with self.assertRaises(SystemExit):
            setup_geo_data.main(["--countries", "XX"])
        with self.assertRaises(SystemExit):
            setup_geo_data.main(["--tiles-only", "--maxzoom", "20"])


if __name__ == "__main__":
    unittest.main()
