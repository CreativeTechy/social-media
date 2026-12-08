import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("DEEPSEEK_API_KEY", "test-key")

import config
import llm_client
from analysis import news_sentiment


class ParseReplyTests(unittest.TestCase):
    def test_reads_reason_label_and_flag(self):
        result = news_sentiment.parse_reply(
            '{"reason": "Talks resumed.", "sentiment": "Positive", "market_report": false}'
        )
        self.assertEqual(result, {"label": "positive", "reason": "Talks resumed.", "market_report": False, "pov": None})

    def test_reads_the_point_of_view_reading(self):
        result = news_sentiment.parse_reply(
            '{"reason": "Oil rose.", "sentiment": "neutral", "market_report": true, '
            '"pov_reason": "Fuel imports cost Lebanon more.", "pov_sentiment": "Negative"}'
        )
        self.assertEqual(result["label"], "neutral")
        self.assertEqual(result["pov"], {"label": "negative", "reason": "Fuel imports cost Lebanon more."})

    def test_an_unknown_point_of_view_label_is_no_reading(self):
        result = news_sentiment.parse_reply('{"reason": "x", "sentiment": "neutral", "pov_sentiment": "great"}')
        self.assertEqual(result["label"], "neutral")
        self.assertIsNone(result["pov"])

    def test_code_fences_and_a_string_flag_are_tolerated(self):
        result = news_sentiment.parse_reply(
            '```json\n{"reason": "Prices cut.", "sentiment": "positive", "market_report": "true"}\n```'
        )
        self.assertEqual(result["label"], "positive")
        self.assertIs(result["market_report"], True)

    def test_an_unknown_label_is_no_answer(self):
        self.assertIsNone(news_sentiment.parse_reply('{"reason": "x", "sentiment": "very bad"}'))
        self.assertIsNone(news_sentiment.parse_reply("not json"))
        self.assertIsNone(news_sentiment.parse_reply(""))

    def test_an_unreadable_flag_is_none_not_false(self):
        result = news_sentiment.parse_reply('{"reason": "x", "sentiment": "neutral", "market_report": "maybe"}')
        self.assertIsNone(result["market_report"])

    def test_reason_is_capped(self):
        result = news_sentiment.parse_reply('{"reason": "%s", "sentiment": "neutral"}' % ("a" * 900))
        self.assertEqual(len(result["reason"]), news_sentiment.REASON_MAX_CHARS)


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(config, "SENTIMENT_LLM_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_disabled_makes_no_call(self):
        with patch.object(config, "SENTIMENT_LLM_ENABLED", False), \
                patch("analysis.news_sentiment.llm_client.chat_completion") as call:
            self.assertIsNone(news_sentiment.classify("t", "body"))
        call.assert_not_called()

    def test_sends_title_summary_and_trimmed_body(self):
        with patch.object(config, "SENTIMENT_LLM_MAX_INPUT_CHARS", 50), patch(
            "analysis.news_sentiment.llm_client.chat_completion",
            return_value='{"reason": "r", "sentiment": "negative", "market_report": false}',
        ) as call:
            result = news_sentiment.classify("هجوم", "x" * 500, summary="An attack.")
        self.assertEqual(result["label"], "negative")
        user = call.call_args.kwargs["messages"][1]["content"]
        self.assertIn("Title: هجوم", user)
        self.assertIn("Summary (English): An attack.", user)
        self.assertIn("x" * 50 + " ...", user)
        self.assertNotIn("x" * 51, user)
        self.assertTrue(call.call_args.kwargs["json_mode"])

    POV = {"name": "Lebanon", "name_ar": "لبنان", "key": "lebanon", "country": "LB",
           "aliases": ["Beirut"], "description": "its people, state and economy"}
    REPLY = ('{"reason": "Oil rose.", "sentiment": "neutral", "market_report": true, '
             '"pov_reason": "Fuel imports cost more.", "pov_sentiment": "negative"}')

    def test_the_point_of_view_is_put_in_the_prompt(self):
        with patch("analysis.news_sentiment.llm_client.chat_completion", return_value=self.REPLY) as call:
            result = news_sentiment.classify("t", "body", point_of_view=self.POV)
        system = call.call_args.kwargs["messages"][0]["content"]
        for expected in ("POINT OF VIEW", "Lebanon (لبنان)", "its people, state and economy", "LB", "Beirut",
                         '"pov_sentiment"'):
            self.assertIn(expected, system)
        self.assertEqual(result["pov"], {"label": "negative", "reason": "Fuel imports cost more."})

    def test_without_a_point_of_view_the_prompt_and_result_have_none(self):
        with patch("analysis.news_sentiment.llm_client.chat_completion", return_value=self.REPLY) as call:
            result = news_sentiment.classify("t", "body")
        self.assertNotIn("POINT OF VIEW", call.call_args.kwargs["messages"][0]["content"])
        # A reply that volunteers one anyway is ignored.
        self.assertIsNone(result["pov"])
        self.assertEqual(result["label"], "neutral")

    def test_a_one_off_provider_failure_falls_back(self):
        with patch("analysis.news_sentiment.llm_client.chat_completion",
                   side_effect=llm_client.LLMTimeoutError("slow")):
            self.assertIsNone(news_sentiment.classify("t", "body"))

    def test_a_fatal_provider_failure_propagates(self):
        with patch("analysis.news_sentiment.llm_client.chat_completion",
                   side_effect=llm_client.LLMConnectionError("down")):
            with self.assertRaises(llm_client.LLMConnectionError):
                news_sentiment.classify("t", "body")


class MarketReportFromFiguresTests(unittest.TestCase):
    def test_only_market_levels_is_a_market_report(self):
        extracted = {"event": None, "figures": [
            {"label": "dollar exchange rate", "value": "89,500 LBP", "kind": "exchange_rate"},
            {"label": "change", "value": "0.3%", "kind": "other"},
        ]}
        self.assertTrue(news_sentiment.market_report_from_figures(extracted))

    def test_an_economic_measure_event_still_counts(self):
        extracted = {"event": {"what": "Fuel prices set", "type": "economic_measure"},
                     "figures": [{"label": "gasoline 95 price", "value": "2,135,000", "kind": "fuel_price"}]}
        self.assertTrue(news_sentiment.market_report_from_figures(extracted))

    def test_a_war_report_quoting_a_price_is_news(self):
        extracted = {"event": {"what": "Strike on refinery", "type": "airstrike_shelling"},
                     "figures": [{"label": "Brent crude price", "value": "$94", "kind": "fuel_price"}]}
        self.assertFalse(news_sentiment.market_report_from_figures(extracted))
        casualties = {"event": None, "figures": [
            {"label": "killed", "value": "60", "kind": "killed"},
            {"label": "Brent crude price", "value": "$94", "kind": "fuel_price"},
        ]}
        self.assertFalse(news_sentiment.market_report_from_figures(casualties))

    def test_no_market_figure_is_not_a_market_report(self):
        self.assertFalse(news_sentiment.market_report_from_figures({"figures": []}))
        self.assertFalse(news_sentiment.market_report_from_figures(
            {"figures": [{"label": "seats", "value": "48", "kind": "other"}]}
        ))


if __name__ == "__main__":
    unittest.main()
