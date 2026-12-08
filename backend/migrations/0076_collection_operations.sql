-- Collection operations (integration phase 04): every strata-scraper source
-- type, per-project collection scheduling and News Collector settings, run
-- options/retries, and the collection-time relevance screening audit.
--
-- Nothing here touches what analysis owns. In particular `projects.last_run_at`
-- / `last_run_status` stay the *analysis* run's fields; collection keeps its
-- own schedule state in `project_collection_settings`, so the two schedules
-- (and report scheduling, `report_schedules`) stay independent.

-- -----------------------------------------------------------------------------
-- Every strata-scraper source type. Provider-specific optional settings
-- (reddit kind, linkedin kind, apify actor overrides...) ride in
-- `sources.settings`.
-- -----------------------------------------------------------------------------
alter table public.sources drop constraint if exists sources_source_type_check;
alter table public.sources add constraint sources_source_type_check
    check (source_type in (
        'rss', 'web', 'keyword', 'hashtag', 'username', 'social',
        'tweet', 'reddit', 'telegram', 'facebook', 'instagram', 'linkedin', 'threads'
    ));

-- -----------------------------------------------------------------------------
-- Per-project collection settings: strata-scraper's repeat schedule and
-- AI News Collector ("ai_briefing_*") settings, one row per project that has
-- any. A project without a row collects only when someone presses Collect.
-- -----------------------------------------------------------------------------
create table if not exists public.project_collection_settings (
    project_id              bigint primary key references public.projects(id) on delete cascade,
    repeat_enabled          boolean not null default false,
    repeat_interval_value   integer,
    repeat_interval_unit    text,
    repeat_weekdays         jsonb not null default '[]'::jsonb,
    first_run_at            timestamptz,
    -- Claimed atomically by the worker (set to null) before a scheduled run
    -- is queued, so competing workers can never both start it.
    next_run_at             timestamptz,
    last_collection_at      timestamptz,
    last_collection_status  text,
    uses_default_sources    boolean,
    -- AI News Collector. NULL news_collector_date = "today" in the timezone
    -- at run time; NULL topics = the global topic template.
    news_collector_enabled  boolean not null default false,
    news_collector_language text not null default 'ar',
    news_collector_count    integer not null default 30,
    news_collector_date     date,
    news_collector_timezone text not null default 'Asia/Beirut',
    news_collector_topics   jsonb,
    created_at              timestamptz not null default now(),
    updated_at              timestamptz not null default now(),
    constraint project_collection_settings_unit_check
        check (repeat_interval_unit is null or repeat_interval_unit in ('minutes', 'hours', 'days', 'weeks')),
    constraint project_collection_settings_value_check
        check (repeat_interval_value is null or repeat_interval_value > 0),
    constraint project_collection_settings_count_check
        check (news_collector_count between 1 and 200),
    constraint project_collection_settings_language_check
        check (news_collector_language in ('ar', 'en'))
);

create index if not exists project_collection_settings_due_idx
    on public.project_collection_settings (next_run_at)
    where repeat_enabled and next_run_at is not null;

drop trigger if exists set_project_collection_settings_updated_at on public.project_collection_settings;
create trigger set_project_collection_settings_updated_at
before update on public.project_collection_settings
for each row
execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- Collection runs: what the run was asked to do and retry lineage.
--   options: {"crawl": bool, "news_collector": bool, "target_date": "YYYY-MM-DD",
--             "language": "ar"|"en", "count": int, "force": bool}
--   retry_of: the failed/partial run this one retries (same sources).
-- -----------------------------------------------------------------------------
alter table public.collection_runs
    add column if not exists options              jsonb not null default '{}'::jsonb,
    add column if not exists retry_of             text references public.collection_runs(id) on delete set null,
    add column if not exists articles_screened    integer not null default 0,
    add column if not exists articles_included    integer not null default 0,
    add column if not exists articles_excluded    integer not null default 0,
    add column if not exists articles_needs_review integer not null default 0;

alter table public.collection_run_sources
    add column if not exists item_errors integer not null default 0,
    add column if not exists rejected    integer not null default 0;

-- -----------------------------------------------------------------------------
-- Collection-time relevance screening audit, per run. The decision itself is
-- cached where analysis-time screening already keeps it (article_projects'
-- relevance columns, services/articles/relevance_screening.py), so a decision
-- made at collection is reused by the next analysis run and a manual override
-- set on either side wins on both. Keeps url/title so the run still lists
-- what it unlinked after the link is gone.
-- -----------------------------------------------------------------------------
create table if not exists public.collection_run_screenings (
    id               bigint generated always as identity primary key,
    run_id           text not null references public.collection_runs(id) on delete cascade,
    project_id       bigint not null references public.projects(id) on delete cascade,
    subject          text not null default 'article',
    article_id       bigint references public.articles(id) on delete set null,
    url              text not null,
    title            text,
    topic            text,
    decision         text not null,
    included         boolean not null,
    -- kept | unlinked (removed from this project only, restorable) |
    -- dropped (a News Collector candidate discarded before triage) |
    -- protected (excluded, but a human decision, an upload or other evidence
    -- for this project keeps it).
    action           text not null default 'kept',
    similarity_score numeric,
    decision_source  text not null,
    explanation      text,
    created_at       timestamptz not null default now(),
    constraint collection_run_screenings_decision_check
        check (decision in ('relevant', 'not_relevant', 'needs_review')),
    constraint collection_run_screenings_action_check
        check (action in ('kept', 'unlinked', 'dropped', 'protected'))
);

create index if not exists collection_run_screenings_run_idx
    on public.collection_run_screenings (run_id, subject, included, decision);
