import os
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.geo import article_locations, custom_places, place_corrections
from services.geo.gazetteer import CUSTOM_DATASET_CODE, Place
from services.geo.geocoder import Geocoder


def place(key, name, lat, lon, level="city", country="SD", **extra):
    return Place(place_key=key, level=level, name=name, country_code=country, lat=lat, lon=lon, **extra)


KHARTOUM = place("geonames:379252", "Khartoum", 15.5518, 32.5324)
KHARTOUM_STATE = place("geonames:379253", "Khartoum State", 15.6, 32.6, level="governorate")


@contextmanager
def fake_transaction(cursor):
    yield cursor


class CountryAtTests(unittest.TestCase):
    def test_reads_the_country_from_the_map_outlines(self):
        self.assertEqual(custom_places.country_at(15.55, 32.53), "SD")   # Khartoum
        self.assertEqual(custom_places.country_at(15.35, 44.20), "YE")   # Sanaa
        self.assertIsNone(custom_places.country_at(0.0, -30.0))          # the Atlantic


class ParentTests(unittest.TestCase):
    def test_a_neighborhood_joins_the_nearest_city_and_a_city_its_governorate(self):
        around = [KHARTOUM, KHARTOUM_STATE]
        self.assertEqual(custom_places._parent_for("neighborhood", 15.56, 32.54, "SD", around), KHARTOUM.place_key)
        self.assertEqual(custom_places._parent_for("city", 15.56, 32.54, "SD", around), KHARTOUM_STATE.place_key)
        self.assertIsNone(custom_places._parent_for("governorate", 15.56, 32.54, "SD", around))

    def test_nothing_close_or_in_another_country_is_no_parent(self):
        self.assertIsNone(custom_places._parent_for("neighborhood", 19.6, 37.2, "SD", [KHARTOUM]))
        self.assertIsNone(custom_places._parent_for("neighborhood", 15.56, 32.54, "EG", [KHARTOUM]))


class CreateTests(unittest.TestCase):
    def setUp(self):
        self.cursor = MagicMock()
        self.cursor.fetchone.return_value = {"id": 99}
        patchers = [
            patch("services.geo.custom_places.db.transaction", side_effect=lambda: fake_transaction(self.cursor)),
            patch("services.geo.custom_places.db.fetch_all", return_value=[]),
            patch("services.geo.custom_places._clear_caches"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_adds_a_place_under_the_custom_dataset(self):
        created = custom_places.create(name="  Hay  al-Matar ", lat=15.56, lon=32.54, level="neighborhood",
                                       around=[KHARTOUM])
        self.assertTrue(created.place_key.startswith("custom:"))
        self.assertEqual((created.name, created.name_en, created.name_ar), ("Hay al-Matar", "Hay al-Matar", None))
        self.assertEqual((created.country_code, created.parent_key, created.level), ("SD", KHARTOUM.place_key, "neighborhood"))
        dataset_sql, dataset_params = self.cursor.execute.call_args_list[0].args
        self.assertIn("geo_gazetteer_datasets", dataset_sql)
        self.assertEqual(dataset_params, (CUSTOM_DATASET_CODE,))
        insert_params = self.cursor.execute.call_args_list[1].args[1]
        self.assertEqual(insert_params[:3], (99, created.place_key, "neighborhood"))

    def test_an_arabic_name_is_the_arabic_label(self):
        created = custom_places.create(name="حي المطار", lat=15.56, lon=32.54)
        self.assertEqual((created.name_ar, created.name_en), ("حي المطار", None))

    def test_outside_every_outline_the_country_hint_decides(self):
        created = custom_places.create(name="Somewhere", lat=0.0, lon=-30.0, country_hint="Yemen")
        self.assertEqual(created.country_code, "YE")

    def test_the_same_name_nearby_reuses_the_place(self):
        existing = {"place_key": "custom:abc", "level": "city", "name": "Tawila", "name_ar": None, "name_en": "Tawila",
                    "alt_names": [], "country_code": "SD", "parent_key": None, "lat": 14.0, "lon": 25.0, "population": None}
        with patch("services.geo.custom_places.db.fetch_all", return_value=[existing]):
            created = custom_places.create(name="tawila", lat=14.001, lon=25.001)
        self.assertEqual(created.place_key, "custom:abc")
        self.cursor.execute.assert_not_called()

    def test_refuses_a_bad_name_point_or_level(self):
        for kwargs in ({"name": " "}, {"name": "x" * 121}, {"lat": 95}, {"lon": "east"}, {"level": "country"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(custom_places.CustomPlaceError):
                custom_places.create(**{"name": "Tawila", "lat": 14.0, "lon": 25.0, **kwargs})


class DeleteIfUnusedTests(unittest.TestCase):
    def test_only_a_custom_place_nothing_points_at(self):
        with patch("services.geo.custom_places.db.fetch_one", return_value={"dataset_id": 99}) as delete, \
             patch("services.geo.custom_places.db.execute") as recount, \
             patch("services.geo.custom_places._clear_caches") as clear:
            self.assertFalse(custom_places.delete_if_unused("geonames:379252"))
            delete.assert_not_called()
            self.assertTrue(custom_places.delete_if_unused("custom:abc"))
        self.assertIn("not exists (select 1 from geo_place_overrides", delete.call_args.args[0])
        recount.assert_called_once()
        clear.assert_called_once()

    def test_a_place_still_in_use_stays(self):
        with patch("services.geo.custom_places.db.fetch_one", return_value=None), \
             patch("services.geo.custom_places._clear_caches") as clear:
            self.assertFalse(custom_places.delete_if_unused("custom:abc"))
        clear.assert_not_called()


class ReadinessAndDatasetTests(unittest.TestCase):
    def test_custom_places_alone_are_not_a_gazetteer(self):
        with patch("services.geo.article_locations.gazetteer.active_datasets",
                   return_value=[{"id": 9, "country_code": CUSTOM_DATASET_CODE, "version": "custom"}]):
            self.assertFalse(article_locations.is_ready())
        with patch("services.geo.article_locations.gazetteer.active_datasets",
                   return_value=[{"id": 9, "country_code": CUSTOM_DATASET_CODE}, {"id": 3, "country_code": "YE"}]):
            self.assertTrue(article_locations.is_ready())

    def test_a_custom_place_resolves_against_the_custom_dataset(self):
        custom = place("custom:abc", "Tawila", 14.0, 25.0)
        geocoder = Geocoder([KHARTOUM, custom], dataset_ids={"SD": 3, CUSTOM_DATASET_CODE: 9})
        self.assertEqual(geocoder.dataset_id_for(custom), 9)
        self.assertEqual(geocoder.dataset_id_for(KHARTOUM), 3)
        self.assertEqual(geocoder.resolve("Tawila").place_key, "custom:abc")


class CorrectionWithCustomPlaceTests(unittest.TestCase):
    def setUp(self):
        self.custom = place("custom:abc", "Tawila", 14.0, 25.0)
        patchers = [
            patch("services.geo.place_corrections.article_locations.is_ready", return_value=True),
            patch("services.geo.place_corrections._mention_article_ids", return_value={7}),
            patch("services.geo.place_corrections.gazetteer.active_places_with_ancestors",
                  side_effect=lambda keys: [self.custom] if self.custom.place_key in set(keys) else []),
            patch("services.geo.place_corrections.article_locations.reresolve",
                  return_value={"mentions": 1, "resolved": 1, "unresolved": 0, "regions_updated": 0}),
            patch("services.geo.place_corrections._project_ids", return_value=[3]),
            patch("services.geo.place_corrections.clear_shared_geocoder"),
            patch("services.geo.place_corrections._places_around", return_value=[]),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_places_the_mention_at_a_new_place(self):
        stamp = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)
        with patch("services.geo.place_corrections.custom_places.create", return_value=self.custom) as create, \
             patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[None, {"id": 5, "created": True, "updated_at": stamp}]) as fetch_one, \
             patch("services.geo.place_corrections.db.fetch_all", return_value=[]):
            result = place_corrections.set_override(
                3, mention="Tawila", country_hint="Sudan", place_key=None,
                custom_place={"name": "Tawila", "lat": 14.0, "lon": 25.0, "level": "village"}, user_id=1,
            )
        self.assertEqual(create.call_args.kwargs["level"], "village")
        self.assertEqual(create.call_args.kwargs["country_hint"], "Sudan")
        self.assertEqual(fetch_one.call_args.args[1][3], "custom:abc")
        self.assertEqual(result["place"]["place_key"], "custom:abc")

    def test_a_bad_custom_place_is_a_correction_error(self):
        with patch("services.geo.place_corrections.custom_places.create",
                   side_effect=custom_places.CustomPlaceError("Give the place a name.")):
            with self.assertRaisesRegex(place_corrections.CorrectionError, "name"):
                place_corrections.set_override(3, mention="Tawila", custom_place={"name": "", "lat": 14, "lon": 25})
        with self.assertRaises(place_corrections.CorrectionError):
            place_corrections.set_override(3, mention="Tawila", custom_place={"name": "Tawila", "lat": "x", "lon": 25})

    def test_replacing_a_custom_correction_removes_the_old_place(self):
        stamp = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)
        with patch("services.geo.place_corrections.custom_places.delete_if_unused") as delete, \
             patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"place_key": "custom:old"}, {"id": 5, "created": False, "updated_at": stamp}]), \
             patch("services.geo.place_corrections.db.fetch_all", return_value=[]):
            place_corrections.set_override(3, mention="Tawila", place_key="custom:abc")
        delete.assert_called_once_with("custom:old")

    def test_undo_removes_the_place_before_re_resolving(self):
        order = []
        with patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"normalized_mention": "tawila"}, {"normalized_mention": "tawila", "place_key": "custom:abc"}]), \
             patch("services.geo.place_corrections.custom_places.delete_if_unused",
                   side_effect=lambda key: order.append(("delete", key))), \
             patch("services.geo.place_corrections._reresolve_mention",
                   side_effect=lambda key, also=(): order.append(("reresolve", key)) or {"article_ids": set(), "project_ids": [3]}):
            place_corrections.undo_override(5, 3, "2026-11-16T10:00:00+00:00")
        self.assertEqual(order, [("delete", "custom:abc"), ("reresolve", "tawila")])

    def test_undo_re_resolves_every_article_resolved_to_the_removed_place(self):
        # Article 9 never wrote "Tawila": it named "Bar" with Tawila as its
        # parent, so it resolved to the custom place without the override.
        with patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"normalized_mention": "tawila"}, {"normalized_mention": "tawila", "place_key": "custom:abc"}]), \
             patch("services.geo.place_corrections.custom_places.delete_if_unused", return_value=True), \
             patch("services.geo.place_corrections.db.fetch_all", return_value=[{"article_id": 9}]) as fetch_all, \
             patch("services.geo.place_corrections._project_ids", side_effect=lambda ids: sorted(ids)) as project_ids:
            result = place_corrections.undo_override(5, 3, "2026-11-16T10:00:00+00:00")
        self.assertEqual(fetch_all.call_args.args[1], ("custom:abc",))
        place_corrections.article_locations.reresolve.assert_called_once_with(article_ids={7, 9})
        project_ids.assert_called_once_with({7, 9})
        self.assertEqual(result["reresolved"]["articles"], 2)

    def test_replacing_re_resolves_every_article_resolved_to_the_old_place(self):
        stamp = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)
        with patch("services.geo.place_corrections.custom_places.delete_if_unused", return_value=True), \
             patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"place_key": "custom:old"}, {"id": 5, "created": False, "updated_at": stamp}]), \
             patch("services.geo.place_corrections.db.fetch_all", side_effect=[[{"article_id": 9}], []]):
            place_corrections.set_override(3, mention="Tawila", place_key="custom:abc")
        place_corrections.article_locations.reresolve.assert_called_once_with(article_ids={7, 9})

    def test_a_place_still_in_use_re_resolves_only_the_mention(self):
        with patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"normalized_mention": "tawila"}, {"normalized_mention": "tawila", "place_key": "custom:abc"}]), \
             patch("services.geo.place_corrections.custom_places.delete_if_unused", return_value=False), \
             patch("services.geo.place_corrections.db.fetch_all") as fetch_all:
            place_corrections.undo_override(5, 3, "2026-11-16T10:00:00+00:00")
        fetch_all.assert_not_called()
        place_corrections.article_locations.reresolve.assert_called_once_with(article_ids={7})


if __name__ == "__main__":
    unittest.main()
