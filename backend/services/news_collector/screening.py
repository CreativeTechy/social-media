"""Relevance screening of News Collector search candidates, before triage.

Ported from strata-scraper's `screen_news_collector_candidates`
(services/articles/relevance_screening.py there). Each topic's candidates are
scored against the topic they were searched for - its label, description and
seed queries - with the same local embedding model and optional local
reranker analysis-time screening uses (backend/embeddings.py,
backend/reranker.py; services/articles/relevance_screening.py's text hashing).
Nothing in analysis-time screening is changed or called with different
arguments: this module only borrows its helpers.

Never an LLM call of its own - that would defeat the point - so a borderline
candidate (and every candidate when no embedding model is available) simply
goes on to triage, which is itself the LLM's judgement. In `enforce` mode a
clearly unrelated candidate is dropped before triage; in `observe` (the
default) every decision is recorded and nothing is dropped.

Every decision is written to `collection_run_screenings` with subject
`briefing_candidate` (decision relevant / not_relevant / needs_review, action
kept / dropped), so the run keeps an audit of what it discarded.
"""

from __future__ import annotations

import logging

import config
import db
from embeddings import cosine_similarity, get_embeddings
from reranker import rerank_scores, reranker_enabled
from services.articles.relevance_screening import _hash_text

logger = logging.getLogger(__name__)

SUBJECT = "briefing_candidate"
MODES = ("off", "observe", "enforce")

# strata-scraper's decision words -> collection_run_screenings' vocabulary.
_DECISION = {"accepted": "relevant", "excluded": "not_relevant", "needs_review": "needs_review"}


def screening_mode() -> str:
    """NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE, else the article mode."""
    mode = config.NEWS_COLLECTOR_RELEVANCE_SCREENING_MODE or config.ARTICLE_RELEVANCE_SCREENING_MODE
    return mode if mode in MODES else "observe"


def _clean(value) -> str:
    return " ".join(str(value or "").split())


def _join_unique(values) -> str:
    seen, parts = set(), []
    for value in values:
        text = _clean(value)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            parts.append(text)
    return "\n".join(parts)


def topic_scope_text(topic) -> str:
    """A topic's scope: its label, description and seed queries."""
    parts = [getattr(topic, "label", ""), getattr(topic, "description", "")]
    for terms in (getattr(topic, "queries", None) or {}).values():
        parts.extend(terms or [])
    return _join_unique(parts)[:4000]


def _vector(embedded: dict | None) -> list[float]:
    return (embedded or {}).get("embedding_json") or []


def _band(similarity: float) -> str | None:
    if similarity >= config.NEWS_COLLECTOR_RELEVANCE_ACCEPT_THRESHOLD:
        return "accepted"
    if similarity <= config.NEWS_COLLECTOR_RELEVANCE_EXCLUDE_THRESHOLD:
        return "excluded"
    return None


def _record(run_id: str | None, project_id: int, results: list[dict]) -> None:
    if not run_id or not results:
        return
    try:
        with db.transaction() as cur:
            cur.executemany(
                """
                insert into collection_run_screenings
                    (run_id, project_id, subject, url, title, topic, decision, included, action,
                     similarity_score, decision_source, explanation)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (str(run_id), int(project_id), SUBJECT, item["url"], (item.get("title") or "")[:500] or None,
                     item.get("topic"), _DECISION[item["decision"]], item["included"], item["action"],
                     item.get("similarity_score"), item["source"], item.get("explanation"))
                    for item in results
                ],
            )
    except Exception:
        # The audit is a record, not the decision: losing it must not undo
        # or fail the screening that already happened.
        logger.warning("news collector: could not record screening audit rows for run %s", run_id, exc_info=True)


def clear_run_screenings(run_id: str) -> None:
    """Forget a run's candidate decisions (a re-executed briefing screens anew)."""
    db.execute(
        "delete from collection_run_screenings where run_id = %s and subject = %s",
        (str(run_id), SUBJECT),
    )


def screen_news_collector_candidates(
    project_id: int,
    topic,
    candidates: list,
    *,
    run_id: str | None = None,
    mode: str | None = None,
) -> tuple[list, dict]:
    """Screen one topic's search results before its triage call.

    Returns (candidates to send to triage, summary). Summary keys: mode,
    screened, excluded, dropped, decisions ({candidate id: decision}).
    Fails open: with no embedding model every candidate goes through
    unscreened (and nothing is recorded for it).
    """
    mode = mode if mode in MODES else screening_mode()
    summary = {"mode": mode, "screened": 0, "excluded": 0, "dropped": 0, "decisions": {}}
    if mode == "off" or not candidates:
        return list(candidates), summary
    scope_text = topic_scope_text(topic)
    embedded = get_embeddings([scope_text], role="query") if scope_text else [{}]
    scope_vector = _vector(embedded[0] if embedded else None)
    texts = [_clean(f"{candidate.title}\n{candidate.snippet or ''}")[:2000] for candidate in candidates]
    vectors = [_vector(item) for item in get_embeddings(texts, role="passage")] if scope_vector else []
    if not scope_vector or not any(vectors):
        logger.info("news collector screening: no embedding for topic %s; sending every candidate on", topic.key)
        return list(candidates), summary

    scope_digest = _hash_text(scope_text)
    results, borderline = [], []
    for candidate, text, vector in zip(candidates, texts, vectors):
        common = {"url": candidate.url, "title": candidate.title, "topic": topic.key,
                  "scope_hash": scope_digest, "_candidate": candidate}
        if not vector:
            results.append({**common, "decision": "needs_review", "similarity_score": None,
                            "source": "fallback", "explanation": "Embedding unavailable; sent to triage."})
            continue
        similarity = cosine_similarity(scope_vector, vector)
        band = _band(similarity)
        if band is None:
            borderline.append((common, similarity, text))
            continue
        word = "above the acceptance" if band == "accepted" else "below the exclusion"
        results.append({**common, "decision": band, "similarity_score": round(similarity, 4), "source": "embedding",
                        "explanation": f"Embedding similarity {similarity:.2f} to the topic is {word} threshold."})

    scores = None
    if borderline and reranker_enabled():
        scores = rerank_scores(scope_text, [text[:2000] for _c, _s, text in borderline])
    for index, (common, similarity, _text) in enumerate(borderline):
        score = scores[index] if scores else None
        decision = None
        if score is not None:
            if score >= config.ARTICLE_RELEVANCE_RERANK_ACCEPT_THRESHOLD:
                decision = "accepted"
            elif score <= config.ARTICLE_RELEVANCE_RERANK_EXCLUDE_THRESHOLD:
                decision = "excluded"
        if decision is not None:
            results.append({**common, "decision": decision, "similarity_score": round(similarity, 4),
                            "source": "reranker", "explanation": f"Reranker score {score:.2f} decided it."})
        else:
            results.append({**common, "decision": "needs_review", "similarity_score": round(similarity, 4),
                            "source": "embedding",
                            "explanation": f"Borderline similarity {similarity:.2f}; left to the triage step."})

    kept = []
    for item in results:
        item["included"] = not (mode == "enforce" and item["decision"] == "excluded")
        item["action"] = "kept" if item["included"] else "dropped"
        if item["included"]:
            kept.append(item["_candidate"])
        summary["decisions"][item["_candidate"].id] = (_DECISION[item["decision"]], item["included"])
    _record(run_id, int(project_id), [{k: v for k, v in item.items() if k != "_candidate"} for item in results])
    # Keep triage's input in the order retrieval ranked it.
    order = {id(candidate): index for index, candidate in enumerate(candidates)}
    kept.sort(key=lambda candidate: order[id(candidate)])
    summary.update(
        screened=len(results),
        excluded=sum(1 for item in results if item["decision"] == "excluded"),
        dropped=sum(1 for item in results if not item["included"]),
    )
    return kept, summary
