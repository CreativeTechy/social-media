"""services/reports/prediction_themes.py - theme assignment, chunking, digest
validation, the code-side combine, and the themed generation end to end
with every model call and database read mocked."""

import os
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
from llm_client import LLMConnectionError, LLMTimeoutError
from services.reports import prediction_themes as T
from services.reports import predictions as P

PROJECT = {"id": 1, "name": "Coast Watch", "keywords": []}
NOW = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)
NO_CONTEXT = {"certainty": {}, "places": {}, "themes": {}}


def row(article_id, *, published="2026-10-20", sentiment="negative"):
    # Words unique to each article, so near-duplicate grouping never merges them.
    summary = " ".join(f"w{article_id}x{j}" for j in range(14)) + "."
    return {
        "id": article_id, "title": f"Article {article_id}", "summary": summary, "published": published,
        "sentiment": sentiment, "analysis_status": "success", "source": f"doc-{article_id}.pdf",
        "source_url": f"document://project-document/{article_id}",
    }


def groups_of(rows):
    return [{"rep": r, "members": [r]} for r in rows]


def idea(key, label):
    return [{"key": key, "label": label}]


def prediction(ids, strength="moderate", statement="Shelling reports continue around the harbour."):
    return {
        "statement": statement,
        "timeframe_start": "2026-11-01", "timeframe_end": "2026-11-20",
        "reasoning": "Several cited reports describe the same ongoing activity.",
        "evidence_ids": ids, "evidence_strength": strength,
        "strength_explanation": "Independent recent reports point the same way.",
        "assumptions": ["Nothing changes abruptly."],
        "alternative_outcome": "The activity stops after a ceasefire.",
        "contradicting_evidence_ids": [],
        "supporting_signals": ["More reports from the same places."],
        "weakening_signals": ["Reports stop."],
    }


class AssignThemesTests(unittest.TestCase):
    def test_every_group_lands_in_exactly_one_theme_busiest_first(self):
        rows = [row(i) for i in range(1, 9)]
        context = {"themes": {
            1: idea("idea:1", "port fees"), 2: idea("idea:1", "port fees"), 3: idea("idea:1", "port fees"),
            4: idea("idea:1", "port fees") + idea("idea:2", "fuel"),
            5: idea("idea:2", "fuel"), 6: idea("idea:2", "fuel"), 7: idea("idea:2", "fuel"),
        }, "places": {}}
        themes = T.assign_themes(groups_of(rows), context, max_themes=8, min_groups=3)
        self.assertEqual([t["label"] for t in themes], ["port fees", "fuel", "Other coverage"])
        # Article 4 belongs to both; it goes to the busier theme only.
        self.assertEqual(sorted(int(g["rep"]["id"]) for g in themes[0]["groups"]), [1, 2, 3, 4])
        self.assertEqual(sorted(int(g["rep"]["id"]) for g in themes[1]["groups"]), [5, 6, 7])
        self.assertEqual([int(g["rep"]["id"]) for g in themes[2]["groups"]], [8])

    def test_a_theme_left_too_small_after_assignment_is_dissolved(self):
        rows = [row(i) for i in range(1, 7)]
        # "fuel" has 3 candidates, but 2 of them belong to the busier "port fees".
        context = {"themes": {
            1: idea("idea:1", "port fees") + idea("idea:2", "fuel"),
            2: idea("idea:1", "port fees") + idea("idea:2", "fuel"),
            3: idea("idea:1", "port fees"), 4: idea("idea:1", "port fees"),
            5: idea("idea:2", "fuel"),
        }, "places": {}}
        themes = T.assign_themes(groups_of(rows), context, max_themes=8, min_groups=3)
        self.assertEqual([t["label"] for t in themes], ["port fees", "Other coverage"])
        self.assertEqual(sorted(int(g["rep"]["id"]) for g in themes[1]["groups"]), [5, 6])

    def test_event_sites_are_themes_too_and_no_context_means_one_theme(self):
        rows = [row(i) for i in range(1, 5)]
        places = {i: [{"key": "geonames:1", "label": "Aden"}] for i in range(1, 5)}
        themes = T.assign_themes(groups_of(rows), {"themes": {}, "places": places}, max_themes=8, min_groups=3)
        self.assertEqual([(t["label"], t["kind"]) for t in themes], [("Aden", "event_site")])
        themes = T.assign_themes(groups_of(rows), NO_CONTEXT, max_themes=8, min_groups=3)
        self.assertEqual([(t["label"], t["kind"]) for t in themes], [("All coverage", "other")])


class ChunkTests(unittest.TestCase):
    def items(self, count):
        return [P._evidence_item(g) for g in groups_of(
            [row(i, published=f"2026-10-{i:02d}") for i in range(1, count + 1)])]

    def test_chunks_run_oldest_first_and_fit_the_budget(self):
        items = self.items(10)
        cost = P._estimate_tokens(P._render_item(items[0]))
        chunks, omitted = T.chunk_items(list(reversed(items)), token_budget=cost * 3, max_chunks=10)
        self.assertEqual([[i["id"] for i in c] for c in chunks], [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10]])
        self.assertEqual(omitted, 0)

    def test_past_the_chunk_cap_the_oldest_chunks_are_left_out(self):
        items = self.items(10)
        cost = P._estimate_tokens(P._render_item(items[0]))
        chunks, omitted = T.chunk_items(items, token_budget=cost * 3, max_chunks=2)
        self.assertEqual([[i["id"] for i in c] for c in chunks], [[7, 8, 9], [10]])
        self.assertEqual(omitted, 6)


class DigestValidationTests(unittest.TestCase):
    def test_uncited_and_foreign_ids_are_dropped(self):
        digest = T.validate_digest({
            "summary": "Shelling around the harbour intensified.",
            "timeline": [
                {"date": "2026-10-03", "development": "Shelling hit the quay.", "evidence_ids": [2, 99]},
                {"date": "2026-10-01", "development": "Warehouses were struck.", "evidence_ids": [1]},
                {"date": "", "development": "Uncited development.", "evidence_ids": []},
                {"date": "2026-10-05", "development": "Only a foreign id.", "evidence_ids": [99]},
            ],
            "open_threads": [{"what": "Talks are planned next week.", "evidence_ids": [3]}],
            "contradictions": "not a list",
        }, {1, 2, 3})
        self.assertEqual([(e["date"], e["evidence_ids"]) for e in digest["timeline"]],
                         [("2026-10-01", [1]), ("2026-10-03", [2])])
        self.assertEqual(digest["open_threads"][0]["evidence_ids"], [3])
        self.assertEqual(digest["contradictions"], [])

    def test_a_digest_with_nothing_usable_is_rejected(self):
        with self.assertRaises(T.DigestError):
            T.validate_digest({"summary": "", "timeline": [{"development": "x", "evidence_ids": [5]}]}, {1})


class CombineTests(unittest.TestCase):
    def result(self, key, preds):
        return {"plan": {"key": key, "label": key.title(), "kind": "idea"},
                "output": {"status": "predictions", "predictions": preds}}

    def test_best_supported_first_with_a_per_theme_cap_until_the_list_would_stay_short(self):
        loud = self.result("loud", [prediction([1, 2, 3], "strong", f"Loud {n}") for n in range(3)])
        quiet = self.result("quiet", [prediction([7], "limited", "Quiet one")])
        combined = T.combine([loud, quiet], max_predictions=5)
        self.assertEqual([p["statement"] for p in combined], ["Loud 0", "Loud 1", "Quiet one", "Loud 2"])
        self.assertEqual(combined[2]["theme"], "Quiet")

    def test_the_cap_holds_when_there_is_enough_to_fill_the_list(self):
        loud = self.result("loud", [prediction([1, 2, 3], "strong", f"Loud {n}") for n in range(3)])
        others = [self.result(f"t{n}", [prediction([10 + n], "limited", f"Other {n}")]) for n in range(3)]
        combined = T.combine([loud] + others, max_predictions=5)
        self.assertEqual(sum(1 for p in combined if p["theme"] == "Loud"), 2)
        self.assertEqual(len(combined), 5)


class ThemedGenerationTests(unittest.TestCase):
    """Two themes: "harbour" with enough items for several batches, "fuel"
    small enough for one."""

    def setUp(self):
        self.rows = [row(i, published=f"2026-10-{i:02d}") for i in range(1, 13)] + \
                    [row(i, published=f"2026-10-{i - 80:02d}", sentiment="neutral") for i in range(81, 85)]
        self.context = {"certainty": {}, "places": {}, "themes": {
            **{i: idea("idea:1", "harbour shelling") for i in range(1, 13)},
            **{i: idea("idea:2", "fuel protests") for i in range(81, 85)},
        }}
        item = P._evidence_item(groups_of([self.rows[0]])[0])
        self.budget = P._estimate_tokens(P._render_item(item)) * 5
        self.stack = [
            patch.object(P, "_fetch_project_rows", return_value=self.rows),
            patch.object(P, "filter_rows_for_period", side_effect=lambda r, p: r),
            patch.object(P.prediction_signals, "fetch_article_context", return_value=self.context),
            patch.object(T, "_cache_ready", return_value=False),
            patch.object(config, "PREDICTION_INPUT_TOKEN_BUDGET", self.budget),
            patch.object(config, "PREDICTION_PIPELINE", "auto"),
            patch.object(config, "PREDICTION_CONCURRENCY", 1),
            patch.object(config, "PREDICTION_REVIEW_ENABLED", False),
        ]
        for p in self.stack:
            p.start()

    def tearDown(self):
        for p in reversed(self.stack):
            p.stop()

    def evidence(self):
        return P.build_evidence(1, "30d", None, 30, now=NOW)

    def digest_reply(self, prompt):
        ids = [int(part.split("]")[0]) for part in prompt.split("[E")[1:]]
        return {"summary": "Shelling reports in this batch.",
                "timeline": [{"date": "2026-10-01", "development": "Shelling reported.", "evidence_ids": ids[:2]}],
                "open_threads": [], "contradictions": []}

    def test_an_oversized_scope_switches_to_themes_and_supplies_everything(self):
        evidence = self.evidence()
        self.assertEqual(evidence["coverage"]["selection"]["strategy"], "themes")
        self.assertEqual([t["label"] for t in evidence["themes"]], ["harbour shelling", "fuel protests"])
        self.assertGreater(len(evidence["themes"][0]["chunks"]), 1)
        self.assertEqual(len(evidence["themes"][1]["chunks"]), 1)
        self.assertEqual(evidence["coverage"]["supplied_groups"], 16)

    def test_digests_feed_the_theme_forecast_and_their_ids_are_citable(self):
        prompts = []

        def forecast(prompt):
            prompts.append(prompt)
            if "harbour shelling" in prompt.split("<<<EVIDENCE")[0]:
                # Article 1 is only in the first batch's digest, never shown in full.
                return {"status": "predictions", "predictions": [prediction([1, 11, 12], "strong")]}
            return {"status": "predictions", "predictions": [prediction([81, 84], statement="Fuel protests recur.")]}

        stages, ticks = [], []
        with patch.object(T, "_call_digest_model", side_effect=self.digest_reply) as digest, \
             patch.object(P, "_call_model", side_effect=forecast):
            output, validation = P.generate_output(PROJECT, self.evidence(), 30, False, stage=stages.append,
                                                   progress=lambda done, total: ticks.append((done, total)))
        batches = len(self.evidence()["themes"][0]["chunks"])
        self.assertEqual(digest.call_count, batches)
        self.assertEqual(stages, ["digesting", "forecasting"])
        # Every digest batch, then each of the two theme forecasts, counted from zero.
        self.assertEqual(ticks, [(n, batches) for n in range(batches + 1)] + [(0, 2), (1, 2), (2, 2)])
        self.assertEqual(P.planned_steps(self.evidence(), "en"), ["collecting", "digesting", "forecasting"])
        self.assertIn("DIGESTS OF EARLIER BATCHES", prompts[0])
        self.assertNotIn("[E1] ", prompts[0])
        self.assertEqual([p["theme"] for p in output["predictions"]], ["harbour shelling", "fuel protests"])
        self.assertEqual(output["predictions"][0]["evidence_strength"], "strong")
        self.assertEqual(validation["pipeline"], "themes")
        self.assertEqual([t["kept"] for t in validation["themes"]], [1, 1])

    def test_a_failing_theme_is_contained_but_an_unreachable_model_stops_everything(self):
        def forecast(prompt):
            if "harbour shelling" in prompt.split("<<<EVIDENCE")[0]:
                raise LLMTimeoutError("slow")
            return {"status": "predictions", "predictions": [prediction([81, 84])]}

        with patch.object(T, "_call_digest_model", side_effect=self.digest_reply), \
             patch.object(P, "_call_model", side_effect=forecast):
            output, validation = P.generate_output(PROJECT, self.evidence(), 30, False)
        self.assertEqual(len(output["predictions"]), 1)
        self.assertEqual(validation["themes"][0]["outcome"], "failed")

        with patch.object(T, "_call_digest_model", side_effect=LLMConnectionError("down")), \
             patch.object(P, "_call_model") as model:
            with self.assertRaises(LLMConnectionError):
                P.generate_output(PROJECT, self.evidence(), 30, False)
        model.assert_not_called()

    def test_every_theme_insufficient_is_an_insufficient_result(self):
        reply = {"status": "insufficient_evidence", "insufficient_reason": "Too scattered.", "predictions": []}
        with patch.object(T, "_call_digest_model", side_effect=self.digest_reply), \
             patch.object(P, "_call_model", return_value=reply):
            output, _ = P.generate_output(PROJECT, self.evidence(), 30, False)
        self.assertEqual(output["status"], "insufficient_evidence")
        self.assertIn("harbour shelling: Too scattered.", output["insufficient_reason"])

    def test_digests_are_served_from_the_cache_when_the_batch_is_unchanged(self):
        store = {}
        with patch.object(T, "_cache_ready", return_value=True), \
             patch.object(T, "prune_digest_cache"), \
             patch.object(T, "_cache_get", side_effect=store.get), \
             patch.object(T, "_cache_put", side_effect=store.__setitem__), \
             patch.object(T, "_call_digest_model", side_effect=self.digest_reply) as digest, \
             patch.object(P, "_call_model", return_value={"status": "predictions",
                                                          "predictions": [prediction([11, 12])]}):
            P.generate_output(PROJECT, self.evidence(), 30, False)
            first = digest.call_count
            _, validation = P.generate_output(PROJECT, self.evidence(), 30, False)
        self.assertGreater(first, 0)
        self.assertEqual(digest.call_count, first)
        self.assertEqual(validation["themes"][0]["digests_cached"], first)

    def test_combined_predictions_are_reviewed_against_their_own_themes_evidence(self):
        from services.reports import prediction_review as R

        def forecast(prompt):
            if "harbour shelling" in prompt.split("<<<EVIDENCE")[0]:
                return {"status": "predictions", "predictions": [prediction([1, 11, 12], "strong")]}
            return {"status": "predictions", "predictions": [prediction([81, 84], statement="Fuel protests recur.")]}

        shown = []

        def review(prompt):
            shown.append(prompt)
            if "Fuel protests recur" in prompt:
                return {"verdict": "drop", "issues": ["No item mentions new protests."]}
            return {"verdict": "keep", "evidence_strength": "strong"}

        stages = []
        with patch.object(config, "PREDICTION_REVIEW_ENABLED", True),              patch.object(T, "_call_digest_model", side_effect=self.digest_reply),              patch.object(P, "_call_model", side_effect=forecast),              patch.object(R, "_call_review_model", side_effect=review):
            output, validation = P.generate_output(PROJECT, self.evidence(), 30, False, stage=stages.append)
        self.assertEqual(stages, ["digesting", "forecasting", "reviewing"])
        # Article 1 was only digested for the forecast, but its reviewer reads it in full.
        harbour = next(p for p in shown if "harbour" in p)
        self.assertIn("[E1]", harbour)
        self.assertNotIn("[E81]", harbour)
        self.assertEqual([p["theme"] for p in output["predictions"]], ["harbour shelling"])
        self.assertEqual(validation["review"]["dropped"], 1)
        self.assertEqual([t["kept"] for t in validation["themes"]], [1, 0])
        self.assertIn("review: No item mentions new protests.", validation["rejected"][-1]["reasons"])

    def test_provenance_keeps_full_text_only_for_cited_items(self):
        evidence = self.evidence()
        output = {"predictions": [prediction([11, 12])]}
        items = {i["id"]: i for i in P._provenance_items(evidence, output)}
        self.assertIn("summary", items[11])
        self.assertNotIn("summary", items[1])
        self.assertIn("summary_sha256", items[1])


class TranslationTests(unittest.TestCase):
    def test_the_theme_label_is_translated_with_the_rest(self):
        output = {"status": "predictions", "insufficient_reason": None,
                  "predictions": [{**prediction([1]), "theme": "harbour shelling", "theme_kind": "idea"}]}
        paths = P._text_paths(output)
        self.assertEqual(paths["p0.theme"], "harbour shelling")
        reply = {key: f"AR {value}" for key, value in paths.items()}
        with patch.object(P, "chat_completion", return_value="{}"), \
             patch.object(P, "parse_json_response", return_value=reply):
            translated = P.translate_output(output, "ar")
        self.assertEqual(translated["predictions"][0]["theme"], "AR harbour shelling")
        self.assertEqual(translated["predictions"][0]["theme_kind"], "idea")


if __name__ == "__main__":
    unittest.main()
