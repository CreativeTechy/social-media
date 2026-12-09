# Phase 05 - competitors and Under Scope: verification report

Branch `feature/phase-05-competitors-verification` (local only; no remote,
nothing pushed), built on phase 04 (`5ec0795`). Guides: `docs/competitors.md`,
`docs/under-scope.md`.

## What landed

| Part | Where | Migration |
|---|---|---|
| Collected articles as competitor evidence (opt-in per run), origin/scope/review on every citation, independent-origin count, citations endpoint, run-dialog option and report badges | `services/competitors/evidence_scope.py`, `competitor_analysis.py`, `competitor_api.py`, `CompetitorRunAnalysis.jsx`, `CompetitorReportPage.jsx` | `0080` |
| Under Scope media and claim checks: local forensics/C2PA/EXIF/hashes, local-corpus claim evidence, history, reviewer overrides (append-only), quotas, provider settings, owner/project/reviewer visibility, stored-media checks | `services/verify/`, `/api/verify`, `/under-scope` | `0081` |
| strata-scraper's online competitor workflow: website profile scrape, DB-backed discovery jobs, channels that become project-linked sources when validated, failing-account disabling, cultural analysis, study schedule | `services/competitors/competitor_discovery.py`, `channel_finder.py`, `CompetitorOnlinePanel.jsx` | `0082` |

Defaults stay offline:
- Competitor discovery, channel finding and the website scrape answer 409 `collection_disabled` unless `COLLECTION_ENABLED` is on, and each network tier follows its `PROJECT_DISCOVERY_*` switch.
- Under Scope sends nothing to an external provider unless three things hold: `VERIFY_EXTERNAL_PROVIDERS_ENABLED`, the provider's own setting, and the check's own "use external providers" box, which is unticked by default.
- The Under Scope verdict never writes `evidence_provenance_reviews`, so it stays separate from the analyst's evidence assessment.
- Every competitor and verify route checks project visibility. strata-scraper's competitor routes had no such checks, and its Under Scope leaks (corpus evidence, `previous_checks`) are closed.

## Acceptance checks

| Requirement | Test |
|---|---|
| Finding from an approved document and collected sources; both citations open; independent origins counted | `integration/test_competitor_collected_evidence.py::test_finding_from_a_document_and_collected_sources_counts_independent_origins` |
| Exclusion | `...::test_an_excluded_collected_article_drops_out_and_its_old_citation_says_so` |
| Rejected mirror stays excluded after re-sync | `...::test_a_rejected_mirror_stays_excluded_after_resync_even_when_collected` |
| Under Scope owner / project member / unrelated user / reviewer | `integration/test_verify_api.py::test_visibility_matrix`, `..._cannot_delete_someone_elses_check` |
| Direct access to stored media | `test_stored_media_is_not_reachable_by_path_or_hash` |
| Explicit action before any external provider | `test_no_provider_call_without_the_requests_opt_in`, `test_master_switch_off_means_no_provider_call_even_when_asked` |
| Deterministic media and claim checks with provider fixtures | `tests/test_verify.py` (87), `tests/fixtures/verify/` |
| Quotas, override history | `test_quota_and_reviewer_exemption`, `test_override_history_is_append_only` |
| Online competitor workflow (visibility, gating, source linking) | `integration/test_competitor_online_workflow.py`, `test_competitor_channel_finder.py`, `test_competitor_discovery.py` (40) |

## Commands and results (2026-12-09)

Backend, from `backend/`, on a freshly created database:

```
TEST_DATABASE_URL=postgresql://strata_unified:strata_unified@127.0.0.1:55433/strata_unified_test_p05 python -m pytest tests -q -p no:cacheprovider -rf
```

**2592 passed, 10 failed, 424 subtests passed** (9 min 14 s). The 10 failures
are the known baseline, the same as on `main`:
- `test_map_data.py::MapAndEvidenceAgreeTests` (7)
- `test_geo_gazetteer.py::LevelConstraintTests` (1)
- `integration/test_remove_article_from_project.py` (2)

Dashboard, from `dashboard/`:

| Command | Result |
|---|---|
| `npx vitest run` | 697 passed, 4 failed (baseline: DashboardOverview 1, NewsMapPage 2, ImportOptionsModal 1) |
| `npx vite build` | builds |
| `npx eslint .` | 33 errors / 7 warnings, the same set as `main`; new files clean |

## Open issues

- **Under Scope jobs run in-process** as BackgroundTasks, as in strata-scraper. If the backend restarts mid-check, the row stays until `VERIFY_STALE_MINUTES` and is then marked interrupted.
- **Optional extras are not in the default image.** c2pa-python, trafilatura, yt-dlp and ffmpeg (`requirements-verify.txt`) are missing, so those signals show as "unavailable". Phase 06 decides whether to add them.
- **No provider tried with real credentials.** Sightengine, Hive, Google Vision, SerpApi, Fact Check, GDELT, search engines and fxtwitter are exercised only against fixtures.
- **Onboarding wizard not rewired.** The online competitor workflow lives on the study workspace (`CompetitorOnlinePanel`), and the study schedule has an API but no UI yet.
- **No "fact-check this" link from articles.** The Under Scope start page already accepts `?tab=claim&claim=…&article_id=…`; nothing links to it yet.
- **Timing-sensitive test.** `test_collection_operations::test_stop_mid_crawl…` failed once in an agent's full run under load and passed on rerun and in the final run.
