"""Local cross-encoder reranker (BAAI/bge-reranker-v2-m3 by default).

An embedding compares two vectors computed separately; a cross-encoder reads
the query and the passage together, which is slower per pair but much sharper
on "is this actually about that". It is used only as a second pass over a
shortlist the embedding already narrowed: the borderline band of article
relevance screening (services/articles/relevance_screening.py) and each
article's candidate evidence passages (services/evidence/workspace.py).

Scores are the model's sigmoid output in 0..1. Like the embedding model, it
runs in-process through sentence-transformers and fails open: when it is
disabled or can't load, `rerank_scores()` returns None and callers keep their
embedding-only behaviour.
"""

from __future__ import annotations

import logging
from functools import lru_cache

import config
try:
    from sentence_transformers import CrossEncoder
except Exception:  # pragma: no cover - handled at runtime
    CrossEncoder = None

logger = logging.getLogger(__name__)


def reranker_enabled() -> bool:
    return bool(config.RERANKER_ENABLED and config.RERANKER_MODEL)


def reranker_signature() -> str:
    """What a cached decision depends on, for callers' cache keys."""
    return f"{config.RERANKER_MODEL}:{config.RERANKER_MAX_LENGTH}" if reranker_enabled() else "off"


@lru_cache(maxsize=1)
def _load_model():
    if CrossEncoder is None:
        logger.error("sentence-transformers is not installed; the reranker is disabled.")
        return None
    try:
        return CrossEncoder(
            config.RERANKER_MODEL,
            device=config.RERANKER_DEVICE or "cpu",
            max_length=config.RERANKER_MAX_LENGTH,
        )
    except Exception:
        logger.exception(
            "Failed to load reranker model '%s' on device '%s'",
            config.RERANKER_MODEL,
            config.RERANKER_DEVICE or "cpu",
        )
        return None


def _clean_text(value) -> str:
    return " ".join(str(value or "").strip().split())


def rerank_scores(query: str, passages: list[str]) -> list[float] | None:
    """One 0..1 relevance score per passage, in input order, or None when the
    reranker is off/unavailable or the call failed. An empty passage scores 0."""
    if not reranker_enabled():
        return None
    query = _clean_text(query)
    cleaned = [_clean_text(passage) for passage in passages]
    if not query or not cleaned:
        return [] if query else None
    model = _load_model()
    if model is None:
        return None
    positions = [index for index, text in enumerate(cleaned) if text]
    scores = [0.0] * len(cleaned)
    if not positions:
        return scores
    try:
        # num_labels=1 models get a sigmoid by default in CrossEncoder.predict.
        predicted = model.predict(
            [(query, cleaned[index]) for index in positions],
            batch_size=config.RERANKER_BATCH_SIZE,
            show_progress_bar=False,
        )
    except Exception:
        logger.exception("Reranking failed for model '%s'", config.RERANKER_MODEL)
        return None
    for index, value in zip(positions, predicted):
        try:
            scores[index] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            logger.debug("rerank_scores(): non-numeric score, using 0", exc_info=True)
    return scores
