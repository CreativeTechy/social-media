"""The reranker fails open and keeps scores in input order."""

import unittest
from unittest.mock import MagicMock, patch

import reranker


class RerankerTests(unittest.TestCase):
    def test_disabled_returns_none(self):
        with patch.object(reranker.config, "RERANKER_ENABLED", False):
            self.assertIsNone(reranker.rerank_scores("fuel", ["petrol prices"]))
            self.assertEqual(reranker.reranker_signature(), "off")

    def test_scores_keep_positions_and_blank_passages_score_zero(self):
        model = MagicMock()
        model.predict.return_value = [0.9, 1.4]
        with patch.object(reranker.config, "RERANKER_ENABLED", True), \
             patch.object(reranker, "_load_model", return_value=model):
            scores = reranker.rerank_scores("fuel", ["petrol prices", "  ", "football"])
        self.assertEqual(scores, [0.9, 0.0, 1.0])
        pairs = model.predict.call_args.args[0]
        self.assertEqual(pairs, [("fuel", "petrol prices"), ("fuel", "football")])

    def test_unloadable_or_failing_model_returns_none(self):
        with patch.object(reranker.config, "RERANKER_ENABLED", True), \
             patch.object(reranker, "_load_model", return_value=None):
            self.assertIsNone(reranker.rerank_scores("fuel", ["petrol"]))
        model = MagicMock()
        model.predict.side_effect = RuntimeError("boom")
        with patch.object(reranker.config, "RERANKER_ENABLED", True), \
             patch.object(reranker, "_load_model", return_value=model):
            self.assertIsNone(reranker.rerank_scores("fuel", ["petrol"]))


if __name__ == "__main__":
    unittest.main()
