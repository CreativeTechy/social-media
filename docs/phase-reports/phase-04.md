# Phase 04 - collection operations: verification report

Branch `feature/phase-04-collection-ops` (local only; no remote, nothing pushed).
Built on phase 03 (`377252d`). Operator guide: `docs/collection.md`.

## What landed

| Area | Where |
|---|---|
| Base migration: all source types, schedule/News Collector settings, run options, screening audit | `0076_collection_operations.sql` |
| News Collector tables | `0077_news_collector.sql` |
| One active run per project, worker registry | `0079_collection_worker_health.sql` |
| Every strata-scraper source type (rss, web, keyword, hashtag, username, tweet, reddit, telegram, facebook, instagram, linkedin, threads), each provider off until its own setting/credential is set; per-source outcomes and diagnostics; date window and timezone handling | `backend/collector/spiders.py`, `collector/providers/`, `collector/diagnostics.py`, `services/collection/source_types.py` |
| Worker-owned scheduling with an atomic due claim (`for update skip locked` CTE in the same transaction as the run) | `services/collection/schedule.py`, `collector/worker.py` |
| Heartbeats, stale-run and dead-worker recovery, cancellation mid-crawl, retry of failed sources | `collector/worker.py`, `services/collection/runs_store.py`, `POST /api/collection-runs/{id}/retry` |
| Worker health | `collection_workers`, `GET /api/collection/health`, Collection page banner |
| Relevance screening of collected articles (observe / enforce / off) with protections and an audit | `services/collection/screening.py`, `collection_run_screenings`, run page |
| AI News Collector as a collection-run step | `services/news_collector/`, `/news-collector` |
| Project discovery (metadata, sources, keywords, hashtags, accounts), opt-in default source pack, source diagnostics, source management page | `services/projects/project_discovery*.py`, `services/collection/default_sources.py`, `/collection/sources` |
| Dashboard | Collection page (health, schedule, News Collector option, discovery), run detail (retry, screening audit, stages), sources page, News Collector page; en + ar |

Scheduled PDF reports (`report_schedules`) are untouched and run independently
of collection scheduling. With `COLLECTION_ENABLED=false` (the default) no
collection, discovery or News Collector code reaches the network.

## Acceptance checks

| Requirement | Test |
|---|---|
| Scheduled run with competing claims | `test_collection_operations.py::TestScheduling` (5 threads and 2 workers -> exactly one run; rescheduled) |
| Cancel mid-crawl | `TestCancellationAndRecovery::test_stop_mid_crawl_kills_it_and_nothing_lands_after` (subprocess killed, nothing ingested after Stop) |
| Restart recovery | `TestCancellationAndRecovery` (dead worker's run reclaimed; crash between claim and queue keeps the project due) |
| Failing + successful source | `TestPartialAndRetry` (partial run, retry covers only the failed source, permission checked) |
| News Collector with recorded responses | `test_news_collector.py` (step end to end) and `TestThroughTheWorker` (real worker claims and runs it) |
| Rejected URL shared by two projects | `TestCollectionScreening` (unlinked from one project; the other keeps its link, analysis and evidence) |
| Previously reviewed upload / human decision | `TestCollectionScreening` (protected, recorded as `protected`) |
| Correct project keeps its evidence | `TestCollectionScreening` (evidence relationship intact) |
| Disabling the worker leaves local analysis usable | `TestDisabled`, `test_collection_rss_workflow.py` disabled case, `TestThroughTheWorker::test_worker_with_collection_disabled_never_reaches_the_step` |
| Every provider gated, no network in tests | `test_collector_providers.py`, `test_collector_spider.py`, `test_collection_source_types.py` (recorded fixtures; network calls raise) |
| Discovery gated and permission-checked | `test_project_discovery.py`, `integration/test_project_discovery_api.py` |

## Commands and results (2026-12-08)

From `backend/`, with a scratch Postgres (`TEST_DATABASE_URL=postgresql://strata_unified:strata_unified@127.0.0.1:55433/strata_unified_test`):

```
python -m pytest tests -q -p no:cacheprovider -rf
```

**2443 passed, 11 failed, 424 subtests passed** (15 min 46 s). Ten failures are
the known baseline, identical on `main`:

- `test_map_data.py::MapAndEvidenceAgreeTests` (7)
- `test_geo_gazetteer.py::LevelConstraintTests::test_the_database_accepts_every_level_the_gazetteer_produces`
- `integration/test_remove_article_from_project.py` (2)

The eleventh, `test_articles_export_routes.py::test_the_response_is_one_json_object_per_line`,
was test pollution (fake rows enriched from `article_origins` left by earlier
integration tests); fixed in `281f817`, now 6/6 passed.

From `dashboard/`:

| Command | Result |
|---|---|
| `npx vite build` | builds |
| `npx vitest run` | 674 passed, 5 failed: 4 baseline (DashboardOverview 1, NewsMapPage 2, ImportOptionsModal 1); SourcesPage timed out while the backend suite ran alongside and passes alone (6/6) |
| `npx vitest run src/components/Collection* src/components/NewsCollectorPage.test.jsx` | 39 passed |
| `npx eslint .` | 33 errors / 7 warnings, the same set as `main` (inherited code); every new file is clean |

## Open issues and follow-ups

- **Provider requests bypass the Scrapy SSRF middleware.** GDELT, Apify,
  fxtwitter, the Reddit token request and the Google News decoder use
  `requests` against fixed provider hosts.
- **Fixture-only provider coverage.** No provider has been exercised with
  real credentials; that needs an operator with accounts.
- **Stop-mid-crawl timing.** The test failed once in a full run under heavy
  load and passed on rerun and in the final full run. It is timing-sensitive
  by nature (subprocess kill within 20 s).
- **Discovery duplicates.** Accepting the same discovery suggestion twice
  should be checked once more: `source_types.prepare()` normalizes URLs on
  create, and the existing-source lookup must use the same normalized URL.
- **Collected-account failure handling.** Automatically disabling failing
  competitor accounts (strata-scraper's `disable_failing_accounts`) belongs
  with the competitor port in phase 05.
- **Relevance cache.** News Collector candidate screening does not write the
  article relevance cache.
- **Phase 01 smoke test.** The API smoke test on a fresh database (upload a
  JSONL file) is still to be recorded.
