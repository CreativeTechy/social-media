# Phase 07 report: legacy-data migration

Branch `feature/phase-07-legacy-migration`. Tool: `python -m migration_tool` (`docs/migration.md`).

## What was built

* `backend/migration_tool/` - `Migration` engine (15 transactional steps, id map keyed by source system / entity type / legacy id),
  `reconcile.py` (read-only checks), `fixtures.py` (synthetic legacy databases built from the pinned schemas in `legacy_schemas/`),
  CLI `__main__.py`. Ledger tables in `backend/migrations/0083_migration_ledger.sql`.
* Replaces the first draft of this phase, which skipped duplicate-URL articles, did not migrate users/projects/roles, dropped
  origins of unmapped articles, had no tests and claimed requirements without evidence.

## Brief vs result

| Requirement | Result |
|---|---|
| dry-run / apply / resume / reconcile | all four; dry-run = apply inside a rolled-back transaction |
| read-only sources, isolated target | sources opened `default_transaction_read_only=on` (tested); target equal to a source refused |
| explicit resolutions for ambiguous users/projects | same username/email or project name across systems is `unresolved` until a resolutions file says merge/separate (tested both ways) |
| roles/scopes/authorship, no widening, sessions reset | role reused only if unified grants no more, else `legacy-*` role; project edges = union of legacy edges; sessions cleared at end of apply (reconcile checks all three) |
| duplicate URLs, already analyzed, shared origins, removals, snapshots | merge by URL with documented note; analysis moves only on identical `content_hash`; origins + `collection_observations`; removal not undone by the other system; `article_analyses` copied |
| documents, files, checksums, colliding filenames | copied to per-id paths, sha256 at source and target, ledger in `migration_files`; missing file is reported, row kept |
| findings/citations, Under Scope media, News Collector, schedules, settings | citations rewritten to new ids; media hash must equal asset sha256, thumbnail copied; schedules and repeat/News Collector off; secret-like/unknown settings not copied |
| apply twice, interrupt once and resume | rehearsed (below) and tested |
| reconcile | counts, merges, orphans, timestamps, permissions, schedules, secrets, file hashes; unresolved rows listed |

## Verification actually run

* `tests/integration/test_migration_tool.py`: **16 passed** (`TEST_DATABASE_URL=... python -m pytest tests/integration/test_migration_tool.py -q`).
* Rehearsal on synthetic sources (fresh target): dry-run left the target at 0 rows; `apply --stop-after articles` exited 3; `resume` completed;
  a second `apply` left every per-table count identical (users 5, roles 11, projects 3, articles 6, collection_observations 4,
  document files hashed 4, migration_id_map 63, unresolved 4); `reconcile` printed **39 PASS, 0 FAIL**, 4 unresolved rows
  (missing document file, secret setting not copied, setting not in unified settings, setting value conflict) and 5 documented merges.
* Opened through the unified app (in-process client, rehearsal target): project list, the merged project's articles (the removed article
  absent), `origin=collected` filter, `/api/runs` listing analysis `run-1` and collection `run-1` separately, both competitor-finding
  citations resolving to migrated articles, both verification requests, and the media thumbnail (200, `image/jpeg`).

## Not verified / blockers

* **Full backend suite and the dashboard checks were not completed for this commit**: the full run was still in progress when
  this was committed, so no pass/fail numbers are claimed. The phase adds a migration and a tool package only; no dashboard files changed.
* Real operator backups were not used (none supplied; the legacy databases were deliberately not touched). The checks that still need
  them are listed in `docs/migration.md` ("What still needs real operator backups").
* Not migrated: derived reports, generated PDF history, idea clusters, certainty, incidents, translation caches, cultural analyses
  (see `docs/migration.md`).
* Scratch scripts from the first draft remain untracked in the working tree (a delete was blocked by the tool's permission check);
  they are not part of this commit.
