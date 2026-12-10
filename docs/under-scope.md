# Under Scope - operator guide

Integration phase 05. Under Scope checks a picture, a video or a piece of
news: is the media AI-generated or edited, and is a claim backed by
evidence? It was ported from strata-scraper (`backend/services/verify/`,
dashboard `/under-scope`), with one deliberate change: **it runs on this
server by default**, and anything that would leave the machine is opt-in at
three levels.

## What runs locally (always)

| Signal | What it does | Needs |
|---|---|---|
| File forensics | EXIF/XMP/IPTC metadata, AI-tool markers, software tags, SHA-256 + perceptual hash | Pillow (already installed) |
| Content Credentials | Signed C2PA manifests from cameras and editing tools | optional `c2pa-python` |
| Video frames | Duration and keyframes of an uploaded video | optional `ffmpeg`/`ffprobe` binaries |
| Your projects' articles | Evidence for a claim from the articles of projects the requester can see (folded keyword match, Arabic spelling variants included) | - |
| Written summaries | Splitting text into claims, weighing evidence, the summary - through the configured LLM (`LLM_PROVIDER`, `ollama` by default) | - |

A signal that is missing is skipped and listed on the result as "not
included"; it never counts as evidence either way.

## External providers (opt-in)

A provider is used only when **all three** hold:

1. the master switch `VERIFY_EXTERNAL_PROVIDERS_ENABLED=true` (default `false`);
2. the provider's own setting or credential;
3. the check's own opt-in: `use_external_providers` on the request, the
   **"Use external providers for this check"** checkbox in the dashboard
   (default unticked). The checkbox lists every provider that would receive
   material and what it would receive.

| Provider | Receives | Setting |
|---|---|---|
| Sightengine | the uploaded image/video (frames) | `VERIFY_DETECTOR_PROVIDER` + `SIGHTENGINE_API_USER`/`SIGHTENGINE_API_SECRET` |
| Hive | the uploaded image/video (frames) | `VERIFY_DETECTOR_PROVIDER` + `HIVE_API_KEY` |
| Google Vision (web detection) | the uploaded image/frames | `VERIFY_REVERSE_SEARCH_PROVIDER` + `GOOGLE_VISION_API_KEY` |
| SerpApi Google Lens | the media's public link (link checks only) | `VERIFY_REVERSE_SEARCH_PROVIDER=serpapi` + `SERPAPI_API_KEY` |
| Google Fact Check Tools | search queries built from the claim | `GOOGLE_FACTCHECK_API_KEY` |
| SerpApi web search | search queries built from the claim | `VERIFY_WEB_SEARCH_ENABLED` + `SERPAPI_API_KEY` |
| GDELT DOC API | search queries built from the claim | `VERIFY_GDELT_ENABLED` |
| Link fetching | the link pasted into a media check | `VERIFY_URL_FETCH_ENABLED` |
| FxTwitter | an X post link (to find its media) | `VERIFY_FXTWITTER_ENABLED` (+ link fetching) |
| yt-dlp | a video-site link | `VERIFY_YTDLP_ENABLED` (+ link fetching, optional `yt-dlp`) |
| Reading found pages | the pages a search returned | `VERIFY_PAGE_FETCH_ENABLED` |

`VERIFY_DETECTOR_PROVIDER` / `VERIFY_REVERSE_SEARCH_PROVIDER` are `auto`
(first one with a credential), a provider name, or `none`.

Guarantees:

* Project documents, analyst evidence, private prompts and credentials are
  never sent: only what the table says, and only for that check.
* A check started from a **link** contacts that site, so it needs the opt-in
  (400 `verify.url_needs_external`) and `VERIFY_URL_FETCH_ENABLED` (409
  `verify.url_fetch_disabled`). An upload or a claim can always run locally.
* Ticking the opt-in when nothing applies is refused (409
  `verify.external_unavailable`) rather than silently running locally.
* Each check records which providers it actually sent material to
  (`external_calls`: provider name, kind of material, count - never the
  payload), shown on the result as "Sent to external providers". The entry is
  written just before the call, so a call that then fails is still on record.
* Cached results are reused only between checks with the same opt-in, so a
  local-only check never shows a result produced with external providers.
* `GET /api/verify/capabilities` reports the master switch, which providers
  are configured, and which a check of each kind would use (`planned`).

Outbound fetches go through `ssrf_guard` (no private/loopback addresses,
redirects re-checked). Logs never contain claim text, prompts, media bytes or
credentials.

## Using it

Sidebar → **Under Scope** (Analysis section, `verify.view`).

* **Image or video**: upload a file (or, with link fetching enabled and the
  opt-in ticked, paste a link). File under a project to share it with that
  project's members.
* **News or claim**: paste text. Evidence comes from the articles of the
  projects you can see; picking a project limits it to that project. A claim
  can be tied to an article (`article_id`, only one you can see).
* Each check opens at `/under-scope/<id>` with live progress, then the
  **Under Scope verdict**, signals, sources/evidence and what was sent where.

The Under Scope verdict is the tool's automated reading (or a reviewer's
override). It is separate from the analysts' evidence assessment of articles
(`evidence_provenance_reviews`, article provenance) and never writes to it.

## Permissions and visibility

| Permission | Grants | Default roles |
|---|---|---|
| `verify.view` | see checks you are allowed to see, capabilities, translations | admin, editor, operator, viewer |
| `verify.run` | start checks; delete your own | admin, editor, operator |
| `verify.review` | see every check, override verdicts, delete any check, quota-exempt | admin, editor |

A check is visible to: the user who ran it; members of the project it was
filed under; reviewers (and full-access roles). Anyone else gets 404
`verify.not_found` - for the check, its thumbnail, translations, review and
delete alike. Stored media is reachable only through
`GET /api/verify/{id}/thumbnail` after that check; the file is located from
the stored hash and must resolve inside `VERIFY_STORAGE_DIR`, so neither a
hash nor a path gets anything. "This picture was checked before" lists only
earlier checks the viewer can see.

Translating a finished check (`POST /api/verify/{id}/translations`) needs
only `verify.view` plus visibility: it uses the configured LLM on text the
viewer can already read and sends nothing anywhere else.

## Reviewer overrides

A reviewer can set or clear a verdict with a note. The latest override is on
the check (`review_verdict`, `review_note`); every change is appended to
`verification_reviews` (previous verdict, new verdict, reviewer, note, time).
That table rejects UPDATE and DELETE (trigger) and has no foreign keys, so the
trail survives the check being deleted. The result page shows the history to
everyone who can see the check.

## Quota, cache, retention

* `VERIFY_DAILY_QUOTA_PER_USER` (50; 0 = unlimited) checks per rolling 24 h,
  counted in `verification_usage` (deleting a check does not give its use
  back). Reviewers are exempt. Over the limit: 429 `verify.quota_exceeded`.
* Identical media (same SHA-256) checked within `VERIFY_CACHE_DAYS` (7) with
  the same opt-in reuses that result; the reuse gives the quota use back.
* Media files not checked within `VERIFY_MEDIA_RETENTION_DAYS` (30) are
  deleted (at startup and after each media check); results stay.
* At startup, checks still queued/running and idle for more than
  `VERIFY_STALE_MINUTES` (30) are failed as `interrupted`; younger ones may
  belong to another process and are left alone.

## Storage and optional dependencies

* Media lives in `storage/verify/<sha[:2]>/` (gitignored) - keep it on the
  same persistent volume as `storage/`.
* The default backend image (phase 06) includes the local extras:
  `requirements-verify-local.txt` (`c2pa-python`, plus `trafilatura` for
  cleaner page text) and `ffmpeg`/`ffprobe` for video frames. Build with
  `INSTALL_VERIFY_EXTRAS=false` (`STRATA_INSTALL_VERIFY_EXTRAS`) to leave them
  out. `yt-dlp` (`requirements-verify.txt`) is only installed with
  `INSTALL_YTDLP=true`. Everything is imported behind an ImportError fallback,
  and outside the image `FFMPEG_PATH`/`FFPROBE_PATH` can point at the
  binaries. See `docs/deployment.md`.

## Routes

| Route | Permission |
|---|---|
| `GET /api/verify/capabilities` | `verify.view` |
| `POST /api/verify/media` (form: `file` or `url`, `project_id`, `language`, `use_external_providers`) | `verify.run` |
| `POST /api/verify/claim` (JSON: `text`, `project_id`, `article_id`, `source_url`, `language`, `use_external_providers`) | `verify.run` |
| `GET /api/verify` (`kind`, `status`, `search`, `article_id`, `limit`, `offset`) | `verify.view` |
| `GET /api/verify/{id}` (check, `review_history`, `can_review`, `can_delete`) | `verify.view` + visibility |
| `GET /api/verify/{id}/thumbnail` | `verify.view` + visibility |
| `POST /api/verify/{id}/translations` | `verify.view` + visibility |
| `POST /api/verify/{id}/review` | `verify.review` |
| `DELETE /api/verify/{id}` | `verify.run` + owner, or reviewer |

Schema: `backend/migrations/0081_under_scope_verification.sql`.

## Tests

* `backend/tests/test_verify.py` - unit tests; real network access raises,
  providers answer from `backend/tests/fixtures/verify/`, the LLM is stubbed.
* `backend/tests/integration/test_verify_api.py` - real Postgres
  (`TEST_DATABASE_URL`): visibility matrix, thumbnail/path-traversal, quota,
  the opt-in gate, override history, local-corpus scoping, stale-job handling.
* `dashboard/src/components/verify/Verify.test.jsx`.
