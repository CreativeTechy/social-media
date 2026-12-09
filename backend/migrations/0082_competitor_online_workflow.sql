-- Phase 05: strata-scraper's online competitor workflow (business-website
-- scrape, competitor discovery, accounts/channel validation, cultural
-- analysis) on top of data-analysis's document-driven competitor study.
-- Superset columns on the shared tables, one table per new concept. Name
-- translations stay in competitor_name_translations (0055): discovery writes
-- the names it is given there instead of a competitors.name_translations
-- column. See docs/competitors.md.

-- Business profile: what the optional website scrape read, and the language
-- the derived prose was written in.
alter table public.business_profiles
    add column if not exists scrape_status      text not null default 'not_scraped',
    add column if not exists scrape_error       text,
    add column if not exists scraped_pages      integer not null default 0,
    add column if not exists scraped_chars      integer not null default 0,
    add column if not exists scraped_at         timestamptz,
    add column if not exists generated_language text;

-- Competitors: the language discovery wrote description/why_competitor in.
alter table public.competitors
    add column if not exists generated_language text;

-- A competitor's channels. Only `valid` accounts are linked to the study's
-- project as collection sources (`source_id`); the source row itself is
-- shared and never edited or deleted from here.
create table if not exists public.competitor_accounts (
    id                bigint generated always as identity primary key,
    competitor_id     bigint not null references public.competitors(id) on delete cascade,
    platform          text not null,
    handle            text,
    url               text not null,
    confidence        numeric,
    validation_status text not null default 'pending',
    validation_reason text,
    source_id         bigint references public.sources(id) on delete set null,
    -- True when validating this account is what linked source_id to the
    -- study's project; a link that already existed (an operator linked the
    -- same URL on the Collection page) is never removed by a rejection here.
    owns_project_link boolean not null default false,
    created_at        timestamptz not null default now(),
    updated_at        timestamptz not null default now(),
    constraint competitor_accounts_validation_status_check
        check (validation_status in ('pending', 'valid', 'rejected'))
);

create unique index if not exists competitor_accounts_competitor_platform_url_key
    on public.competitor_accounts (competitor_id, platform, lower(url));
create index if not exists competitor_accounts_source_idx on public.competitor_accounts (source_id);

drop trigger if exists set_competitor_accounts_updated_at on public.competitor_accounts;
create trigger set_competitor_accounts_updated_at
before update on public.competitor_accounts
for each row
execute function public.set_updated_at();

-- One cultural-fit assessment per study.
create table if not exists public.cultural_analyses (
    id                 bigint generated always as identity primary key,
    project_id         bigint not null unique references public.projects(id) on delete cascade,
    status             text not null default 'pending',
    target_countries   jsonb not null default '[]'::jsonb,
    summary            text,
    success_factors    jsonb not null default '[]'::jsonb,
    benefits           jsonb not null default '[]'::jsonb,
    challenges         jsonb not null default '[]'::jsonb,
    insights           jsonb not null default '[]'::jsonb,
    error              text,
    analysis_model     text,
    prompt_version     text,
    generated_language text,
    generated_at       timestamptz,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now()
);

drop trigger if exists set_cultural_analyses_updated_at on public.cultural_analyses;
create trigger set_cultural_analyses_updated_at
before update on public.cultural_analyses
for each row
execute function public.set_updated_at();

-- Competitor discovery / channel discovery jobs. strata-scraper kept these in
-- an in-process registry; a row survives a restart (the run is then marked
-- abandoned once its heartbeat goes quiet) and one active job per study is
-- enforced by the partial unique index, not by process memory.
create table if not exists public.competitor_discovery_runs (
    id              text primary key,
    project_id      bigint not null references public.projects(id) on delete cascade,
    kind            text not null,
    status          text not null default 'queued',
    stage           text not null default 'queued',
    message         text,
    error           text,
    logs            jsonb not null default '[]'::jsonb,
    discovered      integer not null default 0,
    rejected        jsonb not null default '[]'::jsonb,
    output_language text,
    options         jsonb not null default '{}'::jsonb,
    created_by      bigint references public.users(id) on delete set null,
    heartbeat_at    timestamptz not null default now(),
    finished_at     timestamptz,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    constraint competitor_discovery_runs_kind_check
        check (kind in ('competitors', 'accounts')),
    constraint competitor_discovery_runs_status_check
        check (status in ('queued', 'running', 'success', 'failed', 'abandoned'))
);

create unique index if not exists competitor_discovery_runs_one_active_idx
    on public.competitor_discovery_runs (project_id) where status in ('queued', 'running');
create index if not exists competitor_discovery_runs_project_idx
    on public.competitor_discovery_runs (project_id, created_at desc);

drop trigger if exists set_competitor_discovery_runs_updated_at on public.competitor_discovery_runs;
create trigger set_competitor_discovery_runs_updated_at
before update on public.competitor_discovery_runs
for each row
execute function public.set_updated_at();
