# Competitor studies

A competitor study is a project with `mode = 'competitor'`. It has two ways of getting competitors and evidence:

- **Documents (offline, the default).** Upload documents, the local model splits them into articles, `document_analysis.py` names the companies they are about and tracks each one, and `competitor_analysis.generate_findings` writes findings. Nothing leaves the machine except calls to the configured LLM.
- **Online workflow (phase 05, opt-in).** Ported from strata-scraper: read the business's own website, discover competitors, find and validate their channels, which then become collection sources for the study. Every step that reaches the network is gated twice: `COLLECTION_ENABLED` (off by default) and the matching `PROJECT_DISCOVERY_*` tier.

## What sends what where

| Step | Network | What leaves the machine |
|---|---|---|
| Business profile, typed (`POST .../profile`) | none | profile text goes to the competitor LLM |
| Website scrape (`POST .../profile/scrape`) | the business's own website, up to 6 pages (`PROJECT_DISCOVERY_RESOLVE_URLS` not needed: it is an explicit action, but `COLLECTION_ENABLED` is) | page text goes to the competitor LLM |
| Competitor discovery (`POST .../discover`) | search engines when `PROJECT_DISCOVERY_SEARCH_ENGINES` is set; competitor homepages when `PROJECT_DISCOVERY_RESOLVE_URLS` is on | business-profile metadata only (name, website, industry, market, countries...), to the search engine and the competitor LLM |
| Channel discovery (`POST .../discover-accounts`, `POST /competitors/{id}/accounts/discover`) | competitor websites (resolve tier), search (search tier), fxtwitter for X handles (`PROJECT_DISCOVERY_VERIFY_X_HANDLES`) | competitor name and website |
| Cultural analysis (`POST .../cultural-analysis`) | none | business profile to the competitor LLM |
| Accounts list / add / validate / reject, schedule | none | nothing |

Uploaded document text, evidence, private prompts and credentials are never part of any of these requests. With `COLLECTION_ENABLED` off the online routes answer `409 {"error": "collection_disabled"}` before anything else, and the dashboard shows an "online features are off" note instead of their controls.

All model calls use the competitor provider (`COMPETITOR_ANALYSIS_LLM_PROVIDER` / `COMPETITOR_LLM_*`, inheriting `LLM_PROVIDER`).

## Channels become sources

`competitor_accounts` holds each competitor's channels (`platform`, `url`, `handle`, `validation_status` pending/valid/rejected). The URL is normalized by the same rules a collection source uses (`source_types.normalize_source`), so an account and its source always agree.

- **Valid** on a **tracked** competitor: the account becomes a collection source (`source_types.prepare` → `sources_store.create_source`), linked to the study's project only. A source with the same URL that already exists is reused untouched (name, type, enabled flag) and simply linked.
- **Rejected**, deleted, or its competitor ignored/deleted: the study's link is removed only if this account made it (`owns_project_link`) and no other valid account of the study still uses the source. A link the project already had stays. The source itself is never deleted.
- Linking needs `sources.create` + `sources.update` on top of `competitors.manage`. A discovery job started by someone without them saves the channels but links nothing; validating one later links it.
- Discovery-found social profiles come only from the competitor's own website (or a name-matching search hit); the model's own guesses for social platforms are ignored, and an X handle the model proposes is checked (when the X tier is on) before it counts as valid.
- After every collection run of a competitor study the worker calls `competitors_store.disable_failing_accounts()`: an owned social account whose last `COMPETITOR_ACCOUNT_DISABLE_AFTER_EMPTY_RUNS` (3) runs all came back empty is marked rejected, which unlinks it. `0` turns this off.

## Jobs

Discovery runs are rows in `competitor_discovery_runs` (kind `competitors` or `accounts`), one active per project (partial unique index), heartbeated and marked `abandoned` after `COMPETITOR_DISCOVERY_STALE_MINUTES` of silence. A second request while one is queued or running returns that run (`deduplicated: true`). Each run keeps its log, the count of competitors found and the rejected suggestions with a reason code (`ownBusiness`, `outsideCountries`, ...).

Discovered names' Arabic spellings are stored in `competitor_name_translations`, the one store for display names.

## Routes (`/api/competitor`)

Every route resolves its object to the study's project and calls `ensure_project_visible`: a user who can't see the study gets 404.

| Route | Permission | Online |
|---|---|---|
| `POST /studies/{id}/profile/scrape` | competitors.manage | yes |
| `POST /studies/{id}/discover`, `GET .../discover`, `GET .../discover/{run_id}` | analyze / view / view | POST only |
| `POST /studies/{id}/discover-accounts` | competitors.analyze | yes |
| `POST /competitors/{id}/accounts/discover` | competitors.analyze | yes |
| `GET/POST /competitors/{id}/accounts` | view / manage (+ sources perms for `valid`) | no |
| `POST /accounts/{id}/validate`, `DELETE /accounts/{id}` | manage (+ sources perms for `valid`) | no |
| `POST /studies/{id}/competitors/manual` | competitors.manage | no |
| `POST /studies/{id}/competitors/translate-names` | competitors.manage | no |
| `GET/POST /studies/{id}/cultural-analysis` | view / analyze | no |
| `GET/PUT /studies/{id}/schedule` | view / manage | no (saving is allowed; it fires only once collection runs) |

`GET /studies/{id}` adds `online` (`collection_enabled`, `web_search`, `fetch_urls`, `verify_x_handles`; flags only) and `cultural_analysis`.

## Settings

`COMPETITOR_DISCOVERY_LLM_TIMEOUT_SECONDS` (120), `COMPETITOR_DISCOVERY_STALE_MINUTES` (20), `COMPETITOR_DISCOVERY_CONCURRENCY` (3), `COMPETITOR_ACCOUNT_DISABLE_AFTER_EMPTY_RUNS` (3). Migration `0082_competitor_online_workflow.sql`.

## Dashboard

The study workspace shows `CompetitorOnlinePanel`: Find competitors (discovery job, polled), Channels (per tracked competitor: list, validate/reject/delete, add by hand, find channels), and Cultural analysis.
