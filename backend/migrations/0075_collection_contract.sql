-- Collection data contract (integration phase 02).
--
-- Brings strata-scraper's collection model into this database as *new*
-- tables layered on the analysis lineage, without touching what analysis
-- owns:
--
--   * `pipeline_runs` / `pipeline_run_documents` / `article_analyses(run_id,
--     article_id)` stay the analysis run model, unchanged. A collection run is
--     its own record (`collection_runs`), so a collection run id and an
--     analysis run id are independently addressable even if they happen to
--     be equal strings.
--   * `articles`, `article_projects`, `projects`, `users`, `roles` are the
--     canonical tables both apps already share in shape; collection reuses
--     them. `articles.url` stays the article identity.
--   * What collection observed (which run, which source, what the page said
--     at that moment) lives in `collection_observations`, one row per
--     (run, source, article) - never on the article row, so re-collecting an
--     article never overwrites its content, its analysis or its review state.
--   * `article_origins` records how an article first entered this database
--     (upload, import or collection) - first-seen provenance - without any
--     database-local id in what is exported (see docs/data-contract.md).

-- -----------------------------------------------------------------------------
-- Sources: strata-scraper's crawl targets (its `sources` shape, plus the
-- fields the unified UI needs). Collection source management, not the
-- per-project "Sources" intelligence grouping (GET /api/projects/{id}/sources),
-- which is derived from articles and has no table of its own.
-- -----------------------------------------------------------------------------
create table if not exists public.sources (
    id          bigint generated always as identity primary key,
    url         text not null unique,
    name        text,
    enabled     boolean not null default true,
    source_type text not null default 'rss',
    limited     boolean not null default true,
    settings    jsonb not null default '{}'::jsonb,
    created_by  bigint references public.users(id) on delete set null,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    constraint sources_source_type_check
        check (source_type in ('rss', 'web', 'keyword', 'hashtag', 'username', 'social'))
);

create index if not exists sources_enabled_idx on public.sources (enabled);

drop trigger if exists set_sources_updated_at on public.sources;
create trigger set_sources_updated_at
before update on public.sources
for each row
execute function public.set_updated_at();

-- A source only ever collects *for* a project it is linked to: collection
-- never infers project membership from which source fetched a URL (strata-
-- scraper's list_project_ids_for_source_url did; the unified ingestion
-- contract links only the run's own project).
create table if not exists public.project_sources (
    project_id bigint not null references public.projects(id) on delete cascade,
    source_id  bigint not null references public.sources(id) on delete cascade,
    created_at timestamptz not null default now(),
    primary key (project_id, source_id)
);

create index if not exists project_sources_source_idx on public.project_sources (source_id);

-- -----------------------------------------------------------------------------
-- Collection runs and per-source outcomes.
-- -----------------------------------------------------------------------------
create table if not exists public.collection_runs (
    id                  text primary key,
    project_id          bigint references public.projects(id) on delete set null,
    -- Snapshot so the run stays meaningful (and visibility-checkable by name
    -- in history) after a project is deleted.
    project_name        text,
    trigger             text not null default 'manual',
    status              text not null default 'queued',
    stage               text not null default 'queued',
    message             text,
    error               text,
    requested_by        bigint references public.users(id) on delete set null,
    -- Durable job claim (phase 03 worker): the worker that owns the run and
    -- the last time it proved it was alive.
    claimed_by          text,
    claimed_at          timestamptz,
    heartbeat_at        timestamptz,
    source_ids          bigint[],
    sources_total       integer not null default 0,
    sources_succeeded   integer not null default 0,
    sources_failed      integer not null default 0,
    items_seen          integer not null default 0,
    articles_new        integer not null default 0,
    articles_existing   integer not null default 0,
    articles_linked     integer not null default 0,
    observations        integer not null default 0,
    cancel_requested_at timestamptz,
    started_at          timestamptz,
    finished_at         timestamptz,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now(),
    constraint collection_runs_status_check
        check (status in ('queued', 'running', 'success', 'partial', 'failed', 'cancelled')),
    constraint collection_runs_trigger_check
        check (trigger in ('manual', 'schedule', 'api', 'migration'))
);

create index if not exists collection_runs_project_idx on public.collection_runs (project_id, created_at desc);
create index if not exists collection_runs_status_idx on public.collection_runs (status);

drop trigger if exists set_collection_runs_updated_at on public.collection_runs;
create trigger set_collection_runs_updated_at
before update on public.collection_runs
for each row
execute function public.set_updated_at();

create table if not exists public.collection_run_sources (
    run_id            text not null references public.collection_runs(id) on delete cascade,
    -- `source_key` rather than source_id as the key: a run keeps its outcome
    -- for a source that is later deleted, and a migrated legacy run may name
    -- a source this database never had.
    source_key        text not null,
    source_id         bigint references public.sources(id) on delete set null,
    source_url        text,
    source_name       text,
    source_type       text,
    status            text not null default 'pending',
    items_seen        integer not null default 0,
    duplicate         integer not null default 0,
    content_filtered  integer not null default 0,
    date_filtered     integer not null default 0,
    articles_new      integer not null default 0,
    articles_existing integer not null default 0,
    articles_linked   integer not null default 0,
    link_skipped_removed integer not null default 0,
    observations      integer not null default 0,
    http_status       integer,
    network_blocked   boolean not null default false,
    fetch_note        text,
    error             text,
    started_at        timestamptz,
    finished_at       timestamptz,
    created_at        timestamptz not null default now(),
    updated_at        timestamptz not null default now(),
    primary key (run_id, source_key),
    constraint collection_run_sources_status_check
        check (status in ('pending', 'running', 'success', 'empty', 'failed', 'cancelled', 'skipped'))
);

create index if not exists collection_run_sources_source_idx on public.collection_run_sources (source_id);

drop trigger if exists set_collection_run_sources_updated_at on public.collection_run_sources;
create trigger set_collection_run_sources_updated_at
before update on public.collection_run_sources
for each row
execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- Collection observations: what one run saw of one article through one
-- source. Owned by collection; never rewritten after insert.
-- -----------------------------------------------------------------------------
create table if not exists public.collection_observations (
    id                  bigint generated always as identity primary key,
    article_id          bigint not null references public.articles(id) on delete cascade,
    project_id          bigint references public.projects(id) on delete set null,
    collection_run_id   text references public.collection_runs(id) on delete set null,
    source_key          text not null,
    source_id           bigint references public.sources(id) on delete set null,
    source_url          text,
    source_type         text,
    observed_url        text not null,
    title               text,
    publisher           text,
    author              text,
    published_raw       text,
    published_at        timestamptz,
    published_precision text,
    published_timezone  text,
    content_hash        text,
    -- Whether this observation's body differs from the article's stored body
    -- at the time it was observed (the stored body is never replaced by
    -- collection; see docs/data-contract.md).
    content_changed     boolean not null default false,
    origin_metadata     jsonb not null default '{}'::jsonb,
    observed_at         timestamptz not null default now()
);

-- Retried ingestion of the same item in the same run is a no-op, not a second
-- observation. A null run id (a migrated observation with no surviving run)
-- is distinct by definition and never collides.
create unique index if not exists collection_observations_run_article_source_uidx
    on public.collection_observations (collection_run_id, article_id, source_key);
create index if not exists collection_observations_article_idx
    on public.collection_observations (article_id, observed_at);
create index if not exists collection_observations_project_idx
    on public.collection_observations (project_id, observed_at desc);

-- -----------------------------------------------------------------------------
-- First-seen provenance: how an article first entered *this* database.
-- -----------------------------------------------------------------------------
create table if not exists public.article_origins (
    article_id                 bigint primary key references public.articles(id) on delete cascade,
    first_seen_kind            text not null,
    first_seen_at              timestamptz not null default now(),
    first_seen_project_id      bigint references public.projects(id) on delete set null,
    first_seen_collection_run_id text references public.collection_runs(id) on delete set null,
    first_seen_source_url      text,
    first_seen_source_type     text,
    constraint article_origins_kind_check
        check (first_seen_kind in ('upload', 'import', 'collection', 'legacy'))
);

-- Every article inserted by any path gets an origin row in the same
-- statement. Collection ingestion overwrites the inferred row inside its own
-- transaction (it knows it was the inserter); uploads and imports keep the
-- inferred one. Inferred from source_url because that is the one column every
-- existing write path already sets meaningfully: document:// = an upload or a
-- records import materialized through the document flow.
create or replace function public.record_article_origin()
returns trigger
language plpgsql
as $$
begin
    insert into public.article_origins (article_id, first_seen_kind, first_seen_at)
    values (
        new.id,
        case when new.source_url like 'document://%' then 'upload' else 'import' end,
        coalesce(new.created_at, now())
    )
    on conflict (article_id) do nothing;
    return new;
end;
$$;

drop trigger if exists articles_record_origin on public.articles;
create trigger articles_record_origin
after insert on public.articles
for each row
execute function public.record_article_origin();

-- Existing rows: everything already here came in through this app's upload /
-- records-import paths before collection existed, so it is 'legacy' with its
-- own creation time as first seen.
insert into public.article_origins (article_id, first_seen_kind, first_seen_at)
select a.id, 'legacy', coalesce(a.created_at, now())
from public.articles a
on conflict (article_id) do nothing;

-- -----------------------------------------------------------------------------
-- Permissions: collection source management and collection runs. Analysis
-- keeps pipeline.*; collection gets its own keys so a role can run analysis
-- without being able to reach the network, and the reverse.
-- -----------------------------------------------------------------------------
insert into public.permissions (key, description) values
    ('sources.view', 'View collection sources'),
    ('sources.create', 'Create collection sources'),
    ('sources.update', 'Edit collection sources and link them to projects'),
    ('sources.delete', 'Delete collection sources'),
    ('collection.view', 'View collection runs and observations'),
    ('collection.run', 'Start collection runs'),
    ('collection.stop', 'Cancel collection runs')
on conflict (key) do nothing;

-- Grants mirror strata-scraper's defaults for sources.* and its pipeline.*
-- grants for collection.* ('admin' is full_access and needs no rows).
insert into public.role_permissions (role_id, permission_id)
select r.id, p.id
from (values
    ('editor', 'sources.view'),
    ('editor', 'sources.create'),
    ('editor', 'sources.update'),
    ('editor', 'sources.delete'),
    ('editor', 'collection.view'),
    ('operator', 'sources.view'),
    ('operator', 'collection.view'),
    ('operator', 'collection.run'),
    ('operator', 'collection.stop'),
    ('viewer', 'sources.view'),
    ('viewer', 'collection.view')
) as seed(role_name, perm_key)
join public.roles r        on r.name = seed.role_name
join public.permissions p  on p.key  = seed.perm_key
on conflict do nothing;
