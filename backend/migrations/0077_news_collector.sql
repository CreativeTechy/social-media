-- AI News Collector (integration phase 04): strata-scraper's briefing_runs /
-- briefing_items, keyed to the collection run that executed them rather than
-- to a pipeline_runs row (pipeline_runs stays the analysis run model).
--
-- A News Collector briefing is one step of a collection run whose
-- options.news_collector is true (services/news_collector/collection_step.py),
-- so there is at most one briefing per collection run. Its settings live in
-- project_collection_settings.news_collector_* (migration 0076); its
-- candidate screening audit in collection_run_screenings with subject
-- 'briefing_candidate'. The articles it writes go through the collection
-- ingestion contract (services/collection/ingest.py) under the pseudo source
-- key 'news_collector', so they get observations and first-seen provenance
-- like any collected article.

create table if not exists public.news_collector_runs (
    id                    bigint generated always as identity primary key,
    collection_run_id     text not null references public.collection_runs(id) on delete cascade,
    project_id            bigint references public.projects(id) on delete cascade,
    target_date           date,
    language              text,
    timezone              text,
    requested_count       integer not null default 0,
    -- success | empty | failed | cancelled | skipped while finished; running
    -- while a worker executes it.
    status                text not null default 'running',
    stage                 text,
    -- A stable machine code (collection_disabled, project_not_enabled,
    -- recent_success, nothing_found, budget_exhausted, ...) the dashboard
    -- words per language, plus the operator-facing English note.
    reason                text,
    note                  text,
    error                 text,
    force                 boolean not null default false,
    reused_run_id         bigint references public.news_collector_runs(id) on delete set null,
    screening_mode        text,
    discovery_provider    text,
    topics                jsonb not null default '[]'::jsonb,
    candidates_found      integer not null default 0,
    candidates_discovered integer not null default 0,
    candidates_screened   integer not null default 0,
    candidates_excluded   integer not null default 0,
    candidates_dropped    integer not null default 0,
    events_selected       integer not null default 0,
    items_written         integer not null default 0,
    items_rejected        integer not null default 0,
    items_saved           integer not null default 0,
    articles_new          integer not null default 0,
    articles_existing     integer not null default 0,
    llm_calls             integer not null default 0,
    search_calls          integer not null default 0,
    -- How many times this collection run's briefing was (re)started: a
    -- worker retrying an unfinished step re-runs it on the same row.
    attempt               integer not null default 1,
    started_at            timestamptz not null default now(),
    finished_at           timestamptz,
    updated_at            timestamptz not null default now(),
    constraint news_collector_runs_status_check
        check (status in ('running', 'success', 'empty', 'failed', 'cancelled', 'skipped')),
    constraint news_collector_runs_screening_mode_check
        check (screening_mode is null or screening_mode in ('off', 'observe', 'enforce'))
);

create unique index if not exists news_collector_runs_collection_run_uidx
    on public.news_collector_runs (collection_run_id);
create index if not exists news_collector_runs_project_idx
    on public.news_collector_runs (project_id, started_at desc);
create index if not exists news_collector_runs_reuse_idx
    on public.news_collector_runs (project_id, target_date, language, started_at desc)
    where status = 'success' and items_saved > 0;

drop trigger if exists set_news_collector_runs_updated_at on public.news_collector_runs;
create trigger set_news_collector_runs_updated_at
before update on public.news_collector_runs
for each row
execute function public.set_updated_at();

-- Per-step record: strata-scraper kept only the current `stage`; here every
-- stage a briefing went through keeps its own status, timing and counts.
create table if not exists public.news_collector_steps (
    id                bigint generated always as identity primary key,
    news_collector_run_id bigint not null references public.news_collector_runs(id) on delete cascade,
    step              text not null,
    position          integer not null default 0,
    status            text not null default 'running',
    detail            jsonb not null default '{}'::jsonb,
    error             text,
    started_at        timestamptz not null default now(),
    finished_at       timestamptz,
    constraint news_collector_steps_status_check
        check (status in ('running', 'success', 'skipped', 'failed', 'cancelled')),
    constraint news_collector_steps_unique unique (news_collector_run_id, step)
);

-- Every search candidate a briefing considered, with what became of it:
-- screened out before triage, grouped into an event, selected, fetched.
create table if not exists public.news_collector_candidates (
    news_collector_run_id bigint not null references public.news_collector_runs(id) on delete cascade,
    candidate_id      integer not null,
    topic             text,
    origin            text,
    query             text,
    url               text not null,
    title             text,
    publisher         text,
    published_at      timestamptz,
    date_precision    text,
    -- relevant | not_relevant | needs_review, or null when screening was off.
    screening_decision text,
    included          boolean not null default true,
    event_id          integer,
    selected          boolean not null default false,
    primary key (news_collector_run_id, candidate_id)
);

-- The briefing's saved items, ranked. One article per item; the article row
-- itself, its observation and provenance come from the ingestion contract.
create table if not exists public.news_collector_items (
    news_collector_run_id bigint not null references public.news_collector_runs(id) on delete cascade,
    article_id        bigint not null references public.articles(id) on delete cascade,
    rank              integer not null,
    topic             text,
    kind              text not null default 'news',
    origin            text,
    source_url        text,
    -- new | existing: what ingestion found the first time this item was saved.
    outcome           text,
    created_at        timestamptz not null default now(),
    primary key (news_collector_run_id, article_id),
    constraint news_collector_items_kind_check check (kind in ('news', 'indicator'))
);

create index if not exists news_collector_items_article_idx on public.news_collector_items (article_id);
