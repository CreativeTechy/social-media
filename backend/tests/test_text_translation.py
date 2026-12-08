import json
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from fastapi.testclient import TestClient

import main
from services.auth import auth
from services.i18n import label_translation, text_translation
from services.i18n.text_translation import clean_texts, split_passages, translate_texts

ARABIC_PARAGRAPH = "قصفت الطائرات المدينة صباح اليوم. " * 30  # ~1000 chars, many sentences


def fake_translate(project_id, labels, locale, system_prompt=None):
    return {label: f"<{label}>" for label in labels}


class SplitPassagesTests(unittest.TestCase):
    def assert_round_trip(self, text, limit=50):
        pieces = split_passages(text, limit)
        self.assertEqual("".join(pieces), text)
        for passage in pieces[::2]:
            self.assertLessEqual(len(passage), limit)
        return pieces

    def test_short_text_is_one_passage(self):
        self.assertEqual(split_passages("Hello world."), ["Hello world."])

    def test_paragraphs_keep_their_line_breaks(self):
        pieces = self.assert_round_trip("First para.\n\nSecond para.\n  Third.")
        self.assertEqual(pieces[::2], ["First para.", "Second para.", "Third."])

    def test_long_paragraph_splits_on_sentences_and_packs_them(self):
        pieces = self.assert_round_trip(ARABIC_PARAGRAPH.strip(), limit=120)
        self.assertGreater(len(pieces[::2]), 1)
        # packed: every passage but the last holds more than one sentence
        self.assertTrue(all(passage.count(".") >= 2 for passage in pieces[::2][:-1]))

    def test_a_sentence_longer_than_the_limit_splits_on_words(self):
        self.assert_round_trip("word " * 40 + "end", limit=30)

    def test_an_unspaced_run_is_cut(self):
        self.assert_round_trip("x" * 130, limit=50)

    def test_leading_and_trailing_breaks(self):
        self.assert_round_trip("\nline one.\nline two.\n")


class CleanTextsTests(unittest.TestCase):
    def test_dedupes_and_drops_blanks(self):
        self.assertEqual(clean_texts(["a", " a ", "", "b"]), ["a", "b"])

    def test_rejects_non_strings(self):
        with self.assertRaises(ValueError):
            clean_texts(["a", 3])
        with self.assertRaises(ValueError):
            clean_texts("a")

    def test_rejects_oversized_requests(self):
        with self.assertRaises(ValueError):
            clean_texts(["x" * (text_translation.MAX_TEXT_LENGTH + 1)])
        with self.assertRaises(ValueError):
            clean_texts([f"t{i}" for i in range(text_translation.MAX_TEXTS_PER_REQUEST + 1)])


class TranslateTextsTests(unittest.TestCase):
    def test_text_already_in_locale_needs_no_call(self):
        with patch.object(text_translation, "translate_labels") as mock:
            translations, incomplete = translate_texts(1, ["Already English."], "en")
        mock.assert_not_called()
        self.assertEqual(translations, {"Already English.": "Already English."})
        self.assertEqual(incomplete, [])

    def test_passages_are_translated_and_reassembled(self):
        text = "مرحبا بكم.\n\nهذا خبر."
        with patch.object(text_translation, "translate_labels", side_effect=fake_translate) as mock:
            translations, incomplete = translate_texts(1, [text], "en")
        self.assertEqual(translations[text], "<مرحبا بكم.>\n\n<هذا خبر.>")
        self.assertEqual(incomplete, [])
        self.assertIs(mock.call_args.kwargs["system_prompt"], text_translation.TEXT_TRANSLATION_SYSTEM_PROMPT)

    def test_shared_passages_are_asked_for_once(self):
        with patch.object(text_translation, "translate_labels", side_effect=fake_translate) as mock:
            translate_texts(1, ["خبر.\nأول", "خبر.\nثاني"], "en")
        self.assertEqual(sorted(mock.call_args.args[1]), sorted(["خبر.", "أول", "ثاني"]))

    def test_untranslated_passage_marks_text_incomplete(self):
        def partial(project_id, labels, locale, system_prompt=None):
            return {label: (label if label == "ثاني" else f"<{label}>") for label in labels}

        with patch.object(text_translation, "translate_labels", side_effect=partial):
            translations, incomplete = translate_texts(1, ["أول\nثاني", "أول"], "en")
        self.assertEqual(translations["أول\nثاني"], "<أول>\nثاني")
        self.assertEqual(incomplete, ["أول\nثاني"])

    def test_long_body_never_sends_a_passage_over_the_label_limit(self):
        with patch.object(text_translation, "translate_labels", side_effect=fake_translate) as mock:
            translations, _ = translate_texts(1, [ARABIC_PARAGRAPH], "en")
        sent = mock.call_args.args[1]
        self.assertTrue(all(len(p) <= text_translation.MAX_PASSAGE_CHARS for p in sent))
        self.assertGreater(len(sent), 1)


class TranslateTextsThroughLabelTranslationTests(unittest.TestCase):
    """Only the model call (and the DB cache) is stubbed, so the real
    translate_labels -> _translate_resilient -> _translate_batch path runs."""

    def setUp(self):
        label_translation._failure_cache.clear()
        label_translation._garbled_cache.clear()

    def test_passages_reach_the_model_with_the_text_prompt(self):
        prompts = []

        def fake_chat(**kwargs):
            prompts.append(kwargs["messages"][0]["content"])
            labels = json.loads(kwargs["messages"][1]["content"])["labels"]
            return json.dumps({"labels": [f"EN {index}" for index, _ in enumerate(labels)]})

        text = "مرحبا بكم.\n\nهذا خبر."
        with patch.object(label_translation, "chat_completion", side_effect=fake_chat), \
                patch.object(label_translation, "_database_ready", return_value=False):
            translations, incomplete = translate_texts(1, [text], "en")

        self.assertEqual(len(prompts), 1)
        self.assertTrue(prompts[0].startswith(text_translation.TEXT_TRANSLATION_SYSTEM_PROMPT))
        self.assertEqual(translations[text], "EN 0\n\nEN 1")
        self.assertEqual(incomplete, [])

    def test_labels_still_use_the_label_prompt(self):
        prompts = []

        def fake_chat(**kwargs):
            prompts.append(kwargs["messages"][0]["content"])
            return json.dumps({"labels": ["Lebanon"]})

        with patch.object(label_translation, "chat_completion", side_effect=fake_chat), \
                patch.object(label_translation, "_database_ready", return_value=False):
            result = label_translation.translate_labels(1, ["لبنان"], "en")

        self.assertEqual(result, {"لبنان": "Lebanon"})
        self.assertTrue(prompts[0].startswith(label_translation.TRANSLATION_SYSTEM_PROMPT))


FAKE_USER = {"id": 1, "username": "analyst", "role_id": 2, "status": "active"}


class TextTranslationRouteTests(unittest.TestCase):
    def setUp(self):
        main.app.dependency_overrides[auth.get_current_user] = lambda: FAKE_USER
        self._patchers = [
            patch("services.auth.auth._enforce_csrf"),
            patch("services.auth.permissions_store.user_permission_keys", return_value={"articles.view"}),
            patch("services.auth.permissions_store.user_is_full_access", return_value=False),
            patch("services.auth.authz.list_project_ids_for_user", return_value=[7]),
        ]
        for patcher in self._patchers:
            patcher.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        main.app.dependency_overrides.clear()
        for patcher in self._patchers:
            patcher.stop()

    def _post(self, **body):
        return self.client.post("/api/i18n/texts", json=body)

    def test_project_the_user_cannot_see_is_404_and_never_translates(self):
        with patch("main.translate_article_texts") as mock:
            resp = self._post(project_id=8, locale="en", texts=["خبر"])
        self.assertEqual(resp.status_code, 404)
        mock.assert_not_called()

    def test_missing_project_id_is_400(self):
        self.assertEqual(self._post(locale="en", texts=["خبر"]).status_code, 400)

    def test_unsupported_locale_is_400(self):
        self.assertEqual(self._post(project_id=7, locale="fr", texts=["خبر"]).status_code, 400)

    def test_bad_texts_are_400(self):
        self.assertEqual(self._post(project_id=7, locale="en", texts="خبر").status_code, 400)

    def test_returns_translations_and_incomplete(self):
        with patch("main.translate_article_texts", return_value=({"خبر": "News"}, [])) as mock:
            resp = self._post(project_id=7, locale="en", texts=["خبر", "خبر"])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"locale": "en", "translations": {"خبر": "News"}, "incomplete": []})
        mock.assert_called_once_with(7, ["خبر"], "en")


if __name__ == "__main__":
    unittest.main()
