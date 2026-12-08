"""Unified orchestration for the modular analysis pipeline.

Runs, per article: article_prep -> structured_extraction -> sentiment ->
classification (category + writer_tone + article_tone) -> language ->
entity_extraction (optional) -> embeddings. Results are folded into the
article dict shape services/articles/analysis_defaults.py's
DEFAULT_ENRICHMENT defines, plus the additional per-stage metadata
(scores/confidences/model ids/processing status) the persistence layer
needs - so store.py can write it straight into the columns added for the
analysis pipeline without any further translation.

Each stage already applies its own low-confidence/unavailable fallback
(not-assessed sentiment, general_article/neutral tone, [] feedback lists).
analyze_article() ALWAYS returns a dict, never None: if structured
extraction itself fails outright (no valid JSON even after the correction
retry), there is no trustworthy summary/feedback to report, so the result
carries neutral/empty content fields but analysis_status="failed" and
analysis_error set to why - the caller (reanalyze.py) stores that as a real,
queryable failure state instead of silently guessing at content. A bare
exception escaping every stage's own handling is the only case this
doesn't catch; reanalyze.reanalyze_article() still guards for that.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import config
from analysis import article_prep, classification, demographics_detection, entity_extraction, language, news_sentiment, region_detection, structured_extraction
from analysis.aggregation import compute_overall_tone
from embeddings import build_article_embedding_text, get_embedding

logger = logging.getLogger(__name__)

PIPELINE_VERSION = "analysis-pipeline/1"

_EMPTY_EMBEDDING_FIELDS = {
    "embedding_json": [],
    "embedding_model": "",
    "embedding_source": "",
    "embedded_at": "",
}

# Used to fill `extracted` when structured extraction fails outright, so the
# rest of analyze_article() (which reads from `extracted`) doesn't need a
# separate code path for the failure case.
_NEUTRAL_EXTRACTED = {
    "topic": "",
    "summary": "",
    "relevance_score": 0,
    "people_opinions": [],
    "frequent_ideas": [],
    **{field: [] for field in structured_extraction.LIST_FIELDS},
}

# Sentiment when no LLM gave a valid label: the neutral placeholder, marked
# not assessed (sentiment_status "skipped_model_unavailable"), so every
# sentiment count leaves it out (intelligence.is_sentiment_assessed()).
_NOT_ASSESSED = {
    "label": "neutral", "score": 0.0, "low_confidence": True, "raw_label": None,
    "outcome": "skipped_model_unavailable",
}


def describe_models() -> str:
    """Compact "stage=model;stage=model" label stored in analysis_model,
    since the schema has one text column for what used to be one model.
    Per-stage model identifiers are also stored in their own columns
    (sentiment_model/classification_model/extraction_model/embedding_model)
    for querying - this stays for backward compatibility with rows/readers
    written before those columns existed."""
    return (
        # Sentiment is decided by the LLM (the dedicated call, else the
        # extraction field) - there is no dedicated sentiment model.
        f"sentiment={_describe_extraction_model()}"
        f";classification={config.CLASSIFICATION_MODEL or 'unavailable'}"
        f";extraction={_describe_extraction_model()}"
        f";embedding={config.EMBEDDING_MODEL or 'unavailable'}"
    )


def _describe_extraction_model() -> str:
    """Structured extraction now runs through the configured LLM provider
    (see config.LLM_PROVIDER/llm_client.py) rather than a dedicated local
    model, so its identifier is "<provider>:<model>", not a bare model name."""
    if not config.LLM_CHAT_MODEL:
        return "unavailable"
    return f"{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}"


def _llm_model_id() -> str:
    """Model-id stamp for a stage whose value came from the LLM fallback
    path ('ran_via_llm'), not the dedicated HF/local classifier - lets
    anyone querying by model tell an HF-labeled row from an LLM-labeled one."""
    return f"llm:{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}"


def _stage_outcome(result: dict, configured_model: str | None) -> str:
    """Translate a classifier result into the persisted stage contract.

    A zero-score fallback with no raw label is the existing signal emitted
    when a model is unavailable or produced no result.  Low-confidence model
    output still counts as ``ran`` because it did produce a score/label and
    the UI may truthfully show that confidence.
    """
    explicit = result.get("outcome")
    if explicit in {"ran", "ran_via_llm", "skipped_model_unavailable", "failed"}:
        return explicit
    if not (configured_model or "").strip():
        return "skipped_model_unavailable"
    if result.get("raw_label") is None and result.get("low_confidence") and not float(result.get("score") or 0):
        return "skipped_model_unavailable"
    return "ran"


def _combined_stage_outcome(results: tuple[dict, ...], configured_model: str | None) -> str:
    outcomes = {_stage_outcome(result, configured_model) for result in results}
    if "failed" in outcomes:
        return "failed"
    if "ran" in outcomes:
        return "ran"
    if "ran_via_llm" in outcomes:
        return "ran_via_llm"
    return "skipped_model_unavailable"


def _apply_llm_fallback(stage_result: dict, llm_value, configured_model: str | None) -> dict:
    """If the dedicated HF/local classifier for this stage didn't actually
    run (no model configured, or it fell back to its own default/neutral
    label) and the same structured-extraction call gave a valid label for
    this stage, use the LLM's label instead of the neutral/default fallback.

    score is deliberately 0.0, not a fabricated confidence - an LLM's
    categorical answer in JSON mode has no calibrated probability.
    low_confidence stays False: this is a real answer, not a fallback
    default: 'outcome' is what tells the reader there's no numeric
    confidence here, not low_confidence.
    """
    if _stage_outcome(stage_result, configured_model) == "ran" or llm_value is None:
        return stage_result
    return {
        "label": llm_value,
        "score": 0.0,
        "low_confidence": False,
        "raw_label": llm_value,
        "outcome": "ran_via_llm",
    }


def _pov_reading(dedicated: dict | None, point_of_view: dict | None) -> dict | None:
    pov = (dedicated or {}).get("pov")
    if not (pov and point_of_view):
        return None
    return {
        "label": pov["label"], "reason": pov.get("reason", ""),
        "pov_name": point_of_view["name"], "pov_key": point_of_view["key"],
    }


def _llm_answer(llm_value) -> dict:
    """A stage result for a label the structured-extraction call itself gave,
    shaped like _apply_llm_fallback's (score 0.0: no calibrated confidence)."""
    return {"label": llm_value, "score": 0.0, "low_confidence": False, "raw_label": llm_value, "outcome": "ran_via_llm"}


def analyze_article(article: dict, *, project_context: str = "", point_of_view: dict | None = None) -> dict:
    """`point_of_view` (services/projects/sentiment_pov.for_analysis()): the
    article's project's sentiment point of view, if it has one - the
    dedicated sentiment call then also judges the article from it
    (insight_json.pov_sentiment)."""
    title = article.get("title", "")
    started_at = datetime.now(timezone.utc).isoformat()

    prepared = article_prep.prepare_article(article)
    model_title = prepared["title"] or title
    model_text = prepared["text"]

    extraction = structured_extraction.extract_structured_data(
        model_title, model_text, project_context=project_context
    )
    if extraction.failed:
        logger.warning("Structured extraction failed for '%s...': %s", title[:50], extraction.reason)
        analysis_status = "failed"
        analysis_error = extraction.reason
        extracted = dict(_NEUTRAL_EXTRACTED)
    else:
        analysis_status = "success"
        analysis_error = None
        extracted = extraction.data

    # Sentiment is the polarity of what is reported (an airstrike is negative
    # however calmly it is written), and only an LLM decides it: the
    # dedicated sentiment call (analysis/news_sentiment.py - reason first,
    # nothing else to fill in), else the extraction call's own sentiment
    # field. When neither gave a valid label the article's sentiment is not
    # assessed (_NOT_ASSESSED) - left out of every sentiment count rather than
    # guessed. There is no classifier fallback any more: the tweet-trained one
    # this replaced read only the writing's tone and scored most news neutral.
    # Category comes from the extraction LLM first, which picks from the news
    # types the zero-shot labels can't separate well; that classifier runs -
    # and, on the hf_api provider, sends text off the machine - only when the
    # LLM gave no valid label. A failed extraction skips the dedicated call:
    # the article is stored as failed either way.
    dedicated = None if extraction.failed else news_sentiment.classify(
        model_title, model_text, summary=extracted.get("summary", ""), point_of_view=point_of_view,
    )
    if dedicated is not None:
        sentiment_result = _llm_answer(dedicated["label"])
        sentiment_reason = dedicated["reason"]
    elif extracted.get("sentiment"):
        sentiment_result = _llm_answer(extracted["sentiment"])
        sentiment_reason = extracted.get("sentiment_reason", "")
    else:
        sentiment_result = dict(_NOT_ASSESSED)
        sentiment_reason = ""
    if extracted.get("category"):
        category_result = _llm_answer(extracted["category"])
    else:
        category_result = classification.classify_category(model_text)
    writer_tone_result = classification.classify_writer_tone(model_text)
    article_tone_result = classification.classify_article_tone(model_text)
    language_result = language.detect_language(model_text)

    # The same call's writer_tone/article_tone are only a fallback: used when
    # the dedicated HF/local stage above didn't actually run, so for the tones
    # 'ran' always means the dedicated model produced the value.
    writer_tone_result = _apply_llm_fallback(
        writer_tone_result, extracted.get("writer_tone"), config.CLASSIFICATION_MODEL
    )
    article_tone_result = _apply_llm_fallback(
        article_tone_result, extracted.get("article_tone"), config.CLASSIFICATION_MODEL
    )

    for stage_name, stage_result in (
        ("sentiment", sentiment_result),
        ("category", category_result),
        ("writer_tone", writer_tone_result),
        ("article_tone", article_tone_result),
        ("language", language_result),
    ):
        if stage_result.get("low_confidence"):
            logger.info(
                "Low-confidence %s for '%s...': label=%r (raw=%r, score=%.3f)",
                stage_name, title[:50], stage_result.get("label"),
                stage_result.get("raw_label"), stage_result.get("score", 0.0),
            )

    organizations = extracted.get("organizations") or []
    entities = extracted.get("entities") or []
    entities_override = entity_extraction.extract_entities(model_text)
    if entities_override is not None:
        organizations = entities_override.get("organizations") or organizations
        entities = entities_override.get("entities") or entities

    writer_tone = writer_tone_result["label"]
    article_tone = article_tone_result["label"]
    overall_tone = compute_overall_tone(article_tone, writer_tone)
    dominant_demographics = demographics_detection.detect_demographics(
        title=model_title, text=model_text, people_opinions=extracted.get("people_opinions"),
    )
    region_result = region_detection.detect_region(
        title=model_title,
        text=model_text,
        people_opinions=extracted.get("people_opinions"),
        entities=entities,
        organizations=organizations,
    )
    if region_result.get("region_low_confidence"):
        logger.info(
            "Low-confidence region for '%s...': region=%r (confidence=%.3f)",
            title[:50], region_result.get("region"), region_result.get("region_confidence", 0.0),
        )

    # A market/price report (an exchange rate, a fuel price list, an index
    # level...) is kept out of the sentiment aggregates - see
    # services/intelligence/intelligence.py's sentiment_bucket(). The
    # dedicated call decides; without its answer, the figures do.
    market_report = dedicated.get("market_report") if dedicated is not None else None
    if market_report is None:
        market_report = False if extraction.failed else news_sentiment.market_report_from_figures(extracted)

    insight_json = {
        "topic": extracted.get("topic", ""),
        "article_category": category_result["label"],
        "overall_sentiment": sentiment_result["label"],
        # Why the LLM chose that sentiment ("" when the classifier decided).
        "sentiment_reason": sentiment_reason if sentiment_result.get("outcome") == "ran_via_llm" else "",
        "market_report": bool(market_report),
        # The point-of-view reading (services/projects/sentiment_pov.py):
        # {label, reason, pov_name, pov_key}, or None when the project has no
        # point of view or the dedicated call gave no valid one. pov_key ties
        # it to the point of view it was judged from - a reading counts only
        # while that is still the project's (intelligence.pov_sentiment_bucket()).
        "pov_sentiment": _pov_reading(dedicated, point_of_view),
        "writer_tone": writer_tone,
        "article_tone": article_tone,
        "overall_tone": overall_tone,
        "region": region_result["region"],
        "region_confidence": region_result["region_confidence"],
        "gender": dominant_demographics["gender"],
        "age_range": dominant_demographics["age_range"],
        "summary": extracted.get("summary", ""),
        "positive_feedback": extracted.get("positive_feedback", []),
        "negative_feedback": extracted.get("negative_feedback", []),
        "nice_to_have_features": extracted.get("nice_to_have_features", []),
        "complaints": extracted.get("complaints", []),
        "great_features": extracted.get("great_features", []),
        "comfort_issues": extracted.get("comfort_issues", []),
        "performance_feedback": extracted.get("performance_feedback", []),
        "price_value_feedback": extracted.get("price_value_feedback", []),
        "maintenance_reliability_feedback": extracted.get("maintenance_reliability_feedback", []),
        "technology_feedback": extracted.get("technology_feedback", []),
        "safety_feedback": extracted.get("safety_feedback", []),
        "people_opinions": extracted.get("people_opinions", []),
        "frequent_ideas": extracted.get("frequent_ideas", []),
        "stance": extracted.get("stance"),
        # News fields: the main event, who was involved, what named sources
        # said, and the numbers reported.
        "event": extracted.get("event"),
        "actors": extracted.get("actors", []),
        "claims": extracted.get("claims", []),
        "figures": extracted.get("figures", []),
        # The words the article chose for the event, its victims and its
        # actors (term as written + a neutral equivalent) - compared across
        # source alignments by services/intelligence/wording_comparison.py.
        "wording": extracted.get("wording", []),
        # What the article says is still to come (speeches, sessions, visits,
        # deadlines...) - read by the Sunday Report's calendar.
        "upcoming": extracted.get("upcoming", []),
    }

    result = {
        **insight_json,
        "entities": entities,
        "organizations": organizations,
        "topics": extracted.get("topics", []),
        "key_points": extracted.get("key_points", []),
        "risks": extracted.get("risks", []),
        "opportunities": extracted.get("opportunities", []),
        "car_models": entities,
        "brands": organizations,
        "sentiment": sentiment_result["label"],
        "category": category_result["label"],
        "relevance_score": extracted.get("relevance_score", 0),
        "analysis_model": describe_models(),
        "analysis_prompt_version": PIPELINE_VERSION,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "insight_json": insight_json,
        **_EMPTY_EMBEDDING_FIELDS,
        # --- per-stage metadata for the persistence layer ---
        "sentiment_score": float(sentiment_result.get("score", 0.0)),
        "sentiment_low_confidence": bool(sentiment_result.get("low_confidence")),
        # "ran_via_llm" when an LLM gave the label, else not assessed.
        "sentiment_model": _llm_model_id() if sentiment_result["outcome"] == "ran_via_llm" else None,
        "sentiment_status": sentiment_result["outcome"],
        "category_confidence": float(category_result.get("score", 0.0)),
        "writer_tone_confidence": float(writer_tone_result.get("score", 0.0)),
        "article_tone_confidence": float(article_tone_result.get("score", 0.0)),
        # classification_model covers all three classify_* stages (see this
        # module's docstring) - only stamped "llm:..." when ALL THREE came
        # from the LLM fallback, since the column is documented as a single
        # combined field and a mixed HF/LLM provenance across the three
        # sub-stages can't be represented by one value. A mixed case is still
        # fully recoverable per-stage from category_status/writer_tone_status/
        # article_tone_status below.
        "classification_model": (
            _llm_model_id()
            if all(
                _stage_outcome(r, config.CLASSIFICATION_MODEL) == "ran_via_llm"
                for r in (category_result, writer_tone_result, article_tone_result)
            )
            else (config.CLASSIFICATION_MODEL or None)
        ),
        "classification_status": _combined_stage_outcome(
            (category_result, writer_tone_result, article_tone_result),
            config.CLASSIFICATION_MODEL,
        ),
        # classification_status above is a combined flag across all three
        # independent classify_* calls (see this module's docstring) - it
        # can read "ran" even when one specific sub-stage actually fell
        # back, so each confidence field needs its own outcome to gate on
        # (articles_query._shape_article_analysis reads these per-field).
        "category_status": _stage_outcome(category_result, config.CLASSIFICATION_MODEL),
        "writer_tone_status": _stage_outcome(writer_tone_result, config.CLASSIFICATION_MODEL),
        "article_tone_status": _stage_outcome(article_tone_result, config.CLASSIFICATION_MODEL),
        "extraction_model": f"{config.LLM_PROVIDER}:{config.LLM_CHAT_MODEL}" if config.LLM_CHAT_MODEL else None,
        "analysis_pipeline_version": PIPELINE_VERSION,
        "source_language": language_result.get("language"),
        "source_language_confidence": float(language_result.get("score", 0.0)),
        "analysis_status": analysis_status,
        "analysis_error": analysis_error,
        "analysis_started_at": started_at,
        "analysis_finished_at": datetime.now(timezone.utc).isoformat(),
        "analysis_attempt_count": extraction.attempts,
    }

    embedding_text = build_article_embedding_text(article, result)
    embedding = get_embedding(embedding_text)
    if embedding:
        result.update(embedding)

    return result
