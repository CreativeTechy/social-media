"""Collection-time relevance screening (integration phase 04).

The two forks screened relevance at different moments:

* data-analysis (`services/articles/relevance_screening.py`) screens a
  project's articles at the start of every *analysis* run, caches the decision
  on the (article, project) link, lets a manual override win either way, and
  only ever leaves an excluded article out of analysis - it never removes it.
* strata-scraper screened every article a *crawl* produced, cached per
  (project, url) and, in `enforce` mode, unlinked the article from the
  project - deleting it outright when no other project held it.

Reconciled here: there is one scorer and one decision cache, data-analysis's
(embedding -> optional reranker -> LLM for the borderline band, fail-open as
`needs_review`), called with `record_run=False` so the collection run keeps
its own audit in `collection_run_screenings`. A decision made at collection is
therefore the cached decision the next analysis run reads, and a manual
override set on either side wins on both.

What collection screening may *act* on is narrower than what it scores:

* only articles this run observed for this project, still linked to it;
* only **eligible web material**: an article first seen through collection.
  Anything that first arrived as an upload or import (or predates provenance
  tracking), has a document candidate in this project, or is cited by this
  project's evidence is `protected` - scored and recorded, never unlinked;
* a human decision (`manual_relevance_override`) is never overridden;
* `enforce` only ever unlinks the article from *this* project, through the
  same restorable path as "Remove from project" (`removed_article_projects`);
  the article row, its analysis and its links to every other project stay.
  Re-collection does not re-link it (ingest skips removed links).

Modes (`COLLECTION_RELEVANCE_SCREENING_MODE`): `off`, `observe` (default:
record decisions, act on nothing), `enforce`.
"""

from __future__ import annotations

import logging
from typing import Callable

import config
import db

logger = logging.getLogger(__name__)

# `enforce` (unlink from the project) is retired in the unified run: collection
# only scores and records; what is not relevant is skipped by analysis's own
# gate (ARTICLE_RELEVANCE_SCREENING_MODE=enforce) and stays stored.
MODES = ("off", "observe")
_DECISION_LABELS = {"accepted": "relevant", "excluded": "not_relevant", "needs_review": "needs_review"}


def mode() -> str:
    value = str(getattr(config, "COLLECTION_RELEVANCE_SCREENING_MODE", "observe") or "observe").strip().lower()
    return value if value in MODES else "observe"  # a legacy "enforce" reads as observe


def _table_exists(name: str) -> bool:
    row = db.fetch_one("select to_regclass(%s) as t", (f"public.{name}",))
    return bool(row and row.get("t"))


def run_candidates(run_id: str, project_id: int) -> list[dict]:
    """Articles this run observed for this project that are still linked."""
    return db.fetch_all(
        """
        select distinct a.id, a.url, a.title, a.source_url, ap.manual_relevance_override,
               ao.first_seen_kind
        from collection_observations o
        join articles a on a.id = o.article_id
        join article_projects ap on ap.article_id = a.id and ap.project_id = o.project_id
        left join article_origins ao on ao.article_id = a.id
        where o.collection_run_id = %s and o.project_id = %s
        order by a.id
        """,
        (str(run_id), int(project_id)),
    ) or []


def protected_reasons(project_id: int, rows: list[dict]) -> dict[int, str]:
    """article id -> why collection screening must not act on it here."""
    reasons: dict[int, str] = {}
    ids = [int(row["id"]) for row in rows]
    for row in rows:
        article_id = int(row["id"])
        if str(row.get("manual_relevance_override") or "").strip():
            reasons[article_id] = "human_decision"
        elif str(row.get("source_url") or "").startswith("document://"):
            reasons[article_id] = "uploaded_document"
        elif (row.get("first_seen_kind") or "legacy") != "collection":
            reasons[article_id] = f"first_seen_{row.get('first_seen_kind') or 'legacy'}"
    if not ids:
        return reasons
    for found in db.fetch_all(
        "select distinct article_id from project_document_articles "
        "where project_id = %s and article_id = any(%s)",
        (int(project_id), ids),
    ) or []:
        reasons.setdefault(int(found["article_id"]), "document_candidate")
    if _table_exists("evidence_items") and _table_exists("evidence_claims"):
        for found in db.fetch_all(
            "select distinct ei.article_id from evidence_items ei join evidence_claims ec on ec.id = ei.claim_id "
            "where ec.project_id = %s and ei.article_id = any(%s)",
            (int(project_id), ids),
        ) or []:
            reasons.setdefault(int(found["article_id"]), "project_evidence")
    return reasons


def _unlink(project_id: int, article_id: int) -> tuple[bool, str | None]:
    from services.articles.store import ArticleRemovalConflict, remove_article_from_project

    try:
        result = remove_article_from_project(project_id, article_id, actor="collection-screening")
    except ArticleRemovalConflict:
        return False, "analysis_run_active"
    if result is None:
        return False, "unlink_failed"
    return True, None


def screen_collection_run(run: dict, *, should_cancel: Callable[[], bool] | None = None,
                          screening_mode: str | None = None) -> dict:
    """Screen what this run observed; record every decision; in `enforce`
    mode unlink unprotected `not_relevant` articles from this project only."""
    from services.articles.relevance_screening import ScreeningCancelled, screen_project_articles

    current_mode = screening_mode or mode()
    summary = {"mode": current_mode, "screened": 0, "included": 0, "excluded": 0,
               "needs_review": 0, "unlinked": 0, "protected": 0, "status": "skipped"}
    project_id = run.get("project_id")
    if current_mode == "off" or project_id is None:
        return summary
    rows = run_candidates(run["id"], int(project_id))
    if not rows:
        summary["status"] = "empty"
        return summary
    protected = protected_reasons(int(project_id), rows)
    try:
        scored = screen_project_articles(
            int(project_id), run["id"], mode="observe", article_ids=[int(r["id"]) for r in rows],
            should_cancel=should_cancel, record_run=False,
        )
    except ScreeningCancelled:
        summary["status"] = "cancelled"
        return summary
    except Exception:
        logger.warning("Collection screening failed for run %s; nothing acted on", run["id"], exc_info=True)
        summary["status"] = "failed"
        return summary

    by_id = {int(row["id"]): row for row in rows}
    audit = []
    for item in scored.get("results") or []:
        article_id = int(item["article_id"])
        row = by_id.get(article_id, {})
        decision = _DECISION_LABELS.get(item.get("decision"), "needs_review")
        action, explanation = "kept", item.get("explanation")
        if decision == "not_relevant":
            if article_id in protected:
                action = "protected"
                explanation = f"{explanation} Kept: {protected[article_id]}."
            elif current_mode == "enforce":
                done, why = _unlink(int(project_id), article_id)
                if done:
                    action = "unlinked"
                else:
                    explanation = f"{explanation} Not unlinked: {why}."
        summary["screened"] += 1
        summary["included" if decision != "not_relevant" else "excluded"] += 1
        if decision == "needs_review":
            summary["needs_review"] += 1
        if action == "unlinked":
            summary["unlinked"] += 1
        if action == "protected":
            summary["protected"] += 1
        audit.append((
            run["id"], int(project_id), article_id, row.get("url") or "", row.get("title"),
            decision, decision != "not_relevant", action, item.get("similarity_score"),
            item.get("source") or "unknown", explanation,
        ))
    with db.transaction() as cur:
        cur.executemany(
            """
            insert into collection_run_screenings
                (run_id, project_id, article_id, url, title, decision, included, action,
                 similarity_score, decision_source, explanation)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            audit,
        )
        cur.execute(
            """
            update collection_runs set articles_screened = %s, articles_included = %s,
                articles_excluded = %s, articles_needs_review = %s
            where id = %s
            """,
            (summary["screened"], summary["included"], summary["excluded"], summary["needs_review"], run["id"]),
        )
    summary["status"] = "success"
    return summary


def list_run_screenings(run_id: str) -> list[dict]:
    return db.fetch_all(
        """
        select id, subject, article_id, url, title, topic, decision, included, action,
               similarity_score, decision_source, explanation, created_at
        from collection_run_screenings where run_id = %s order by id
        """,
        (str(run_id),),
    ) or []
