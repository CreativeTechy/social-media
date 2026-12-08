# Data contract: collection, analysis and review

Phase 02 of the integration (see `docs/integration-map.md`). Defines which
tables hold what, who may write each field, and the one entry point by which
a collected item becomes an article.

## Lineage

- The data-analysis migration lineage is canonical: `schema.sql` = `0001_baseline`, then `migrations/0002..0074` unchanged.
- Collection is added by **`0075_collection_contract.sql`**. strata-scraper's own migration numbers (`0002..0013` on its squashed baseline) are never applied here.

## Tables

| Table | Purpose | Owner |
|---|---|---|
| `articles` | One row per article identity (`url`, unique) | see field ownership |
| `article_projects` | Article ↔ project membership + relevance screening + manual override | link: whoever adds it first; screening: analysis; override: reviewer |
| `removed_article_projects` | Reviewer removals (restorable) | reviewer |
| `pipeline_runs`, `pipeline_run_documents`, `article_analyses(run_id, article_id)` | **Analysis** runs and per-run analysis snapshots | analysis (unchanged) |
| `sources` | Collection sources (crawl targets) | operator |
| `project_sources` | Which project a source collects for | operator |
| `collection_runs` | **Collection** runs (own id space, durable claim/heartbeat columns) | collection |
| `collection_run_sources` | Per-source outcome of a run (counters, HTTP status, diagnostics, error) | collection |
| `collection_observations` | One row per (run, article, source): what collection saw, never rewritten | collection |
| `article_origins` | First-seen provenance of each article in this database | first writer |

Collection and analysis run ids are both uuid hex, but live in different tables and are read through different routes (`/api/collection-runs/{id}` vs `/api/pipeline-runs/{id}`), so an equal string never resolves to the wrong kind (`test_collection_and_analysis_run_ids_are_independent`).

## Field ownership

| Data | Fields | Written by | Never written by |
|---|---|---|---|
| **Raw content** | `articles.url, title, text, summary, author, published*, source, source_url, fetched_at, content_hash` | The **first** writer of the URL: an upload/records import (`project_document_articles._materialize`), or collection ingestion when the URL is new. A records re-import of the same URL may update it (data-analysis behavior, unchanged). | Collection ingestion of an **existing** URL. |
| **Collection observations** | `collection_observations.*` (title, publisher, author, raw/parsed date + precision + timezone, content hash, `content_changed`, origin metadata), `collection_run_sources.*`, `collection_runs.*` | Collection ingestion / worker | Anything else |
| **Origin / provenance** | `articles.source_provenance` (set once, `coalesce`), `articles.source_run_snapshot` (set once), `article_origins` (set once) | First writer | — |
| **Analysis outputs** | `articles` enrichment columns (`store.ENRICHMENT_FIELDS`), `analysis_status`, `article_analyses`, `pipeline_runs*` | Analysis pipeline (`reanalyze.py`, `pipeline.py`) | Collection. A pending write never blanks a successful analysis of unchanged content (`store.py` guard). |
| **Review decisions** | `article_projects.manual_relevance_*`, `removed_article_projects`, evidence reviews | Reviewers via the API | Collection (links are `insert … on conflict do nothing`; a removed article is not relinked) |
| **Project associations** | `article_projects` rows | Upload/import (explicit project), collection (the run's project only), reviewers (remove/restore) | Collection never infers membership from a source's other projects |

## Ingestion entry point

`services/collection/ingest.py: ingest_article(project_id, run_id, source, article) -> IngestResult`

Input `article` (normalized by the collector):

| Key | Required | Notes |
|---|---|---|
| `url` | yes | Real URL; identity. `document://` is rejected. |
| `title` / `text` / `summary` | at least one | |
| `author`, `publisher` | no | |
| `published` | no | Raw string as the source wrote it; parsed to `published_at` + `published_precision` (`exact`/`day`/`unknown`) by `timestamps.parse_published`. |
| `published_timezone` | no | The timezone the source's dates are in (kept on the observation). |
| `fetched_at` | no | Defaults to now. |
| `origin_metadata` | no | Free-form dict (feed guid, feed title, platform ids...). Stored on the observation. |

One transaction, per-URL advisory lock:

1. Run must exist, be `queued`/`running`, and belong to `project_id`; a source with an id must be linked to that project (`IngestionError` codes `run_not_found`, `run_project_mismatch`, `run_not_active`, `source_not_linked`).
2. New URL → insert as `analysis_status='pending'`, `source_provenance` in the same shape `records.py` builds for an import, `article_origins.first_seen_kind='collection'` with run, project and source.
   Existing URL → article untouched; the observation carries `content_changed` when the body differs.
3. Link to the run's project unless already linked (existing link untouched) or removed by a reviewer.
4. Observation `on conflict (collection_run_id, article_id, source_key) do nothing`; counters advance only for a new observation. A retry returns `outcome='duplicate_in_run'`.

## Portable records (JSONL)

- Import stays the document-upload path (`records.py`). A scraper-format record (its export columns minus `pipeline_run_id`, with `source_run_snapshot`) imports unchanged; fixture `backend/tests/integration/fixtures/strata_scraper_export.jsonl`.
- Export (`GET /api/articles/export`) adds `collection_origin` = `{first_seen_kind, first_seen_at, collection_run_id, source_url, source_type}`: no article/source/project ids. On import it is kept as `source_provenance.collection_origin` (an archive fact, never a foreign key).
- The export's existing top-level `id` is kept for backward compatibility with data-analysis exports; import ignores it (the URL is the identity).

## Access control

New permissions (seeded by 0075): `sources.view/create/update/delete`, `collection.view/run/stop`. Grants: editor gets `sources.*` and `collection.view`; operator gets `sources.view` and `collection.*`; viewer gets `sources.view` and `collection.view`; admin has everything through `full_access`.

Every collection route checks the permission **and** project visibility (`project_users`), returning 404 for an invisible project, including `GET /api/collection-runs/{id}` for a run of an invisible project. `/api/sources` lists every source but only the project links the caller can see. `GET /api/articles/{id}/collection-provenance` returns only observations from visible projects, and hides where the article was first seen if that project is invisible.
