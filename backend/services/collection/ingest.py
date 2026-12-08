"""The atomic ingestion entry point for collected articles.

`ingest_article(project_id, run_id, source, article)` is the one way a
collected item becomes an `articles` row. Everything it does for one item
happens in a single database transaction, serialized per URL, so concurrent
runs and retried deliveries of the same item converge on one article:

1. Validate scope: the run exists, is still active, belongs to `project_id`,
   and `source` is linked to that project. Collection never writes for a
   project the run was not started for, and never infers project membership
   from which source fetched a URL. The one source with no `sources` row is
   the AI News Collector's pseudo source (`source_type` "news_collector",
   run-sources key "news_collector"): it is allowed only into a run whose
   `options.news_collector` is true.
2. Take a transaction-scoped advisory lock on the URL, then look the article
   up by `articles.url` (the existing article identity).
3. New URL: insert it through store.py's upsert (same row shaping, publish
   date parsing, content hash, publisher domain and story grouping every
   other write path gets) as `analysis_status='pending'`, and record
   first-seen provenance as a collection.
   Existing URL: change nothing on the article. Its content, analysis and
   review state belong to whoever first wrote them (an upload, an import, an
   earlier collection, the analysis pipeline); a re-collection only adds an
   observation, flagged `content_changed` when the page's body differs from
   the stored one.
4. Link the article to the run's project with `insert ... on conflict do
   nothing`, so an existing link keeps its relevance screening and manual
   override. An article an operator removed from this project
   (`removed_article_projects`) is not linked again - that decision stands.
5. Record the observation (unique per run/article/source - a retry is a
   no-op) and advance the run's and the source's counters only when the
   observation is new.

Field ownership is documented in docs/data-contract.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging

from psycopg.types.json import Jsonb

import db
from services.articles import store
from services.articles.analysis_defaults import DEFAULT_ENRICHMENT
from timestamps import parse_published

logger = logging.getLogger(__name__)

ACTIVE_RUN_STATUSES = ("queued", "running")

# Outcomes, also the keys the API reports per item.
OUTCOME_NEW = "new"
OUTCOME_EXISTING = "existing"
OUTCOME_DUPLICATE = "duplicate_in_run"

# The AI News Collector writes through this contract as a pseudo source: no
# `sources` row, `source_type` "news_collector", run-sources key
# "news_collector". It is authorized by the run itself (options.news_collector)
# instead of a project link - see ingest_article step 1.
NEWS_COLLECTOR_SOURCE_TYPE = "news_collector"
NEWS_COLLECTOR_SOURCE_KEY = "news_collector"


class IngestionError(ValueError):
    """The item can't be ingested for this project/run/source at all - a
    scope violation or an unusable record, never a transient failure."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


@dataclass
class IngestResult:
    article_id: int
    outcome: str
    linked: bool
    link_skipped_removed: bool = False
    content_changed: bool = False
    observation_id: int | None = None
    warnings: list[str] = field(default_factory=list)


def is_news_collector_source(source: dict) -> bool:
    """The AI News Collector's pseudo source (phase 04): not a `sources` row
    and never linked through `project_sources`; see ingest_article step 1."""
    return source.get("id") is None and source.get("source_type") == NEWS_COLLECTOR_SOURCE_TYPE


def source_key(source: dict) -> str:
    """Stable key for a source inside a run: its id when it has one, the
    fixed key "news_collector" for the News Collector's pseudo source, else
    its URL (a legacy/migrated source that no longer exists here)."""
    if is_news_collector_source(source):
        return NEWS_COLLECTOR_SOURCE_KEY
    if source.get("id") is not None:
        return f"source:{int(source['id'])}"
    url = str(source.get("url") or "").strip()
    if not url:
        raise IngestionError("source_missing", "A source needs an id or a url.")
    return f"url:{url}"


def normalize_article(article: dict) -> dict:
    """The normalized article a collector hands over. Only `url` and some
    text are required; everything else is optional origin metadata."""
    if not isinstance(article, dict):
        raise IngestionError("article_invalid", "Article must be an object.")
    url = str(article.get("url") or "").strip()
    if not url or url.lower().startswith("document://"):
        raise IngestionError("article_url_missing", "A collected article needs its real URL.")
    title = str(article.get("title") or "").strip()
    text = str(article.get("text") or "").strip()
    summary = str(article.get("summary") or "").strip()
    if not (text or summary or title):
        raise IngestionError("article_empty", "A collected article needs a title, summary or text.")
    published = article.get("published")
    published = str(published).strip() if published not in (None, "") else None
    origin = article.get("origin_metadata") if isinstance(article.get("origin_metadata"), dict) else {}
    return {
        "url": url,
        "title": title or (summary or text)[:120],
        "text": text or summary or title,
        "summary": summary,
        "author": str(article.get("author") or "").strip() or None,
        "published": published,
        "published_timezone": str(article.get("published_timezone") or "").strip() or None,
        "publisher": str(article.get("publisher") or "").strip() or None,
        "fetched_at": article.get("fetched_at") or datetime.now(timezone.utc).isoformat(),
        "origin_metadata": origin,
    }


def _provenance(normalized: dict, source: dict) -> dict:
    """The article's `source_provenance`, in exactly the shape
    services/documents/records.py builds for an imported record, so a
    collected article and the same record imported from JSONL carry the same
    provenance fields."""
    provenance = {
        "publisher": normalized["publisher"],
        "collected_at": normalized["fetched_at"],
        "collection_platform": source.get("source_type") or None,
        "collection_source_url": source.get("url") or None,
        "original_url": normalized["url"],
        "verification_status": "unassessed",
    }
    # records.py drops unset keys the same way.
    return {key: value for key, value in provenance.items() if value is not None}


def _new_article_row(normalized: dict, source: dict) -> dict:
    return {
        **DEFAULT_ENRICHMENT,
        "url": normalized["url"],
        "source": normalized["publisher"] or source.get("name") or source.get("url"),
        "source_url": source.get("url"),
        "title": normalized["title"],
        "summary": normalized["summary"],
        "text": normalized["text"],
        "author": normalized["author"],
        "published": normalized["published"],
        "fetched_at": normalized["fetched_at"],
        "source_provenance": _provenance(normalized, source),
        "analysis_status": "pending",
        "analysis_error": None,
    }


def _bump(cur, run_id: str, key: str, columns: dict[str, int]) -> None:
    columns = {name: value for name, value in columns.items() if value}
    if not columns:
        return
    run_sets = ", ".join(f"{name} = {name} + %s" for name in columns if name != "link_skipped_removed")
    source_sets = ", ".join(f"{name} = {name} + %s" for name in columns)
    run_values = [value for name, value in columns.items() if name != "link_skipped_removed"]
    if run_sets:
        cur.execute(f"update collection_runs set {run_sets} where id = %s", (*run_values, run_id))
    cur.execute(
        f"update collection_run_sources set {source_sets} where run_id = %s and source_key = %s",
        (*columns.values(), run_id, key),
    )


def ingest_article(project_id: int, run_id: str, source: dict, article: dict) -> IngestResult:
    """Ingest one normalized collected article. See the module docstring."""
    project_id = int(project_id)
    normalized = normalize_article(article)
    key = source_key(source)
    observed_hash = store._content_hash(normalized["text"])
    published_at, precision = parse_published(normalized["published"])

    with db.transaction(pin=True) as cur:
        cur.execute(
            "select id, project_id, status, options from collection_runs where id = %s for share",
            (run_id,),
        )
        run = cur.fetchone()
        if not run:
            raise IngestionError("run_not_found", "Collection run not found.")
        if run["project_id"] is None or int(run["project_id"]) != project_id:
            raise IngestionError("run_project_mismatch", "The run was not started for this project.")
        if run["status"] not in ACTIVE_RUN_STATUSES:
            raise IngestionError("run_not_active", f"The run is {run['status']}.")

        if is_news_collector_source(source):
            # The News Collector has no linked source row: it may write only
            # into a run that was started with the News Collector requested.
            if not (run.get("options") or {}).get("news_collector"):
                raise IngestionError("source_not_linked", "The run did not request the News Collector.")
        elif source.get("id") is not None:
            cur.execute(
                """
                select s.id, s.url, s.name, s.source_type
                from sources s
                join project_sources ps on ps.source_id = s.id and ps.project_id = %s
                where s.id = %s
                """,
                (project_id, int(source["id"])),
            )
            linked_source = cur.fetchone()
            if not linked_source:
                raise IngestionError("source_not_linked", "The source is not linked to this project.")
            source = {**dict(linked_source), **{k: v for k, v in source.items() if v is not None}}

        cur.execute(
            """
            insert into collection_run_sources (run_id, source_key, source_id, source_url, source_name, source_type, status, started_at)
            values (%s, %s, %s, %s, %s, %s, 'running', now())
            on conflict (run_id, source_key) do nothing
            """,
            (run_id, key, source.get("id"), source.get("url"), source.get("name"), source.get("source_type")),
        )

        # Serialize everything below per URL across concurrent transactions
        # (two runs, two workers, a retry racing its original).
        cur.execute("select pg_advisory_xact_lock(hashtextextended(%s, 7501))", (normalized["url"],))
        cur.execute("select id, content_hash from articles where url = %s", (normalized["url"],))
        existing = cur.fetchone()

        if existing:
            article_id = int(existing["id"])
            outcome = OUTCOME_EXISTING
            content_changed = bool(
                observed_hash and existing.get("content_hash") and observed_hash != existing["content_hash"]
            )
        else:
            row = store._upsert_article_row(_new_article_row(normalized, source))
            if not row:
                raise IngestionError("article_write_failed", "The article could not be stored.")
            article_id = int(row["id"])
            store._assign_story_group(_new_article_row(normalized, source), row)
            outcome = OUTCOME_NEW
            content_changed = False
            cur.execute(
                """
                update article_origins set
                    first_seen_kind = 'collection',
                    first_seen_project_id = %s,
                    first_seen_collection_run_id = %s,
                    first_seen_source_url = %s,
                    first_seen_source_type = %s
                where article_id = %s
                """,
                (project_id, run_id, source.get("url"), source.get("source_type"), article_id),
            )

        cur.execute(
            "select 1 from removed_article_projects where article_id = %s and project_id = %s limit 1",
            (article_id, project_id),
        )
        removed = cur.fetchone() is not None
        linked = False
        if not removed:
            cur.execute(
                """
                insert into article_projects (article_id, project_id)
                values (%s, %s)
                on conflict (article_id, project_id) do nothing
                returning article_id
                """,
                (article_id, project_id),
            )
            linked = cur.fetchone() is not None

        cur.execute(
            """
            insert into collection_observations (
                article_id, project_id, collection_run_id, source_key, source_id, source_url, source_type,
                observed_url, title, publisher, author, published_raw, published_at, published_precision,
                published_timezone, content_hash, content_changed, origin_metadata
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (collection_run_id, article_id, source_key) do nothing
            returning id
            """,
            (
                article_id, project_id, run_id, key, source.get("id"), source.get("url"), source.get("source_type"),
                normalized["url"], normalized["title"], normalized["publisher"], normalized["author"],
                normalized["published"], published_at, precision, normalized["published_timezone"],
                observed_hash, content_changed, Jsonb(normalized["origin_metadata"]),
            ),
        )
        observation = cur.fetchone()
        if observation is None:
            # Same item, same run, same source: a retry. Nothing new happened.
            return IngestResult(article_id=article_id, outcome=OUTCOME_DUPLICATE, linked=False,
                                content_changed=content_changed)

        _bump(cur, run_id, key, {
            "items_seen": 1,
            "observations": 1,
            "articles_new": 1 if outcome == OUTCOME_NEW else 0,
            "articles_existing": 1 if outcome == OUTCOME_EXISTING else 0,
            "articles_linked": 1 if linked else 0,
            "link_skipped_removed": 1 if removed else 0,
        })
        return IngestResult(
            article_id=article_id,
            outcome=outcome,
            linked=linked,
            link_skipped_removed=removed,
            content_changed=content_changed,
            observation_id=int(observation["id"]),
        )
