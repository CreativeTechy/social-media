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

## Scheduling, health and retries (phase 04)

**Schedule.** The Collection page's *Schedule* card (`projects.update` to edit;
`GET/PUT /api/projects/{id}/collection-schedule`) stores strata-scraper's
rules in `project_collection_settings`: an interval in minutes/hours/days, an
optional weekday filter (no days ticked = every day) and an optional first
run. The next due time is recomputed only when the cadence changes. Due
projects are claimed by the **worker**, never by the API process: one
`select … for update skip locked` CTE clears `next_run_at` and creates the run
in the same transaction, so two workers (or two threads) racing for the same
due project produce exactly one run. A project with no enabled sources and
the News Collector off is rescheduled, not queued. If the claim fails before
the run is written, the transaction rolls back and the project stays due.
`COLLECTOR_SCHEDULER_ENABLED=false` keeps a worker from scheduling (manual
runs still execute). Scheduled PDF reports (`report_schedules`) are a separate
thread in the backend and are not affected by any of this.

**One active run per project.** A partial unique index
(`collection_runs_one_active_per_project`, migration 0079) backs the API's
check: a second *Collect now* while a run is queued or running returns the
active run with `started: false`.

**Health.** `GET /api/collection/health` (and the banner on the Collection
page) reports `disabled` (`COLLECTION_ENABLED` off), `no_worker` (on, but no
worker has beaten within `COLLECTOR_WORKER_STALE_SECONDS`), `degraded` (a run
stopped heart-beating) or `ok`, with the queue counts and the next scheduled
run. Workers register in `collection_workers` and beat while idle too. A run
belonging to a project the caller cannot see is never named.

**Retry.** A `failed`, `partial` or `cancelled` run has *Retry failed sources*
(`collection.run`; `POST /api/collection-runs/{id}/retry`): a new run with
`retry_of` set, covering only the sources that failed or were cancelled (and
the News Collector step if it failed). Codes: `run_not_retryable`,
`run_project_deleted`, `nothing_to_retry`.

**Run options.** `POST /api/collection-runs` takes
`options: {"news_collector": true}` to add the AI News Collector step after
the crawl; the page has a checkbox for it. The step runs only when the News
Collector is enabled for the project and on the server.

## Relevance screening of collected articles

After a run's crawl, the worker screens the articles **that run** collected
with the same module analysis screening uses
(`services/articles/relevance_screening.screen_project_articles`), and records
every decision in `collection_run_screenings` (shown on the run page). The
mode is `COLLECTION_RELEVANCE_SCREENING_MODE`:

* `observe` (default) - decide and record, change nothing;
* `enforce` - a `not_relevant` article is unlinked from **that project only**
  through the same removal path as the Articles page (restorable, and a later
  collection will not re-link it);
* `off` - skip the step.

Never touched, whatever the mode: an article with a human relevance override,
an uploaded or imported article (`document://` source or a non-collection
first-seen), an article that came out of a reviewed document, and an article
used as evidence. Those rows are recorded with action `protected`. Other
projects' links to the same URL are left alone: screening is scoped to the
run's project.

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

`backend/tests/integration/test_collection_operations.py` covers competing
schedule claims, Stop mid-crawl, dead-worker recovery, a crash between claim
and queue, a failing plus a successful source with retry, screening of a URL
shared by two projects, a previously reviewed upload, a human include, and
local analysis with the worker disabled.
