import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from services.articles import reanalyze
from services.articles import store

# The location stage after a save would otherwise check the configured
# database for a gazetteer and, once one is imported there, call the real
# model from these tests. LocateAfterAnalysisHookTests covers the hook itself.
_locate_patcher = patch("services.articles.reanalyze.locate_after_analysis")


def setUpModule():
    _locate_patcher.start()


def tearDownModule():
    _locate_patcher.stop()


class PrimaryProjectIdForArticleTests(unittest.TestCase):
    def test_exactly_one_linked_project_is_returned(self):
        with patch("services.articles.reanalyze.db.fetch_all", return_value=[{"project_id": 7}]):
            self.assertEqual(reanalyze._primary_project_id_for_article(1), 7)

    def test_zero_linked_projects_returns_none(self):
        with patch("services.articles.reanalyze.db.fetch_all", return_value=[]):
            self.assertIsNone(reanalyze._primary_project_id_for_article(1))

    def test_multiple_linked_projects_returns_none(self):
        with patch("services.articles.reanalyze.db.fetch_all", return_value=[{"project_id": 7}, {"project_id": 8}]):
            self.assertIsNone(reanalyze._primary_project_id_for_article(1))

    def test_query_error_returns_none(self):
        with patch("services.articles.reanalyze.db.fetch_all", side_effect=RuntimeError("boom")):
            self.assertIsNone(reanalyze._primary_project_id_for_article(1))


class ProjectContextForTests(unittest.TestCase):
    PROJECT = {
        "name": "Fuel crisis", "description": "Shortages and prices of gasoline and diesel.",
        "location": "Lebanon", "keywords": ["fuel", "diesel", " ", None],
    }

    def test_includes_name_description_location_and_keywords(self):
        with patch("services.projects.projects_store.get_project", return_value=dict(self.PROJECT)):
            context = reanalyze._project_context_for(7)
        self.assertIn("Project: Fuel crisis", context)
        self.assertIn("Description: Shortages and prices of gasoline and diesel.", context)
        self.assertIn("Location: Lebanon", context)
        self.assertIn("Keywords: fuel, diesel", context)

    def test_no_single_project_yields_empty_context_without_lookup(self):
        with patch("services.projects.projects_store.get_project") as mock_get:
            self.assertEqual(reanalyze._project_context_for(None), "")
        mock_get.assert_not_called()

    def test_failing_or_missing_project_yields_empty_context(self):
        with patch("services.projects.projects_store.get_project", side_effect=RuntimeError("boom")):
            self.assertEqual(reanalyze._project_context_for(7), "")
        with patch("services.projects.projects_store.get_project", return_value=None):
            self.assertEqual(reanalyze._project_context_for(7), "")

    def test_context_is_truncated_at_1500_characters(self):
        project = {**self.PROJECT, "description": "d" * 5000}
        with patch("services.projects.projects_store.get_project", return_value=project):
            self.assertEqual(len(reanalyze._project_context_for(7)), 1500)


class ReanalyzePassesProjectContextTests(unittest.TestCase):
    ARTICLE_ROW = {"id": 1, "url": "https://example.com/a", "title": "t", "text": "x" * 300}
    PROJECT = {"name": "Fuel crisis", "description": "Fuel shortages", "location": "Lebanon", "keywords": ["fuel"]}

    def _run(self, linked_rows, project=None, project_error=None, pov=None, key="project_context"):
        get_project = patch("services.projects.projects_store.get_project",
                            side_effect=project_error, return_value=project)
        get_pov = patch("services.projects.sentiment_pov.get_pov",
                        return_value=pov or {"configured": False})
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze.db.fetch_all", return_value=linked_rows), \
             patch("services.articles.reanalyze.analyze_article",
                   return_value={"analysis_status": "success", "analysis_error": None}) as mock_analyze, \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})), \
             get_project, get_pov:
            reanalyze.reanalyze_article(1)
        return mock_analyze.call_args.kwargs[key]

    def test_the_projects_point_of_view_reaches_analyze_article(self):
        pov = {"configured": True, "name_en": "Lebanon", "name_ar": "لبنان", "key": "lebanon",
               "country": "LB", "aliases": [], "description": "its people"}
        passed = self._run([{"project_id": 7}], project=dict(self.PROJECT), pov=pov, key="point_of_view")
        self.assertEqual((passed["name"], passed["key"], passed["country"]), ("Lebanon", "lebanon", "LB"))
        # None when the project has none, or the article has no single project.
        self.assertIsNone(self._run([{"project_id": 7}], project=dict(self.PROJECT), key="point_of_view"))
        self.assertIsNone(self._run([{"project_id": 7}, {"project_id": 8}], pov=pov, key="point_of_view"))

    def test_single_linked_project_context_reaches_analyze_article(self):
        context = self._run([{"project_id": 7}], project=dict(self.PROJECT))
        for expected in ("Fuel crisis", "Fuel shortages", "Lebanon", "fuel"):
            self.assertIn(expected, context)

    def test_zero_or_multiple_linked_projects_pass_empty_context(self):
        self.assertEqual(self._run([], project=dict(self.PROJECT)), "")
        self.assertEqual(self._run([{"project_id": 7}, {"project_id": 8}], project=dict(self.PROJECT)), "")

    def test_failing_project_lookup_passes_empty_context(self):
        self.assertEqual(self._run([{"project_id": 7}], project_error=RuntimeError("boom")), "")


class ArticleSourceFieldsTests(unittest.TestCase):
    def test_includes_source_provenance(self):
        """store._resolved_publisher_url() (verified/source_domain) prefers
        source_provenance.original_url over the article's own `url` - which
        for an LLM split is a synthetic document://... reference with no
        publisher identity. Without this field in the reanalysis projection,
        a reanalyzed article resolves off that synthetic url instead and
        loses the publisher identity it was materialized with."""
        self.assertIn("source_provenance", reanalyze.ARTICLE_SOURCE_FIELDS)


class ReanalyzeArticleTests(unittest.TestCase):
    ARTICLE_ROW = {"id": 1, "url": "https://example.com/a", "title": "t", "text": "x" * 300}

    def test_article_not_found_reports_not_found_without_running_analysis(self):
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=None), \
             patch("services.articles.reanalyze.analyze_article") as mock_analyze:
            result = reanalyze.reanalyze_article(999)
        self.assertFalse(result["ok"])
        self.assertEqual(result["analysis_status"], "not_found")
        mock_analyze.assert_not_called()

    def test_successful_analysis_saves_and_reports_ok(self):
        analysis_result = {"analysis_status": "success", "analysis_error": None, "sentiment": "positive"}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=5), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})) as mock_save:
            result = reanalyze.reanalyze_article(1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["analysis_status"], "success")
        args, kwargs = mock_save.call_args
        saved_articles = args[0]
        self.assertEqual(saved_articles[0]["url"], "https://example.com/a")
        self.assertEqual(saved_articles[0]["sentiment"], "positive")
        self.assertEqual(kwargs["project_id"], 5)

    def test_failed_analysis_status_is_not_ok_even_though_save_succeeded(self):
        analysis_result = {"analysis_status": "failed", "analysis_error": "model_unavailable"}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})):
            result = reanalyze.reanalyze_article(1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["analysis_status"], "failed")
        self.assertEqual(result["analysis_error"], "model_unavailable")

    def test_analyze_article_raising_marks_failed_and_returns_ok_false(self):
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None), \
             patch("services.articles.reanalyze.analyze_article", side_effect=RuntimeError("boom")), \
             patch("services.articles.reanalyze._mark_failed") as mock_mark_failed, \
             patch("services.articles.reanalyze.save_articles") as mock_save:
            result = reanalyze.reanalyze_article(1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["analysis_status"], "failed")
        mock_mark_failed.assert_called_once()
        mock_save.assert_not_called()

    def test_reanalysis_carries_source_provenance_into_the_saved_article(self):
        """Regression test: an approved LLM-split candidate is materialized
        with source_provenance.original_url set
        (project_document_articles._materialize()), which is what lets
        store._article_row() resolve `verified`/`source_domain` off the real
        publisher URL instead of the article's own synthetic `url`
        (document://project-document/<id>/article/<n>). Before this fix,
        load_article_for_reanalysis()'s select list dropped source_provenance,
        so the dict handed to save_articles() on every reanalysis pass had
        already lost it - silently re-resolving to the synthetic url and
        blanking out both fields the moment analysis re-ran."""
        stored_row = {
            "id": 1,
            "url": "document://project-document/9/article/3",
            "source": "report.pdf",
            "source_url": "document://project-document/9",
            "title": "t",
            "author": None,
            "published": None,
            "text": "x" * 300,
            "source_provenance": {"original_url": "https://www.reuters.com/world/a1"},
        }
        analysis_result = {"analysis_status": "success", "analysis_error": None, "sentiment": "positive"}

        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(stored_row)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=5), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})) as mock_save:
            result = reanalyze.reanalyze_article(1)

        self.assertTrue(result["ok"])
        saved_article = mock_save.call_args[0][0][0]
        self.assertEqual(
            saved_article.get("source_provenance", {}).get("original_url"),
            "https://www.reuters.com/world/a1",
        )
        # And store._article_row() actually resolves verified/source_domain
        # correctly off what reanalyze_article() produced here - closing the
        # loop from "the field survived the merge" to "the write is correct".
        # _article_write_fields() is pinned (as in test_store.py's own
        # ArticleRowFieldHandlingTests) so this doesn't depend on a real
        # database connection to resolve which columns exist.
        with patch("services.articles.store._article_write_fields", return_value=["source_domain", "verified"]):
            fields, params = store._article_row(saved_article)
        row = dict(zip(fields, params))
        self.assertEqual(row.get("source_domain"), "reuters.com")
        self.assertTrue(row.get("verified"))

    def test_save_failure_is_reported_without_raising(self):
        analysis_result = {"analysis_status": "success", "analysis_error": None}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", side_effect=RuntimeError("db down")), \
             patch("services.articles.reanalyze._mark_failed") as mock_mark_failed:
            result = reanalyze.reanalyze_article(1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["analysis_status"], "failed")
        mock_mark_failed.assert_called_once()


class SnapshotOnSaveTests(unittest.TestCase):
    """A successful save always gets a comparison-history snapshot now - a
    real run_id when this is part of a tracked analysis run, otherwise a
    synthetic per-project-per-day one (see article_analyses.
    ensure_adhoc_snapshot_run) so a one-off retry (main.py's .../analyze,
    .../reprocess) isn't invisible to point-in-time historical reporting
    comparison the way it used to be."""

    ARTICLE_ROW = {"id": 1, "url": "https://example.com/a", "title": "t", "text": "x" * 300}

    def test_run_scoped_save_snapshots_against_the_real_run(self):
        analysis_result = {"analysis_status": "success", "analysis_error": None}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=5), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})), \
             patch("services.articles.reanalyze.ensure_adhoc_snapshot_run") as adhoc, \
             patch("services.articles.reanalyze.record_analysis_snapshot") as snapshot:
            reanalyze.reanalyze_article(1, run_id="run-9")
        snapshot.assert_called_once_with("run-9", 1)
        adhoc.assert_not_called()

    def test_one_off_save_snapshots_against_a_synthetic_adhoc_run(self):
        analysis_result = {"analysis_status": "success", "analysis_error": None}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=5), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})), \
             patch("services.articles.reanalyze.ensure_adhoc_snapshot_run", return_value="snap-5-2026-03-05") as adhoc, \
             patch("services.articles.reanalyze.record_analysis_snapshot") as snapshot:
            reanalyze.reanalyze_article(1)
        adhoc.assert_called_once_with(5)
        snapshot.assert_called_once_with("snap-5-2026-03-05", 1)

    def test_no_snapshot_when_nothing_was_actually_saved(self):
        analysis_result = {"analysis_status": "success", "analysis_error": None}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=5), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(0, {})), \
             patch("services.articles.reanalyze.ensure_adhoc_snapshot_run") as adhoc, \
             patch("services.articles.reanalyze.record_analysis_snapshot") as snapshot:
            reanalyze.reanalyze_article(1)
        adhoc.assert_not_called()
        snapshot.assert_not_called()

    def test_no_snapshot_when_the_adhoc_run_could_not_be_created(self):
        """No DB, or an article linked to zero/several projects - best-effort,
        same as record_analysis_snapshot's own failure handling."""
        analysis_result = {"analysis_status": "success", "analysis_error": None}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(1, {})), \
             patch("services.articles.reanalyze.ensure_adhoc_snapshot_run", return_value=None), \
             patch("services.articles.reanalyze.record_analysis_snapshot") as snapshot:
            reanalyze.reanalyze_article(1)
        snapshot.assert_not_called()


class ReanalyzeArticlesBatchTests(unittest.TestCase):
    def test_runs_each_article_independently_and_collects_results(self):
        with patch("services.articles.reanalyze.reanalyze_article",
                   side_effect=lambda aid, run_id=None: {"article_id": aid, "ok": True}) as mock_single:
            results = reanalyze.reanalyze_articles([1, 2, 3])
        self.assertEqual(results, [{"article_id": 1, "ok": True}, {"article_id": 2, "ok": True}, {"article_id": 3, "ok": True}])
        self.assertEqual(mock_single.call_count, 3)

    def test_run_id_is_passed_through_to_every_article(self):
        """The analysis run tags the articles it analyzes, so per-run
        dashboard/report scoping has something to filter on."""
        with patch("services.articles.reanalyze.reanalyze_article",
                   side_effect=lambda aid, run_id=None: {"article_id": aid, "run_id": run_id}) as mock_single:
            results = reanalyze.reanalyze_articles([7, 8], run_id="run-1")
        self.assertEqual([r["run_id"] for r in results], ["run-1", "run-1"])
        self.assertEqual(mock_single.call_count, 2)


class MarkHelpersTests(unittest.TestCase):
    def test_mark_processing_swallows_db_errors(self):
        with patch("services.articles.reanalyze.db.execute", side_effect=RuntimeError("boom")):
            reanalyze.mark_processing(1)  # must not raise

    def test_mark_reprocess_requested_returns_a_timestamp_even_on_db_error(self):
        with patch("services.articles.reanalyze.db.execute", side_effect=RuntimeError("boom")):
            result = reanalyze.mark_reprocess_requested(1)
        self.assertIsInstance(result, str)
        self.assertTrue(result)



class LocateAfterAnalysisHookTests(unittest.TestCase):
    ARTICLE_ROW = {"id": 1, "url": "https://example.com/a", "title": "t", "text": "x" * 300}

    def _reanalyze(self, saved=1, analysis_result=None):
        analysis_result = analysis_result or {"analysis_status": "success", "region": "Yemen"}
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)), \
             patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None), \
             patch("services.articles.reanalyze.analyze_article", return_value=analysis_result), \
             patch("services.articles.reanalyze.save_articles", return_value=(saved, {})), \
             patch("services.articles.reanalyze.ensure_adhoc_snapshot_run", return_value=None), \
             patch("services.articles.reanalyze.locate_after_analysis",
                   side_effect=lambda *args: {"ok": False, "error": "model down"}) as mock_locate:
            result = reanalyze.reanalyze_article(1)
        return result, mock_locate

    def test_runs_after_a_save_with_the_article_and_its_analysis(self):
        result, mock_locate = self._reanalyze()
        article_id, article, analysis_result = mock_locate.call_args.args
        self.assertEqual((article_id, article["title"], analysis_result["region"]), (1, "t", "Yemen"))
        # A failed location pass leaves the article's own outcome alone.
        self.assertTrue(result["ok"])

    def test_runs_before_the_run_snapshot_so_it_freezes_the_located_region(self):
        calls = []
        with patch("services.articles.reanalyze.load_article_for_reanalysis", return_value=dict(self.ARTICLE_ROW)),              patch("services.articles.reanalyze._primary_project_id_for_article", return_value=None),              patch("services.articles.reanalyze.analyze_article", return_value={"analysis_status": "success"}),              patch("services.articles.reanalyze.save_articles", return_value=(1, {})),              patch("services.articles.reanalyze.locate_after_analysis",
                   side_effect=lambda *args: calls.append("locate")),              patch("services.articles.reanalyze.record_analysis_snapshot",
                   side_effect=lambda *args: calls.append("snapshot")):
            reanalyze.reanalyze_article(1, run_id="run-1")
        self.assertEqual(calls, ["locate", "snapshot"])

    def test_not_run_when_nothing_was_saved(self):
        _, mock_locate = self._reanalyze(saved=0)
        mock_locate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
