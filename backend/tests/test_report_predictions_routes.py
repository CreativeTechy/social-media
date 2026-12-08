"""AI Predictions routes and their place in the Export Summary: access checks
on every endpoint, scope validation, and that the PDF renders exactly the
saved version the page showed - never a newly generated one."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import fitz

import main
from services.reports import pdf_renderer
from services.reports import predictions as P
from test_reports_routes import ReportsRoutesTestCase

PROJECT = {"id": 1, "name": "Acme"}
RUN = {"id": "run-2", "project_id": 1, "sequence_number": 2}

PREDICTION = {
    "statement": "The transport ministry publishes a decision on the disputed port fees.",
    "timeframe_start": "2026-11-01", "timeframe_end": "2026-11-20",
    "reasoning": "The ministry said it is reviewing complaints from traders and shippers.",
    "evidence_ids": [2, 4], "evidence_strength": "moderate",
    "strength_explanation": "Two independent reports point to an active review.",
    "assumptions": ["The review is not postponed."],
    "alternative_outcome": "The ministry keeps the fees and only issues guidance.",
    "contradicting_evidence_ids": [3],
    "supporting_signals": ["A ministry hearing is scheduled."],
    "weakening_signals": ["The fees are collected without comment."],
}
VERSION = {
    "id": 41, "scope_key": "period:30d", "period": "30d", "run_id": None, "horizon_days": 30,
    "outcome": "predictions", "generated_at": "2026-10-28T12:00:00+00:00",
    "forecast_anchor": "2026-10-28", "forecast_start": "2026-10-29", "forecast_end": "2026-11-27",
    "evidence_start": "2026-10-20", "evidence_cutoff": "2026-10-23", "is_run_snapshot": False, "is_historical": False,
    "coverage": {"usable_articles": 6, "supplied_groups": 4, "supplied_articles": 5, "duplicates_collapsed": 1,
                 "undated_supplied": 0, "old_supplied": 0, "selection": {"strategy": "all", "omitted_groups": 0}},
    "evidence": [{"id": i, "title": f"Port report {i}", "published": "2026-10-2%d" % i, "group_size": 2 if i == 2 else 1}
                 for i in (1, 2, 3, 4)],
    "predictions": [PREDICTION], "insufficient_reason": None,
    "translation": {"locale": "en", "status": "canonical"},
}


class PredictionRouteTests(ReportsRoutesTestCase):
    def test_get_reads_the_saved_version_for_the_scope(self):
        view = {"version": VERSION, "generation": None}
        with patch("main.get_project", return_value=PROJECT), \
             patch.object(P, "get_predictions_view", return_value=view) as get_view, \
             patch.object(P, "start_generation") as start:
            resp = self.client.get("/api/projects/1/reports/predictions?period=7d&horizon_days=90&locale=ar")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["version"]["id"], 41)
        kwargs = get_view.call_args.kwargs
        self.assertEqual((kwargs["period"], kwargs["run"], kwargs["horizon_days"], kwargs["locale"]), ("7d", None, 90, "ar"))
        start.assert_not_called()  # opening the report never generates

    def test_post_starts_a_generation_for_the_run_scope(self):
        with patch("main.get_project", return_value=PROJECT), \
             patch("main.get_pipeline_run", return_value=RUN), \
             patch.object(P, "start_generation", return_value={"generation": {"id": 5}, "deduplicated": False}) as start:
            resp = self.client.post("/api/projects/1/reports/predictions?run_id=run-2&horizon_days=7")
        self.assertEqual(resp.status_code, 202)
        kwargs = start.call_args.kwargs
        self.assertEqual(kwargs["run"], RUN)
        self.assertEqual(kwargs["horizon_days"], 7)
        self.assertEqual(kwargs["user_id"], 1)

    def test_rejects_a_horizon_outside_7_30_90(self):
        with patch("main.get_project", return_value=PROJECT), patch.object(P, "start_generation") as start:
            resp = self.client.post("/api/projects/1/reports/predictions?horizon_days=14")
        self.assertEqual(resp.status_code, 400)
        start.assert_not_called()

    def test_rejects_a_run_from_another_project(self):
        with patch("main.get_project", return_value=PROJECT), \
             patch("main.get_pipeline_run", return_value={"id": "run-9", "project_id": 9}), \
             patch.object(P, "get_predictions_view") as get_view:
            resp = self.client.get("/api/projects/1/reports/predictions?run_id=run-9")
        self.assertEqual(resp.status_code, 400)
        get_view.assert_not_called()

    def test_every_endpoint_hides_a_project_the_user_cannot_see(self):
        with patch("services.auth.permissions_store.user_is_full_access", return_value=False), \
             patch("services.auth.authz.list_project_ids_for_user", return_value=[7]), \
             patch("main.get_project", return_value=PROJECT), \
             patch.object(P, "get_predictions_view") as get_view, \
             patch.object(P, "start_generation") as start, \
             patch.object(P, "get_generation") as get_generation, \
             patch.object(P, "translate_version") as translate:
            responses = [
                self.client.get("/api/projects/1/reports/predictions"),
                self.client.post("/api/projects/1/reports/predictions"),
                self.client.get("/api/projects/1/reports/predictions/generations/5"),
                self.client.post("/api/projects/1/reports/predictions/41/translations?locale=ar"),
                self.client.post("/api/projects/1/reports/summary-exports?prediction_version_id=41"),
            ]
        self.assertEqual([r.status_code for r in responses], [404] * 5)
        for mock in (get_view, start, get_generation, translate):
            mock.assert_not_called()

    def test_generation_status_is_project_scoped(self):
        with patch.object(P, "get_generation", return_value=None) as get_generation:
            resp = self.client.get("/api/projects/1/reports/predictions/generations/5")
        self.assertEqual(resp.status_code, 404)
        get_generation.assert_called_once_with(1, 5)

    def test_translation_route_validates_the_locale(self):
        resp = self.client.post("/api/projects/1/reports/predictions/41/translations?locale=fr")
        self.assertEqual(resp.status_code, 400)


class ExportPredictionTests(ReportsRoutesTestCase):
    def test_export_rejects_a_version_from_another_scope_before_starting(self):
        with patch("main.get_project", return_value=PROJECT), \
             patch.object(P, "_fetch_version", return_value={"id": 41, "status": "success", "scope_key": "period:7d"}), \
             patch("main.summary_export_jobs.start_export") as start:
            resp = self.client.post("/api/projects/1/reports/summary-exports?period=30d&prediction_version_id=41")
        self.assertEqual(resp.status_code, 400)
        start.assert_not_called()

    def _build(self, version_id, latest=None):
        report_data = {"project": {"id": 1, "name": "Acme"}, "scope": {}, "_analyzed_rows": []}
        latest = latest if latest is not None else {"version": None, "generating": False}
        with patch("main.build_report_data", return_value=report_data), \
             patch("main.build_variation_from_last_run", return_value={}), \
             patch.object(P, "version_for_export", return_value={"version": VERSION, "freshness": {"stale": False}}) as load, \
             patch.object(P, "latest_for_export", return_value=latest) as fallback, \
             patch.object(P, "start_generation") as generate, \
             patch("services.reports.pdf_renderer.render_summary_pdf", return_value=b"%PDF") as render:
            main._build_summary_pdf(PROJECT, None, "30d", "en", False, prediction_version_id=version_id)
        generate.assert_not_called()
        self.fallback = fallback
        return load, render.call_args.args[0]["predictions"]

    def test_the_pdf_gets_exactly_the_version_the_page_showed(self):
        load, section = self._build(41)
        self.assertEqual(load.call_args.args[1], 41)
        self.fallback.assert_not_called()
        self.assertEqual(section["status"], "included")
        self.assertEqual(section["source"], "shown")
        self.assertEqual(section["version"]["id"], 41)

    def test_without_a_shown_version_the_latest_saved_one_is_included(self):
        load, section = self._build(None, {"version": VERSION, "freshness": {"stale": True}})
        load.assert_not_called()
        self.assertEqual(self.fallback.call_args.kwargs["period"], "30d")
        self.assertEqual((section["status"], section["source"]), ("included", "latest"))
        self.assertEqual(section["version"]["id"], 41)

    def test_nothing_saved_is_absent_or_still_generating_and_never_generates(self):
        _, section = self._build(None)
        self.assertEqual(section, {"status": "absent"})
        _, section = self._build(None, {"version": None, "generating": True})
        self.assertEqual(section, {"status": "generating"})


class LatestForExportTests(unittest.TestCase):
    def test_prefers_the_default_horizon_and_never_generates(self):
        row = {"id": 7, "status": "success", "horizon_days": 30}
        with patch.object(P.db, "fetch_one", return_value=row) as fetch, \
             patch.object(P, "localized_output", return_value=({}, {})), \
             patch.object(P, "public_version", return_value={"id": 7}), \
             patch.object(P, "freshness", return_value={"stale": False}), \
             patch.object(P, "start_generation") as generate:
            result = P.latest_for_export({"id": 1}, period="30d", run=None, locale="en")
        self.assertEqual(result["version"], {"id": 7})
        sql, params = fetch.call_args.args
        self.assertIn("order by (horizon_days = %s) desc", sql)
        self.assertEqual(params, (1, "period:30d", 30))
        generate.assert_not_called()

    def test_reports_a_generation_in_flight_when_nothing_is_saved(self):
        with patch.object(P.db, "fetch_one", side_effect=[None, {"id": 9}]), \
             patch.object(P, "_expire_abandoned"):
            result = P.latest_for_export({"id": 1}, period="30d", run=None, locale="en")
        self.assertEqual(result, {"version": None, "generating": True})


class PredictionPdfTests(unittest.TestCase):
    def render(self, locale, section):
        report_data = {"project": {"id": 1, "name": "Acme"}, "scope": {"type": "period", "period": "30d"},
                       "counts": {}, "sentiment": {}, "executive_summary": {}, "predictions": section}
        pdf = pdf_renderer.render_summary_pdf(report_data, {}, locale=locale, include_article_list=False)
        out_dir = os.environ.get("PREDICTION_PDF_OUT")
        if out_dir:
            with open(os.path.join(out_dir, f"predictions-{locale}-{section['status']}.pdf"), "wb") as handle:
                handle.write(pdf)
        with fitz.open(stream=pdf, filetype="pdf") as doc:
            return "\n".join(page.get_text() for page in doc)

    def test_english_pdf_shows_the_version_with_dates_uncertainty_and_references(self):
        text = self.render("en", {"status": "included", "version": VERSION,
                                  "freshness": {"stale": True, "reasons": ["evidence_changed"]}})
        for expected in ("AI Predictions", "transport ministry publishes a decision", "Forecast window",
                         "not the probability", "#2 Port report 2", "may be out of date", "Contradicting evidence"):
            self.assertIn(expected, text.replace("\n", " "))

    def test_latest_fallback_theme_counts_and_review_are_shown(self):
        version = {**VERSION, "predictions": [{**PREDICTION, "theme": "harbour shelling"}],
                   "validation": {"themes": [{"label": "harbour shelling"}],
                                  "review": {"reviewed": 2, "kept": 1, "revised": 0, "dropped": 1}}}
        text = " ".join(self.render("en", {"status": "included", "source": "latest", "version": version,
                                           "freshness": {"stale": False}}).split())
        for expected in ("latest saved version for this scope", "Theme: harbour shelling", "supporting",
                         "1 kept, 0 revised, 1 dropped"):
            self.assertIn(expected, text)

    def test_arabic_pdf_renders_the_translated_version(self):
        translated = {**VERSION, "predictions": [{**PREDICTION, "statement": "تنشر وزارة النقل قرارًا بشأن رسوم الميناء."}],
                      "translation": {"locale": "ar", "status": "translated"}}
        section = {"status": "included", "version": translated, "freshness": {"stale": False}}
        # The PDF's text layer holds shaped Arabic presentation forms, so the
        # Arabic wording is checked on the section's HTML; the PDF itself
        # must render with the same article references.
        html = pdf_renderer._predictions_html({"predictions": section}, "ar")
        self.assertIn("توقعات الذكاء الاصطناعي", html)
        self.assertIn("تنشر وزارة النقل", html)
        self.assertIn("ليست احتمال حدوثه", html)
        text = self.render("ar", section)
        for reference in ("#2", "Port report 2", "#3", "Port report 3"):
            self.assertIn(reference, text)

    def test_absent_and_historical_states_are_disclosed(self):
        self.assertIn("does not generate new ones", self.render("en", {"status": "absent"}).replace("\n", " "))
        self.assertIn("still being generated", " ".join(self.render("en", {"status": "generating"}).split()))
        historical = {**VERSION, "is_run_snapshot": True, "is_historical": True, "forecast_anchor": "2026-09-01"}
        text = self.render("en", {"status": "included", "version": historical, "freshness": {"stale": False}})
        flat = " ".join(text.split()).replace("- ", "-")
        self.assertIn("not a current forecast", flat)
        self.assertIn("not a leakage-free backtest", flat)


if __name__ == "__main__":
    unittest.main()
