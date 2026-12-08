import json
import os
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from llm_client import LLMConnectionError
from services.auth import auth
from services.geo import location_backfill
import main


class BackfillTestCase(unittest.TestCase):
    def setUp(self):
        location_backfill._jobs.clear()
        patches = [
            # The job's worker runs inline, so each test sees its final state.
            patch.object(location_backfill, "_spawn", location_backfill._run),
            patch.object(location_backfill, "shared_geocoder", return_value=object()),
            patch.object(location_backfill.config, "ANALYSIS_CONCURRENCY", 1),
            patch.object(location_backfill.article_locations, "is_ready", return_value=True),
        ]
        self.recompute = patch("services.incidents.incidents.compute_project_incidents").start()
        self.addCleanup(patch.stopall)
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(location_backfill._jobs.clear)

    def _start(self, article_ids, locate):
        with patch.object(location_backfill.article_locations, "articles_needing_locations", return_value=article_ids), \
             patch.object(location_backfill.article_locations, "locate_article", side_effect=locate) as mock_locate:
            view = location_backfill.start_backfill(3, user_id=1)
        return location_backfill.get_job(view["job_id"], project_id=3), mock_locate


class StartBackfillTests(BackfillTestCase):
    def test_locates_every_article_and_counts_outcomes(self):
        outcomes = {1: {"ok": True, "resolved": 2}, 2: {"ok": False, "error": "invalid_response"},
                    3: {"ok": True, "resolved": 0}}
        job, mock_locate = self._start([1, 2, 3], lambda article_id, **_: outcomes[article_id])
        self.assertEqual(job["status"], "done")
        self.assertEqual((job["total"], job["done"], job["located"], job["failed"], job["places_resolved"]),
                         (3, 3, 2, 1, 2))
        self.assertEqual(mock_locate.call_count, 3)

    def test_an_unexpected_error_fails_only_that_article(self):
        def locate(article_id, **_):
            if article_id == 1:
                raise RuntimeError("boom")
            return {"ok": True, "resolved": 1}

        job, _ = self._start([1, 2], locate)
        self.assertEqual((job["status"], job["located"], job["failed"]), ("done", 1, 1))

    def test_an_unreachable_provider_stops_the_whole_backfill(self):
        job, mock_locate = self._start([1, 2, 3], lambda article_id, **_: (_ for _ in ()).throw(LLMConnectionError("down")))
        self.assertEqual(job["status"], "failed")
        # The provider's code (the map page words it), not its raw text.
        self.assertEqual(json.loads(job["error"]), {"code": "llm_connection_error"})
        self.assertEqual(mock_locate.call_count, 1)

    def test_nothing_to_do_is_done_immediately(self):
        job, mock_locate = self._start([], lambda *_args, **_kwargs: None)
        self.assertEqual((job["status"], job["total"]), ("done", 0))
        mock_locate.assert_not_called()

    def test_refused_without_a_gazetteer(self):
        with patch.object(location_backfill.article_locations, "is_ready", return_value=False):
            with self.assertRaises(ValueError):
                location_backfill.start_backfill(3)

    def test_cancel_lands_at_the_next_article(self):
        job_ids = []

        def locate(article_id, **_):
            location_backfill.cancel_job(job_ids[0], project_id=3)
            return {"ok": True, "resolved": 1}

        original_record = location_backfill._jobs.__setitem__

        def remember(job_id, job):
            job_ids.append(job_id)
            original_record(job_id, job)

        with patch.object(location_backfill, "_jobs", wraps=location_backfill._jobs) as jobs:
            jobs.__setitem__.side_effect = remember
            job, mock_locate = self._start([1, 2, 3], locate)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(mock_locate.call_count, 1)
        self.assertTrue(job["cancel_requested"])
        # The one article it did locate still regroups incidents.
        self.recompute.assert_called_once_with(3)

    def test_no_incident_recompute_when_nothing_was_located(self):
        job, _ = self._start([1], lambda article_id, **_: {"ok": False, "error": "invalid_response"})
        self.assertEqual(job["status"], "done")
        self.recompute.assert_not_called()

    def test_an_unreachable_provider_stops_every_worker_and_stays_failed(self):
        calls = []

        def locate(article_id, **_):
            calls.append(article_id)
            raise LLMConnectionError("down")

        with patch.object(location_backfill.config, "ANALYSIS_CONCURRENCY", 2):
            job, _ = self._start(list(range(1, 21)), locate)
        self.assertEqual(job["status"], "failed")
        # The provider's code (the map page words it), not its raw text.
        self.assertEqual(json.loads(job["error"]), {"code": "llm_connection_error"})
        # Only the articles already picked up when the provider failed ran.
        self.assertLessEqual(len(calls), 2)

    def test_cancel_after_the_job_ended_does_not_mark_it_stopping(self):
        job, _ = self._start([1], lambda article_id, **_: {"ok": True})
        self.assertTrue(location_backfill.cancel_job(job["job_id"], project_id=3))
        self.assertFalse(location_backfill.get_job(job["job_id"], project_id=3)["cancel_requested"])

    def test_one_running_job_per_project(self):
        release = threading.Event()
        started = threading.Event()

        def locate(article_id, **_):
            started.set()
            release.wait(5)
            return {"ok": True}

        def spawn(job_id, article_ids):
            threading.Thread(target=location_backfill._run, args=(job_id, article_ids), daemon=True).start()

        with patch.object(location_backfill, "_spawn", spawn), \
             patch.object(location_backfill.article_locations, "articles_needing_locations", return_value=[1]), \
             patch.object(location_backfill.article_locations, "locate_article", side_effect=locate):
            first = location_backfill.start_backfill(3)
            started.wait(5)
            second = location_backfill.start_backfill(3)
            other_project = location_backfill.active_job_for_project(4)
            release.set()
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertIsNone(other_project)

    def test_a_job_is_only_visible_under_its_own_project(self):
        job, _ = self._start([1], lambda article_id, **_: {"ok": True})
        self.assertIsNone(location_backfill.get_job(job["job_id"], project_id=99))
        self.assertFalse(location_backfill.cancel_job(job["job_id"], project_id=99))


FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


class LocationRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        cls._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys",
                  return_value={"pipeline.run", "pipeline.view", "pipeline.stop"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=True),
            patch("main.get_project", return_value={"id": 3}),
        ]
        for patcher in cls._patchers:
            patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        for patcher in cls._patchers:
            patcher.stop()

    def test_start_returns_the_job(self):
        view = {"job_id": "abc", "status": "running"}
        with patch("main.get_active_run_for_project", return_value=None), \
             patch("main.location_backfill.start_backfill", return_value=view) as mock_start:
            resp = self.client.post("/api/projects/3/locations/backfill")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.json(), view)
        self.assertEqual(mock_start.call_args.args, (3,))

    def test_start_is_refused_while_an_analysis_run_is_active(self):
        with patch("main.get_active_run_for_project", return_value={"id": "run-1"}), \
             patch("main.location_backfill.start_backfill") as mock_start:
            resp = self.client.post("/api/projects/3/locations/backfill")
        self.assertEqual(resp.status_code, 409)
        mock_start.assert_not_called()

    def test_start_without_a_gazetteer_is_a_400(self):
        with patch("main.get_active_run_for_project", return_value=None), \
             patch("main.location_backfill.start_backfill", side_effect=ValueError("No gazetteer")):
            resp = self.client.post("/api/projects/3/locations/backfill")
        self.assertEqual(resp.status_code, 400)

    def test_poll_and_cancel_unknown_job_are_404(self):
        with patch("main.location_backfill.get_job", return_value=None):
            self.assertEqual(self.client.get("/api/projects/3/locations/backfill/nope").status_code, 404)
        with patch("main.location_backfill.cancel_job", return_value=False):
            self.assertEqual(self.client.post("/api/projects/3/locations/backfill/nope/cancel").status_code, 404)

    def test_reresolve_returns_counts(self):
        counts = {"mentions": 4, "resolved": 3, "unresolved": 1}
        with patch("main.article_locations.is_ready", return_value=True), \
             patch("main.article_locations.reresolve", return_value=counts) as mock_reresolve:
            resp = self.client.post("/api/projects/3/locations/reresolve")
        self.assertEqual(resp.json(), counts)
        self.assertEqual(mock_reresolve.call_args.kwargs, {"project_id": 3})

    def test_reresolve_without_a_gazetteer_is_a_400(self):
        with patch("main.article_locations.is_ready", return_value=False):
            self.assertEqual(self.client.post("/api/projects/3/locations/reresolve").status_code, 400)


if __name__ == "__main__":
    unittest.main()
