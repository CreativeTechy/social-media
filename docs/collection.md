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

## Source management

Dashboard → **Collection** → **Manage all sources** (`/collection/sources`,
needs `sources.view`) lists every collection source with its type, enabled
state, linked projects (only the projects you can see) and last outcome.

* **Create / edit** (`sources.create` / `sources.update`): every source type -
  `rss`, `web`, `keyword`, `hashtag`, `username`, `tweet`, `reddit`, `telegram`,
  `facebook`, `instagram`, `linkedin`, `threads` (and legacy `social`). For
  Reddit, LinkedIn, Threads, Facebook and Instagram an optional "what the URL
  points at" setting is stored in `sources.settings` (`reddit_kind`:
  subreddit/user/search/subreddit_search, `linkedin_kind`: company/profile/search,
  `threads_kind`: profile/search, `facebook_kind`: page/group/profile/search,
  `instagram_kind`: profile/hashtag/search) - strata-scraper's provider
  options, all unset by default. Per-type URL validation lives in
  `sources_store` and applies to every path that creates a source.
* **Enable / disable**, **link / unlink** to projects, and **delete** (with an
  inline confirmation; `sources.delete`). Deleting a source unlinks it
  everywhere; past runs keep their per-source rows (`source_key`).
* **Diagnostics** per source: `GET /api/sources/{id}/diagnostics` returns its
  recent `collection_run_sources` rows (status, HTTP status, network-guard
  block, fetch note, error, counts) plus a summary (failures in a row,
  blocked, new articles), only from runs of projects the caller can see.
  `GET /api/sources/last-outcomes` is each source's latest such row for the
  list.

**Default source pack** (`backend/services/collection/default_sources.json`,
strata-scraper's curated Middle East / international RSS feeds and indicator
feeds). Opt-in per project: **Use default sources** on the Collection page
(`POST /api/projects/{id}/collection-sources/defaults`, `sources.create` +
`sources.update`) creates whatever pack entries don't exist yet as sources,
links all of them and records `project_collection_settings.uses_default_sources
= true`. Applying it again creates and links nothing new - except entries
added to the file since, which is how a pack update reaches a project (there
is no startup backfill). A source already present with the same URL is linked
as it is, keeping any rename or disable. `GET .../collection-sources/defaults`
reports the opt-in and how much of the pack is linked; `GET
/api/sources/defaults` lists the pack. These routes only touch the database,
so they work with collection off (nothing is fetched until a run).

## Discovery

Discovery suggests keywords, hashtags, X accounts and collection sources for a
project. It is online: every route answers 409 `collection_disabled` unless
`COLLECTION_ENABLED=true`, needs `projects.update` and a project visible to the
caller. Dashboard: the **Discovery** panel on the Collection page.

| Route | What it returns |
|---|---|
| `POST /api/projects/{id}/discovery/metadata` | target audience, hashtags, keywords, confirmed `usernames`, `pending_usernames` |
| `POST .../discovery/keywords` / `hashtags` / `accounts` | one kind, minus what the project already has (`accounts` adds `pending`) |
| `POST .../discovery/sources` | `suggestions` [{url, name, source_type, reason, origin, verified, existing_source_id, linked}] |
| `POST .../discovery/accept` | applies what was ticked (see below) |

The body may carry `locale` (else `Accept-Language`) and `project` (unsaved
form values laid over the stored project).

**What is sent.** Only the project's own metadata - name, description,
location, location type, target audience, keywords, hashtags, usernames
(`project_discovery.project_metadata()`, the one whitelist). Never uploaded
documents, articles, evidence or private prompts. The configured LLM drafts
the suggestions (prompts `storage/prompts/project_discovery_*`); if it is
unreachable, terms fall back to words from the project's own name and
description and the response carries `warnings: ["llm_unavailable"]`.

**Outbound tiers** - each its own switch, all off by default, so with only
`COLLECTION_ENABLED=true` discovery talks to the configured LLM and nothing
else:

* `PROJECT_DISCOVERY_SEARCH_ENGINES` (`duckduckgo,bing`; empty = off): ground
  suggestions in real search results; the model then picks numbered results
  and never writes a URL itself. Off, sources come from the model's knowledge
  (`grounded: false`).
* `PROJECT_DISCOVERY_RESOLVE_URLS`: fetch each suggested URL (HEAD, then a
  streamed GET, every redirect hop SSRF-checked) to drop dead links and swap a
  site for the feed it advertises. Off, suggestions are `verified: false`.
* `PROJECT_DISCOVERY_GDELT_ENABLED` (+ `PROJECT_DISCOVERY_GDELT_LANGUAGES`):
  ask GDELT which publishers cover the project's keywords and suggest their
  feeds.
* `PROJECT_DISCOVERY_VERIFY_X_HANDLES`: check suggested handles with fxtwitter
  (missing ones are dropped, matching ones confirmed). Off, every handle is
  returned as pending for a person to confirm.

**Accepting.** Discovery requests write nothing. `POST .../discovery/accept`
takes `keywords`/`hashtags`/`usernames` (added to the project, never replacing
existing terms; needs `projects.update`), `target_audience`, and `sources`
([{url, name, source_type, settings}]; needs `sources.create` +
`sources.update`): each URL that isn't a source yet is created through
`sources_store` (flagged `settings.discovered`), an existing one is linked as
it is, and every one is linked to the project. Accepting the same thing twice
changes nothing the second time; one invalid item is reported in `skipped`
without losing the rest.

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

`backend/tests/test_project_discovery.py` runs discovery against recorded
DuckDuckGo/Bing pages, a recorded GDELT reply and recorded model replies
(`tests/fixtures/project_discovery/`), with `requests` made to fail outright;
`backend/tests/integration/test_project_discovery_api.py` (needs
`TEST_DATABASE_URL`) covers the 409 gate, permissions and visibility,
idempotent accept and default pack, and diagnostics limited to visible
projects. Dashboard: `src/components/CollectionSourcesPage.test.jsx`.
