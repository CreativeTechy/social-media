-- AI daily briefing (SM-218): per-project settings plus a record of each
-- briefing and the ranked articles it produced. See services/briefing/.
--
-- Existing projects stay opted out (`ai_briefing_enabled` defaults false);
-- the create-project API opts new sentiment projects in explicitly, the same
-- way `uses_default_sources` is set only at creation time.
alter table public.projects
    add column if not exists ai_briefing_enabled  boolean not null default false,
    add column if not exists ai_briefing_language text    not null default 'ar',
    add column if not exists ai_briefing_count    integer not null default 30,
    add column if not exists ai_briefing_date     date,
    add column if not exists ai_briefing_timezone text    not null default 'Asia/Beirut',
    add column if not exists ai_briefing_topics   jsonb;

alter table public.projects drop constraint if exists projects_ai_briefing_count_check;
alter table public.projects
    add constraint projects_ai_briefing_count_check
        check (ai_briefing_count between 1 and 100);

create table if not exists public.briefing_runs (
    id                    bigint generated always as identity primary key,
    project_id            bigint not null references public.projects(id) on delete cascade,
    pipeline_run_id       text references public.pipeline_runs(id) on delete set null,
    target_date           date not null,
    language              text not null,
    requested_count       integer not null,
    status                text not null default 'running',
    stage                 text,
    note                  text,
    error                 text,
    candidates_found      integer not null default 0,
    candidates_discovered integer not null default 0,
    events_selected       integer not null default 0,
    items_saved           integer not null default 0,
    llm_calls             integer not null default 0,
    search_calls          integer not null default 0,
    discovery_provider    text,
    started_at            timestamptz not null default now(),
    finished_at           timestamptz,
    constraint briefing_runs_status_check
        check (status in ('running', 'success', 'partial', 'failed', 'skipped', 'cancelled'))
);

create index if not exists briefing_runs_project_date_idx
    on public.briefing_runs (project_id, target_date, language, started_at desc);

create table if not exists public.briefing_items (
    briefing_run_id bigint not null references public.briefing_runs(id) on delete cascade,
    article_id      bigint not null references public.articles(id) on delete cascade,
    rank            integer not null,
    topic           text,
    kind            text not null default 'news',
    origin          text,
    primary key (briefing_run_id, article_id),
    constraint briefing_items_kind_check check (kind in ('news', 'indicator'))
);
