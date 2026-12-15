# Online collection - operator guide

Integration phases 03-04. Collection is **on by default**: out of the box this
app collects and analyzes. This page covers how a collection run works, what
it guarantees, and how to run document-only instead (set
`COLLECTION_ENABLED=false` and start with `--scale collector=0`).

## Running it

1. `COLLECTION_ENABLED` defaults to `true`; see the "Online collection" block
   in `.env.example` for the tuning knobs.
2. The worker is part of the default stack, so a plain
   `podman compose up -d` starts it. To rebuild just the worker:

   ```
   podman compose up -d --build collector
   ```

   The `collector` image is the backend image built with
   `INSTALL_COLLECTOR=true` (adds `requirements-collector.txt`: Scrapy and
   trafilatura). The backend image itself never gets the crawl stack. (Before
   phase 06 the Containerfile ignored that build arg, so the collector image
   had no Scrapy.) The collector waits for a healthy backend, mounts only
   `storage/prompts` (read-only, for the News Collector step), and its
   container healthcheck is `python -m collector.healthcheck` (below). The
   whole online configuration is in `docs/deployment.md`.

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

Collected articles land as `analysis_status = pending` in the project. Since
phase 09 a run started from **Runs** (or by a schedule) continues on its own:
collect → relevance scoring → analysis (see "One Run section" below). A collection
run made directly with `POST /api/collection-runs` still only collects. The
article page's **Provenance** panel shows how the article first arrived and
links every collection run that observed it.

## Source management

Sidebar → Coverage → **Sources** (`/sources`, needs `sources.view`; the old
`/collection/sources` links redirect there) is strata-scraper's Source Manager, ported as it is
(`CollectionSourcesPage.jsx`, i18n namespace `sourceManager`, styles in
`SourceManager.css`): totals (sources, enabled, assigned, RSS), type tabs with
counts, search over name/URL/project names, status, reach and project filters,
page size, and one card per source with its state, reach, type and linked
projects (only the projects you can see). `/api/sources` returns every source
at once, so filtering, counts and paging happen in the page.

* **Create / edit** (`/sources/new`, `sources.create`;
  `/sources/:id/edit`, `sources.update`): a full page with the type
  tabs (hashtag/username/tweet under one "Twitter/X" tab), the URL or - for
  `keyword`/`hashtag`/`username` - the term in the name field, the enabled and
  limited toggles, and project assignment. For Reddit, LinkedIn, Threads,
  Facebook and Instagram the form also asks what the URL points at
  (`reddit_kind`: subreddit/user/search/subreddit_search, `linkedin_kind`:
  company/profile/search, `threads_kind`: profile/search, `facebook_kind`:
  page/group/profile/search, `instagram_kind`: profile/hashtag/search), saved as
  `sources.settings.kind`. Per-type URL validation lives in
  `source_types.py` and applies to every path that creates a source; its
  error code is shown on the field it is about. Project assignment links and
  unlinks through `/api/projects/{id}/collection-sources/{source_id}` after
  the source is saved (that needs `sources.update`).
* **Delete** (`sources.delete`) after a confirmation dialog. Deleting a source
  unlinks it everywhere; past runs keep their per-source rows (`source_key`).
* **Diagnostics** per source (API only; strata-scraper's page has no
  diagnostics view): `GET /api/sources/{id}/diagnostics` returns its
  recent `collection_run_sources` rows (status, HTTP status, network-guard
  block, fetch note, error, counts) plus a summary (failures in a row,
  blocked, new articles), only from runs of projects the caller can see.
  `GET /api/sources/last-outcomes` is each source's latest such row.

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

**Outbound tiers** - each its own switch. Web search, URL resolving and
GDELT publisher discovery are on by default; the X handle check is off. With
`COLLECTION_ENABLED=false` discovery is refused outright:

* `PROJECT_DISCOVERY_SEARCH_ENGINES` (default `duckduckgo`; `duckduckgo,bing`; empty = off): ground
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
            SourceSpider: per type (see Source types) → items (≤ COLLECTION_MAX_ITEMS_PER_SOURCE) → page → trafilatura text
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
run. Workers register in `collection_workers` and beat while idle too. The
collector container's own healthcheck (`collector/healthcheck.py`) reads the
same rows: healthy while a worker from its hostname beat recently (or, while
crawling, its run did). A run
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

## One Run section (phase 09)

`/runs` is the one place to start and follow a run. Modes: **collect, score and
analyze** (`full`), **collect only**, **analyze only** (the only one while
`COLLECTION_ENABLED` is off), plus **Re-analyze everything** (analysis scope
`all`). `POST /api/runs` `{project_id, mode, scope}`; `pipeline.run`, plus
`collection.run` when collecting.

A run is the analysis `pipeline_runs` row, linked to its collection run by
`pipeline_runs.collection_run_id` (`0084`). A collection run with
`options.analyze` is *adopted* by the backend (`services/pipeline/unified_run.py`):
a driver thread waits for it, and on `success`/`partial` hands the same row to the
ordinary analysis pipeline (which only scores what collection did not: decisions
are cached). `failed`/`cancelled` end the run without analysis; Stop cancels both.
Scheduled runs set `analyze`, so a schedule now collects and analyzes; a poller
(every 15 s) adopts them and re-attaches after a restart. Old links to
`/collection-runs/:id` redirect to the run's page.

## Relevance screening of collected articles

After a run's crawl, the worker screens the articles **that run** collected
with the same module analysis screening uses
(`services/articles/relevance_screening.screen_project_articles`), and records
every decision in `collection_run_screenings` (shown on the run page). The
mode is `COLLECTION_RELEVANCE_SCREENING_MODE`:

* `observe` (default) - decide and record, change nothing;
* `off` - skip the step.

`enforce` (unlinking) is retired in phase 09 and reads as `observe`: skipping
what is not relevant is the analysis gate's job (`ARTICLE_RELEVANCE_SCREENING_MODE`,
default `enforce`): such an article is not analyzed but stays stored and linked,
and a human include override puts it back.

Never touched, whatever the mode: an article with a human relevance override,
an uploaded or imported article (`document://` source or a non-collection
first-seen), an article that came out of a reviewed document, and an article
used as evidence. Those rows are recorded with action `protected`. Other
projects' links to the same URL are left alone: screening is scoped to the
run's project.

## Source types (phase 04)

`COLLECTION_ENABLED=true` only allows collection to run. Each provider beyond
plain RSS/web also needs its **own** setting or credential. Google News and
GDELT (both keyless) are on by default; every other one is off or empty (the
"Online collection providers" block in
`.env.example`, `config.py`'s phase 04 section). A source whose provider is not
enabled ends its run as **skipped**, with the setting it needs named in the
note. It is never fetched some other way.

What an operator types is turned into one canonical URL per type by
`services/collection/source_types.py` (`prepare()`, called from
`sources_store.create_source`/`update_source`). Invalid input is a 400 with a
stable code: `source_url_required`, `source_type_invalid`,
`source_url_invalid`, `source_<type>_invalid`, `source_kind_invalid`,
`source_settings_invalid[:<key>]`. A URL that is really one platform's
(a Reddit link added as `web`) is stored as that platform. The legacy
`social` type is resolved from its URL the same way.

Per-source `settings` (validated, unknown keys kept):

* `max_items` (1-1000) is this source's own cap. `COLLECTION_MAX_ITEMS_PER_SOURCE`
  still applies on top, and Apify actors are sent the lower of the two and their
  own `APIFY_*_MAX_*`.
* `kind` is the kind a bare term was entered as (reddit/linkedin/threads/
  facebook/instagram). Only the URL's shape is used when collecting.
* `providers`, `gdelt_countries` and `gdelt_languages` apply only to `keyword`.

Every type keeps only items whose published date falls inside the project's
`start_date`..`end_date`. Items with no date, or a date that can't be read, are
kept and never guessed. Dropped items count in `date_filtered`. `published` and
`published_timezone` reach `ingest_article` as each provider gave them. Epochs,
X's `Mon Nov 30 ... +0000 2026` and GDELT's `20261130T081500Z` are converted to
ISO UTC; any other string is kept as written, with its offset label.

| Type | Entered as | Collected through | Needs |
| --- | --- | --- | --- |
| `rss` | feed URL, or a site URL (its declared feed is followed) | Scrapy + trafilatura | nothing extra |
| `web` | page URL | the page plus up to 120 same-domain links | nothing extra |
| `keyword` | a term (stored as a Google News RSS search URL) | Google News RSS, GDELT DOC API, Apify X search (`settings.providers` picks; default all enabled ones) | `COLLECTION_GOOGLE_NEWS_ENABLED`, `COLLECTION_GDELT_ENABLED`, `APIFY_API_TOKEN` |
| `hashtag` | `#tag` or an x.com hashtag URL | Apify X search for `#tag`; the x.com page as a fallback | `APIFY_API_TOKEN` (or `COLLECTION_X_ENABLED` for the page) |
| `username` | `@handle` or an x.com profile URL | the profile page, `/status/` links hydrated through fxtwitter | `COLLECTION_X_ENABLED` |
| `tweet` | an x.com/twitter.com status URL | fxtwitter hydration | `COLLECTION_X_ENABLED` |
| `reddit` | `r/name`, `u/name`, a reddit.com URL, or a term + kind `subreddit`/`user`/`search`/`subreddit_search` | Apify actor first, else Reddit OAuth, else public JSON, plus one comment thread per post | `APIFY_API_TOKEN`, or `REDDIT_OAUTH_CLIENT_ID`/`SECRET`/`USER_AGENT`, or `COLLECTION_REDDIT_PUBLIC_ENABLED` |
| `telegram` | `@channel` or a t.me URL (stored as `t.me/s/<channel>`) | the public web preview plus each post's discussion | `COLLECTION_TELEGRAM_ENABLED` |
| `facebook` | page/group/profile URL, or a slug + kind `page`/`group`/`profile`/`search` | Apify | `APIFY_API_TOKEN` |
| `instagram` | `@handle`, `#tag` (kind `hashtag`), a term (kind `search`) or a URL | Apify | `APIFY_API_TOKEN` |
| `linkedin` | company/profile URL, or a slug/term + kind `company`/`profile`/`search` | Apify | `APIFY_API_TOKEN` |
| `threads` | `@handle`, a term (kind `search`) or a URL | Apify | `APIFY_API_TOKEN` |

Notes per type:

* **keyword / Google News.** Google News links are resolved to the publisher's
  URL with `googlenewsdecoder` (`GOOGLE_NEWS_DECODE_CONCURRENCY` at a time).
  This feed is aggregation-only, so robots.txt is not consulted for it.
* **keyword / GDELT.** Requests are throttled to one every 8 s.
  `COLLECTION_GDELT_MAX_RECORDS` (max 250) caps results per source. Source
  countries come from the source's `gdelt_countries`, else the project's
  business-profile target countries, else `GDELT_SOURCE_COUNTRIES`, and
  languages work the same way. The page's own date wins over GDELT's seendate.
* **X.** Unauthenticated X pages show few or no posts, so a profile page that
  yields nothing reports as `empty`, which is normal.
* **Reddit.** A failed OAuth token request with no public fallback fails the
  source, and the error never includes the credentials. `REDDIT_PROXY_URL`
  routes Reddit requests through a proxy.
* **Telegram.** A private or missing channel (the 302 to the app page) fails
  with a reason. `TELEGRAM_PROXY_URL` routes these requests through a proxy.
* **Apify (every platform).** Each actor is configurable (`APIFY_*_ACTOR`) and
  bounded (`APIFY_*_TIMEOUT_SECONDS`, `APIFY_*_MAX_*`). A run Apify stopped for
  billing or usage limits fails the source with that reason.

Each source in a run ends as exactly one of: **success** (at least one article
observed), **empty** (fetched, nothing new; the note gives duplicate/not-an-
article counts), **failed** (with a reason: HTTP status, `network_blocked` for
an anti-bot answer: 401/403/429/451, provider error),
**skipped** (with the setting it needs) or **cancelled**. These are written
to `collection_run_sources` with their counters (`duplicate`,
`content_filtered`, `date_filtered`, `item_errors`, `rejected`).

The only data sent to a provider is what the source itself holds: its URL,
its term or its handle. Credentials go only in the provider's own auth header
or token parameter. They are masked in every note, error and log line
(`collector/providers/common.redact`).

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
   page (`/news-collector`, sidebar Coverage → "AI News Collector";
   `collection.view` to read, `projects.update` to change), or `PUT /api/projects/{id}/news-collector/settings`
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

**Outcome.** `success` saved something (`completed`, `fewer_than_requested`,
`budget_exhausted`, `partially_saved`, `llm_unusable`); `empty` (`nothing_found`)
is a quiet day only - nothing written, no step error, the searches worked - and
its note says where the funnel ran dry (screening, triage, fetch/date check,
validation). Anything else that saved nothing is `failed`: `search_failed`,
`save_failed`, `budget_exhausted`, `step_errors` (e.g. triage failed on every
topic; the note gives the first error) or `llm_unusable`. The last one is the
model failing in a way every later call would repeat - `LLMAuthError`,
`LLMConfigError`, `LLMConnectionError`, `LLMEndpointNotFoundError`,
`LLMQuotaError` (`news_collector/llm.FATAL_ERRORS`, the same set an analysis
run stops on): the briefing stops at the next step instead of searching and
screening for nothing, the steps it never reached are `skipped` with reason
`llm_unusable`, anything already written is still saved, and the note names
the error code and the settings to check (never the provider's raw reply).

**Network.** Search queries are built from the project's topics (the
configured topic names, hints and keywords) and the target day only. Providers: Google News RSS (on), GDELT, DeepSeek search/fetch,
web discovery (`deepseek`/`openai`/`ollama`) and Yahoo Finance quotes - all off
by default (see `backend/.env.example`). Fetched pages go through the same SSRF
guard (redirect targets included). Uploaded text, evidence, private prompts and
credentials are never part of a request; API keys come from the environment
and are never logged.

**API.** `GET /api/projects/{id}/news-collector/runs` (history),
`GET /api/news-collector/runs/{briefing_id}` (steps, candidates, screening,
saved articles), `GET`/`PUT /api/projects/{id}/news-collector/settings`,
`GET /api/projects/{id}/news-collector?date=&language=&format=full|compact`
(the day view: the newest briefing for that day and language that saved
anything - a later empty one doesn't hide it - with its items in rank order,
plus `days`, the recent days that have one; without `date`, the newest such
day; `format=compact` is the portable export, `[{title, text, published_date,
source_url, topic, topic_label}]`, strata-scraper's shape; not bounded by
`NEWS_COLLECTOR_MAX_DAYS_BACK`), and `GET /api/news-collector/workflow
?project_id=` (`services/news_collector/workflow.py`: every step with what it
runs on and this server's settings for it, the system prompts read live from
`storage/prompts/`, the project's topics and the indicator targets - model
names only, never keys, base URLs or endpoints). All need `collection.view`.
A briefing or project the user can't see answers 404.

**Pages.** Sidebar Coverage → "AI News Collector", laid out like
strata-scraper's, two tabs that keep the selected project:
`/news-collector` (collected news: a day with Today/Yesterday, language and
article count, Refresh, "Collect with AI", the briefing's summary with
Copy/Download JSON from the compact export, and the items in rank order;
`?date=&language=` open a given day) and `/news-collector/workflow`
(workflow & prompts). A project's News Collector settings are edited in the
project wizard (`/projects/:id/edit`). "Collect with AI" (`collection.run`) queues
`POST /api/collection-runs` with `source_ids: []` and
`options.news_collector` + that day/language/count + `force`, so the run does
only the News Collector step, then polls it and reloads the day; it is
disabled while collection is off or the project has the collector turned off
(the step would skip it). The older `/news-collector/day` and
`/news-collector/briefings` links redirect to `/news-collector`. Template topic descriptions
and indicator names are translated only while the stored text still equals
the template (`dashboard/src/i18n/newsCollectorTemplate.test.js` keeps the
English copy in step with `storage/prompts/`).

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

`backend/tests/integration/test_news_collector.py` (needs `TEST_DATABASE_URL`)
runs the News Collector step end to end against recorded Google News feeds,
article pages and model replies (`fixtures/news_collector/`) - no network, no
model - and covers idempotency, reuse/force, cancellation, every gate and the
API's permissions.

`backend/tests/test_project_discovery.py` runs discovery against recorded
DuckDuckGo/Bing pages, a recorded GDELT reply and recorded model replies
(`tests/fixtures/project_discovery/`), with `requests` made to fail outright;
`backend/tests/integration/test_project_discovery_api.py` (needs
`TEST_DATABASE_URL`) covers the 409 gate, permissions and visibility,
idempotent accept and default pack, and diagnostics limited to visible
projects. Dashboard: `src/components/CollectionSourcesPage.test.jsx` (Source
Manager) and `src/components/collection/CollectionPanels.test.jsx`.
