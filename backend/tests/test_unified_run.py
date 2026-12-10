"""The unified run's driver and start paths (services/pipeline/unified_run.py).

No database: the collection/pipeline stores are patched, so these pin the
hand-off decisions - what a finished collection run leads to - not the SQL."""

import unittest
from unittest.mock import patch

from services.pipeline import unified_run


def _active(status="running"):
    return {"id": "r1", "status": status, "project_id": 7}


class DriveTests(unittest.TestCase):
    def _drive(self, collection_status, scope):
        finished, analyzed = [], []
        with patch("services.collection.runs_store.get_run", return_value={"id": "c1", "status": collection_status}), \
             patch("services.collection.runs_store.cancel_run") as cancel, \
             patch("services.pipeline.pipeline_runs.get_pipeline_run", return_value=_active()), \
             patch("services.pipeline.pipeline._is_cancel_requested", return_value=False), \
             patch("services.pipeline.pipeline._finish_run", side_effect=lambda *a, **k: finished.append(k)), \
             patch("services.pipeline.pipeline.run_analysis_pipeline",
                   side_effect=lambda *a, **k: analyzed.append(a)), \
             patch.object(unified_run.db, "fetch_one", return_value=None):
            unified_run._drive("r1", 7, "c1", scope)
        return finished, analyzed, cancel

    def test_successful_collection_continues_into_analysis_with_the_requested_scope(self):
        for status in ("success", "partial"):
            finished, analyzed, _ = self._drive(status, "all")
            self.assertEqual(analyzed, [("r1", 7, "all")], status)
            self.assertEqual(finished, [])

    def test_failed_collection_ends_the_run_without_analysis(self):
        finished, analyzed, _ = self._drive("failed", "pending")
        self.assertEqual(analyzed, [])
        self.assertEqual(finished[0]["status"], "failed")
        self.assertEqual(finished[0]["stage"], "error")

    def test_cancelled_collection_cancels_the_run(self):
        finished, analyzed, _ = self._drive("cancelled", "pending")
        self.assertEqual(analyzed, [])
        self.assertEqual(finished[0]["status"], "cancelled")

    def test_collect_only_run_finishes_after_collection(self):
        finished, analyzed, _ = self._drive("success", "none")
        self.assertEqual(analyzed, [])
        self.assertEqual((finished[0]["status"], finished[0]["stage"]), ("success", "done"))

    def test_stopping_the_run_cancels_the_collection_run(self):
        with patch("services.pipeline.pipeline_runs.get_pipeline_run", return_value=_active("cancelled")), \
             patch("services.collection.runs_store.cancel_run") as cancel, \
             patch("services.pipeline.pipeline._clear_cancellation"), \
             patch("services.pipeline.pipeline.run_analysis_pipeline") as analysis:
            unified_run._drive("r1", 7, "c1", "pending")
        cancel.assert_called_once_with("c1")
        analysis.assert_not_called()


class AdoptTests(unittest.TestCase):
    def test_a_collection_run_without_the_analyze_option_is_not_adopted(self):
        with patch.object(unified_run.db, "fetch_one") as fetch:
            self.assertIsNone(unified_run.adopt({"id": "c1", "project_id": 7, "options": {"crawl": True}}))
        fetch.assert_not_called()

    def test_an_already_adopted_run_starts_no_second_driver(self):
        with patch.object(unified_run.db, "fetch_one", return_value=None), \
             patch.object(unified_run, "_start_driver") as start:
            result = unified_run.adopt({"id": "c1", "project_id": 7, "options": {"analyze": True}})
        self.assertIsNone(result)
        start.assert_not_called()

    def test_adoption_starts_a_driver_with_the_options_scope(self):
        with patch.object(unified_run.db, "fetch_one", return_value={"id": "x"}), \
             patch.object(unified_run, "_start_driver") as start, \
             patch("services.pipeline.pipeline_runs.get_pipeline_run", return_value={"id": "x"}):
            unified_run.adopt({"id": "c1", "project_id": 7, "options": {"analyze": True, "analysis_scope": "all"}})
        self.assertEqual(start.call_args.args[1:], (7, "c1", "all"))

    def test_scope_is_clamped(self):
        self.assertEqual(unified_run._scope("bogus"), "pending")
        self.assertEqual(unified_run._scope("none"), "none")


class StartFullRunTests(unittest.TestCase):
    def _start(self, scope, *, has_sources):
        row = {"x": 1} if has_sources else None
        with patch("services.pipeline.pipeline_runs.get_active_run_for_project", return_value=None), \
             patch("services.collection.runs_store.reclaim_stale_runs"), \
             patch("services.collection.schedule.get_settings", return_value={}), \
             patch("services.collection.schedule._wants_news_collector", return_value=False), \
             patch.object(unified_run.db, "fetch_one", return_value=row), \
             patch("services.pipeline.pipeline.start_or_reuse_analysis_run",
                   return_value={"run_id": "a1", "started": True}) as analysis:
            return unified_run.start_full_run(7, {"id": 1}, scope=scope), analysis

    def test_nothing_to_collect_runs_analysis_only(self):
        result, analysis = self._start("all", has_sources=False)
        analysis.assert_called_once_with(7, "all")
        self.assertEqual(result["run_id"], "a1")
        self.assertIsNone(result["collection_run_id"])

    def test_nothing_to_collect_is_an_error_for_collect_only(self):
        with self.assertRaises(ValueError):
            self._start("none", has_sources=False)


if __name__ == "__main__":
    unittest.main()
