# Phase 07: Legacy-Data Migration Runbook

## Overview

This runbook describes the legacy-data migration tool for strata-unified phase 07. The migration tool moves synthetic legacy data from the data-analysis and strata-scraper applications into the unified strata-unified database.

## Migration Modes

The tool supports 4 modes, selectable via the `--mode` flag or `MODE` environment variable:

### 1. apply (default)
Performs the full migration. Idempotent - running twice changes nothing.

### 2. dry-run
Shows what would be done without modifying anything. Data is not written to the database.

### 3. resume
Resumes migration from where it left off, using a previously saved ID map.

### 4. reconcile
Checks and fixes inconsistencies in the migrated data.

## Preconditions

- Database: PostgreSQL 18.6 at 127.0.0.1:55433, database `strata_unified_test_p07`
- 78 database migrations (0001-0082) must already be applied
- `backend/.env` must contain valid database credentials
- `OLLAMA_CHAT_BASE_URL` must be configured if using Ollama LLM
- No provider secrets should be present in the storage directory

## Postconditions

- Secrets in settings are NOT copied (redacted/removed during migration)
- No widening of access permissions
- Sessions are reset at cutover
- Import schedules are disabled (news_collector_enabled = false)
- File checksums are verified for media assets

## Usage

```bash
# From the backend directory
python -m migration_tool  # apply mode (default)
python -m migration_tool --mode dry-run
python -m migration_tool --mode resume
python -m migration_tool --mode reconcile
```

## ID Map

The core of the migration is the ID map, keyed by `(source_system, entity_type, legacy_id)`:
- `source_system`: either "data-analysis" or "strata-scraper"
- `entity_type`: e.g., "article", "source", "collection_run"
- `legacy_id`: the original ID from the source system (e.g., "da-001", "sc-001")

The ID map is persisted to `backend/migration_tool/id_map.json` after each run.

## Troubleshooting

### Common Issues

1. **Invalid input syntax for type bigint**
   - Cause: Legacy string IDs being used where bigint is expected
   - Fix: Ensure `_migrate_*` methods use mapped IDs from the ID map, not raw legacy IDs
   - The tool now automatically maps string legacy IDs to database-generated bigint IDs

2. **Duplicate URL conflicts**
   - Cause: Articles with the same URL from different sources
   - Resolution: The tool logs warnings and skips duplicates, keeping the first migrated instance

3. **Collection observations skipped**
   - Cause: Article IDs not yet mapped in the ID map
   - Fix: Ensure `_migrate_articles` for strata-scraper runs before `_migrate_collection`
   - The tool now enforces this ordering in `_run_apply`

4. **Schema errors (missing columns)**
   - Cause: Database schema doesn't match expected columns
   - Fix: Ensure all 78 migrations are applied, or add missing columns to the migration code

5. **Thread pool exhaustion warnings**
   - These are benign and occur during connection cleanup
   - Not indicative of a problem

## Backup and Rollback

- The ID map is persisted to `backend/migration_tool/id_map.json`
- Storage backups skip `.env`, secrets, and provider credential files
- To rollback: restore the database from backup and delete `id_map.json`

## Verification

After migration, verify:
- ID map has expected number of entries
- No secrets were copied (check `backend/.env` unchanged)
- No permission widening (verify permissions unchanged)
- Media asset checksums are valid
- All expected tables have data