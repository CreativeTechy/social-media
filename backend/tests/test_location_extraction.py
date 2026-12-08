import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from analysis import location_extraction


def _reply(locations):
    return json.dumps({"locations": locations}, ensure_ascii=False)


class NormalizeMentionsTests(unittest.TestCase):
    def test_keeps_the_fields_and_cleans_whitespace(self):
        mentions = location_extraction.normalize_mentions([
            {"name": "  Hadda ", "parent": "Sanaa", "country": "Yemen", "role": "event_site",
             "snippet": "an airstrike  hit\nHadda"},
        ])
        self.assertEqual(mentions, [{
            "name": "Hadda", "parent": "Sanaa", "country": "Yemen", "role": "event_site",
            "snippet": "an airstrike hit Hadda",
        }])

    def test_unknown_role_becomes_mentioned_never_event_site(self):
        mentions = location_extraction.normalize_mentions([{"name": "Aden", "role": "headquarters"}])
        self.assertEqual(mentions[0]["role"], "mentioned")

    def test_nameless_items_are_dropped_and_bare_strings_accepted(self):
        mentions = location_extraction.normalize_mentions([{"name": " "}, {"parent": "Sanaa"}, 42, "Marib"])
        self.assertEqual([mention["name"] for mention in mentions], ["Marib"])
        self.assertEqual(location_extraction.normalize_mentions("not a list"), [])

    def test_same_place_and_role_in_another_spelling_is_a_duplicate(self):
        mentions = location_extraction.normalize_mentions([
            {"name": "Sanaa", "role": "event_site"},
            {"name": "Sana'a", "role": "event_site"},
            {"name": "Sanaa", "role": "source_origin"},
        ])
        self.assertEqual([(mention["name"], mention["role"]) for mention in mentions],
                         [("Sanaa", "event_site"), ("Sanaa", "source_origin")])

    def test_a_parent_that_is_the_place_itself_is_dropped(self):
        mentions = location_extraction.normalize_mentions([{"name": "Sanaa", "parent": "Sana'a"}])
        self.assertIsNone(mentions[0]["parent"])

    def test_event_sites_survive_the_cap(self):
        items = [{"name": f"Place {index}", "role": "mentioned"} for index in range(20)]
        items.append({"name": "Hadda", "role": "event_site"})
        with patch.object(location_extraction.config, "LOCATION_EXTRACTION_MAX_MENTIONS", 3):
            mentions = location_extraction.normalize_mentions(items)
        self.assertEqual(len(mentions), 3)
        self.assertEqual(mentions[0]["name"], "Hadda")


class ExtractLocationsTests(unittest.TestCase):
    def test_valid_reply_returns_mentions(self):
        reply = _reply([{"name": "Sanaa", "role": "event_site", "snippet": "A raid on the capital, Sanaa"}])
        with patch.object(location_extraction.llm_client, "chat_completion", return_value=reply) as mock_chat:
            result = location_extraction.extract_locations("Raid", "A raid on the capital, Sanaa.")
        self.assertFalse(result.failed)
        self.assertEqual(result.mentions[0]["name"], "Sanaa")
        self.assertEqual(result.attempts, 1)
        self.assertTrue(mock_chat.call_args.kwargs["json_mode"])
        self.assertIn("A raid on the capital, Sanaa.", mock_chat.call_args.kwargs["messages"][1]["content"])

    def test_invalid_reply_gets_one_correction_retry(self):
        replies = ["not json at all", _reply([{"name": "Aden"}])]
        with patch.object(location_extraction.llm_client, "chat_completion", side_effect=replies) as mock_chat:
            result = location_extraction.extract_locations("t", "Aden")
        self.assertFalse(result.failed)
        self.assertEqual(result.attempts, 2)
        retry_messages = mock_chat.call_args_list[1].kwargs["messages"]
        self.assertEqual(retry_messages[-2], {"role": "assistant", "content": "not json at all"})

    def test_still_invalid_after_retries_fails_instead_of_returning_partial_data(self):
        with patch.object(location_extraction.llm_client, "chat_completion", return_value='{"places": []}'):
            result = location_extraction.extract_locations("t", "x")
        self.assertTrue(result.failed)
        self.assertEqual(result.reason, "invalid_response")
        self.assertEqual(result.mentions, [])

    def test_no_reply_is_model_unavailable(self):
        with patch.object(location_extraction.llm_client, "chat_completion", return_value=None):
            result = location_extraction.extract_locations("t", "x")
        self.assertTrue(result.failed)
        self.assertEqual(result.reason, "model_unavailable")

    def test_empty_article_makes_no_call(self):
        with patch.object(location_extraction.llm_client, "chat_completion") as mock_chat:
            result = location_extraction.extract_locations("", "  ")
        self.assertFalse(result.failed)
        mock_chat.assert_not_called()

    def test_provider_errors_propagate(self):
        from llm_client import LLMConnectionError

        with patch.object(location_extraction.llm_client, "chat_completion", side_effect=LLMConnectionError("down")):
            with self.assertRaises(LLMConnectionError):
                location_extraction.extract_locations("t", "x")

    def test_prompt_is_loaded(self):
        self.assertIn("event_site", location_extraction._SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
