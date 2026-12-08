"""Actors page routes: overrides are global, so every correction is checked
against what the project's own articles actually name before it is written."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import main
from services.actors import project_actors
from test_reports_routes import ReportsRoutesTestCase

PROJECT = {"id": 1, "name": "Acme"}
ACTORS = {
    "hezbollah": {
        "actor_key": "hezbollah", "label": "Hezbollah", "merged_from": [{"actor_key": "raw:hizb", "label": "Hizb"}],
        "variants": [{"name": "Hizbullah", "spellings": ["Hizbullah"]}, {"name": "Hizb", "spellings": ["Hizb", "HIZB"]}],
    },
    "raw:village elder": {
        "actor_key": "raw:village elder", "label": "Village elders", "merged_from": [],
        "variants": [{"name": "Village elders", "spellings": ["Village elders"]}],
    },
}


class ActorRouteTests(ReportsRoutesTestCase):
    def setUp(self):
        patchers = [
            patch("main.get_project", return_value=PROJECT),
            patch.object(project_actors, "project_actor_keys", return_value=ACTORS),
            patch("services.auth.permissions_store.user_permission_keys",
                  return_value={"articles.view", "projects.update"}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_merge_accepts_a_project_actor_into_a_registry_actor(self):
        with patch.object(project_actors, "merge_actor", return_value={"actor_key": "idf"}) as merge:
            resp = self.client.post("/api/projects/1/actors/merge",
                                    json={"source_key": "raw:village elder", "target_key": "idf"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(merge.call_args.args, ("raw:village elder", "idf"))
        self.assertEqual(merge.call_args.kwargs["project_id"], 1)

    def test_merge_refuses_an_actor_the_project_does_not_have(self):
        with patch.object(project_actors, "merge_actor") as merge:
            unknown_source = self.client.post("/api/projects/1/actors/merge",
                                              json={"source_key": "raw:someone else", "target_key": "hezbollah"})
            unknown_target = self.client.post("/api/projects/1/actors/merge",
                                              json={"source_key": "hezbollah", "target_key": "raw:someone else"})
        self.assertEqual((unknown_source.status_code, unknown_target.status_code), (404, 404))
        merge.assert_not_called()

    def test_merge_into_itself_is_a_bad_request(self):
        with patch.object(project_actors, "merge_actor", side_effect=ValueError("Those are already the same actor.")):
            resp = self.client.post("/api/projects/1/actors/merge",
                                    json={"source_key": "hezbollah", "target_key": "hezbollah"})
        self.assertEqual(resp.status_code, 400)

    def test_split_and_restore_take_any_spelling_the_project_has_seen(self):
        with patch.object(project_actors, "split_variant", return_value={"actor_key": "raw:hizb"}) as split, \
             patch.object(project_actors, "restore_variant", return_value={"actor_key": "hezbollah"}) as restore:
            self.assertEqual(self.client.post("/api/projects/1/actors/split", json={"name": "HIZB"}).status_code, 200)
            self.assertEqual(self.client.post("/api/projects/1/actors/restore", json={"name": "Hizbullah"}).status_code, 200)
            self.assertEqual(self.client.post("/api/projects/1/actors/split", json={"name": "Never seen"}).status_code, 404)
        self.assertEqual(split.call_args.args, ("HIZB",))
        self.assertEqual(restore.call_args.args, ("Hizbullah",))

    def test_unmerge_only_a_merge_shown_in_this_project(self):
        with patch.object(project_actors, "unmerge_actor", return_value={"actor_key": "raw:hizb"}) as unmerge:
            ok = self.client.post("/api/projects/1/actors/unmerge", json={"source_key": "raw:hizb"})
            missing = self.client.post("/api/projects/1/actors/unmerge", json={"source_key": "raw:other"})
        self.assertEqual((ok.status_code, missing.status_code), (200, 404))
        unmerge.assert_called_once_with("raw:hizb")

    def test_corrections_need_projects_update(self):
        with patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),              patch.object(project_actors, "merge_actor") as merge:
            resp = self.client.post("/api/projects/1/actors/merge",
                                    json={"source_key": "raw:village elder", "target_key": "hezbollah"})
        self.assertEqual(resp.status_code, 403)
        merge.assert_not_called()

    def test_list(self):
        payload = {"actors": list(ACTORS.values()), "registry": [], "registry_version": "x"}
        with patch.object(project_actors, "list_project_actors", return_value=payload):
            resp = self.client.get("/api/projects/1/actors")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["actors"]), 2)


if __name__ == "__main__":
    unittest.main()
