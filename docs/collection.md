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

## News Collector

The AI News Collector (ported from strata-scraper) writes a daily briefing for
a project: it searches for the day's news on the project's topics, screens and
triages the candidates, picks the main events, fetches the articles and saves
up to the requested number of them as ordinary articles. It is a step of a
collection run, not a separate job.

**Turning it on.** All of these must hold, otherwise the step returns
`skipped` with a reason and touches nothing:

1. `COLLECTION_ENABLED=true` (reason `collection_disabled`).
2. The run was started with `options.news_collector` set (`not_requested`).
3. The project's settings have `news_collector_enabled` on - News Collector
   page (`/news-collector`, `collection.view` to read, `projects.update` to
   change), or `PUT /api/projects/{id}/news-collector/settings`
   (`project_not_enabled`).

Settings per project (`project_collection_settings`): language (`ar`/`en`),
article count (1-100), an optional fixed day (else yesterday in the project's
time zone; never in the future, never older than `NEWS_COLLECTOR_MAX_DAYS_BACK`),
time zone, and topics (JSON; empty = `storage/prompts/news_collector_topics.default.json`).
Run options (`target_date`, `language`, `count`, `force`) override them for one run.

**Steps** (each recorded in `news_collector_steps`, shown on the page):
indicators → plan → retrieve (+ discovery) → screen → triage → select → fetch
→ write → save. Every candidate is kept in `news_collector_candidates`; every
saved article in `news_collector_items`.

**Screening.** Candidates are screened against the project's scope with the
local embedding model (and the reranker when `RERANKER_ENABLED`) - no LLM
call. Each decision is written to `collection_run_screenings` with subject
`briefing_candidate`. In `observe` mode (default) nothing is dropped; in
`enforce` mode `not_relevant` candidates are dropped and counted.

**Saving.** Articles go through `services/collection/ingest.ingest_article()`
like a crawled page, under a pseudo source (`source_type="news_collector"`,
`id=None`, source key `news_collector`) that ingestion accepts only for a run
whose `options.news_collector` is set. The article URL is the publisher page
plus `#strata-briefing-YYYYMMDD-<lang>`, so the same day/language briefing
never duplicates an article, and its `origin_metadata.news_collector` records
the briefing id, day, language, topic, rank and source URLs. The step also
writes the run's `collection_run_sources` row for that key.

**Idempotency.** One briefing per collection run (`news_collector_runs`,
unique on `collection_run_id`): calling the step again after `success`/`empty`
returns the stored result; an interrupted attempt is restarted from scratch.
A successful briefing for the same project/day/language newer than
`NEWS_COLLECTOR_REFRESH_HOURS` is reused (`recent_success`) unless the run
sets `force`. Cancellation is checked between steps.

**Network.** Search queries are built from the project's topics (the
configured topic names, hints and keywords) and the target day only. Providers: Google News RSS (on), GDELT, DeepSeek search/fetch,
web discovery (`deepseek`/`openai`/`ollama`) and Yahoo Finance quotes - all off
by default (see `backend/.env.example`). Fetched pages go through the same SSRF
guard (redirect targets included). Uploaded text, evidence, private prompts and
credentials are never part of a request; API keys come from the environment
and are never logged.

**API.** `GET /api/projects/{id}/news-collector/runs` (history),
`GET /api/news-collector/runs/{briefing_id}` (steps, candidates, screening,
saved articles), `GET`/`PUT /api/projects/{id}/news-collector/settings`.
A briefing of a project the user can't see answers 404.

## Tests

`backend/tests/integration/test_collection_rss_workflow.py` (needs
`TEST_DATABASE_URL` and the collector extras) serves a feed from a local HTTP
server, runs the real worker twice (one article, two observations), analyzes
with a deterministic model fixture, compares the collected article with the
same record imported as JSONL, and checks that with collection disabled
uploads, analysis and reports still work.

`backend/tests/integration/test_news_collector.py` (needs `TEST_DATABASE_URL`)
runs the News Collector step end to end against recorded Google News feeds,
article pages and model replies (`fixtures/news_collector/`) - no network, no
model - and covers idempotency, reuse/force, cancellation, every gate and the
API's permissions.
