# Phase 06 - unified dashboard and deployment: verification report

Branch `feature/phase-06-dashboard-deployment`, built on phase 05 (`af9810e`).
Local only: the `origin` remote exists, nothing was pushed, no PR opened.
Guide: `docs/deployment.md`.

## What landed

| Part | Where |
|---|---|
| Project visibility on every unscoped article/run route: article ids, `/api/articles/stats`, `/api/analysis/status`, `/api/articles/analysis-errors`, `/api/pipeline-runs` list/detail/stop/delete, reanalyze/batch analyze | `services/auth/authz.py`, `main.py`, `articles_query.py`, `pipeline_runs.py` |
| Article origin filter (`origin=document\|collected`) on the list and export, with an `origin` field on each row; the Articles page filter, chip and badge | `services/articles/article_origin.py`, `ArticlesPage.jsx`, `articles/OriginBadge.jsx` |
| Unified Runs: `GET /api/runs` (both kinds, typed, permission-filtered per kind) and `GET /api/runs/lookup/{id}`; `/runs` page; `/runs/:id` resolver; same-id note on the analysis run page | `services/pipeline/runs_api.py`, `RunsPage.jsx`, `RunLookupPage.jsx`, `PipelineRunDetailPage.jsx` |
| Permission-gated navigation and routes; "Access denied" on a deep link; home = first allowed page | `Sidebar.jsx`, `routes/RouteGuards.jsx`, `App.jsx` |
| `/collection/sources` in the sidebar beside `/sources` (source intelligence); Collection panel on the dashboard | `Sidebar.jsx`, `collection/DashboardCollectionPanel.jsx` |
| Competitor study schedule UI (carried over from phase 05) | `CompetitorOnlinePanel.jsx`, `collection/CollectionScheduleCard.jsx` |
| Article → Under Scope claim check link (carried over from phase 05) | `ArticleDetailPage.jsx`, `lib/underScope.js` |
| English/Arabic labels for all of the above | `i18n/locales/{en,ar}/*.json` |
| Outbound-input audit fixes (below) | `config.py`, `competitor_llm.py`, `competitor_discovery.py`, `competitor_api.py`, `llm_client.py`, `social_sources.py`, `news_collector/fetcher.py`, `verify/*` |
| Deployment: `compose.offline.yaml`; `STRATA_*` env file, storage and ports; healthchecks for backend, collector, frontend and nginx; Adminer on 127.0.0.1; image build switches (the collector image had no scrapy because `INSTALL_COLLECTOR` was ignored); Under Scope's local extras and ffmpeg in the image; CPU torch; `scripts/provision_models.py`; `collector/healthcheck.py`; `.env.online.example` | `compose.yaml`, `compose.offline.yaml`, `backend/Containerfile`, `nginx/default.conf`, `docs/deployment.md` |

No migration in this phase.

## Legacy links

- `/pipeline-runs/<id>` is the **analysis** run, as it was in data-analysis, so those bookmarks still work.
- In strata-scraper the same path meant a **scrape** run, which is now a collection run at `/collection-runs/<id>`. The two id spaces are independent: an old strata-scraper link opens the analysis run with that id if one exists, and otherwise "not found".
- `/runs/<id>` is the unambiguous form. It redirects when one kind has the id and offers both when they share it.
- The analysis run page also says when a collection run has the same id, and links to it.

## Outbound-input audit

Every path that sends data off the machine was read. The question for each was: could uploaded text, evidence, private prompts or credentials reach it without an operator enabling that feature?

| Path | Finding | Action |
|---|---|---|
| Bulk channel search (`POST .../competitors/discover-accounts`) | It sent every tracked competitor, including those named only from uploaded documents, to search engines | **Fixed.** Document-named competitors are searched only when picked by id. A document competitor's website account starts `pending`, never auto-validated. |
| Hosted discovery model | Setting `COMPETITOR_ANALYSIS_LLM_PROVIDER` to a hosted provider to get hosted discovery also moved document-side competitor work (splitting, naming, findings) to it | **Fixed.** New `DISCOVERY_LLM_PROVIDER` applies to the online discovery calls only. Analysis and the competitor document calls keep their local provider. |
| `llm_client` errors | Error messages echoed the provider URL with its query string, where some providers put keys; redirects were followed with the Authorization header | **Fixed.** Query stripped; `allow_redirects=False`. |
| Reddit OAuth URLs | Host check by substring | **Fixed.** Exact `reddit.com` / `*.reddit.com` host and absolute path. |
| News Collector page fetch | Redirects followed without the SSRF check on each hop | **Fixed.** Manual redirects, `is_url_safe` per hop (max 5). |
| Under Scope detector / reverse search | Exception text logged (could include provider URLs with keys) | **Fixed.** Class name only. |
| `scrapy` minimum | 2.11.0 kept Authorization across cross-domain redirects | **Fixed.** `scrapy>=2.11.1`. |
| Project discovery | Sends the project's name/description/keywords to the configured or discovery LLM and, if enabled, search engines | By design (documented); only with `COLLECTION_ENABLED` |
| `NEWS_COLLECTOR_DEEPSEEK_*_URL` | `DEEPSEEK_API_KEY` goes to whatever host these env vars name | Operator config, left; noted |
| `googlenewsdecoder` | No request timeout of its own | Open; collector-only |
| yt-dlp | Replays request headers across redirect hops | Open; behind three opt-ins, not installed by default |
| Under Scope claim judging | Sends local evidence (from the user's projects) to the **app** LLM | Same host as analysis; acceptable |
| `requests` | 2.32.4 fixes a .netrc credential leak | Suggested floor, not changed |

Tests: `tests/test_outbound_boundaries.py`, `tests/integration/test_competitor_online_workflow.py` (two new).

## Acceptance checks

| Requirement | Test or manual run |
|---|---|
| Sign-in; one login across all modules | `integration/test_unified_access.py::test_one_login_reaches_every_module`; manual (below) |
| Project switching; API enforcement | `test_every_get_route_hides_an_unlinked_project`, `test_unscoped_lists_and_counts_cover_only_visible_projects`, `test_admin_still_sees_every_project` |
| Permission-hidden navigation | `dashboard/src/components/UnifiedShell.test.jsx` (hidden items, Access denied on deep link); `test_runs_view_respects_kind_permissions_and_visibility` |
| Article filter by origin | `test_article_origin_filter`; manual (below) |
| Run cancellation and deep links with colliding ids | `test_runs_view_keeps_colliding_ids_apart`; `UnifiedShell.test.jsx` (lookup chooser/redirect, stop goes to the collection route only) |
| Arabic RTL navigation | `UnifiedShell.test.jsx` (Arabic, `dir=rtl`, new entries); manual (below) |
| Existing scheduled report | manual (below) |
| Local analysis keeps its provider with hosted discovery | `tests/test_outbound_boundaries.py` (subprocess config resolution + call routing); manual (below) |
| Worker health | `integration/test_collector_healthcheck.py`; manual (below) |
| Both configurations on disposable volumes; document-only analysis with no network | manual (below) |

## Commands and results (2026-12-09)

Backend, from `backend/`, on a freshly created database:

```
TEST_DATABASE_URL=postgresql://strata_unified:strata_unified@127.0.0.1:55433/strata_unified_test_p06 python -m pytest tests -q -p no:cacheprovider -rf
```

| Command | Result |
|---|---|
| backend suite | **2617 passed, 10 failed** in 8 min. All 10 failures are known baselines: `test_map_data` MapAndEvidenceAgree (7), `test_geo_gazetteer` LevelConstraint (1), `integration/test_remove_article_from_project` (2) |
| `npx vitest run` (from `D:\`, PowerShell) | **4 failed**, all baseline: DashboardOverview 1, NewsMapPage 2, ImportOptionsModal 1. In the full run, 7 files hit "Failed to start forks worker" while a container build loaded the machine; rerun alone they gave 171/175 with the same baseline failures (NewsMapPage alone: 2). New: `UnifiedShell.test.jsx` (7) |
| `npx vite build` | builds |
| `npx eslint .` | 33 errors / 7 warnings, the baseline; new files clean |
| `podman compose ... config -q` (both configurations) | valid |

### Both configurations against disposable stacks

Each stack ran from a clean worktree of the branch under its own compose project, with:
- its own env file, storage copy and volumes, removed afterwards with `down -v`;
- its own ports, clashing with neither 8211/8083, 8213/8084 nor 8313/8184.

| | Document-only (`su-p06-doc`) | Online (`su-p06-online`) |
|---|---|---|
| Command | `-f compose.yaml -f compose.offline.yaml` | `--profile online` |
| Ports | 8413 / 8414 | 8423 / 8424 |
| Health | db, backend, frontend, nginx, ollama all `healthy`; nginx started only after the backend's `/api/health` passed | same, plus `collector` `healthy` ("worker … idle, last beat 1s ago"), started only after a healthy backend |
| Egress from backend | none: `pypi.org` does not resolve, `1.1.1.1` unreachable; `ollama:11434` reachable | allowed (collector profile) |
| Driver (`acceptance.py`; script, logs and stub kept outside the repo in `D:/tmp/su-p06-data`) | **36/36** | **36/36** |

The driver logs in through nginx as a bootstrap admin and as a `viewer` linked to one project. It checks:
- sign-in, and that an unauthenticated call is refused;
- one session answering 200 from projects, articles, intelligence, runs, collection health, competitors, Under Scope, scheduled reports, settings, event types, map, incidents and News Collector;
- project switching: the viewer sees only the linked project, and the hidden project's intelligence, documents and map routes answer 404;
- API enforcement: the viewer gets 403 on settings, scheduled reports, starting a run and stopping a run;
- the origin filter (`document`, `collected`, and a bad value giving 400);
- an analysis run listed as `analysis` in `/api/runs`, with lookup resolving it;
- the seeded scheduled reports. On each stack, the existing `incidents_daily` schedule was enabled for a project in Arabic and run with Run now. A 155 KB PDF was generated and downloaded.

Document-only:
- an uploaded article was analyzed to `success` (1 analyzed, 0 failed) with no egress.
- Collection was `disabled`, and `POST /api/collection-runs` answered 409.

Online:
- An analysis run was stopped and ended `cancelled`.
- Collection health was `ok` with one live worker.
- A real collection run was queued and claimed; it ended `no_sources`, as expected with no source linked.

Colliding ids, live. On the online stack, a collection run was inserted with the same id as an analysis run:
- `/api/runs/lookup/<id>` answered `ambiguous: true` with `/pipeline-runs/<id>` and `/collection-runs/<id>`;
- `/api/runs` listed both, each with its own status;
- each detail route returned its own run;
- stopping through the collection route cancelled only the collection run;
- `/runs/<id>`, `/pipeline-runs/<id>` and `/collection-runs/<id>` were all served by the SPA.

The analysis run was already cancelled at that point, so `test_runs_view_keeps_colliding_ids_apart` is what proves a stop leaves an *active* same-id run alone.

Local analysis keeps its provider with hosted discovery. Inside the online backend, with `DISCOVERY_LLM_PROVIDER=openai`:
- `LLM_PROVIDER` stayed `ollama` (`http://ollama:11434/...`), and so did the competitor document provider;
- only `competitor_llm.model_name(online=True)` and `discovery_llm_overrides()` resolved to OpenAI.

Arabic RTL navigation and permission-hidden navigation are covered by `UnifiedShell.test.jsx`. The acceptance stacks had no browser.

### What the acceptance runs could not use, and why

The network delivered about 3 KB/s during this session, measured from the host and from the Podman VM alike. At that rate the full image build could not finish:
- apt with ffmpeg, plus CPU torch;
- the Ollama image (3.3 GB);
- a chat model;
- the language-detection model.

So the stacks ran on substitutes:
- **Images.** The branch's backend code was layered over the user's already-built `strata-unified-backend` image, which has no torch or ffmpeg. For the collector image, scrapy and its dependencies were borrowed from the cached `strata-scraper-backend` image. The compose files, healthchecks, networks, ports, env files and storage were the branch's own. The branch's `backend/Containerfile` itself was **not** built end to end; its build reached the apt step before it was stopped.
- **The local LLM.** A stub OpenAI-compatible server on the internal network answered as `ollama`, returning a fixed schema-valid reply. So "a document-only analysis completes with external network access disabled" is verified for the plumbing: every stage ran, the run finished `success`, and nothing left the network. It is **not** verified with a real local model. That check still needs a provisioned Ollama model (`ollama-pull`) and `scripts/provision_models.py` on a normal connection.
- **HF models.** Nothing was provisioned. With `HF_HUB_OFFLINE=1`, the embedding model failed at load with "outgoing traffic has been disabled" and the run carried on without embeddings. That is the intended behavior of the offline override.

The Podman machine was also restarted from outside this session partway through. That killed one build and the test database, and both were rerun.

## Found during acceptance

- The collector image never had scrapy: `backend/Containerfile` ignored `INSTALL_COLLECTOR`. Fixed.
- The collector had no `storage/prompts`, so a News Collector step in the worker would refuse to run ("Missing news collector prompt"). Fixed: `storage/prompts` is now mounted read-only into the collector, and nothing else of `storage/`.

## Open issues

- A real local-model run of the network-locked configuration, and a full build of `backend/Containerfile` with its new build args, are still to do on a normal connection (see above).
- `OLLAMA_CHAT_MODEL` defaults still disagree (`Qwen/Qwen3-8B` in config/.env.example vs `llama3.1` in `ollama-pull`).
- Outbound items left open in the audit table: `googlenewsdecoder` timeout, yt-dlp header replay, and a `requests>=2.32.4` floor.
- Under Scope's yt-dlp is behind `INSTALL_YTDLP` and not in the default image.
- The fixed-host providers (Apify, fxtwitter, GDELT, Yahoo) still bypass the SSRF middleware. Their hosts are fixed in code, so they are not reachable from user input.
