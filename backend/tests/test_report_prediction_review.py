"""services/reports/prediction_review.py - applying a reviewer's verdict,
choosing the related evidence it is shown, and the review pass over a whole
output, with every model call mocked."""

import os
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
from llm_client import LLMConnectionError, LLMTimeoutError
from services.reports import prediction_review as R
from services.reports import predictions as P

WINDOW = (date(2026, 10, 29), date(2026, 11, 27))
NOW = datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)


def item(article_id, *, published="2026-10-20", sentiment="negative", places=(), actors=()):
    return {
        "id": article_id, "title": f"Article {article_id}", "summary": f"Summary of article {article_id}.",
        "published": published, "latest_published": published, "earliest_published": published,
        "sentiment": sentiment, "document": {"label": f"doc-{article_id}.pdf"}, "group_size": 1,
        "member_ids": [article_id], "documents": [f"doc-{article_id}.pdf"],
        "structure": {"places": list(places), "themes": [], "actors": [{"name": a} for a in actors]},
    }


SUPPLIED = {i: item(i) for i in (1, 2, 3, 4, 5)}


def draft(ids=(1, 2, 3), strength="strong", contradicting=()):
    return {
        "statement": "Shelling reports continue around the harbour during the window.",
        "timeframe_start": "2026-11-01", "timeframe_end": "2026-11-20",
        "reasoning": "Three reports describe the same ongoing shelling.",
        "evidence_ids": list(ids), "evidence_strength": strength,
        "strength_explanation": "Three independent recent reports.",
        "assumptions": [], "alternative_outcome": "A ceasefire holds.",
        "contradicting_evidence_ids": list(contradicting),
        "supporting_signals": [], "weakening_signals": [],
    }


def reply(verdict="keep", unsupported=(), missed=(), strength="strong", issues=()):
    return {"verdict": verdict, "unsupported_evidence_ids": list(unsupported),
            "missed_contradicting_ids": list(missed), "evidence_strength": strength, "issues": list(issues)}


class ApplyReviewTests(unittest.TestCase):
    def apply(self, prediction, response, shown=frozenset(SUPPLIED)):
        return R.apply_review(prediction, response, shown_ids=set(shown), supplied=SUPPLIED)

    def test_keep_leaves_the_prediction_as_it_was(self):
        reviewed, note = self.apply(draft(), reply())
        self.assertEqual(reviewed, draft())
        self.assertEqual(note["verdict"], "keep")

    def test_drop_removes_it(self):
        reviewed, note = self.apply(draft(), reply("drop", issues=["The items report a ceasefire, not shelling."]))
        self.assertIsNone(reviewed)
        self.assertEqual(note["issues"], ["The items report a ceasefire, not shelling."])

    def test_unsupported_citations_are_removed_and_the_strength_recapped(self):
        reviewed, note = self.apply(draft(), reply("revise", unsupported=[3]))
        self.assertEqual(reviewed["evidence_ids"], [1, 2])
        self.assertEqual(reviewed["evidence_strength"], "moderate")
        self.assertEqual(note["verdict"], "revise")

    def test_no_supporting_citation_left_means_dropped(self):
        reviewed, note = self.apply(draft(), reply("revise", unsupported=[1, 2, 3]))
        self.assertIsNone(reviewed)
        self.assertEqual(note["verdict"], "drop")

    def test_missed_contradictions_are_added_only_from_what_was_shown(self):
        reviewed, note = self.apply(draft(), reply("keep", missed=[4, 5, 99]), shown={1, 2, 3, 4})
        self.assertEqual(reviewed["contradicting_evidence_ids"], [4])
        # Strong can't stand once contradicting evidence is on the table.
        self.assertEqual(reviewed["evidence_strength"], "moderate")
        self.assertEqual(note["verdict"], "revise")

    def test_the_reviewer_can_lower_the_strength_but_never_raise_it(self):
        lowered, _ = self.apply(draft(), reply("revise", strength="limited"))
        self.assertEqual(lowered["evidence_strength"], "limited")
        kept, note = self.apply(draft(strength="limited"), reply("keep", strength="strong"))
        self.assertEqual(kept["evidence_strength"], "limited")
        self.assertEqual(note["verdict"], "keep")

    def test_an_unusable_reply_is_an_error(self):
        with self.assertRaises(R.ReviewError):
            self.apply(draft(), reply("approve"))
        with self.assertRaises(R.ReviewError):
            self.apply(draft(), ["keep"])


class RelatedItemsTests(unittest.TestCase):
    def test_related_items_share_a_place_or_actor_and_contradicting_sentiment_comes_first(self):
        supplied = {
            1: item(1, places=["Aden"]), 2: item(2, places=["Aden"]),
            3: item(3, places=["Aden"], sentiment="positive", published="2026-10-01"),
            4: item(4, places=["Aden"], published="2026-10-25"),
            5: item(5, places=["Mukalla"], sentiment="positive"),
            6: item(6, actors=["Port Authority"]),
        }
        related = R.related_items(draft(ids=(1, 2), strength="moderate"), supplied, budget=10_000)
        self.assertEqual([i["id"] for i in related], [3, 4])

    def test_without_structure_items_of_a_different_sentiment_stand_in(self):
        supplied = {1: item(1), 2: item(2), 3: item(3, sentiment="positive"), 4: item(4)}
        related = R.related_items(draft(ids=(1, 2), strength="moderate"), supplied, budget=10_000)
        self.assertEqual([i["id"] for i in related], [3])

    def test_the_draft_stays_inside_the_fence(self):
        prompt, shown = R.review_prompt(draft(), SUPPLIED, WINDOW)
        fenced = prompt.split("<<<EVIDENCE", 1)[1]
        self.assertIn("DRAFT PREDICTION", fenced)
        self.assertIn("Shelling reports continue", fenced)
        self.assertEqual(prompt.count("EVIDENCE>>>"), 1)
        self.assertTrue({1, 2, 3} <= shown)


class ReviewOutputTests(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.object(config, "PREDICTION_REVIEW_ENABLED", True),
                        patch.object(config, "PREDICTION_CONCURRENCY", 1)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def output(self, *predictions):
        return {"status": "predictions", "insufficient_reason": None, "predictions": list(predictions)}

    def run_review(self, output, replies):
        with patch.object(R, "_call_review_model", side_effect=replies):
            return R.review_output(output, {"rejected": [], "adjustments": []},
                                   [SUPPLIED] * len(output["predictions"]), WINDOW)

    def test_drops_and_revisions_are_recorded(self):
        second = {**draft(ids=(4, 5), strength="moderate"), "statement": "The port reopens to container traffic."}
        output, validation = self.run_review(
            self.output(draft(), second),
            [reply("revise", unsupported=[3]), reply("drop", issues=["Nothing says the port reopens."])],
        )
        self.assertEqual(len(output["predictions"]), 1)
        self.assertEqual(output["predictions"][0]["evidence_ids"], [1, 2])
        self.assertEqual(validation["review"], {"reviewed": 2, "kept": 0, "revised": 1, "dropped": 1, "failed": 0})
        self.assertEqual(validation["rejected"][0]["reasons"], ["review: Nothing says the port reopens."])
        self.assertTrue(all(a["stage"] == "review" for a in validation["adjustments"]))

    def test_a_failed_review_keeps_the_draft(self):
        output, validation = self.run_review(self.output(draft()), [LLMTimeoutError("slow"), {"verdict": "??"}])
        self.assertEqual(output["predictions"], [draft()])
        self.assertEqual(validation["review"]["failed"], 1)

    def test_an_unreachable_model_stops_the_generation(self):
        with self.assertRaises(LLMConnectionError):
            self.run_review(self.output(draft()), [LLMConnectionError("down")])

    def test_everything_dropped_is_an_insufficient_result(self):
        output, _ = self.run_review(self.output(draft()), [reply("drop")])
        self.assertEqual(output["status"], "insufficient_evidence")
        self.assertEqual(output["insufficient_code"], "review_rejected_all")

    def test_disabled_review_changes_nothing(self):
        with patch.object(config, "PREDICTION_REVIEW_ENABLED", False), \
             patch.object(R, "_call_review_model") as model:
            output, validation = R.review_output(self.output(draft()), {"rejected": []}, [SUPPLIED], WINDOW)
        model.assert_not_called()
        self.assertNotIn("review", validation)
        self.assertEqual(output["predictions"], [draft()])


class GenerationReviewTests(unittest.TestCase):
    def test_the_single_call_path_reviews_its_predictions(self):
        rows = [{"id": i, "title": f"A{i}", "summary": " ".join(f"w{i}x{j}" for j in range(12)),
                 "published": f"2026-10-{20 + i}", "sentiment": "negative", "analysis_status": "success",
                 "source": f"d{i}.pdf", "source_url": f"document://project-document/{i}"} for i in (1, 2, 3)]
        stages = []
        with patch.object(P, "_fetch_project_rows", return_value=rows), \
             patch.object(P, "filter_rows_for_period", side_effect=lambda r, p: r), \
             patch.object(P.prediction_signals, "fetch_article_context",
                          return_value={"certainty": {}, "places": {}, "themes": {}}), \
             patch.object(config, "PREDICTION_REVIEW_ENABLED", True), \
             patch.object(config, "PREDICTION_PIPELINE", "single"):
            evidence = P.build_evidence(1, "30d", None, 30, now=NOW)
            with patch.object(P, "_call_model", return_value={"status": "predictions", "predictions": [draft()]}), \
                 patch.object(R, "_call_review_model", return_value=reply("revise", unsupported=[3])) as review:
                output, validation = P.generate_output({"id": 1, "name": "X"}, evidence, 30, False,
                                                       stage=stages.append)
        review.assert_called_once()
        self.assertEqual(stages, ["reviewing"])
        self.assertEqual(output["predictions"][0]["evidence_ids"], [1, 2])
        self.assertEqual(validation["review"]["revised"], 1)


if __name__ == "__main__":
    unittest.main()
