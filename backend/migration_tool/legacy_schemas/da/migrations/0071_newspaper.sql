-- The Newspaper page (services/reports/newspaper.py): a daily edition per
-- project, written section by section from that day's analyzed articles -
-- the focus nation's military and political situation, Lebanon, wars and
-- regional tensions (Yemen, Saudi Arabia, Bab el-Mandeb, Hormuz, the rest of
-- the region), the effect on Lebanon, and scenarios.

-- The focus nation of section 1, per project. No row (or no name) = the
-- section shows "not configured" and makes no model call.
create table if not exists public.newspaper_settings (
    project_id      bigint primary key references public.projects(id) on delete cascade,
    nation_name_en  text not null default '',
    nation_name_ar  text not null default '',
    -- ISO alpha-2; articles whose event sites/region are in it are the nation's.
    nation_country  text not null default '',
    -- Extra spellings, cities, leaders or organizations that mark an article
    -- as being about the nation (matched Arabic-folded, like search).
    nation_aliases  text[] not null default '{}',
    updated_by      bigint references public.users(id) on delete set null,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

drop trigger if exists set_newspaper_settings_updated_at on public.newspaper_settings;
create trigger set_newspaper_settings_updated_at
before update on public.newspaper_settings
for each row
execute function public.set_updated_at();

-- One row per generation attempt, like report_prediction_versions: the row is
-- the background job (status/stage/heartbeat/progress) and, once it
-- succeeds, an immutable edition holding the canonical (English) output and
-- which articles each section was given. A failed regeneration is its own
-- row, so the day's last successful edition survives it.
create table if not exists public.newspaper_editions (
    id                   bigint generated always as identity primary key,
    project_id           bigint not null references public.projects(id) on delete cascade,
    edition_date         date not null,
    status               text not null default 'running',
    stage                text,
    progress             jsonb,
    trigger              text not null default 'manual',
    nation               jsonb,
    input_fingerprint    text,
    settings_fingerprint text,
    input_provenance     jsonb,
    output               jsonb,
    validation           jsonb,
    provider             text,
    model                text,
    prompt_version       text,
    requested_locale     text,
    requested_by         bigint references public.users(id) on delete set null,
    error_code           text,
    error                text,
    created_at           timestamptz not null default now(),
    started_at           timestamptz not null default now(),
    heartbeat_at         timestamptz not null default now(),
    finished_at          timestamptz,
    constraint newspaper_editions_status_check check (status in ('running', 'success', 'failed')),
    constraint newspaper_editions_trigger_check check (trigger in ('manual', 'schedule'))
);

create index if not exists newspaper_editions_day_idx
    on public.newspaper_editions (project_id, edition_date, id desc);

-- At most one generation in flight per project and day.
create unique index if not exists newspaper_editions_one_running
    on public.newspaper_editions (project_id, edition_date)
    where status = 'running';

-- Display renderings of one saved edition: only its free-text fields, never
-- article ids or enum values, so every language shows the same edition.
create table if not exists public.newspaper_translations (
    id          bigint generated always as identity primary key,
    edition_id  bigint not null references public.newspaper_editions(id) on delete cascade,
    locale      text not null,
    content     jsonb not null,
    model       text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    constraint newspaper_translations_key unique (edition_id, locale)
);

drop trigger if exists set_newspaper_translations_updated_at on public.newspaper_translations;
create trigger set_newspaper_translations_updated_at
before update on public.newspaper_translations
for each row
execute function public.set_updated_at();

-- Scheduled reports gain the newspaper as a third kind: the previous day's
-- edition, generated if it isn't saved yet, rendered to PDF. Seeded off -
-- each edition costs several local model calls, so an operator opts in.
alter table public.report_schedules drop constraint if exists report_schedules_kind;
alter table public.report_schedules
    add constraint report_schedules_kind check (kind in ('incidents', 'events', 'newspaper'));

insert into public.report_schedules (key, kind, cadence, weekday, run_time, period, event_type, enabled)
values ('newspaper_daily', 'newspaper', 'daily', null, '07:00', 'previous_day', null, false)
on conflict (key) do nothing;
