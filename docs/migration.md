# Legacy-data migration (phase 07)

`python -m migration_tool` moves the data of the two legacy applications - **data-analysis** (A) and
**strata-scraper** (B) - into an **isolated** strata-unified environment. It is operator-run tooling, never
called by the app, and the one place that reads legacy databases. Both legacy deployments stay untouched.

> **Never point it at a live legacy database or volume.** Restore a backup (or a `pg_dump` snapshot) into a
> scratch PostgreSQL and point the tool at *that*. The tool opens sources with
> `default_transaction_read_only=on`, but a restore is the real safeguard. It refuses a target equal to a source.

## What is migrated

| Legacy data | Becomes | Notes |
|---|---|---|
| roles, role permissions | `roles` / `role_permissions` | a unified role is reused only if it grants **no more** than the legacy role; otherwise `legacy-da-<name>` / `legacy-sc-<name>` keeps the legacy permissions |
| users | `users` | username, email, password hash, status, role. `last_login_at` cleared. Sessions are **not** copied and the target's are cleared at the end of `apply` |
| projects | `projects` (+ B's schedule/briefing fields -> `project_collection_settings`, **all off**) | |
| project users | `project_users` | only edges whose user *and* project both migrated |
| B sources / project sources | `sources`, `project_sources` | same URL = same source |
| B collection runs + per-source results | `collection_runs` (`trigger='migration'`), `collection_run_sources` | a run that was active is stored `failed` ("interrupted before migration") so it cannot block its project |
| A analysis runs, snapshots, per-document counts | `pipeline_runs`, `article_analyses`, `pipeline_run_documents` | |
| articles (both) | `articles` + `article_origins` | A first and canonical. B-only articles are `first_seen_kind='collection'` with first-seen time, project, run and source; every B sighting also becomes a `collection_observations` row (the collection snapshot) |
| article <-> project links, A removal decisions, B relevance decisions | `article_projects`, `removed_article_projects` | a link to a pair A removed is **not** recreated from B |
| A documents (+ files), document articles (review states), competitor documents | `project_documents`, `project_document_articles`, `competitor_documents`, ... | files copied to `migrated/da/<type>/<legacy id>/<name>` with sha256 recorded |
| competitors, accounts, analysis runs, findings | `competitors`, `competitor_accounts`, `competitor_analysis_runs`, `competitor_findings` | every `evidence[].article_id` is rewritten to the new article id (`legacy_article_id` kept) |
| B Under Scope: media assets + files + thumbnails, checks, usage | `media_assets`, `verification_requests`, `verification_usage` | files copied to `VERIFY_STORAGE_DIR/<sha[:2]>/`; the file must hash to the asset's `sha256` |
| B News Collector history | `news_collector_runs` / `news_collector_items` | a run with no collection run gets an imported one |
| A report schedules | `report_schedules` | by key; new ones imported disabled, existing ones untouched |
| settings | `runtime_settings` | only keys the unified Settings page knows, never anything secret-like |
| A source trust/profile, evidence provenance reviews | `source_trust`, `source_profiles`, `evidence_provenance_reviews` | analysts' decisions |

**Not migrated (recompute or keep in the legacy backup):** derived reports (newspaper, Sunday report, predictions,
trend summaries), generated PDF history (`report_schedule_runs` and their files), idea clusters, certainty, incidents,
geo overrides, translation caches, embeddings of rows that were not copied, B's `cultural_analyses`, `story_groups`
of unmapped articles, any provider key or token. Re-run analysis / recomputes in the unified app.

## IDs, merges and resolutions

* Every legacy row is recorded in `migration_id_map` as `(source system, entity type, legacy id) -> new id` with the
  action `created`, `merged` or `reused` and a note. Numeric ids from the two systems collide freely
  (`user 2` in A and B are different people); text run ids (`run-1`) may exist in both and are kept when free,
  else become `legacy-<da|sc>-<id>`.
* **A is canonical.** Merges: an article with the same **URL**, a competitor with the same project + domain
  (else name), a source with the same URL. When an article merges, the legacy analysis is taken only when the
  existing row is not analyzed *and* both rows have the same `content_hash`; otherwise the existing analysis stays.
* **Users and projects never merge on a name, email or id alone.** If B has a user whose username/email also exists
  in A, or a project with the same name, B's row is left **unresolved** (`ambiguous_identity` / `ambiguous_project`)
  with everything that hangs off it, until you decide, in a resolutions file:

```json
{
  "users":    [{"da": 2, "sc": 2, "decision": "merge"}],
  "projects": [{"da": 1, "sc": 1, "decision": "merge"}],
  "roles":    {"strata-scraper:operator": "operator"}
}
```

  `merge` = same person/project (A's row, role and password win); `separate` = different (B's user becomes
  `<name>-sc` without email, B's project `<name> (strata-scraper)`). `roles` is the only way to *widen* a legacy
  role to a unified one - an explicit operator decision.
* Merging a project gives B's members that project, and B's data joins A's. That is the only way anyone gains access
  (reconcile accepts exactly the union of the mapped legacy memberships).

## Modes

```powershell
# environment for a rehearsal (names are examples)
$env:MIGRATION_TARGET_URL = "postgresql://u:p@127.0.0.1:55433/unified_rehearsal"   # isolated, `python migrate.py` already run
$env:MIGRATION_DA_URL     = "postgresql://u:p@127.0.0.1:55433/restored_da"
$env:MIGRATION_SC_URL     = "postgresql://u:p@127.0.0.1:55433/restored_sc"
$common = "--da-storage D:\restore\da\storage --sc-verify-storage D:\restore\sc\storage\verify --target-storage D:\rehearsal\storage --verify-storage D:\rehearsal\storage\verify --resolutions resolutions.json"

python -m migration_tool dry-run   $common.Split(' ')
python -m migration_tool apply     $common.Split(' ')
python -m migration_tool resume    $common.Split(' ')
python -m migration_tool reconcile --target-storage D:\rehearsal\storage --report reconcile.json
```

| Mode | Does |
|---|---|
| `dry-run` | the apply engine inside one transaction that is rolled back: prints created / merged / unresolved counts, unresolved rows and merges; writes nothing, copies no file |
| `apply` | 15 steps (roles, users, projects, ... cutover), each in its own transaction and recorded in `migration_runs`. Running it again changes nothing (every row is already in the id map) |
| `resume` | continues the latest `interrupted`/`failed` run, skipping finished steps; error if there is none. `apply --stop-after <step>` rehearses an interruption (exit code 3) |
| `reconcile` | read-only; exits 2 if any check fails. Prints PASS/FAIL per check, unresolved rows and documented merges |

Reconcile checks: per-entity counts (every source row is created, merged, reused or listed unresolved), id-map
targets exist, article origins present, no dangling links, no article linked to a project it was removed from,
finding citations resolve, media rows exist, `created_at` preserved (sampled), no role grants more than its legacy
role, no project access beyond the legacy memberships, sessions cleared, imported schedules and collection settings
off, no secret-like setting copied, every copied file matches its recorded sha256, every migrated document has a
hashed file or a `file_missing` entry.

## Restart, re-run, rollback

* **Interrupted or failed** (crash, Ctrl-C, disk full): the current step rolled back, earlier steps stand. Run
  `resume` with the same arguments. A step that failed on bad data names the row in `migration_unresolved`.
* **Re-run** after fixing a resolution or restoring a missing file: run `apply` again. Rows already migrated are
  skipped; an unresolved row is retried. (A row is never *updated* from the source once migrated - to redo a row,
  delete its `migration_id_map` entry and its target row, or rebuild the rehearsal target.)
* **Rollback:** the target is isolated, so rollback = drop the rehearsal database and delete the copied storage
  (`<target-storage>/migrated/`, `<verify-storage>`), then recreate it from the template. Nothing in a legacy
  deployment ever changed. After cutover, rollback = keep running the legacy apps (they were never stopped by this
  tool) and discard the unified environment.
* **Cutover:** run `apply` (sessions are cleared), `reconcile`, set the real operator passwords/hashes as decided,
  then start the unified stack (`docs/deployment.md`). Enable schedules and collection deliberately, one by one:
  every imported schedule and every project's repeat/News Collector setting is OFF.

## Rehearsing without real data

`python -m migration_tool.fixtures build --admin-url <any db on the server> --root <dir>` creates two empty
databases from the pinned legacy schemas (`migration_tool/legacy_schemas/`), seeds them with a synthetic cast
(colliding ids, a duplicate URL, an already analyzed article in both systems, an unresolved identity and project,
colliding filenames, a removal decision, a missing file, a secret-like setting, Under Scope media with a thumbnail,
findings with citations, a News Collector run) and writes the matching files. `tests/integration/test_migration_tool.py`
runs every mode against it.

## What still needs real operator backups

The synthetic run proves the logic, not your data. Before cutover, on restored copies of the *real* backups:

1. `dry-run`, read every `UNRESOLVED` and `MERGED` line, and write the resolutions file (real user/project overlaps).
2. Confirm the legacy schema versions match `legacy_schemas/` (the tool copies the columns both sides share; an
   extra legacy column is silently not carried - diff the real schema against the pinned one).
3. Real file trees: the storage layout of the backups (`storage_path` conventions, the Under Scope media
   directory, collisions across years of uploads) and total volume/time. Rows are read whole; very large article
   tables want a time estimate from the dry-run.
4. Real permission sets: review the `legacy-*` roles created and map them with `roles` where the unified role is intended.
5. Spot-open historical reports, evidence citations and verification attachments in the unified app against the
   real data (the rehearsal opened them against synthetic data - see the phase report).
6. Password hashes: B and A hash with the same scheme as unified (`users_store.hash_password`); confirm on one real login.
7. Decide what to do about the "not migrated" list above (regenerate, or keep the legacy deployment read-only for history).
