"""POST /api/projects/{project_id}/reports/summary.pdf - route wiring, auth,
and cross-project run rejection. report_data.py/yesterday_comparison.py/
pdf_renderer.py's own logic is covered by their dedicated test modules; this
only asserts the endpoint composes them correctly and enforces access."""

import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

from services.auth import auth
from services.reports import summary_export_jobs
import main

FAKE_USER = {"id": 1, "username": "admin", "role_id": 1, "status": "active"}


def _fake_get_current_user():
    return FAKE_USER


class ReportsRoutesTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        main.app.dependency_overrides[auth.get_current_user] = _fake_get_current_user
        cls._csrf_patcher = patch("services.auth.auth._enforce_csrf")
        cls._csrf_patcher.start()
        cls._perm_patcher = patch(
            "services.auth.permissions_store.user_permission_keys",
            return_value={"articles.view"},
        )
        cls._perm_patcher.start()
        cls._full_access_patcher = patch("services.auth.permissions_store.user_is_full_access", return_value=True)
        cls._full_access_patcher.start()
        # The export's news map reads the database; these tests are about the
        # route, so it answers "no gazetteer" unless a test says otherwise.
        cls._map_patcher = patch("main.map_data.get_project_map", return_value={"gazetteer_ready": False, "points": []})
        cls._map_patcher.start()
        # Likewise an export that names no predictions version looks up the
        # scope's latest saved one; these tests answer "none saved".
        cls._predictions_patcher = patch("main.report_predictions.latest_for_export",
                                         return_value={"version": None, "generating": False})
        cls._predictions_patcher.start()
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls):
        main.app.dependency_overrides.clear()
        cls._csrf_patcher.stop()
        cls._perm_patcher.stop()
        cls._full_access_patcher.stop()
        cls._map_patcher.stop()
        cls._predictions_patcher.stop()


class ReportVariationTests(ReportsRoutesTestCase):
    PROJECT = {"id": 1, "name": "Acme"}
    RUN = {"id": "run-2", "project_id": 1, "sequence_number": 2}

    def test_returns_the_same_run_comparison_used_by_the_pdf(self):
        rows = [{"id": 4, "analysis_status": "success"}, {"id": 5, "analysis_status": "failed"}]
        expected = {"status": "ok", "narrative": "Changed."}
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value=self.RUN), \
             patch("main.fetch_run_article_rows", return_value=rows), \
             patch("main.build_variation_from_last_run", return_value=expected) as build:
            resp = self.client.get("/api/projects/1/reports/variation?run_id=run-2&regenerate=true")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), expected)
        _, kwargs = build.call_args
        self.assertEqual(kwargs["run"], self.RUN)
        self.assertTrue(kwargs["force"])
        report_data = build.call_args.args[1]
        self.assertEqual([row["id"] for row in report_data["_analyzed_rows"]], [4])

    def test_rejects_a_run_from_another_project(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value={"id": "run-2", "project_id": 9}):
            resp = self.client.get("/api/projects/1/reports/variation?run_id=run-2")
        self.assertEqual(resp.status_code, 400)

    def test_passes_an_explicit_previous_run_id_through(self):
        expected = {"status": "ok", "narrative": "Changed."}
        other_run = {"id": "run-1", "project_id": 1}

        def _fake_get_pipeline_run(run_id):
            return self.RUN if run_id == "run-2" else other_run

        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", side_effect=_fake_get_pipeline_run), \
             patch("main.fetch_run_article_rows", return_value=[]), \
             patch("main.build_variation_from_last_run", return_value=expected) as build:
            resp = self.client.get("/api/projects/1/reports/variation?run_id=run-2&previous_run_id=run-1")
        self.assertEqual(resp.status_code, 200)
        _, kwargs = build.call_args
        self.assertEqual(kwargs["previous_run_id"], "run-1")

    def test_rejects_an_explicit_previous_run_id_from_another_project(self):
        def _fake_get_pipeline_run(run_id):
            return self.RUN if run_id == "run-2" else {"id": "run-9", "project_id": 9}

        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", side_effect=_fake_get_pipeline_run):
            resp = self.client.get("/api/projects/1/reports/variation?run_id=run-2&previous_run_id=run-9")
        self.assertEqual(resp.status_code, 400)


class ExportSummaryPdfTests(ReportsRoutesTestCase):
    PROJECT = {"id": 1, "name": "Acme"}

    def test_404_when_project_does_not_exist(self):
        with patch("main.get_project", return_value=None):
            resp = self.client.post("/api/projects/1/reports/summary.pdf")
        self.assertEqual(resp.status_code, 404)

    def test_400_when_the_selected_run_belongs_to_a_different_project(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value={"id": "run-1", "project_id": 2}):
            resp = self.client.post("/api/projects/1/reports/summary.pdf?run_id=run-1")
        self.assertEqual(resp.status_code, 400)
        # main.py's global HTTPException handler reshapes every raised
        # HTTPException to {"error": ...} (see _http_exception_handler), not
        # FastAPI's default {"detail": ...} - matches every other route here.
        self.assertIn("does not belong to this project", resp.json()["error"])

    def test_400_when_the_selected_run_does_not_exist(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value=None):
            resp = self.client.post("/api/projects/1/reports/summary.pdf?run_id=missing")
        self.assertEqual(resp.status_code, 400)

    def test_successful_export_returns_a_pdf_with_a_meaningful_filename(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}) as build_data, \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}) as build_cmp, \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary.pdf?period=7d")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "application/pdf")
        self.assertIn("acme", resp.headers["content-disposition"].lower())
        self.assertIn("summary", resp.headers["content-disposition"].lower())
        self.assertEqual(resp.content, b"%PDF-1.7 fake")
        build_data.assert_called_once()
        build_cmp.assert_called_once()
        render.assert_called_once()

    def test_run_scoped_export_validates_ownership_then_builds_with_that_run(self):
        run = {"id": "run-1", "project_id": 1, "sequence_number": 2}
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value=run), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}) as build_data, \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake"):
            resp = self.client.post("/api/projects/1/reports/summary.pdf?run_id=run-1")

        self.assertEqual(resp.status_code, 200)
        _, kwargs = build_data.call_args
        self.assertEqual(kwargs.get("run"), run)

    def test_arabic_export_passes_the_locale_to_data_comparison_and_renderer(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}) as build_data, \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}) as build_cmp, \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary.pdf?locale=ar")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(build_data.call_args.kwargs["locale"], "ar")
        self.assertEqual(build_cmp.call_args.kwargs["locale"], "ar")
        self.assertEqual(render.call_args.kwargs["locale"], "ar")
        self.assertIn("-ar-", resp.headers["content-disposition"])

    def test_article_list_is_on_by_default_and_can_be_turned_off(self):
        with patch("main.get_project", return_value=self.PROJECT),              patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}) as build_data,              patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}),              patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            self.client.post("/api/projects/1/reports/summary.pdf")
            self.assertTrue(render.call_args.kwargs["include_article_list"])
            self.assertTrue(build_data.call_args.kwargs["localize_source_articles"])
            self.client.post("/api/projects/1/reports/summary.pdf?include_articles=false")
            self.assertFalse(render.call_args.kwargs["include_article_list"])
            self.assertFalse(build_data.call_args.kwargs["localize_source_articles"])

    def test_rejects_an_unsupported_export_locale(self):
        with patch("main.get_project", return_value=self.PROJECT):
            resp = self.client.post("/api/projects/1/reports/summary.pdf?locale=fr")
        self.assertEqual(resp.status_code, 400)

    def test_an_llm_failure_in_the_comparison_still_exports_the_rest_of_the_report(self):
        """build_variation_from_last_run never raises - it degrades to
        status=llm_failed - so a provider outage must not turn the whole
        export into a 500."""
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}), \
             patch("main.build_variation_from_last_run", return_value={"status": "llm_failed", "reason": "boom"}), \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary.pdf")
        self.assertEqual(resp.status_code, 200)
        render.assert_called_once()
        comparison_arg = render.call_args[0][1]
        self.assertEqual(comparison_arg["status"], "llm_failed")

    def test_the_news_map_for_the_same_scope_goes_to_the_renderer(self):
        run = {"id": "run-1", "project_id": 1, "sequence_number": 2}
        map_payload = {"gazetteer_ready": True, "points": [{"place_key": "geonames:1"}]}
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.get_pipeline_run", return_value=run), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}), \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("main.map_data.get_project_map", return_value=map_payload) as get_map, \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            self.client.post("/api/projects/1/reports/summary.pdf?locale=ar")
            self.assertEqual(get_map.call_args.kwargs, {"period": "30d", "run_id": None, "locale": "ar", "article_limit": None})
            self.assertEqual(render.call_args.kwargs["map_data"], map_payload)
            self.client.post("/api/projects/1/reports/summary.pdf?run_id=run-1&period=7d")
            self.assertEqual(get_map.call_args.kwargs["run_id"], "run-1")
            self.assertIsNone(get_map.call_args.kwargs["period"])

    def test_a_map_that_fails_to_load_is_left_out_not_a_failed_export(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}), \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("main.map_data.get_project_map", side_effect=RuntimeError("db down")), \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary.pdf")
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(render.call_args.kwargs["map_data"])

    def test_rendering_failure_is_a_500_not_a_partial_pdf(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}), \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("services.reports.pdf_renderer.render_summary_pdf", side_effect=RuntimeError("boom")):
            resp = self.client.post("/api/projects/1/reports/summary.pdf")
        self.assertEqual(resp.status_code, 500)

    def test_requires_articles_view_permission(self):
        with patch("services.auth.permissions_store.user_permission_keys", return_value=set()), \
             patch("services.auth.permissions_store.user_is_full_access", return_value=False):
            resp = self.client.post("/api/projects/1/reports/summary.pdf")
        self.assertEqual(resp.status_code, 403)


class SummaryExportJobTests(ReportsRoutesTestCase):
    """POST .../summary-exports runs the same export in the background; the
    dialog polls its stage and then downloads the finished file."""

    PROJECT = {"id": 1, "name": "Acme"}

    def _wait_until_finished(self, export_id, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            body = self.client.get(f"/api/projects/1/reports/summary-exports/{export_id}").json()
            if body["status"] != "running":
                return body
            time.sleep(0.02)
        self.fail("export never finished")

    def test_runs_in_the_background_reports_stages_and_serves_the_pdf(self):
        seen_stages = []

        def build_data(*args, progress=None, **kwargs):
            progress("translating_article_list", 8, 20)
            seen_stages.append("translating_article_list")
            return {"project": {"id": 1, "name": "Acme"}}

        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", side_effect=build_data) as build, \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary-exports?locale=ar&include_articles=false")
            self.assertEqual(resp.status_code, 202)
            export_id = resp.json()["export_id"]
            finished = self._wait_until_finished(export_id)

        self.assertEqual(finished["status"], "done")
        self.assertIn("-ar-", finished["filename"])
        self.assertEqual(seen_stages, ["translating_article_list"])
        self.assertFalse(build.call_args.kwargs["localize_source_articles"])
        self.assertFalse(render.call_args.kwargs["include_article_list"])

        file_resp = self.client.get(f"/api/projects/1/reports/summary-exports/{export_id}/file")
        self.assertEqual(file_resp.status_code, 200)
        self.assertEqual(file_resp.content, b"%PDF-1.7 fake")
        self.assertIn("acme", file_resp.headers["content-disposition"].lower())

    def test_the_dashboards_map_pictures_reach_the_renderer_and_bad_ones_are_dropped(self):
        import base64
        import struct

        def png_of(width, height):
            return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"

        png = png_of(1570, 900)
        body = {"map_images": {
            "YE": base64.b64encode(png).decode(),
            "other": base64.b64encode(png).decode(),
            "LB": "not base64 !!",
            "SA": base64.b64encode(b"GIF89a").decode(),
            "../etc": base64.b64encode(png).decode(),
            "YE~geonames:71137": base64.b64encode(png).decode(),
            "YE~../etc": base64.b64encode(png).decode(),
            # Tiny on the wire, but declares a canvas that decodes to gigabytes.
            "AE": base64.b64encode(png_of(30000, 30000)).decode(),
            "KW": base64.b64encode(png_of(0, 900)).decode(),
            "QA": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"rest").decode(),
        }}
        with patch("main.get_project", return_value=self.PROJECT),              patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}),              patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}),              patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF-1.7 fake") as render:
            resp = self.client.post("/api/projects/1/reports/summary-exports?detailed_maps=true", json=body)
            self.assertEqual(resp.status_code, 202)
            self.assertEqual(self._wait_until_finished(resp.json()["export_id"])["status"], "done")
            self.assertEqual(render.call_args.kwargs["map_images"],
                             {"YE": png, "other": png, "YE~geonames:71137": png})
            self.assertTrue(render.call_args.kwargs["detailed_maps"])

            resp = self.client.post("/api/projects/1/reports/summary-exports")
            self._wait_until_finished(resp.json()["export_id"])
            self.assertEqual(render.call_args.kwargs["map_images"], {})
            self.assertFalse(render.call_args.kwargs["detailed_maps"])

    def test_a_rendering_failure_marks_the_job_failed(self):
        with patch("main.get_project", return_value=self.PROJECT), \
             patch("main.build_report_data", return_value={"project": {"id": 1, "name": "Acme"}}), \
             patch("main.build_variation_from_last_run", return_value={"status": "unavailable"}), \
             patch("services.reports.pdf_renderer.render_summary_pdf", side_effect=RuntimeError("boom")):
            export_id = self.client.post("/api/projects/1/reports/summary-exports").json()["export_id"]
            finished = self._wait_until_finished(export_id)
        self.assertEqual(finished["status"], "failed")
        self.assertEqual(finished["error"], "Failed to generate the report PDF.")
        resp = self.client.get(f"/api/projects/1/reports/summary-exports/{export_id}/file")
        self.assertEqual(resp.status_code, 409)

    def test_validation_errors_are_immediate_not_failed_jobs(self):
        with patch("main.get_project", return_value=self.PROJECT):
            resp = self.client.post("/api/projects/1/reports/summary-exports?locale=fr")
        self.assertEqual(resp.status_code, 400)

    def test_another_users_or_projects_export_is_not_found(self):
        job = summary_export_jobs.start_export(project_id=1, user_id=999, work=lambda progress: (b"%PDF", "x.pdf"))
        resp = self.client.get(f"/api/projects/1/reports/summary-exports/{job['export_id']}")
        self.assertEqual(resp.status_code, 404)
        mine = summary_export_jobs.start_export(project_id=2, user_id=FAKE_USER["id"], work=lambda progress: (b"%PDF", "x.pdf"))
        resp = self.client.get(f"/api/projects/1/reports/summary-exports/{mine['export_id']}")
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
