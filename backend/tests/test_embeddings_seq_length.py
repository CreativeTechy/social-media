import unittest
from unittest.mock import patch

import embeddings


class _StubModel:
    def __init__(self, limit):
        self.max_seq_length = limit


class EmbeddingMaxSeqLengthTests(unittest.TestCase):
    def _load(self, model_limit, configured):
        embeddings._load_model.cache_clear()
        try:
            with patch.object(embeddings, "SentenceTransformer", lambda *a, **k: _StubModel(model_limit)), \
                    patch.object(embeddings.config, "EMBEDDING_MAX_SEQ_LENGTH", configured):
                return embeddings._load_model().max_seq_length
        finally:
            embeddings._load_model.cache_clear()

    def test_never_raised_above_the_models_own_limit(self):
        self.assertEqual(self._load(512, 1024), 512)

    def test_lowers_limit_when_configured_below_model_limit(self):
        self.assertEqual(self._load(8192, 1024), 1024)

    def test_zero_keeps_model_limit(self):
        self.assertEqual(self._load(512, 0), 512)


if __name__ == "__main__":
    unittest.main()
