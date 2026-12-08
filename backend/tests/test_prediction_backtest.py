"""services/reports/prediction_backtest.py and scripts/backtest_predictions.py -
outcome selection, relevance, judging, the tally and a run end to end, with
every model call and database read mocked."""

import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
from llm_client import LLMConnectionError
from services.reports import prediction_backtest as B
from services.reports import predictions as P

PROJECT = {"id": 1, "name": "Coast Watch", "keywords": []}
# Finished 2026-09-01: a 30-day window of 09-02..10-01, over by 10-28.
RUN = {"id": "run-7", "sequence_number": 7, "finished_at": datetime(2026, 9, 1, 9, tzinfo=timezone.utc)}
TODAY = date(2026, 10, 28)
NO_CONTEXT = {"certainty": {}, "places": {}, "themes": {}}


def row(article_id, summary, *, published="2026-09-10", title=None, status="success"):
    return {"id": article_id, "title": title or f"Article {article_id}", "summary": summary,
            "published": published, "sentiment": "negative", "analysis_status": status,
            "source": f"doc-{article_id}.pdf", "source_url": f"document://project-document/{article_id}"}


def prediction(statement="Shelling around the harbour district continues.", strength="moderate", ids=(1, 2)):
    return {"statement": statement, "timeframe_start": "2026-09-05", "timeframe_end": "2026-09-30",
            "reasoning": "Repeated shelling reports near the harbour district.", "evidence_ids": list(ids),
            "evidence_strength": strength, "strength_explanation": "Two reports.", "assumptions": [],
            "alternative_outcome": "A ceasefire.", "contradicting_evidence_ids": [],
            "supporting_signals": [], "weakening_signals": []}


class OutcomeTests(unittest.TestCase):
    def test_only_the_windows_articles_outside_the_snapshot_count(self):
        rows = [
            row(1, "Shelling hit the harbour district again overnight.", published="2026-09-10"),
            row(2, "In the run's snapshot already, about harbour shelling.", published="2026-09-12"),
            row(3, "Published before the window opened, harbour shelling.", published="2026-08-20"),
            row(4, "Published after the window closed, harbour shelling.", published="2026-10-05"),
            row(5, "No publication date at all on this harbour report.", published=None),
            row(6, "Not analyzed yet, harbour shelling.", status="pending"),
        ]
        dates = P.forecast_dates(RUN, 30)
        with patch("services.intelligence.intelligence._fetch_project_rows", return_value=rows), \
             patch.object(P.prediction_signals, "fetch_article_context", return_value=NO_CONTEXT):
            items = B.outcome_items(1, dates, exclude_ids={2})
        self.assertEqual([i["id"] for i in items], [1])

    def test_relevance_needs_shared_subject_matter(self):
        outcomes = [P._evidence_item({"rep": r, "members": [r]}) for r in (
            row(10, "Shelling struck the harbour district, damaging warehouses."),
            row(11, "The football league announced its new season schedule."),
        )]
        chosen = B.relevant_outcomes(prediction(), [], outcomes, budget=10_000)
        self.assertEqual([i["id"] for i in chosen], [10])

    def test_shared_places_count_even_without_shared_words(self):
        cited = {"structure": {"places": ["Aden"], "themes": [], "actors": []}}
        outcome = P._evidence_item({"rep": row(12, "Quiet day reported."), "members": [row(12, "x")]})
        outcome["structure"]["places"] = ["Aden"]
        self.assertEqual(len(B.relevant_outcomes(prediction(), [cited], [outcome], budget=10_000)), 1)


class JudgementTests(unittest.TestCase):
    def test_a_positive_verdict_must_cite_an_article_it_was_shown(self):
        judged = B.validate_judgement({"verdict": "happened", "evidence_ids": [10, 99], "explanation": "Shown."}, {10})
        self.assertEqual(judged["evidence_ids"], [10])
        with self.assertRaises(B.JudgeError):
            B.validate_judgement({"verdict": "happened", "evidence_ids": [99]}, {10})
        with self.assertRaises(B.JudgeError):
            B.validate_judgement({"verdict": "true"}, {10})
        self.assertEqual(B.validate_judgement({"verdict": "cannot_tell"}, {10})["verdict"], "cannot_tell")

    def test_nothing_relevant_in_the_window_is_cannot_tell_without_a_model_call(self):
        dates = P.forecast_dates(RUN, 30)
        with patch.object(B, "_call_judge_model") as model:
            judged = B.judge_prediction(prediction(), [], [], dates)
        model.assert_not_called()
        self.assertEqual(judged["verdict"], "cannot_tell")

    def test_a_failed_judgement_is_recorded_but_an_unreachable_model_stops(self):
        dates = P.forecast_dates(RUN, 30)
        outcomes = [P._evidence_item({"rep": row(10, "Harbour district shelling continued."),
                                      "members": [row(10, "x")]})]
        with patch.object(B, "_call_judge_model", return_value={"verdict": "maybe"}):
            judged = B.judge_prediction(prediction(), [], outcomes, dates)
        self.assertIsNone(judged["verdict"])
        self.assertIn("unknown verdict", judged["error"])
        with patch.object(B, "_call_judge_model", side_effect=LLMConnectionError("down")):
            with self.assertRaises(LLMConnectionError):
                B.judge_prediction(prediction(), [], outcomes, dates)


class TallyTests(unittest.TestCase):
    def test_hit_rate_counts_partly_as_half_and_leaves_cannot_tell_out(self):
        runs = [{"predictions": [
            {"evidence_strength": "strong", "verdict": "happened"},
            {"evidence_strength": "strong", "verdict": "partly"},
            {"evidence_strength": "strong", "verdict": "cannot_tell"},
            {"evidence_strength": "limited", "verdict": "did_not_happen"},
            {"evidence_strength": "limited", "verdict": None},
        ]}, {"predictions": []}]
        summary = B.tally(runs)
        self.assertEqual(summary["strong"]["hit_rate"], 0.75)
        self.assertEqual(summary["strong"]["judged"], 2)
        self.assertEqual(summary["limited"]["hit_rate"], 0.0)
        self.assertEqual(summary["limited"]["failed"], 1)
        self.assertIsNone(summary["moderate"]["hit_rate"])
        self.assertEqual(summary["all"]["judged"], 3)


class BacktestRunTests(unittest.TestCase):
    def setUp(self):
        self.window_rows = [row(20, "Shelling hit the harbour district again, residents said.", published="2026-09-15")]
        self.patches = [
            patch("services.intelligence.intelligence._fetch_project_rows", return_value=self.window_rows),
            patch.object(P.prediction_signals, "fetch_article_context", return_value=NO_CONTEXT),
            patch.object(P, "fetch_run_article_rows", return_value=[row(1, "a"), row(2, "b")]),
            patch.object(config, "PREDICTION_CONCURRENCY", 1),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_an_open_window_is_skipped_without_generating(self):
        with patch.object(P, "generate_output") as generate:
            result = B.backtest_run(PROJECT, RUN, 30, use_saved=False, today=date(2026, 9, 20))
        generate.assert_not_called()
        self.assertEqual(result["status"], "window_open")

    def test_a_saved_version_is_judged_without_regenerating(self):
        saved = {"id": 42, "output": {"status": "predictions", "predictions": [prediction()]},
                 "input_provenance": {"evidence": [{"id": 1, "structure": {}}]}}
        with patch.object(P, "_fetch_latest", return_value=saved) as latest, \
             patch.object(P, "generate_output") as generate, \
             patch.object(B, "_call_judge_model",
                          return_value={"verdict": "happened", "evidence_ids": [20], "explanation": "Article 20."}):
            result = B.backtest_run(PROJECT, RUN, 30, use_saved=True, today=TODAY)
        generate.assert_not_called()
        self.assertEqual(latest.call_args.args[1], "run:run-7")
        self.assertEqual(result["source"], "saved version 42")
        self.assertEqual(result["predictions"][0]["verdict"], "happened")
        self.assertEqual(result["outcome_articles"], 1)

    def test_without_a_saved_version_it_generates_a_historical_outlook_in_memory(self):
        evidence = {"items": [], "themes": None}
        with patch.object(P, "_fetch_latest", return_value=None), \
             patch.object(P, "build_evidence", return_value=evidence) as build, \
             patch.object(P, "generate_output", return_value=({"status": "insufficient_evidence", "predictions": [],
                                                               "insufficient_reason": "Too few."}, {})) as generate, \
             patch.object(P, "_insert_running") as insert:
            result = B.backtest_run(PROJECT, RUN, 30, use_saved=True, today=TODAY)
        build.assert_called_once_with(1, None, RUN, 30, None)
        self.assertTrue(generate.call_args.kwargs["historical"])
        insert.assert_not_called()
        self.assertEqual(result["status"], "no_predictions")


class ScriptTests(unittest.TestCase):
    def test_the_script_prints_each_run_and_the_tally(self):
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / "scripts" / "backtest_predictions.py"
        spec = importlib.util.spec_from_file_location("backtest_predictions", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        judged = {"run_id": "run-7", "sequence_number": 7, "anchor": "2026-09-01",
                  "window": ["2026-09-02", "2026-10-01"], "status": "judged", "source": "generated",
                  "outcome_articles": 3, "predictions": [
                      {"statement": "Shelling continues.", "evidence_strength": "strong", "verdict": "happened",
                       "evidence_ids": [20], "explanation": "Article 20 reports it.", "theme": None}]}
        out = io.StringIO()
        with patch.object(script, "configure_logging"), \
             patch.object(script, "get_project", return_value=PROJECT), \
             patch.object(script.B, "list_runs", return_value=[RUN]), \
             patch.object(script.B, "backtest_run", return_value=judged), redirect_stdout(out):
            code = script.main(["--project", "1"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("Run #7 (run-7)", text)
        self.assertIn("happened   strong", text)
        self.assertIn("100%", text)

    def test_an_unknown_run_id_is_refused(self):
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / "scripts" / "backtest_predictions.py"
        spec = importlib.util.spec_from_file_location("backtest_predictions", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        err = io.StringIO()
        with patch.object(script, "configure_logging"), \
             patch.object(script, "get_project", return_value=PROJECT), \
             patch.object(script.B, "list_runs", return_value=[RUN]), \
             patch("sys.stderr", err):
            self.assertEqual(script.main(["--project", "1", "--run", "nope"]), 1)
        self.assertIn("nope", err.getvalue())


if __name__ == "__main__":
    unittest.main()
