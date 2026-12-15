# Integration map: data-analysis + strata-scraper → strata-unified

Source of truth is the code at these pinned revisions, not either app's docs:

| Source | Path | Commit | Uncommitted changes at import |
|---|---|---|---|
| A: data-analysis (baseline) | `D:\Files\BiteRightSummer2025\data-analysis` | `1b88ac8f6322e8c429394bb363d67b8fb9bb912f` | none |
| B: strata-scraper | `D:\Files\BiteRightSummer2025\strata-scraper` | `037eeea5365a954a1d177e3881ceed423602ab1e` | none |

strata-unified started as `git archive` of A's committed tree (commit `777d4fe` on `main`). Nothing from B is copied yet; each B feature below names the phase that ports it.

Phases: **01** bootstrap · **02** persistence/RBAC · **03** RSS collection→analysis · **04** collection ops, discovery, scheduling, News Collector · **05** competitors + Under Scope · **06** unified dashboard/deployment · **07** legacy-data migration · **08** parity/cutover · **09** one Run section (collect → relevance scoring → analysis).

Legend: **A** = data-analysis only, **B** = strata-scraper only, **A+B** = both with the same behavior, **⚠** = same name, different behavior (collision).

---

## 1. Collisions (same name, different behavior)

| Name | A (data-analysis) | B (strata-scraper) | Resolution | Phase |
|---|---|---|---|---|
| `pipeline_runs` table | Analysis runs; counters `articles_selected/analyzed/failed`; stages `prepare`/`analyze`; per-document breakdown `pipeline_run_documents`; also mirrors competitor-analysis runs (`pipeline='competitor-analysis'`) | Scrape/briefing runs (`pipeline` = `scrape`/`briefing`); per-source breakdown `pipeline_run_sources`; screening counters | Keep A's `pipeline_runs` = **analysis** runs unchanged. Add a separate `collection_runs` + `collection_run_sources` for B's runs. Run IDs of the two kinds are independently addressable. | 02 |
| `GET/POST /api/pipeline-runs[/{id}][/stop]` | Analysis-run list/detail/stop (+ `DELETE`) | Scrape-run list/detail/stop, carries source diagnostics + screenings | Keep A's routes for analysis. Collection gets `/api/collection-runs/...`. `GET /api/runs` lists both kinds, each with `kind`, `detail_path` and its own stop route; `GET /api/runs/lookup/{id}` resolves a bare id that may name either kind. | 03 / 06 ✅ |
| `/pipeline-runs` dashboard route | Analysis Runs page | Scrape runs page + RelevanceScreeningPanel | `/pipeline-runs` stays analysis (bookmarks preserved); collection runs at `/collection-runs/:id`; unified `/runs` list; `/runs/:id` redirects or offers a choice when both kinds share the id (legacy strata-scraper `/pipeline-runs/<id>` links meant collection runs - see `docs/phase-reports/phase-06.md`). | 06 ✅ |
| `/sources` dashboard route + `GET /api/projects/{id}/sources` | **Source intelligence**: per-project grouping of where articles came from, with trust tier/profile | **Crawl source management** (CRUD over `sources` table, `/api/sources`) | `/sources` = collection source management (strata-scraper's Source Manager, `sources.view`) with the `/api/sources` API (no path clash with `/api/projects/{id}/sources`); `/collection/sources` redirects there. The source intelligence page was removed from the dashboard; its API stays. | 03 / 06 ✅ |
| `/dashboard` route | Opinion intelligence dashboard (`/api/projects/{id}/intelligence`) | Aggregate summary (`/api/dashboard/summary`) | Keep A's dashboard; B's collection counts move into a Collection panel (`DashboardCollectionPanel.jsx`: worker health, last collection run, collected articles; hidden while collection is off and never used). `/api/dashboard/summary` not ported. | 06 ✅ |
| `POST /api/projects/suggest` | LLM metadata suggestion | LLM metadata suggestion **+ fxtwitter handle check (outbound)** | Keep A's behavior; B's grounded version is `POST /api/projects/{id}/discovery/metadata` (online-only), fxtwitter behind `PROJECT_DISCOVERY_VERIFY_X_HANDLES`. | 04 |
| relevance override | `POST /api/projects/{pid}/articles/{aid}/relevance-override` (by article id) | `POST /api/projects/{id}/articles/relevance-override` (by URL) | Keep A's article-id route; collection screening reuses `project_article_relevance`-style decisions keyed by article id. | 04 |
| relevance screening implementation | `relevance_screening.py` screens analysis scope (`pipeline_run_article_screenings` per analysis run) | `relevance_screening.screen_run_articles` per scrape run, can unlink/delete in `enforce` | Reconcile into one module; collection screening limited to eligible web material, never touches document evidence or other projects' links. | 04 |
| `/api/articles/import` | Not present (JSONL goes through document upload, `records.py`) | Background JSONL import job | Keep A's path; B's endpoint not ported. Scraper-format JSONL fixture tested through document upload. | 02 |
| `GET /api/articles*` visibility | Project-scoped | **No visibility check** on list/stats/export | Unified enforces project visibility. | 02 |
| `/api/competitor/*` | Document-driven studies (documents, analyze-documents, findings, analysis runs) | Discovery-driven studies (profile scrape, discovery jobs, accounts/channels, cultural analysis, schedule) — **no visibility checks** | Merge under one router, add visibility checks, keep study identity. | 05 |
| `competitors`, `business_profiles`, `competitor_findings` tables | Written by document analysis; findings generated | `competitors` + `competitor_accounts`, `name_translations`, `generated_language`; findings only read | Superset columns; one table each. | 05 |
| `story_groups` | Present | Present (global near-dup) | Same purpose; keep A's. | 02 |
| `articles` table | Analysis columns + document provenance (`source_url=document://...`, `source_provenance`, `published_original`, ...) | Collection columns (`search_vector`, `source_run_snapshot`, `pipeline_run_id` = scrape run) | Single `articles` (A's). `articles.pipeline_run_id` in B means *scrape* run; unified records first-seen collection run in collection tables, never in A's analysis FK. | 02 |
| `articles.store.save_articles` | Links only to the caller's project | Also infers links from `project_sources` by source URL | Unified ingestion links only to the explicit project of the collection run. | 02 |
| `projects` table | Analysis columns | Adds `repeat_*`, `next_run_at`, `ai_briefing_*`, `uses_default_sources`, embedding | Additive forward migrations onto A's `projects`. | 02 / 04 |
| settings storage | `runtime_settings` (+history), `GET/PATCH /api/settings[/{key}]` | `app_settings`, `/api/settings/apify`, `/api/settings/screening` | Port B's keys into `runtime_settings`; keep `/api/settings`. | 04 |
| Schema migrations | `0001_baseline` + 0002..0074 (gaps 0018, 0022, 0023) | Squashed `0001_baseline` + 0002..0013 | **A's lineage is canonical.** B's DDL re-expressed as new forward migrations from **0075**. B's version numbers never applied. | 02 |
| LLM provider default | `ollama` (local) | `openai`/`deepseek` (hosted) | Unified default stays `ollama`; hosted providers for collection/discovery are a separate, explicit opt-in (`DISCOVERY_LLM_PROVIDER`, which never moves analysis off `LLM_PROVIDER`). | 04 / 06 ✅ |
| i18n localStorage key | `strata.locale` | `strata.language` | Keep `strata.locale`. | 06 ✅ |
| Host ports | nginx 8213, adminer 8084 | nginx 8211, adminer 8083 | Unified: nginx **8313**, adminer **8184**. | 01 ✅ |

## 2. Permissions (RBAC)

| Permission | A | B | Unified | Phase |
|---|---|---|---|---|
| projects.view/create/update/delete/link_users | ✓ | ✓ | keep | — |
| articles.view/delete/import | ✓ (`import` UI-only in A) | ✓ (`import` enforced on `/api/articles/import`) | keep; `import` stays UI gate (upload needs `projects.update`) | 02 |
| pipeline.view/run/stop | ✓ | ✓ | keep for analysis | — |
| pipeline.delete | ✓ (migration 0004) | — | keep | — |
| competitors.view/manage/analyze | ✓ | ✓ | keep | — |
| users.*, roles.*, settings.view/update | ✓ | ✓ | keep | — |
| sources.view/create/update/delete | — | ✓ | add (collection source management) | 02 |
| collection.view/run/stop | — | (B uses pipeline.*) | add, granted like pipeline.* | 02 |
| verify.view/run/review | — | ✓ (0011) | added (`0081`) | 05 ✅ |

Default grants follow B for the added keys (editor: sources.*, verify.view/run/review; operator: sources.view, verify.view/run, collection.*; viewer: sources.view, verify.view, collection.view).

## 3. User-visible routes (dashboard)

| Route | Source | Destination | Phase |
|---|---|---|---|
| `/login` | A+B | keep | — |
| `/dashboard` | ⚠ | A's page + Collection panel | 06 ✅ |
| `/reports`, `/newspaper`, `/sunday-report` | A | keep | — |
| `/articles`, `/articles/:id` | A (B has `/articles` list) | A's page; origin filter (document/collected) and badge, provenance to collection run, "Check claims in Under Scope" | 03 / 06 ✅ |
| `/sources` | ⚠ | B's Source Manager (A's source intelligence page removed) | 06 ✅ |
| `/sources`, `/sources/new`, `/sources/:id/edit` (B) | B | `/collection` (phase 03: feeds listed, added and unlinked per project on the Collection page; a standalone source editor for the other types follows in 04) | 03 / 04 |
| `/actors`, `/incidents[/:key]`, `/map`, `/events` | A | keep | — |
| `/pipeline-runs[/:runId]` | ⚠ | A's analysis runs; legacy B links documented as ambiguous; the detail page names a collection run with the same id | 06 ✅ |
| (new) `/collection-runs/:runId`, `/runs`, `/runs/:runId` | — | collection run detail; combined runs list; id lookup | 03 / 06 ✅ |
| `/analysis` | A | keep | — |
| `/projects`, `/projects/new`, `/:id/edit`, `/:id`, `/:id/topics`, `/:id/evidence`, idea comparisons | A (B: projects + discovery wizard) | A's pages; add discovery + collection sources/schedule panel | 04 |
| `/workflow` | B | folded into project collection panel | 03 |
| `/news-collector`, `/news-collector/workflow` (+ `/briefing` redirects) | B | port | 04 |
| `/intelligence` | A | keep | — |
| `/competitors/...` | A+B ⚠ | merged; B's onboarding discovery + accounts + cultural analysis, A's documents/findings/reports | 05 |
| `/under-scope[/:id]` | B | port | 05 |
| `/admin/users`, `/admin/roles...`, `/admin/project-linkage...` | A+B | keep A | — |
| `/admin/settings` | ⚠ (A runtime settings; B Apify + screening cards) | A's page + B's cards behind online features | 04 |
| `/admin/event-types`, `/admin/scheduled-reports` | A | keep | — |

## 4. Backend API by feature

| Feature | A routes | B routes | Destination | Phase |
|---|---|---|---|---|
| Auth/session/CSRF | `/api/auth/*` (cookie `strata_session`, `strata_csrf`) | same shape | A | — |
| Users/roles/permissions | `/api/users*`, `/api/roles*`, `/api/permissions` | same | A | — |
| Projects CRUD | `/api/projects*` | same + `/discover`, `/{id}/sources` | A + B additions | 02 / 04 |
| Document upload/split/approve | `/api/projects/{id}/documents`, `document-articles/*`, `articles/manual` | — | A (unchanged) | — |
| JSONL handoff | via document upload (`records.py`, carries `source_run_snapshot`) | `GET /api/articles/export`, `POST /api/articles/import` | A's import; B-format export kept compatible | 02 |
| Collection sources | — | `/api/sources*`, `/api/sources/defaults` | `/api/sources` CRUD, `/api/projects/{id}/collection-sources[/{source_id}]`; default pack opt-in at `GET/POST /api/projects/{id}/collection-sources/defaults` (+ `GET /api/sources/defaults`), records `project_collection_settings.uses_default_sources`; dashboard `/sources` | 03 / 04 |
| Collection run start/stop | — | `POST /scrape`, `/api/pipeline-runs/{id}/stop` | `POST /api/collection-runs`, `/api/collection-runs/{id}[/stop]` | 03 |
| Source diagnostics | — | inside `GET /api/pipeline-runs/{id}` (`pipeline_run_sources`) | `collection_run_sources` in run detail; per source `GET /api/sources/{id}/diagnostics`, latest per source `GET /api/sources/last-outcomes` (visible projects only) | 03 / 04 |
| Relevance screening + overrides | per analysis run | per scrape run + URL override | reconciled | 04 |
| **Discovery** (keywords, hashtags, accounts, sources) | — | `POST /api/projects/discover` (LLM + Bing/DDG) | `POST /api/projects/{id}/discovery/{metadata,keywords,hashtags,accounts,sources}` (suggest only) + `.../discovery/accept`; 409 `collection_disabled` when off; search/URL resolution/GDELT/fxtwitter each opt-in (`PROJECT_DISCOVERY_*`) | 04 |
| AI News Collector | — | `/api/news-collector/*`, `/api/projects/{id}/news-collector*` | port, online-only | 04 |
| Collection scheduling | — | asyncio `scheduler_loop`, `claim_due_project` | worker-owned | 04 |
| Analysis runs | `POST /api/analysis-runs`, `/api/pipeline-runs*` | — | A | — |
| Evidence workspace, certainty, incidents, events, map, actors, predictions, newspaper, Sunday report, translations, copilot | A | — | A | — |
| **Scheduled reports** | `/api/admin/report-schedules*`, `report-scheduler` thread | — | A; stays independent of collection scheduling | 04 (independence) |
| **Competitor workflow A** (documents → naming → findings) | `/api/competitor/studies/{id}/documents`, `analyze-documents`, `analyze`, findings, reports, `competitor_analysis_runs` | — | keep | 05 |
| **Competitor workflow B** (profile scrape → discovery → accounts/channel validation → cultural analysis → schedule) | — | `/api/competitor/studies/{id}/profile` (POST scrapes), `discover`, `discover-accounts`, `accounts/*`, `cultural-analysis`, `schedule`, `translate-names` | port, online-only | 05 |
| **Under Scope** (media/claim verification) | — | `/api/verify/*` | ported: `/under-scope`, `/under-scope/:id`; local checks by default, external providers behind `VERIFY_EXTERNAL_PROVIDERS_ENABLED` + per-check opt-in (`docs/under-scope.md`) | 05 ✅ |
| Admin settings | `/api/settings*` | `/api/settings/apify[/pricing]`, `/api/settings/screening` | merged | 04 |
| Dashboard summary | `/api/projects/{id}/intelligence` | `/api/dashboard/summary` | A | 06 |
| Health | `/api/health` | `/api/health` | A + worker health | 04 / 06 |

## 5. Jobs and background work

| Job | Source | Mechanism today | Destination | Phase |
|---|---|---|---|---|
| Analysis run | A | BackgroundTask / daemon thread, `ANALYSIS_CONCURRENCY` pool, in-memory cancel flag | keep | — |
| Competitor analysis run | A | BackgroundTask, DB-backed cancel | keep | — |
| Report scheduler | A | `report-scheduler` daemon thread, claim via unique index on `report_schedule_runs` | keep, independent | — |
| Summary/page exports, location backfill | A | in-memory job registries | keep | — |
| Newspaper / predictions / Sunday report generation | A | DB rows + heartbeat threads | keep | — |
| Scrape run | B | `scrapy crawl source_rss` subprocess, in-memory process table + cancel set | optional **collection worker** with durable DB job claim | 03 |
| Collection scheduler | B | asyncio loop + atomic `claim_due_project` | worker-owned, same atomic claim, stale/interrupted handling | 04 |
| News Collector | B | thread inside scrape run or `pipeline='briefing'` run | worker job | 04 |
| Competitor discovery / account discovery | B | in-memory `JobRegistry` | worker job | 05 |
| Under Scope media/claim jobs, media purge | B | BackgroundTasks, `fail_stale_running` at startup | ported; startup fails only rows idle past `VERIFY_STALE_MINUTES` | 05 ✅ |

## 6. Data tables

A's tables (see `backend/schema.sql` and `backend/migrations/0002..0074`) are canonical and unchanged. B-only tables, and where they land:

| B table | Purpose | Destination | Phase |
|---|---|---|---|
| `sources` | crawl targets (`source_type` rss/web/keyword/hashtag/username/social, unique url) | new table, forward migration | 02 |
| `project_sources` | project↔source links | new table | 02 |
| `pipeline_runs` (scrape/briefing) | scrape runs | `collection_runs` | 02 |
| `pipeline_run_sources` | per-source outcome + diagnostics | `collection_run_sources` | 02 |
| (none) | per-article collection observations | `collection_observations` (new) | 02 |
| `project_article_relevance` | cached screening decisions + manual overrides | reconcile with A's screening tables | 04 |
| `pipeline_run_article_screenings` | per-run screening audit | ⚠ exists in A for analysis runs; collection screenings get their own table | 04 |
| `briefing_runs`, `briefing_items` | News Collector | port | 04 |
| `app_settings` | Apify/screening overrides | → `runtime_settings` | 04 |
| `competitor_accounts`, `cultural_analyses` | competitor workflow B | port | 05 |
| `media_assets`, `verification_requests`, `verification_usage` | Under Scope | ported (`0081`), plus append-only `verification_reviews` and `verification_requests.article_id`/`use_external_providers`/`external_calls` | 05 ✅ |
| `projects.repeat_*`, `next_run_at`, `ai_briefing_*`, `uses_default_sources` | scheduling/News Collector settings | additive columns | 02 / 04 |
| `articles.search_vector` | generated tsvector | optional, additive | 04 |

## 7. Migrations

- A: `migrate.py` forward-only, `schema_migrations(version, checksum)`, baseline `0001_baseline` = `schema.sql` (re-applied on checksum change), files `0002`..`0074`, gaps 0018/0022/0023, drift on edited applied files is an error.
- B: same runner design, squashed baseline + `0002`..`0013`.
- Unified: A's runner and lineage. New work appends from `0075`. B's numbered files are not imported; their DDL is restated as unified migrations. A database migrated by B's runner is never pointed at this app; legacy data comes in through the phase 07 tool.

## 8. Runtime assets

| Asset | A | B | Unified |
|---|---|---|---|
| `storage/prompts/` | 36 prompts | B's prompt set (discovery, News Collector, verify, profile, cultural analysis) | A's; B's added per phase |
| `storage/project_documents/`, `competitor_documents/`, `scheduled_reports/` | ✓ | — | keep |
| `storage/runs/`, `storage/logs/` | (gitignored) | scrape temp dirs, logs | keep |
| `storage/verify/` | — | Under Scope media | added (05, gitignored) |
| `storage/map-tiles/`, `geo-downloads/` | ✓ | — | keep |
| `services/sources/default_sources.json` | — | default source pack | port (03/04) |
| Models | bge-m3, mDeBERTa classifier, language detector, optional reranker, Ollama chat model, Tesseract eng+ara | bge-m3, optional reranker, hosted LLM | A's set |
| Compose | db, adminer, backend, ollama, ollama-pull, frontend, nginx | db, adminer, backend (+ffmpeg), frontend, nginx | A's + `collector` (profile `online`), `compose.offline.yaml` (no egress), healthchecks on every service, `STRATA_*` env/storage/ports; backend image with ffmpeg + local Under Scope extras (06 ✅, `docs/deployment.md`) |
| Ports / volumes / project name | 8213/8084, `pgdata18`, `hf-cache`, `ollama-data` | 8211/8083, `pgdata`, `hf-cache` | `strata-unified`: 8313/8184, `unified-pgdata`, `unified-hf-cache`, `unified-ollama-data` |

## 9. Outbound network surface (B features that send data out)

Everything here is **off** in the default (document-only) configuration and only reachable through explicitly enabled online features (phases 04/05/06): Scrapy crawls of configured sources; Google News RSS / GDELT (project keywords); Apify (handles, hashtags, token); Reddit; Telegram `t.me/s`; fxtwitter; Bing/DuckDuckGo HTML search for discovery; hosted LLMs for discovery/News Collector/profile/cultural analysis; Yahoo Finance indicators; Sightengine/Hive (media bytes), Google Vision/SerpAPI (images), Google Fact Check (claim queries); user-supplied URLs (yt-dlp). A's only outbound paths remain the configured LLM, opt-in HF inference, and operator-run dataset/gazetteer scripts.

## 10. Known issues found during inventory

- B: no project-visibility check (closed in 02/05/06; 06 sweeps every GET route in `test_unified_access.py`) on `/api/articles`, `/api/articles/stats`, `/api/articles/export`, `/api/pipeline-runs`, `/stop`, `/scrape`, and every `/api/competitor/*` route. Must not be carried over.
- Both: in-memory cancel sets/job registries assume a single backend process. The collection worker (03/04) uses DB-backed claims instead.
- A: `OLLAMA_CHAT_MODEL` defaults disagree (still open after 06) (`Qwen/Qwen3-8B` in config/.env.example vs `llama3.1` in compose `ollama-pull` fallback).
- A: `articles.import` permission is enforced only in the UI.

## 11. Status by phase

| Phase | Branch | State |
|---|---|---|
| 01 bootstrap | `feature/phase-01-bootstrap` | done |
| 02 persistence / ingestion contract / RBAC | `feature/phase-02-data-contract` | done - `docs/data-contract.md` |
| 03 RSS collection → analysis | `feature/phase-03-rss-workflow` | done - `docs/collection.md`. Feeds (`rss`/`web`) per project on `/collection`, `POST /api/collection-runs` queues, the `collector` worker (compose profile `online`, `backend/collector/`) claims and crawls, `/collection-runs/:id` shows per-source outcomes, the article page shows provenance. Analysis still starts from Analysis Runs. |
| 04 collection operations | `feature/phase-04-collection-ops` | done - `docs/collection.md`, report `docs/phase-reports/phase-04.md`. Every strata-scraper source type in `SourceSpider` (each provider behind its own setting), `source_types.py` validation; worker-owned scheduling with an atomic due claim (`schedule.py`), one active run per project, worker heartbeats and `GET /api/collection/health`, stale-run recovery, retry of failed sources; collection relevance screening (observe/enforce/off) protecting human decisions, uploads, reviewed documents and evidence; AI News Collector as a run step (`services/news_collector/`, `/news-collector`); project discovery and the default source pack (opt-in), source diagnostics, `/collection/sources`. Scheduled reports stay independent. |
| 05 competitors + Under Scope | `feature/phase-05-competitors-verification` | done - `docs/competitors.md`, `docs/under-scope.md`, report `docs/phase-reports/phase-05.md`. Collected articles as competitor evidence with origin/scope/review on every citation and independent-origin counts (`0080`); strata-scraper's online competitor workflow behind `COLLECTION_ENABLED` + `PROJECT_DISCOVERY_*`: website profile scrape, DB-backed discovery jobs, channels that become project-linked sources when validated, cultural analysis, study schedule (`0082`). Under Scope: `docs/under-scope.md`. Media and claim checks run locally (forensics, C2PA/EXIF, hashes, the projects' own articles, the configured LLM); every external provider needs the master switch, its own setting and the check's explicit opt-in, and each check records which providers got what. Visibility: owner, project members, reviewers (`verify.review`). |
| 06 unified dashboard + deployment | `feature/phase-06-dashboard-deployment` | done - `docs/deployment.md`, report `docs/phase-reports/phase-06.md`. Project visibility on every unscoped article/run route (a sweep test over every GET route), article origin filter, unified Runs (`/api/runs`, `/runs`, `/runs/:id` for ids both kinds share; `/pipeline-runs` stays analysis), permission-gated navigation and routes, `/collection/sources` beside `/sources`, dashboard Collection panel, competitor study schedule UI, article → Under Scope claim check; outbound audit (document-named competitors kept out of bulk channel search, `DISCOVERY_LLM_PROVIDER`, redirect/credential hardening); `compose.offline.yaml` (no egress), healthchecks for every service, `STRATA_*` env/storage/ports, collector image with its crawler and prompts, Under Scope local extras + ffmpeg in the backend image, `scripts/provision_models.py`. Both configurations accepted on disposable stacks (36/36 each); a real local-model run awaits a normal connection. |
| 07 legacy-data migration | `feature/phase-07-legacy-migration` | tool done and rehearsed on synthetic data - `docs/migration.md`, report `docs/phase-reports/phase-07.md`. `python -m migration_tool` dry-run/apply/resume/reconcile with a ledger (`0083`), explicit resolutions for ambiguous users/projects, no permission widening, schedules off, no secrets, sha256-verified files. Acceptance on real operator backups still outstanding (listed in `docs/migration.md`). |
| 09 one Run section | `feature/phase-09-unified-run` | in review - `docs/collection.md` ("One Run section"). `/runs` starts and lists every run (`POST /api/runs`: full / collect only / analyze only, re-analyze everything); the analysis run is the run, linked to its collection run (`0084`), adopted and driven by `services/pipeline/unified_run.py`; schedules now collect and analyze; collection `enforce` retired, analysis gate defaults to `enforce` (skip, keep); sidebar "Analysis Runs" removed, `/pipeline-runs` redirects, `/collection-runs/:id` redirects. |
