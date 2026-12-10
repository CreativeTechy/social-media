-- Phase 07: ledger written by `python -m migration_tool` (legacy-data migration).
-- Maps every legacy row to the row it became, records merges and unresolved
-- rows, the hash of every copied file, and which steps of a run finished.
-- Empty (and unused) unless an operator runs the migration tool.

create table if not exists public.migration_runs (
    id          bigint generated always as identity primary key,
    mode        text not null check (mode in ('apply', 'resume')),
    status      text not null default 'running'
                check (status in ('running', 'complete', 'interrupted', 'failed')),
    steps_done  jsonb not null default '[]'::jsonb,
    error       text,
    started_at  timestamptz not null default now(),
    finished_at timestamptz
);

create table if not exists public.migration_id_map (
    source_system text not null,
    entity_type   text not null,
    legacy_id     text not null,
    new_id        text not null,
    action        text not null default 'created'
                  check (action in ('created', 'merged', 'reused')),
    note          text,
    migrated_at   timestamptz not null default now(),
    primary key (source_system, entity_type, legacy_id)
);
create index if not exists migration_id_map_new_idx
    on public.migration_id_map (entity_type, new_id);

create table if not exists public.migration_unresolved (
    id            bigint generated always as identity primary key,
    source_system text not null,
    entity_type   text not null,
    legacy_id     text not null,
    reason        text not null,
    detail        jsonb not null default '{}'::jsonb,
    created_at    timestamptz not null default now(),
    unique (source_system, entity_type, legacy_id, reason)
);

create table if not exists public.migration_files (
    source_system text not null,
    entity_type   text not null,
    legacy_id     text not null,
    source_path   text not null,
    target_path   text not null,
    sha256        text not null,
    size_bytes    bigint not null,
    verified_at   timestamptz not null default now(),
    primary key (source_system, entity_type, legacy_id, target_path)
);
