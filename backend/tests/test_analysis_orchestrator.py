import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")

import config
from analysis import orchestrator
from analysis.structured_extraction import ExtractionResult

ARTICLE = {"title": "New EV Review", "text": "x" * 300, "url": "https://example.com/a"}

EXTRACTED_DATA = {
    "topic": "ev review",
    "summary": "A glowing review.",
    "positive_feedback": ["great range"],
    "negative_feedback": [],
    "nice_to_have_features": [],
    "complaints": [],
    "great_features": [],
    "comfort_issues": [],
    "performance_feedback": [],
    "price_value_feedback": [],
    "maintenance_reliability_feedback": [],
    "technology_feedback": [],
    "safety_feedback": [],
    "key_points": [],
    "risks": [],
    "opportunities": [],
    "organizations": ["Acme Motors"],
    "entities": ["Model X"],
    "topics": ["ev"],
    "relevance_score": 8,
    "people_opinions": [],
    "frequent_ideas": [],
    # Sentiment is LLM-only: the extraction field is what decides it here
    # (the dedicated call is off in these tests - see setUp).
    "sentiment": "positive",
}


class AnalyzeArticleTests(unittest.TestCase):
    def setUp(self):
        self._patchers = [
            patch.object(config, 'CLASSIFICATION_MODEL', 'fixture/classification'),
            # The dedicated sentiment call is tested on its own below.
            patch.object(config, 'SENTIMENT_LLM_ENABLED', False),
            patch(
                "analysis.orchestrator.structured_extraction.extract_structured_data",
                return_value=ExtractionResult(data=dict(EXTRACTED_DATA), attempts=1),
            ),
            patch(
                "analysis.orchestrator.classification.classify_category",
                return_value={"label": "review", "score": 0.9, "low_confidence": False},
            ),
            patch(
                "analysis.orchestrator.classification.classify_writer_tone",
                return_value={"label": "enthusiastic", "score": 0.9, "low_confidence": False},
            ),
            patch(
                "analysis.orchestrator.classification.classify_article_tone",
                return_value={"label": "positive", "score": 0.9, "low_confidence": False},
            ),
            patch(
                "analysis.orchestrator.language.detect_language",
                return_value={"language": "en", "score": 0.98, "low_confidence": False},
            ),
            patch("analysis.orchestrator.entity_extraction.extract_entities", return_value=None),
            patch("analysis.orchestrator.get_embedding", return_value={}),
        ]
        self._mocks = [p.start() for p in self._patchers]

    def tearDown(self):
        for p in self._patchers:
            p.stop()

    def test_merges_every_stage_into_the_legacy_article_shape(self):
        result = orchestrator.analyze_article(ARTICLE)
        self.assertIsNotNone(result)
        self.assertEqual(result["summary"], "A glowing review.")
        self.assertEqual(result["sentiment"], "positive")
        self.assertEqual(result["overall_sentiment"], "positive")
        self.assertEqual(result["article_category"], "review")
        self.assertEqual(result["category"], "review")
        self.assertEqual(result["writer_tone"], "enthusiastic")
        self.assertEqual(result["article_tone"], "positive")
        # writer_tone="enthusiastic" and article_tone="positive" are both
        # non-neutral and differ, so the deterministic merge is "mixed".
        self.assertEqual(result["overall_tone"], "mixed")
        self.assertEqual(result["organizations"], ["Acme Motors"])
        self.assertEqual(result["brands"], ["Acme Motors"])
        self.assertEqual(result["entities"], ["Model X"])
        self.assertEqual(result["car_models"], ["Model X"])
        self.assertEqual(result["relevance_score"], 8)
        self.assertIn("insight_json", result)
        self.assertEqual(result["insight_json"]["summary"], "A glowing review.")

    def test_per_stage_metadata_is_persisted(self):
        result = orchestrator.analyze_article(ARTICLE)
        # An LLM label has no calibrated confidence.
        self.assertEqual(result["sentiment_score"], 0.0)
        self.assertFalse(result["sentiment_low_confidence"])
        self.assertEqual(result["category_confidence"], 0.9)
        self.assertEqual(result["writer_tone_confidence"], 0.9)
        self.assertEqual(result["article_tone_confidence"], 0.9)
        self.assertEqual(result["source_language"], "en")
        self.assertEqual(result["source_language_confidence"], 0.98)
        self.assertEqual(result["analysis_status"], "success")
        self.assertEqual(result["sentiment_status"], "ran_via_llm")
        self.assertEqual(result["classification_status"], "ran")
        self.assertEqual(result["category_status"], "ran")
        self.assertEqual(result["writer_tone_status"], "ran")
        self.assertEqual(result["article_tone_status"], "ran")
        self.assertIsNone(result["analysis_error"])
        self.assertEqual(result["analysis_attempt_count"], 1)
        self.assertIsNotNone(result["analysis_started_at"])
        self.assertIsNotNone(result["analysis_finished_at"])
        for model_field in ("sentiment_model", "classification_model", "extraction_model"):
            self.assertTrue(result[model_field])
        # extraction is now provider-backed (no dedicated local model), so its
        # identifier is "<provider>:<model>" rather than a bare model name.
        self.assertIn(":", result["extraction_model"])
        self.assertTrue(result["extraction_model"].startswith(f"{config.LLM_PROVIDER}:"))

    def test_no_llm_label_means_sentiment_is_not_assessed(self):
        # There is no sentiment classifier to fall back on: when the LLM gave
        # no valid label the article keeps the neutral placeholder, marked
        # not assessed so no sentiment count includes it.
        without_sentiment = {k: v for k, v in EXTRACTED_DATA.items() if k != "sentiment"}
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=without_sentiment, attempts=1),
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["sentiment"], "neutral")
        self.assertEqual(result["sentiment_status"], "skipped_model_unavailable")
        self.assertIsNone(result["sentiment_model"])
        self.assertEqual(result["insight_json"]["sentiment_reason"], "")
        self.assertEqual(result["analysis_status"], "success")

    def test_per_substage_status_survives_a_lone_classification_fallback(self):
        # writer_tone falls back (model produced no result) while category and
        # article_tone succeed - classification_status is a combined flag and
        # reads "ran" regardless, but writer_tone's own status must still say
        # it didn't run so its confidence isn't shown as genuine.
        with patch(
            "analysis.orchestrator.classification.classify_writer_tone",
            return_value={"label": "neutral", "score": 0.0, "low_confidence": True, "raw_label": None},
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["classification_status"], "ran")
        self.assertEqual(result["category_status"], "ran")
        self.assertEqual(result["writer_tone_status"], "skipped_model_unavailable")
        self.assertEqual(result["article_tone_status"], "ran")

    def test_extraction_sentiment_is_recorded_as_llm_decided(self):
        extracted_with_sentiment = dict(EXTRACTED_DATA, sentiment="negative")
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=extracted_with_sentiment, attempts=1),
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["sentiment"], "negative")
        self.assertEqual(result["sentiment_status"], "ran_via_llm")
        self.assertEqual(result["sentiment_model"], f"llm:{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}")

    def test_llm_category_wins_over_the_zero_shot_classifier(self):
        extracted = dict(EXTRACTED_DATA, category="event_report")
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=extracted, attempts=1),
        ), patch("analysis.orchestrator.classification.classify_category") as classifier:
            result = orchestrator.analyze_article(ARTICLE)
        classifier.assert_not_called()
        self.assertEqual(result["article_category"], "event_report")
        self.assertEqual(result["category_status"], "ran_via_llm")

    def test_stance_is_kept_in_insight_json(self):
        stance = {"target": "the government", "position": "critical"}
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=dict(EXTRACTED_DATA, stance=stance), attempts=1),
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["insight_json"]["stance"], stance)

    def test_classification_model_only_stamped_llm_when_all_three_substages_used_it(self):
        extracted_with_tones = dict(
            EXTRACTED_DATA, category="news", writer_tone="critical", article_tone="critical"
        )
        unavailable = {"label": "neutral", "score": 0.0, "low_confidence": True, "raw_label": None}
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=extracted_with_tones, attempts=1),
        ), patch("analysis.orchestrator.classification.classify_category", return_value=unavailable), patch(
            "analysis.orchestrator.classification.classify_writer_tone", return_value=unavailable
        ), patch(
            "analysis.orchestrator.classification.classify_article_tone", return_value=unavailable
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["category_status"], "ran_via_llm")
        self.assertEqual(result["writer_tone_status"], "ran_via_llm")
        self.assertEqual(result["article_tone_status"], "ran_via_llm")
        self.assertEqual(result["classification_model"], f"llm:{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}")

        # Only writer_tone falls through to the LLM this time (the LLM gave no
        # category, so the classifier decides it) - the combined
        # classification_model column must not be stamped "llm:..." for a
        # mixed HF/LLM provenance across the three sub-stages.
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=dict(extracted_with_tones, category=None), attempts=1),
        ), patch("analysis.orchestrator.classification.classify_writer_tone", return_value=unavailable):
            mixed_result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(mixed_result["writer_tone_status"], "ran_via_llm")
        self.assertEqual(mixed_result["category_status"], "ran")
        self.assertEqual(mixed_result["classification_model"], "fixture/classification")

    def test_explicit_stage_failure_is_preserved(self):
        self.assertEqual(
            orchestrator._stage_outcome({"outcome": "failed"}, "classifier/model"),
            "failed",
        )
        self.assertEqual(
            orchestrator._combined_stage_outcome(
                ({"outcome": "ran"}, {"outcome": "failed"}),
                "classifier/model",
            ),
            "failed",
        )

    def test_combined_stage_outcome_precedence_includes_ran_via_llm(self):
        self.assertEqual(
            orchestrator._combined_stage_outcome(
                ({"outcome": "ran_via_llm"}, {"outcome": "skipped_model_unavailable"}),
                "classifier/model",
            ),
            "ran_via_llm",
        )
        self.assertEqual(
            orchestrator._combined_stage_outcome(
                ({"outcome": "ran"}, {"outcome": "ran_via_llm"}),
                "classifier/model",
            ),
            "ran",
        )
        self.assertEqual(
            orchestrator._combined_stage_outcome(
                ({"outcome": "failed"}, {"outcome": "ran_via_llm"}),
                "classifier/model",
            ),
            "failed",
        )

    def test_entity_extraction_override_replaces_extraction_entities_when_enabled(self):
        with patch(
            "analysis.orchestrator.entity_extraction.extract_entities",
            return_value={"organizations": ["Other Corp"], "entities": ["Widget"]},
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["organizations"], ["Other Corp"])
        self.assertEqual(result["entities"], ["Widget"])

    def test_extraction_failure_returns_neutral_content_with_failed_status(self):
        """Structured extraction failing outright no longer means None -
        analyze_article() always returns a dict so the failure itself is
        persisted (analysis_status/analysis_error), not silently dropped."""
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(failed=True, reason="model_unavailable", attempts=1),
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertIsNotNone(result)
        self.assertEqual(result["analysis_status"], "failed")
        self.assertEqual(result["analysis_error"], "model_unavailable")
        self.assertEqual(result["summary"], "")
        self.assertEqual(result["positive_feedback"], [])
        self.assertEqual(result["relevance_score"], 0)
        # Tone/category classifiers still run when extraction fails, but
        # sentiment is LLM-only: with no extraction (and the dedicated call
        # skipped for a failed article) it is not assessed, never guessed.
        self.assertEqual(result["sentiment"], "neutral")
        self.assertEqual(result["sentiment_status"], "skipped_model_unavailable")
        self.assertEqual(result["writer_tone"], "enthusiastic")

    def test_embedding_fields_default_to_empty_when_embedding_unavailable(self):
        result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["embedding_json"], [])
        self.assertEqual(result["embedding_model"], "")

    def test_embedding_result_is_merged_when_available(self):
        with patch(
            "analysis.orchestrator.get_embedding",
            return_value={"embedding_json": [0.1, 0.2], "embedding_model": "fake-model", "embedding_source": "test", "embedded_at": "now"},
        ):
            result = orchestrator.analyze_article(ARTICLE)
        self.assertEqual(result["embedding_json"], [0.1, 0.2])
        self.assertEqual(result["embedding_model"], "fake-model")


class DedicatedSentimentTests(unittest.TestCase):
    """The dedicated sentiment call (analysis/news_sentiment.py) comes first,
    then the extraction field; with neither, sentiment is not assessed.
    Reuses AnalyzeArticleTests' stage mocks (not its tests); every test
    patches the call itself, so no real model is reached."""

    def setUp(self):
        AnalyzeArticleTests.setUp(self)
        patcher = patch.object(config, 'SENTIMENT_LLM_ENABLED', True)
        patcher.start()
        self._patchers.append(patcher)

    def tearDown(self):
        AnalyzeArticleTests.tearDown(self)

    def _analyze(self, dedicated, extracted=None):
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=dict(extracted or EXTRACTED_DATA), attempts=1),
        ), patch("analysis.orchestrator.news_sentiment.classify", return_value=dedicated) as call:
            result = orchestrator.analyze_article(ARTICLE)
        return result, call

    def test_dedicated_call_wins_over_the_extraction_field(self):
        result, call = self._analyze(
            {"label": "positive", "reason": "Two states sign a partnership.", "market_report": False},
            extracted=dict(EXTRACTED_DATA, sentiment="neutral", sentiment_reason="Nothing happened."),
        )
        call.assert_called_once()
        self.assertEqual(result["sentiment"], "positive")
        self.assertEqual(result["sentiment_status"], "ran_via_llm")
        self.assertEqual(result["insight_json"]["sentiment_reason"], "Two states sign a partnership.")
        self.assertIs(result["insight_json"]["market_report"], False)

    def test_extraction_field_and_its_reason_when_the_dedicated_call_gives_nothing(self):
        result, _call = self._analyze(
            None, extracted=dict(EXTRACTED_DATA, sentiment="negative", sentiment_reason="An attack killed 60."),
        )
        self.assertEqual(result["sentiment"], "negative")
        self.assertEqual(result["insight_json"]["sentiment_reason"], "An attack killed 60.")

    def test_neither_llm_path_means_not_assessed_and_no_reason(self):
        without_sentiment = {k: v for k, v in EXTRACTED_DATA.items() if k != "sentiment"}
        result, _call = self._analyze(None, extracted=without_sentiment)
        self.assertEqual(result["sentiment_status"], "skipped_model_unavailable")
        self.assertEqual(result["insight_json"]["sentiment_reason"], "")

    def test_market_report_from_the_dedicated_call(self):
        result, _call = self._analyze(
            {"label": "neutral", "reason": "A daily oil price.", "market_report": True},
        )
        self.assertIs(result["insight_json"]["market_report"], True)
        self.assertEqual(result["sentiment"], "neutral")

    def test_market_report_falls_back_to_the_figures(self):
        prices = dict(EXTRACTED_DATA, sentiment="neutral", figures=[
            {"label": "Brent crude price", "value": "$94.79", "kind": "fuel_price"},
            {"label": "daily change", "value": "4.81%", "kind": "other"},
        ])
        result, _call = self._analyze(
            {"label": "neutral", "reason": "A price.", "market_report": None}, extracted=prices,
        )
        self.assertIs(result["insight_json"]["market_report"], True)

    def test_point_of_view_reading_is_stored_next_to_the_general_one(self):
        pov = {"name": "Lebanon", "name_ar": "لبنان", "key": "lebanon", "country": "LB", "aliases": [], "description": ""}
        dedicated = {"label": "neutral", "reason": "An oil price.", "market_report": True,
                     "pov": {"label": "negative", "reason": "Fuel imports cost more."}}
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(data=dict(EXTRACTED_DATA), attempts=1),
        ), patch("analysis.orchestrator.news_sentiment.classify", return_value=dedicated) as call:
            result = orchestrator.analyze_article(ARTICLE, point_of_view=pov)
        self.assertEqual(call.call_args.kwargs["point_of_view"], pov)
        self.assertEqual(result["sentiment"], "neutral")
        self.assertEqual(result["insight_json"]["pov_sentiment"], {
            "label": "negative", "reason": "Fuel imports cost more.", "pov_name": "Lebanon", "pov_key": "lebanon",
        })

    def test_no_point_of_view_reading_without_one(self):
        result, _call = self._analyze({"label": "positive", "reason": "r", "market_report": False, "pov": None})
        self.assertIsNone(result["insight_json"]["pov_sentiment"])

    def test_failed_extraction_skips_the_dedicated_call(self):
        with patch(
            "analysis.orchestrator.structured_extraction.extract_structured_data",
            return_value=ExtractionResult(failed=True, reason="invalid_json", attempts=2),
        ), patch("analysis.orchestrator.news_sentiment.classify") as call:
            result = orchestrator.analyze_article(ARTICLE)
        call.assert_not_called()
        self.assertEqual(result["analysis_status"], "failed")
        self.assertIs(result["insight_json"]["market_report"], False)


if __name__ == "__main__":
    unittest.main()
