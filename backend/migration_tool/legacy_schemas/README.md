# Pinned legacy schemas

Schema snapshots of the two legacy applications, used only to build empty
*rehearsal* source databases (`migration_tool.fixtures.build_sources`). They hold
DDL only - no data, no credentials.

| Directory | Source | Pinned revision |
|---|---|---|
| `da/` | data-analysis (`schema.sql` + `migrations/`) | `1b88ac8f6322e8c429394bb363d67b8fb9bb912f` (the baseline strata-unified was created from; identical to `777d4fe`) |
| `sc/` | strata-scraper (`backend/schema.sql` + `backend/migrations/`) | `74c4fd699538a7f63f8307f62a980234cbd23ebf` |

Against a real backup, restore it into a scratch PostgreSQL and point the tool at
that; do not use these files for that.
