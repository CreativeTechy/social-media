import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.geo import place_corrections
from services.geo.gazetteer import Place
import main


def place(key, name, lat, lon, level="neighborhood", **extra):
    return Place(place_key=key, level=level, name=name, country_code="YE", lat=lat, lon=lon, **extra)


SANAA = place("geonames:71137", "Sanaa", 15.3547, 44.2066, level="city")
HADDA = place("osm:n200", "Hadda", 15.3150, 44.1800, parent_key=SANAA.place_key)
SHUMAILA = place("osm:n300", "Shumaila", 15.3300, 44.1900, parent_key=SANAA.place_key, alt_names=["شميلة"])


class OverrideKeyTests(unittest.TestCase):
    def test_matches_the_geocoders_first_lookup(self):
        self.assertEqual(place_corrections.override_key("Al-Shumaila", "Sana'a", "Yemen"),
                         ("YE", place_corrections.names.name_key("Al-Shumaila"), place_corrections.names.name_key("Sana'a")))
        self.assertEqual(place_corrections.override_key("Shumaila"), ("", "shumaila", ""))


class RankNearbyTests(unittest.TestCase):
    def test_nearest_first(self):
        ranked = place_corrections.rank_nearby([SANAA, HADDA], 15.316, 44.181)
        self.assertEqual([item[0].place_key for item in ranked], [HADDA.place_key, SANAA.place_key])
        self.assertLess(ranked[0][1], 1)

    def test_a_place_named_like_the_mention_comes_first(self):
        ranked = place_corrections.rank_nearby([SANAA, HADDA, SHUMAILA], 15.316, 44.181, mention="شميلة")
        self.assertEqual(ranked[0][0].place_key, SHUMAILA.place_key)
        self.assertTrue(ranked[0][2])
        self.assertFalse(ranked[1][2])

    def test_limit(self):
        self.assertEqual(len(place_corrections.rank_nearby([SANAA, HADDA, SHUMAILA], 15.3, 44.2, limit=2)), 2)


class SetOverrideTests(unittest.TestCase):
    def setUp(self):
        patchers = [
            patch("services.geo.place_corrections.article_locations.is_ready", return_value=True),
            patch("services.geo.place_corrections._mention_article_ids", return_value={7, 8}),
            patch("services.geo.place_corrections.gazetteer.active_places_with_ancestors",
                  side_effect=lambda keys: [p for p in (SANAA, SHUMAILA) if p.place_key in set(keys) | {SANAA.place_key}]),
            patch("services.geo.place_corrections.article_locations.reresolve",
                  return_value={"mentions": 2, "resolved": 2, "unresolved": 0, "regions_updated": 0}),
            patch("services.geo.place_corrections._project_ids", return_value=[3]),
            patch("services.geo.place_corrections.clear_shared_geocoder"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_places_the_mention_and_reresolves_every_article_naming_it(self):
        stamp = datetime(2026, 11, 12, 10, 0, 0, 123456, tzinfo=timezone.utc)
        decided_rows = [
            {"article_id": 7, "mention_text": "Shumaila", "parent_hint": "Sanaa", "country_hint": "Yemen"},
            # Same name written with another country hint: this override's key
            # doesn't reach it, so it isn't counted as placed.
            {"article_id": 8, "mention_text": "Shumaila", "parent_hint": "Sanaa", "country_hint": "Saudi Arabia"},
        ]
        with patch("services.geo.place_corrections.db.fetch_one",
                   return_value={"id": 5, "created": True, "updated_at": stamp}) as insert, \
             patch("services.geo.place_corrections.db.fetch_all", return_value=decided_rows):
            result = place_corrections.set_override(3, mention="Shumaila", parent_hint="Sanaa", country_hint="Yemen",
                                                    place_key=SHUMAILA.place_key, user_id=1)
        params = insert.call_args.args[1]
        self.assertEqual(params[:4], ("YE", "shumaila", place_corrections.names.name_key("Sanaa"), SHUMAILA.place_key))
        self.assertEqual(result["override_id"], 5)
        self.assertTrue(result["created"])
        self.assertEqual(result["version"], stamp.isoformat())
        self.assertEqual(result["articles"], 1)
        self.assertEqual(result["place"]["label"], "Shumaila, Sanaa")
        self.assertEqual(result["reresolved"]["articles"], 2)
        self.assertNotIn("article_ids", result["reresolved"])
        self.assertEqual(result["reresolved"]["project_ids"], [3])
        place_corrections.article_locations.reresolve.assert_called_once_with(article_ids={7, 8})

    def test_not_a_place_stores_a_null_place_key(self):
        with patch("services.geo.place_corrections.db.fetch_one", return_value={"id": 6, "created": False}) as insert, \
             patch("services.geo.place_corrections.db.fetch_all", return_value=[]):
            result = place_corrections.set_override(3, mention="The Ministry", place_key=None)
        self.assertIsNone(insert.call_args.args[1][3])
        self.assertIsNone(result["place"])
        self.assertFalse(result["created"])

    def test_refuses_an_unknown_place_or_a_name_the_project_never_wrote(self):
        with self.assertRaises(place_corrections.CorrectionError):
            place_corrections.set_override(3, mention="Shumaila", place_key="osm:n999")
        with patch("services.geo.place_corrections._mention_article_ids", return_value=set()), \
             self.assertRaises(place_corrections.CorrectionError):
            place_corrections.set_override(3, mention="Shumaila", place_key=SHUMAILA.place_key)
        with self.assertRaises(place_corrections.CorrectionError):
            place_corrections.set_override(3, mention="  ", place_key=None)


class UndoOverrideTests(unittest.TestCase):
    def setUp(self):
        patchers = [
            patch("services.geo.place_corrections._reresolve_mention",
                  return_value={"articles": 2, "article_ids": {7, 8}, "project_ids": [3]}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_removes_its_own_correction_while_unchanged(self):
        with patch("services.geo.place_corrections._mention_article_ids", return_value={7}) as named, \
             patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"normalized_mention": "shumaila"}, {"normalized_mention": "shumaila"}]) as fetch:
            result = place_corrections.undo_override(5, 3, "v1")
        named.assert_called_once_with("shumaila", 3)
        delete_sql, delete_params = fetch.call_args.args
        self.assertIn("updated_at = %s", delete_sql)
        self.assertEqual(delete_params, (5, "v1"))
        self.assertEqual(result, {"override_id": 5, "reresolved": {"articles": 2, "project_ids": [3]}})

    def test_another_projects_correction_is_not_found(self):
        with patch("services.geo.place_corrections._mention_article_ids", return_value=set()), \
             patch("services.geo.place_corrections.db.fetch_one",
                   return_value={"normalized_mention": "shumaila"}) as fetch:
            self.assertIsNone(place_corrections.undo_override(5, 3, "v1"))
        self.assertEqual(fetch.call_count, 1)  # never reached the delete
        with patch("services.geo.place_corrections.db.fetch_one", return_value=None):
            self.assertIsNone(place_corrections.undo_override(99, 3, "v1"))

    def test_a_replaced_correction_is_a_conflict(self):
        with patch("services.geo.place_corrections._mention_article_ids", return_value={7}), \
             patch("services.geo.place_corrections.db.fetch_one",
                   side_effect=[{"normalized_mention": "shumaila"}, None]):
            with self.assertRaises(place_corrections.CorrectionConflict):
                place_corrections.undo_override(5, 3, "stale")
        with patch("services.geo.place_corrections._mention_article_ids", return_value={7}), \
             patch("services.geo.place_corrections.db.fetch_one",
                   return_value={"normalized_mention": "shumaila"}) as fetch:
            with self.assertRaises(place_corrections.CorrectionConflict):
                place_corrections.undo_override(5, 3, "")
        self.assertEqual(fetch.call_count, 1)


FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


class CorrectionRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view", "projects.update"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main.get_project", return_value={"id": 3}),
            patch("main._recompute_incidents_quietly"),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def test_nearby(self):
        with patch("main.place_corrections.nearby_places", return_value=[{"place_key": "x"}]) as nearby:
            resp = self.client.get("/api/projects/3/locations/nearby?lat=15.3&lon=44.2&mention=Shumaila&locale=ar")
        self.assertEqual(resp.json(), {"places": [{"place_key": "x"}]})
        self.assertEqual(nearby.call_args.kwargs, {"mention": "Shumaila", "locale": "ar"})
        self.assertEqual(self.client.get("/api/projects/3/locations/nearby?lat=x&lon=1").status_code, 422)

    def test_set_and_undo(self):
        result = {"override_id": 5, "created": True, "place": None, "reresolved": {"project_ids": [3, 4]}}
        with patch("main.place_corrections.set_override", return_value=result) as set_override:
            resp = self.client.post("/api/projects/3/locations/overrides",
                                    json={"mention": "Shumaila", "parent_hint": "Sanaa", "place_key": "osm:n300"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(set_override.call_args.kwargs["place_key"], "osm:n300")
        self.assertEqual(main._recompute_incidents_quietly.call_count, 2)
        with patch("main.place_corrections.set_override", side_effect=place_corrections.CorrectionError("nope")):
            self.assertEqual(self.client.post("/api/projects/3/locations/overrides", json={}).status_code, 400)
        # The version the correction's answer gave is required.
        self.assertEqual(self.client.delete("/api/projects/3/locations/overrides/5").status_code, 422)
        with patch("main.place_corrections.undo_override", return_value=None):
            self.assertEqual(self.client.delete("/api/projects/3/locations/overrides/5?version=v1").status_code, 404)
        with patch("main.place_corrections.undo_override",
                   side_effect=place_corrections.CorrectionConflict("changed")):
            self.assertEqual(self.client.delete("/api/projects/3/locations/overrides/5?version=v1").status_code, 409)
        with patch("main.place_corrections.undo_override", return_value={"override_id": 5, "reresolved": {}}) as undo:
            self.assertEqual(self.client.delete("/api/projects/3/locations/overrides/5?version=v1").status_code, 200)
        undo.assert_called_once_with(5, 3, "v1")


if __name__ == "__main__":
    unittest.main()
