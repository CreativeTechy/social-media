# Online collection (RSS) - operator guide

Integration phase 03. Collection is **off by default**: out of the box this app
is document-only and fetches nothing. This page covers turning RSS collection
on, how a collection run works, and what it guarantees.

## Turning it on

1. In `backend/.env` set `COLLECTION_ENABLED=true` (see the "Online
   collection" block in `.env.example` for the tuning knobs).
2. Start the worker. It is in the compose `online` profile, so a plain
   `podman compose up` never starts it:

   ```
   podman compose --profile online up -d --build collector
   ```

   The `collector` image is the backend image built with
   `INSTALL_COLLECTOR=true` (adds `requirements-collector.txt`: Scrapy and
   trafilatura). The backend image itself never gets the crawl stack.

Outside containers: `pip install -r backend/requirements-collector.txt`, then
from `backend/`: `python -m collector.worker` (or `--once` to process one
queued run and exit).

With `COLLECTION_ENABLED=false`, `POST /api/collection-runs` answers 409
`collection_disabled`, the worker exits with code 2, and uploads, imports,
analysis and reports work exactly as before.

## Using it

Dashboard → **Collection** (sidebar, Analysis section; needs `collection.view`):

* pick a project, add a feed (or a site URL - its RSS/Atom link is
  discovered), or unlink one (`sources.create`/`sources.update`);
* **Collect now** (`collection.run`) queues a run over the project's linked,
  enabled sources;
* each run opens at `/collection-runs/<id>`: per-source status (success,
  nothing new, failed with HTTP status/note, skipped, cancelled), the articles
  it observed, and **Stop** (`collection.stop`) while it is active.

Collected articles land as `analysis_status = pending` in the project. Collection
never starts analysis; run it from **Analysis Runs** as for uploads. The
article page's **Provenance** panel shows how the article first arrived and
links every collection run that observed it.

## How a run executes

```
POST /api/collection-runs ──► collection_runs (queued)
                                   │  worker: claim (select … for update skip locked)
                                   ▼
                              running + heartbeat every COLLECTOR_HEARTBEAT_SECONDS
                                   │  subprocess: python -m collector.crawl <run_id>
                                   ▼
            RssSpider: feed → items (≤ COLLECTION_MAX_ITEMS_PER_SOURCE) → page → trafilatura text
                                   │  each article → services/collection/ingest.ingest_article()
                                   ▼
            articles / article_projects / collection_observations / article_origins
                                   ▼
               success | partial | failed | cancelled  (+ per-source rows)
```

* **One article, many observations.** The article URL is the identity. The
  first collection writes the article; later runs only add an observation
  (with `content_changed` when the page text differs) and never overwrite
  stored content or analysis. See `docs/data-contract.md`.
* **Cancellation** flips the run to `cancelled` atomically; ingestion re-checks
  the run status inside its transaction, so nothing lands after Stop. The
  worker then kills the crawl subprocess tree.
* **A dead worker** stops heart-beating; any worker reclaims the run as
  `failed/interrupted` after `COLLECTION_STALE_MINUTES`, so the project can
  collect again. Run state lives in Postgres, not process memory, so several
  workers can share one database.
* **SSRF guard.** Requests to private, loopback and link-local addresses are
  refused (`collector/middlewares.py`, `ssrf_guard.py`).
  `COLLECTION_ALLOW_PRIVATE_HOSTS=true` exists only for local test feeds.
* `robots.txt` is obeyed by default; `COLLECTION_DOWNLOAD_DELAY` spaces
  requests per domain.

## What never reaches the network

The worker only reads the run's own source rows and writes articles. It has no
access to `storage/` (uploads), and no uploaded text, evidence, prompt or
credential is part of a crawl request. The only outbound requests are GETs to
the configured feed/site URLs and the article links they list.

## Tests

`backend/tests/integration/test_collection_rss_workflow.py` (needs
`TEST_DATABASE_URL` and the collector extras) serves a feed from a local HTTP
server, runs the real worker twice (one article, two observations), analyzes
with a deterministic model fixture, compares the collected article with the
same record imported as JSONL, and checks that with collection disabled
uploads, analysis and reports still work.
