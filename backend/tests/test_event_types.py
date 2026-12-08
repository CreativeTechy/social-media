"""Custom event types (services/events/event_types.py): normalization with
built-ins winning, the prompt addition, archived types staying readable,
write validation, and the /api/event-types routes' permission gating."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from analysis import structured_extraction as se
from services.auth import auth
from services.events import event_types
from services.intelligence import intelligence
import main


def _custom(key, *, label_en=None, description="", aliases=(), archived=False, color="#123456"):
    return {
        "key": key, "label_en": label_en or key.replace("_", " ").title(), "label_ar": "",
        "description": description, "aliases": list(aliases), "color": color,
        "archived": archived, "archived_at": "2026-11-01T00:00:00+00:00" if archived else None,
    }


CYBER = _custom("cyber_attack", description="a hack or cyber attack on systems", aliases=["hack", "ransomware"])
OLD = _custom("sports_event", archived=True, aliases=["match"])


class RegistryTestCase(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(event_types, "_load_custom", return_value=[CYBER, OLD])
        patcher.start()
        self.addCleanup(patcher.stop)
        event_types.clear_cache()
        self.addCleanup(event_types.clear_cache)


class NormalizeTests(RegistryTestCase):
    def test_custom_keys_and_aliases_resolve(self):
        cases = {
            "cyber_attack": "cyber_attack",
            "Cyber attack": "cyber_attack",
            "ransomware": "cyber_attack",
            "Hack": "cyber_attack",
            "airstrike": "airstrike_shelling",  # built-in alias untouched
            "election": "election",
            "sports_event": "other",  # archived: no longer offered
            "match": "other",  # archived types release their aliases
            "something new": "other",
            "": "",
        }
        for given, expected in cases.items():
            with self.subTest(given=given):
                self.assertEqual(se.normalize_event_type(given), expected)

    def test_prompt_lists_only_active_custom_types(self):
        text = event_types.prompt_addition()
        self.assertIn("cyber_attack (a hack or cyber attack on systems)", text)
        self.assertNotIn("sports_event", text)
        messages = se._build_messages("t", "body")
        self.assertIn("cyber_attack (", messages[0]["content"])

    def test_no_prompt_addition_without_custom_types(self):
        with patch.object(event_types, "_load_custom", return_value=[]):
            event_types.clear_cache()
            self.assertEqual(event_types.prompt_addition(), "")
            self.assertEqual(se._build_messages("t", "body")[0]["content"], se._SYSTEM_PROMPT)

    def test_all_type_keys_keep_archived_and_put_other_last(self):
        keys = event_types.all_type_keys()
        self.assertEqual(keys[-1], "other")
        self.assertIn("cyber_attack", keys)
        self.assertIn("sports_event", keys)
        self.assertLess(keys.index("infrastructure_accident"), keys.index("cyber_attack"))

    def test_dashboard_counts_custom_and_archived_types(self):
        rows = [
            {"insight_json": {"event": {"type": "cyber_attack"}}, "published_at": None},
            {"insight_json": {"event": {"type": "sports_event"}}, "published_at": None},
            {"insight_json": {"event": {"type": "never_defined"}}, "published_at": None},
        ]
        totals, _ = intelligence.event_type_series(rows)
        self.assertEqual({item["type"] for item in totals}, {"cyber_attack", "sports_event"})


class WriteValidationTests(RegistryTestCase):
    def test_key_comes_from_the_english_label(self):
        self.assertEqual(event_types.slugify("Cyber attack / hacking"), "cyber_attack_hacking")
        self.assertEqual(event_types.slugify("2024 floods"), "type_2024_floods")

    def test_refuses_a_key_that_clashes(self):
        for label in ("Election", "Airstrike", "Cyber attack", "Sports event"):
            with self.subTest(label=label), patch.object(event_types.db, "execute") as execute:
                with self.assertRaises(ValueError):
                    event_types.create({"label_en": label}, {"id": 1})
                execute.assert_not_called()

    def test_refuses_an_alias_owned_by_another_type(self):
        for alias in ("strike", "hack", "election"):
            with self.subTest(alias=alias), patch.object(event_types.db, "execute") as execute:
                with self.assertRaises(ValueError):
                    event_types.create({"label_en": "Space launch", "aliases": [alias]}, {"id": 1})
                execute.assert_not_called()

    def test_creates_with_folded_aliases_and_a_default_color(self):
        created = _custom("space_launch", aliases=["rocket_launch"])
        with patch.object(event_types.db, "execute") as execute, \
             patch.object(event_types, "_get", return_value=created):
            result = event_types.create(
                {"label_en": "Space launch", "aliases": "Rocket launch, rocket launch, ", "description": "a\nrocket"},
                {"id": 7},
            )
        params = execute.call_args[0][1]
        self.assertEqual(params[0], "space_launch")
        self.assertEqual(params[3], "a rocket")
        self.assertEqual(params[4], ["rocket_launch"])
        self.assertRegex(params[5], r"^#[0-9a-f]{6}$")
        self.assertEqual(params[6], 7)
        self.assertEqual(result, created)

    def test_requires_a_label(self):
        with self.assertRaises(ValueError):
            event_types.create({"label_en": "  "}, None)

    def test_builtins_cannot_be_edited_or_archived(self):
        with patch.object(event_types, "_get", return_value=None):
            with self.assertRaises(ValueError):
                event_types.update("protest", {"label_en": "Demo"}, None)
            with self.assertRaises(ValueError):
                event_types.archive("protest", None)
            with self.assertRaises(LookupError):
                event_types.archive("not_there", None)


FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._csrf = patch("services.auth.auth._enforce_csrf")
        cls._csrf.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        cls._csrf.stop()

    def _perms(self, *keys):
        return patch("services.auth.permissions_store.user_permission_keys", return_value=set(keys))

    def test_any_signed_in_user_can_list(self):
        with self._perms():
            resp = self.client.get("/api/event-types")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("election", resp.json()["builtin"])

    def test_writes_need_settings_update(self):
        with self._perms("settings.view"):
            self.assertEqual(self.client.post("/api/event-types", json={"label_en": "X ray"}).status_code, 403)
            self.assertEqual(self.client.delete("/api/event-types/x_ray").status_code, 403)

    def test_errors_map_to_400_and_404(self):
        with self._perms("settings.update"), \
             patch("services.events.event_types.create", side_effect=ValueError("taken")):
            resp = self.client.post("/api/event-types", json={"label_en": "Election"})
        self.assertEqual(resp.status_code, 400)
        with self._perms("settings.update"), \
             patch("services.events.event_types.archive", side_effect=LookupError("x")):
            resp = self.client.delete("/api/event-types/x_ray")
        self.assertEqual(resp.status_code, 404)

    def test_create_returns_the_type(self):
        with self._perms("settings.update"), \
             patch("services.events.event_types.create", return_value=CYBER) as create:
            resp = self.client.post("/api/event-types", json={"label_en": "Cyber attack"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["event_type"]["key"], "cyber_attack")
        self.assertEqual(create.call_args[0][0], {"label_en": "Cyber attack"})
