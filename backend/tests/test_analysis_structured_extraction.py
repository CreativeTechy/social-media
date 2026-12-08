import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")

import config
import llm_client
from analysis import structured_extraction as se


VALID_PAYLOAD = {
    "topic": "new model launch",
    "summary": "A glowing review of the new model.",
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
}


class ExtractStructuredDataTests(unittest.TestCase):
    def setUp(self):
        self._original_retries = config.STRUCTURED_EXTRACTION_MAX_RETRIES
        config.STRUCTURED_EXTRACTION_MAX_RETRIES = 1

    def tearDown(self):
        config.STRUCTURED_EXTRACTION_MAX_RETRIES = self._original_retries

    def test_valid_json_response_is_parsed_and_normalized(self):
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(VALID_PAYLOAD)):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertEqual(result.data["summary"], VALID_PAYLOAD["summary"])
        self.assertEqual(result.data["positive_feedback"], ["great range"])
        self.assertEqual(result.data["relevance_score"], 8)

    def test_code_fenced_and_trailing_comma_json_is_repaired(self):
        messy = "```json\n" + json.dumps(VALID_PAYLOAD).rstrip("}") + ",}\n```"
        with patch("analysis.structured_extraction._run_generation", return_value=messy):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertEqual(result.data["summary"], VALID_PAYLOAD["summary"])

    def test_model_unavailable_fails_immediately(self):
        with patch("analysis.structured_extraction._run_generation", return_value=None):
            result = se.extract_structured_data("title", "body")
        self.assertTrue(result.failed)
        self.assertEqual(result.reason, "model_unavailable")

    def test_missing_required_summary_field_fails_after_retry(self):
        bad = json.dumps({"topic": "x"})
        with patch("analysis.structured_extraction._run_generation", return_value=bad) as mock_run:
            result = se.extract_structured_data("title", "body")
        self.assertTrue(result.failed)
        self.assertIn("invalid_json", result.reason)
        # One initial attempt + one correction retry.
        self.assertEqual(mock_run.call_count, 2)

    def test_correction_retry_succeeds_on_second_attempt(self):
        responses = iter(["not json at all", json.dumps(VALID_PAYLOAD)])
        with patch("analysis.structured_extraction._run_generation", side_effect=lambda messages: next(responses)):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertEqual(result.data["summary"], VALID_PAYLOAD["summary"])

    def test_correction_prompt_includes_the_bad_response_and_errors(self):
        responses = iter(["not json at all", json.dumps(VALID_PAYLOAD)])
        captured_messages = []

        def fake_run(messages):
            captured_messages.append(messages)
            return next(responses)

        with patch("analysis.structured_extraction._run_generation", side_effect=fake_run):
            se.extract_structured_data("title", "body")
        second_call_messages = captured_messages[1]
        self.assertEqual(second_call_messages[-2]["content"], "not json at all")
        self.assertIn("Problems:", second_call_messages[-1]["content"])

    def test_empty_summary_is_treated_as_failure(self):
        payload = dict(VALID_PAYLOAD, summary="")
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            result = se.extract_structured_data("title", "body")
        self.assertTrue(result.failed)
        self.assertEqual(result.reason, "empty_summary")

    def test_optional_llm_fallback_fields_pass_through_when_valid(self):
        payload = dict(
            VALID_PAYLOAD,
            sentiment="negative",
            category="news",
            writer_tone="critical",
            article_tone="skeptical",
        )
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertEqual(result.data["sentiment"], "negative")
        # The old "news" label maps onto the news type that replaced it.
        self.assertEqual(result.data["category"], "event_report")
        self.assertEqual(result.data["writer_tone"], "critical")
        self.assertEqual(result.data["article_tone"], "skeptical")

    def test_news_categories_mixed_sentiment_and_stance_are_accepted(self):
        payload = dict(
            VALID_PAYLOAD, sentiment="mixed", category="official_statement",
            stance={"target": "  the ministry ", "position": "Critical"},
        )
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            result = se.extract_structured_data("title", "body")
        self.assertEqual(result.data["sentiment"], "mixed")
        self.assertEqual(result.data["category"], "official_statement")
        self.assertEqual(result.data["stance"], {"target": "the ministry", "position": "critical"})

    def test_news_fields_are_normalized_and_capped(self):
        payload = dict(
            VALID_PAYLOAD,
            event={"what": "An airstrike hit a town in south Lebanon", "event_date": "2026-09-07", "type": "airstrike_shelling"},
            actors=[
                {"name": "Israeli army", "type": "military", "role": "carried out the strike"},
                {"name": "israeli army", "type": "military", "role": "duplicate"},
                {"name": "Residents", "type": "villagers", "role": "fled"},
                {"name": "", "type": "person"},
            ] + [{"name": f"Actor {i}", "type": "person"} for i in range(20)],
            claims=[
                {"claim": "Eleven people were killed", "attributed_to": "the health ministry"},
                {"claim": "No source given", "attributed_to": ""},
            ],
            figures=[
                {"label": "killed", "value": "11", "kind": "killed", "attributed_to": "the health ministry"},
                {"label": "injured", "value": ""},
            ],
        )
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            data = se.extract_structured_data("title", "body").data
        self.assertEqual(data["event"], {
            "what": "An airstrike hit a town in south Lebanon", "event_date": "2026-09-07", "type": "airstrike_shelling",
        })
        self.assertEqual(data["actors"][0], {"name": "Israeli army", "type": "military", "role": "carried out the strike"})
        self.assertEqual(data["actors"][1]["type"], "other")  # unknown type; the duplicate was dropped
        self.assertEqual(len(data["actors"]), se.MAX_ACTORS)
        self.assertEqual(data["claims"], [{"claim": "Eleven people were killed", "attributed_to": "the health ministry"}])
        self.assertEqual(data["figures"], [{
            "label": "killed", "value": "11", "attributed_to": "the health ministry",
            "kind": "killed", "min": 11, "max": 11, "approximate": False,
        }])

    def test_news_fields_default_empty_and_reject_a_vague_event_date(self):
        payload = dict(VALID_PAYLOAD, event={"what": "Talks resumed", "event_date": "yesterday"}, actors="none")
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            data = se.extract_structured_data("title", "body").data
        self.assertEqual(data["event"], {"what": "Talks resumed", "event_date": "", "type": ""})
        self.assertEqual((data["actors"], data["claims"], data["figures"], data["upcoming"]), ([], [], [], []))

    def test_upcoming_items_keep_stated_dates_and_relative_timing(self):
        payload = dict(VALID_PAYLOAD, upcoming=[
            {"what": "Parliament will vote on the budget", "date": "2026-12-03", "date_text": "", "actor": "Parliament",
             "kind": "Session"},
            {"what": "The envoy is due in Beirut", "date": "next week", "date_text": "next week", "kind": "trip"},
            {"what": "parliament will vote on the budget", "date": "2026-12-03"},  # duplicate
            {"what": "Elections", "date": "2027-05", "kind": "election"},
            {"what": "No timing at all", "date": "", "date_text": ""},
            {"what": "", "date_text": "tomorrow"},
            "not an object",
        ] + [{"what": f"Item {i}", "date_text": "soon"} for i in range(10)])
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            data = se.extract_structured_data("title", "body").data
        upcoming = data["upcoming"]
        self.assertEqual(len(upcoming), se.MAX_UPCOMING)
        self.assertEqual(upcoming[0], {"what": "Parliament will vote on the budget", "date": "2026-12-03",
                                       "date_text": "", "actor": "Parliament", "kind": "session"})
        # A relative word in `date` is not a date; the kind falls back to other.
        self.assertEqual(upcoming[1], {"what": "The envoy is due in Beirut", "date": "", "date_text": "next week",
                                       "actor": "", "kind": "other"})
        self.assertEqual((upcoming[2]["what"], upcoming[2]["date"]), ("Elections", "2027-05"))

    def test_event_type_is_validated_against_the_taxonomy(self):
        cases = {
            "protest": "protest",
            "Airstrike/Shelling": "airstrike_shelling",
            "ceasefire": "ceasefire_negotiation",
            "political/official decision": "political_decision",
            "election": "election",
            "Elections": "election",
            "earthquake": "natural_disaster",
            "Court ruling": "legal_court",
            "legal/court": "legal_court",
            "murder": "crime",
            "disease outbreak": "health",
            "building collapse": "infrastructure_accident",
            "summit": "diplomacy",
            "talks": "ceasefire_negotiation",  # unchanged: talks stay a ceasefire/negotiation
            "cyber attack": "other",  # an event, just not one on the list
            "": "",
            None: "",
        }
        for given, expected in cases.items():
            with self.subTest(given=given):
                payload = dict(VALID_PAYLOAD, event={"what": "Something happened", "event_date": "", "type": given})
                with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
                    data = se.extract_structured_data("title", "body").data
                self.assertEqual(data["event"]["type"], expected)

    def test_figures_get_a_parsed_count_and_keep_their_text(self):
        payload = dict(VALID_PAYLOAD, figures=[
            {"label": "killed", "value": "at least 30", "kind": "killed", "attributed_to": "civil defence"},
            {"label": "injured", "value": "بين ١٠ و١٥", "kind": "injured"},
            {"label": "displaced", "value": "dozens"},  # no kind: the label decides
            {"label": "fuel price", "value": "$98 per barrel", "kind": "other"},
            {"label": "arrested", "value": "several", "kind": "arrested"},
        ])
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            figures = se.extract_structured_data("title", "body").data["figures"]
        summary = [(f["kind"], f["min"], f["max"], f["approximate"]) for f in figures]
        self.assertEqual(summary, [
            ("killed", 30, None, True),
            ("injured", 10, 15, False),
            ("displaced", 24, None, True),
            ("other", None, None, False),
            ("arrested", None, None, False),
        ])
        self.assertEqual((figures[0]["value"], figures[0]["attributed_to"]), ("at least 30", "civil defence"))
        self.assertEqual(figures[1]["value"], "بين ١٠ و١٥")

    def test_a_stored_figure_renormalizes_to_itself(self):
        """scripts/backfill_figure_counts.py re-applies normalize_figure to
        stored figures - the current shape must come back unchanged, and an
        old {label, value} figure must gain the parsed fields."""
        new = se.normalize_figure({"label": "killed", "value": "11"})
        self.assertEqual(new, {"label": "killed", "value": "11", "attributed_to": "", "kind": "killed",
                               "min": 11, "max": 11, "approximate": False})
        self.assertEqual(se.normalize_figure(new), new)
        combined = se.normalize_figure({"label": "killed", "value": "4", "kind": "other"})
        self.assertEqual(se.normalize_figure(combined), combined)

    def test_unusable_stance_is_dropped(self):
        for stance in ("critical", {"target": "x", "position": "angry"}, {"target": "", "position": "critical"}):
            payload = dict(VALID_PAYLOAD, stance=stance)
            with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
                result = se.extract_structured_data("title", "body")
            self.assertIsNone(result.data["stance"], stance)

    def test_optional_llm_fallback_fields_normalize_to_none_when_invalid(self):
        payload = dict(
            VALID_PAYLOAD,
            sentiment="very happy",
            category="not_a_real_category",
            writer_tone="",
        )
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(payload)):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertIsNone(result.data["sentiment"])
        self.assertIsNone(result.data["category"])
        self.assertIsNone(result.data["writer_tone"])
        # article_tone was never in the payload at all - same "nothing usable" outcome.
        self.assertIsNone(result.data["article_tone"])

    def test_missing_optional_llm_fallback_fields_does_not_fail_extraction(self):
        with patch("analysis.structured_extraction._run_generation", return_value=json.dumps(VALID_PAYLOAD)):
            result = se.extract_structured_data("title", "body")
        self.assertFalse(result.failed)
        self.assertIsNone(result.data["sentiment"])
        self.assertIsNone(result.data["category"])
        self.assertIsNone(result.data["writer_tone"])
        self.assertIsNone(result.data["article_tone"])

    def test_retries_disabled_fails_after_one_attempt(self):
        config.STRUCTURED_EXTRACTION_MAX_RETRIES = 0
        with patch("analysis.structured_extraction._run_generation", return_value="garbage") as mock_run:
            result = se.extract_structured_data("title", "body")
        self.assertTrue(result.failed)
        self.assertEqual(mock_run.call_count, 1)


class RunGenerationTests(unittest.TestCase):
    """`_run_generation` is the seam onto the configured LLM provider - no
    local model is loaded for this stage anymore (see llm_client.py)."""

    def test_calls_the_provider_backed_client_in_json_mode(self):
        messages = [{"role": "user", "content": "hi"}]
        with patch("analysis.structured_extraction.llm_client.chat_completion", return_value="{}") as mock_chat:
            result = se._run_generation(messages)
        self.assertEqual(result, "{}")
        mock_chat.assert_called_once_with(
            messages=messages,
            temperature=config.STRUCTURED_EXTRACTION_TEMPERATURE,
            max_tokens=config.STRUCTURED_EXTRACTION_MAX_NEW_TOKENS,
            json_mode=True,
        )

    def test_provider_error_propagates_instead_of_returning_none(self):
        """A provider-level failure (bad key, insufficient balance, rate
        limit...) is not the same situation as "the model answered but the
        JSON didn't validate" - every other article would fail identically,
        so this must propagate as a real exception instead of being folded
        into a per-article "model_unavailable" result. The pipeline
        (services/articles/reanalyze.py, services/pipeline/pipeline.py)
        treats it as fatal and stops rather than grinding through doomed
        calls."""
        with patch(
            "analysis.structured_extraction.llm_client.chat_completion",
            side_effect=llm_client.LLMConfigError("no key configured"),
        ):
            with self.assertRaises(llm_client.LLMConfigError):
                se._run_generation([{"role": "user", "content": "hi"}])

    def test_provider_error_propagates_end_to_end(self):
        with patch(
            "analysis.structured_extraction.llm_client.chat_completion",
            side_effect=llm_client.LLMRateLimitError("rate limited"),
        ):
            with self.assertRaises(llm_client.LLMRateLimitError):
                se.extract_structured_data("title", "body")


if __name__ == "__main__":
    unittest.main()
