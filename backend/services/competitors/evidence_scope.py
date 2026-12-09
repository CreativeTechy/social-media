"""Which articles a competitor study may use as evidence, and what each
citation says about where it came from.

Two kinds of evidence, one article id each (an article is never copied):

* **document** - an approved `competitor_document_articles` candidate of one
  of the run's documents (A's original pool; `competitor_analysis.
  _candidate_articles`).
* **collection** - an article this study's project collected online
  (`article_origins.first_seen_kind = 'collection'`), still linked to the
  project. Opt-in per run (`include_collected`).

A collected article is *not* eligible when a person has excluded it for this
project (`article_projects.manual_relevance_override = 'exclude'`), when it was
removed from the project (no link any more), when it is really an upload
(`document://` source) or when this study rejected it as a document candidate
(a rejected `competitor_document_articles` row and no approved one). That last
rule keeps a rejected or excluded document mirror excluded even when the same
article also arrives through collection, and re-syncing the project-document
bridge never changes it (the bridge never re-approves a rejected mirror).

`citation_context()` is what every finding citation carries: the article's
origin (how it first arrived), its scope in this study (which documents,
which collection runs) and its review state (document approval, a human
relevance decision, the latest automated screening), plus an origin key so
independent origins are counted the same way certainty and incidents count
them (`services/articles/certainty.origin_components`).
"""

from __future__ import annotations

import db
from services.articles.certainty import origin_components

# Same columns competitor_analysis._candidate_articles selects, so a collected
# row is interchangeable with a document row downstream.
ARTICLE_COLUMNS = """
    a.id, a.url, a.source, a.source_url, a.title, a.summary, a.text,
    a.published_at, a.published_precision, a.created_at,
    a.content_changed_at, a.story_id,
    a.sentiment, a.article_category, a.embedding_json
"""

_COLLECTED_WHERE = """
    ap.project_id = %(project_id)s
    and o.first_seen_kind = 'collection'
    and coalesce(ap.manual_relevance_override, '') <> 'exclude'
    and coalesce(a.source_url, '') not like 'document://%%'
    and not (
        exists (select 1 from competitor_document_articles r
                where r.project_id = %(project_id)s and r.article_id = a.id and r.status = 'rejected')
        and not exists (select 1 from competitor_document_articles k
                        where k.project_id = %(project_id)s and k.article_id = a.id and k.status = 'approved')
    )
"""


def collected_candidates(project_id: int) -> list[dict]:
    """The study's eligible collected articles, newest first."""
    return db.fetch_all(
        f"""
        select {ARTICLE_COLUMNS}
        from articles a
        join article_projects ap on ap.article_id = a.id
        join article_origins o on o.article_id = a.id
        where {_COLLECTED_WHERE}
        order by a.created_at desc
        """,
        {"project_id": int(project_id)},
    )


def collected_count(project_id: int) -> int:
    row = db.fetch_one(
        f"""
        select count(*) as n
        from articles a
        join article_projects ap on ap.article_id = a.id
        join article_origins o on o.article_id = a.id
        where {_COLLECTED_WHERE}
        """,
        {"project_id": int(project_id)},
    )
    return int((row or {}).get("n") or 0)


def eligible_collected_ids(project_id: int, article_ids: list[int]) -> set[int]:
    if not article_ids:
        return set()
    rows = db.fetch_all(
        f"""
        select a.id
        from articles a
        join article_projects ap on ap.article_id = a.id
        join article_origins o on o.article_id = a.id
        where {_COLLECTED_WHERE} and a.id = any(%(ids)s)
        """,
        {"project_id": int(project_id), "ids": [int(i) for i in article_ids]},
    )
    return {int(r["id"]) for r in rows}


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def citation_context(project_id: int, article_ids: list[int]) -> dict[int, dict]:
    """article id -> {origin, scope, review, origin_key} for this study."""
    ids = sorted({int(i) for i in article_ids if i is not None})
    if not ids:
        return {}
    params = {"project_id": int(project_id), "ids": ids}
    articles = db.fetch_all(
        """
        select a.id, a.url, a.source, a.source_url, a.source_provenance, a.author, a.story_id,
               case when coalesce(a.text, '') <> '' then md5(a.text) end as body_hash,
               o.first_seen_kind, o.first_seen_at, o.first_seen_collection_run_id, o.first_seen_source_url,
               ap.article_id is not null as linked,
               ap.manual_relevance_override, ap.manual_relevance_reviewer_name, ap.manual_relevance_updated_at,
               ap.relevance_decision
        from articles a
        left join article_origins o on o.article_id = a.id
        left join article_projects ap on ap.article_id = a.id and ap.project_id = %(project_id)s
        where a.id = any(%(ids)s)
        """,
        params,
    )
    documents = db.fetch_all(
        """
        select cda.article_id, cda.id as candidate_id, cda.status, cda.document_id,
               d.original_filename, d.source_project_document_id is not null as mirrored
        from competitor_document_articles cda
        join competitor_documents d on d.id = cda.document_id
        where cda.project_id = %(project_id)s and cda.article_id = any(%(ids)s)
        order by cda.id
        """,
        params,
    )
    observations = db.fetch_all(
        """
        select article_id, array_agg(distinct collection_run_id) filter (where collection_run_id is not null) as run_ids,
               min(observed_at) as first_observed_at, max(observed_at) as last_observed_at
        from collection_observations
        where project_id = %(project_id)s and article_id = any(%(ids)s)
        group by article_id
        """,
        params,
    )
    screenings = db.fetch_all(
        """
        select distinct on (article_id) article_id, decision, action, run_id
        from collection_run_screenings
        where project_id = %(project_id)s and article_id = any(%(ids)s)
        order by article_id, id desc
        """,
        params,
    )
    docs_by: dict[int, list[dict]] = {}
    for row in documents:
        docs_by.setdefault(int(row["article_id"]), []).append({
            "document_id": int(row["document_id"]),
            "candidate_id": int(row["candidate_id"]),
            "filename": row["original_filename"],
            "status": row["status"],
            "mirrored": bool(row["mirrored"]),
        })
    obs_by = {int(r["article_id"]): r for r in observations}
    screen_by = {int(r["article_id"]): r for r in screenings}
    origins = origin_components(articles)
    eligible = eligible_collected_ids(project_id, ids)

    out: dict[int, dict] = {}
    for row in articles:
        aid = int(row["id"])
        docs = docs_by.get(aid, [])
        obs = obs_by.get(aid)
        screening = screen_by.get(aid)
        approved_docs = [d for d in docs if d["status"] == "approved"]
        scopes = []
        if approved_docs:
            scopes.append("document")
        if aid in eligible:
            scopes.append("collection")
        out[aid] = {
            "origin": {
                "kind": row.get("first_seen_kind"),
                "first_seen_at": _iso(row.get("first_seen_at")),
                "collection_run_id": row.get("first_seen_collection_run_id"),
                "source_url": row.get("first_seen_source_url"),
            },
            "scope": {
                "kinds": scopes,
                "documents": docs,
                "collection_run_ids": sorted(obs["run_ids"] or []) if obs else [],
            },
            "review": {
                "linked_to_project": bool(row.get("linked")),
                "document_status": (
                    "approved" if approved_docs else (docs[0]["status"] if docs else None)
                ),
                "relevance_override": row.get("manual_relevance_override"),
                "relevance_reviewer": row.get("manual_relevance_reviewer_name"),
                "relevance_reviewed_at": _iso(row.get("manual_relevance_updated_at")),
                "relevance_decision": row.get("relevance_decision"),
                "screening": (
                    {"decision": screening["decision"], "action": screening["action"],
                     "collection_run_id": screening["run_id"]}
                    if screening else None
                ),
            },
            "origin_key": origins.get(aid),
        }
    return out


def independent_origin_count(context: dict[int, dict]) -> int:
    return len({c["origin_key"] for c in context.values() if c.get("origin_key")})
