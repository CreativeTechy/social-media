"""Shared embedding helpers for articles and projects."""

from __future__ import annotations

import logging
import math
from functools import lru_cache
from datetime import datetime, timezone

import config
try:
    from sentence_transformers import SentenceTransformer
except Exception:  # pragma: no cover - handled at runtime
    SentenceTransformer = None

logger = logging.getLogger(__name__)


def _clean_text(value) -> str:
    return " ".join(str(value or "").strip().split())


def _coerce_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [part.strip() for part in value.replace("\n", ",").split(",")]
    return [value]


def _dedupe_texts(values):
    cleaned = []
    seen = set()
    for value in values or []:
        text = _clean_text(value)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
    return cleaned


def build_article_embedding_text(article: dict, enrichment: dict | None = None) -> str:
    # Order matters: the model truncates to its max sequence length, so the
    # highest-signal fields come first and provenance (source/author/url, which
    # says little about meaning) comes last.
    enrichment = enrichment or {}
    parts = []
    for value in (
        article.get("title"),
        enrichment.get("summary"),
        article.get("summary"),
        enrichment.get("topic"),
    ):
        text = _clean_text(value)
        if text:
            parts.append(text)

    list_fields = (
        enrichment.get("key_points"),
        article.get("key_points"),
        enrichment.get("topics"),
        article.get("topics"),
        enrichment.get("risks"),
        article.get("risks"),
        enrichment.get("opportunities"),
        article.get("opportunities"),
        enrichment.get("organizations"),
        article.get("organizations"),
        enrichment.get("entities"),
        article.get("entities"),
        article.get("brands"),
        article.get("car_models"),
    )
    for values in list_fields:
        parts.extend(_dedupe_texts(_coerce_list(values)))

    for value in (
        article.get("source"),
        article.get("author"),
        article.get("source_url"),
    ):
        text = _clean_text(value)
        if text:
            parts.append(text)

    return "\n".join(part for part in parts if part)[:12000]


def build_project_embedding_text(project: dict) -> str:
    parts = []
    for value in (
        project.get("name"),
        project.get("description"),
        project.get("location"),
        project.get("location_type"),
        project.get("target_audience"),
    ):
        text = _clean_text(value)
        if text:
            parts.append(text)

    list_fields = (
        project.get("hashtags"),
        project.get("keywords"),
        project.get("usernames"),
    )
    for values in list_fields:
        parts.extend(_dedupe_texts(_coerce_list(values)))

    return "\n".join(part for part in parts if part)[:8000]


def build_competitor_embedding_text(competitor: dict) -> str:
    parts = []
    for value in (
        competitor.get("name"),
        competitor.get("description"),
        competitor.get("website"),
        competitor.get("domain"),
    ):
        text = _clean_text(value)
        if text:
            parts.append(text)

    parts.extend(_dedupe_texts(_coerce_list(competitor.get("aliases"))))

    return "\n".join(part for part in parts if part)[:4000]


def _normalize_vector(vector):
    if not isinstance(vector, list):
        return []
    cleaned = []
    for value in vector:
        try:
            cleaned.append(float(value))
        except Exception:
            logger.debug("_normalize_vector(): ignored error, using fallback", exc_info=True)
            continue
    return cleaned


@lru_cache(maxsize=1)
def _load_model():
    if SentenceTransformer is None:
        logger.error(
            "sentence-transformers is not installed; embeddings are disabled. "
            "Install backend/requirements.txt in the runtime image."
        )
        return None
    try:
        model = SentenceTransformer(
            config.EMBEDDING_MODEL,
            device=config.EMBEDDING_DEVICE or "cpu",
        )
        # Only ever lower the limit: raising it past the model's own position
        # budget (512 for e5-small, 128 default for mpnet) makes encode() raise
        # on any longer input.
        model_limit = getattr(model, "max_seq_length", None)
        configured = config.EMBEDDING_MAX_SEQ_LENGTH
        if configured > 0:
            model.max_seq_length = min(configured, model_limit) if model_limit else configured
        return model
    except Exception:
        logger.exception(
            "Failed to load embedding model '%s' on device '%s'",
            config.EMBEDDING_MODEL,
            config.EMBEDDING_DEVICE or "cpu",
        )
        return None


def get_embedding(text: str, *, role: str = "passage") -> dict:
    text = _clean_text(text)
    if not text:
        return {}

    try:
        model = _load_model()
        if model is None:
            logger.error(
                "Skipping embedding generation because no embedding model could be loaded "
                "(model=%s, device=%s).",
                config.EMBEDDING_MODEL,
                config.EMBEDDING_DEVICE or "cpu",
            )
            return {}
        prepared_text = text
        model_name = (config.EMBEDDING_MODEL or "").lower()
        if "e5" in model_name and not prepared_text.lower().startswith(("query:", "passage:")):
            prefix = "query" if role == "query" else "passage"
            prepared_text = f"{prefix}: {prepared_text}"
        embedding = model.encode(
            prepared_text,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        ).tolist()
        embedding = _normalize_vector(embedding)
        if not embedding:
            logger.error(
                "Embedding model '%s' returned an empty vector for role '%s'.",
                config.EMBEDDING_MODEL,
                role,
            )
            return {}
        return {
            "embedding_json": embedding,
            "embedding_model": config.EMBEDDING_MODEL,
            "embedding_source": f"sentence-transformers:{role}",
            "embedded_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception:
        logger.exception(
            "Embedding generation failed for model '%s' and role '%s'",
            config.EMBEDDING_MODEL,
            role,
        )
        return {}


def get_embeddings(texts: list[str], *, role: str = "passage") -> list[dict]:
    """Embed many texts in one model call while preserving input positions."""
    cleaned = [_clean_text(text) for text in texts]
    results = [{} for _ in cleaned]
    positions = [index for index, text in enumerate(cleaned) if text]
    if not positions:
        return results
    try:
        model = _load_model()
        if model is None:
            return results
        prepared = [cleaned[index] for index in positions]
        model_name = (config.EMBEDDING_MODEL or "").lower()
        if "e5" in model_name:
            prefix = "query" if role == "query" else "passage"
            prepared = [text if text.lower().startswith(("query:", "passage:")) else f"{prefix}: {text}" for text in prepared]
        vectors = model.encode(
            prepared,
            batch_size=min(32, len(prepared)),
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        embedded_at = datetime.now(timezone.utc).isoformat()
        for position, vector in zip(positions, vectors):
            normalized = _normalize_vector(vector.tolist() if hasattr(vector, "tolist") else vector)
            if normalized:
                results[position] = {
                    "embedding_json": normalized,
                    "embedding_model": config.EMBEDDING_MODEL,
                    "embedding_source": f"sentence-transformers:{role}",
                    "embedded_at": embedded_at,
                }
    except Exception:
        logger.exception("Batch embedding generation failed for model '%s' and role '%s'", config.EMBEDDING_MODEL, role)
    return results


def cosine_similarity(a, b) -> float:
    vector_a = _normalize_vector(a)
    vector_b = _normalize_vector(b)
    if not vector_a or not vector_b or len(vector_a) != len(vector_b):
        return 0.0

    dot_product = sum(x * y for x, y in zip(vector_a, vector_b))
    magnitude_a = math.sqrt(sum(x * x for x in vector_a))
    magnitude_b = math.sqrt(sum(y * y for y in vector_b))
    if not magnitude_a or not magnitude_b:
        return 0.0

    score = dot_product / (magnitude_a * magnitude_b)
    if score != score:
        return 0.0
    return max(-1.0, min(1.0, score))
