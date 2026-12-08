import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.projects import sentiment_pov
import main

FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}
ROW = {"name_en": "Lebanon", "name_ar": "لبنان", "country": "LB", "aliases": ["Beirut"],
       "description": "its people, state and economy", "updated_at": None}


class PovKeyTests(unittest.TestCase):
    def test_key_is_the_english_name_else_the_arabic_one(self):
        self.assertEqual(sentiment_pov.pov_key("  Lebanon ", "لبنان"), "lebanon")
        self.assertEqual(sentiment_pov.pov_key("", "لبنان"), "لبنان")
        self.assertEqual(sentiment_pov.pov_key("", ""), "")


class GetPovTests(unittest.TestCase):
    def test_a_stored_point_of_view(self):
        with patch("services.projects.sentiment_pov.db.fetch_one", return_value=dict(ROW)):
            pov = sentiment_pov.get_pov(7)
        self.assertTrue(pov["configured"])
        self.assertEqual((pov["name_en"], pov["key"], pov["aliases"]), ("Lebanon", "lebanon", ["Beirut"]))

    def test_none_stored_or_a_failed_read_is_unconfigured(self):
        with patch("services.projects.sentiment_pov.db.fetch_one", return_value=None):
            self.assertFalse(sentiment_pov.get_pov(7)["configured"])
        with patch("services.projects.sentiment_pov.db.fetch_one", side_effect=RuntimeError("down")):
            self.assertFalse(sentiment_pov.get_pov(7)["configured"])

    def test_for_analysis_is_none_unless_configured(self):
        self.assertIsNone(sentiment_pov.for_analysis({"configured": False}))
        self.assertIsNone(sentiment_pov.for_analysis(None))
        with patch("services.projects.sentiment_pov.db.fetch_one", return_value=dict(ROW)):
            passed = sentiment_pov.for_analysis(sentiment_pov.get_pov(7))
        self.assertEqual((passed["name"], passed["key"], passed["country"]), ("Lebanon", "lebanon", "LB"))


class SavePovTests(unittest.TestCase):
    def _save(self, payload):
        with patch("services.projects.sentiment_pov.db.execute") as execute, \
             patch("services.projects.sentiment_pov.db.fetch_one", return_value=dict(ROW)):
            result = sentiment_pov.save_pov(7, payload, {"id": 3})
        return result, execute

    def test_saves_cleaned_fields(self):
        _result, execute = self._save({
            "name_en": "  Lebanon  ", "name_ar": "لبنان", "country": "lb",
            "aliases": "Beirut, beirut ,Lebanese state", "description": " its people ",
        })
        params = execute.call_args.args[1]
        self.assertEqual(params, (7, "Lebanon", "لبنان", "LB", ["Beirut", "Lebanese state"], "its people", 3))

    def test_rejects_a_bad_country_and_a_nameless_point_of_view(self):
        with self.assertRaises(sentiment_pov.SentimentPovError):
            self._save({"name_en": "Lebanon", "country": "XX"})
        with self.assertRaises(sentiment_pov.SentimentPovError):
            self._save({"name_en": "", "country": "LB"})
        with self.assertRaises(sentiment_pov.SentimentPovError):
            self._save({"name_en": "Lebanon", "aliases": [f"a{i}" for i in range(sentiment_pov.MAX_ALIASES + 1)]})

    def test_no_name_at_all_clears_it(self):
        with patch("services.projects.sentiment_pov.db.execute") as execute:
            result = sentiment_pov.save_pov(7, {"name_en": "", "name_ar": ""}, None)
        self.assertFalse(result["configured"])
        self.assertIn("delete from public.project_sentiment_pov", execute.call_args.args[0])


class SentimentPovRouteTests(unittest.TestCase):
    PERMISSIONS = {"articles.view", "projects.update"}

    def setUp(self):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        self._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", side_effect=lambda *a, **k: set(self.PERMISSIONS)),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main.get_project", return_value={"id": 7, "name": "P"}),
        ]
        for patcher in self._patchers:
            patcher.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        for patcher in self._patchers:
            patcher.stop()
        main.app.dependency_overrides.clear()

    def test_get_put_and_delete(self):
        configured = {**sentiment_pov._empty(), "name_en": "Lebanon", "key": "lebanon", "configured": True}
        with patch("main.sentiment_pov.get_pov", return_value=configured):
            response = self.client.get("/api/projects/7/sentiment-point-of-view")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["point_of_view"]["key"], "lebanon")

        with patch("main.sentiment_pov.save_pov", return_value=configured) as save:
            response = self.client.put("/api/projects/7/sentiment-point-of-view",
                                       json={"point_of_view": {"name_en": "Lebanon"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(save.call_args.args[:2], (7, {"name_en": "Lebanon"}))

        with patch("main.sentiment_pov.clear_pov", return_value=sentiment_pov._empty()) as clear:
            response = self.client.delete("/api/projects/7/sentiment-point-of-view")
        self.assertEqual(response.status_code, 200)
        clear.assert_called_once_with(7)

    def test_a_validation_error_is_a_400(self):
        with patch("main.sentiment_pov.save_pov", side_effect=sentiment_pov.SentimentPovError("Give it a name.")):
            response = self.client.put("/api/projects/7/sentiment-point-of-view", json={"point_of_view": {}})
        self.assertEqual(response.status_code, 400)

    def test_changing_it_needs_projects_update(self):
        self.PERMISSIONS = {"articles.view"}
        with patch("main.sentiment_pov.save_pov") as save, patch("main.sentiment_pov.clear_pov") as clear:
            put = self.client.put("/api/projects/7/sentiment-point-of-view", json={"point_of_view": {"name_en": "X"}})
            delete = self.client.delete("/api/projects/7/sentiment-point-of-view")
        self.assertEqual((put.status_code, delete.status_code), (403, 403))
        save.assert_not_called()
        clear.assert_not_called()

    def test_unknown_sentiment_view_is_a_400(self):
        response = self.client.get("/api/articles?project_id=7&period=all&sentiment=negative&sentiment_view=sideways")
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
