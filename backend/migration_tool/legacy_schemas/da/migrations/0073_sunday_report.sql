-- The Sunday Report (services/reports/sunday_report.py): a weekly analysis
-- per project, read from a Monday-Sunday week's daily newspaper editions -
-- a brief summary, what changed (3-5 key events), indicators counted in code
-- (market prices from the articles' figures, strikes and casualties per
-- country and strait), the editions' scenarios judged against what
-- happened, the coming week's calendar, and what the forecasts got wrong.

-- One row per generation attempt, like newspaper_editions: the row is the
-- background job (status/stage/heartbeat/progress) and, once it succeeds, an
-- immutable report holding the canonical (English) output and which editions
-- and articles it read. A failed regeneration is its own row, so the week's
-- last successful report survives it. week_start is the week's Monday in
-- REPORT_TIMEZONE.
create table if not exists public.sunday_reports (
    id                   bigint generated always as identity primary key,
    project_id           bigint not null references public.projects(id) on delete cascade,
    week_start           date not null,
    status               text not null default 'running',
    stage                text,
    progress             jsonb,
    trigger              text not null default 'manual',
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
    constraint sunday_reports_status_check check (status in ('running', 'success', 'failed')),
    constraint sunday_reports_trigger_check check (trigger in ('manual', 'schedule')),
    constraint sunday_reports_monday_check check (extract(isodow from week_start) = 1)
);

create index if not exists sunday_reports_week_idx
    on public.sunday_reports (project_id, week_start, id desc);

-- At most one generation in flight per project and week.
create unique index if not exists sunday_reports_one_running
    on public.sunday_reports (project_id, week_start)
    where status = 'running';

-- Display renderings of one saved report: only its free-text fields, never
-- ids, numbers or enum values, so every language shows the same report.
create table if not exists public.sunday_report_translations (
    id          bigint generated always as identity primary key,
    report_id   bigint not null references public.sunday_reports(id) on delete cascade,
    locale      text not null,
    content     jsonb not null,
    model       text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    constraint sunday_report_translations_key unique (report_id, locale)
);

drop trigger if exists set_sunday_report_translations_updated_at on public.sunday_report_translations;
create trigger set_sunday_report_translations_updated_at
before update on public.sunday_report_translations
for each row
execute function public.set_updated_at();

-- Scheduled reports gain the Sunday Report as a fourth kind: every Monday at
-- 18:00, the previous Monday-Sunday week (its missing daily editions written
-- first). Seeded off - it can make dozens of local model calls.
alter table public.report_schedules drop constraint if exists report_schedules_kind;
alter table public.report_schedules
    add constraint report_schedules_kind check (kind in ('incidents', 'events', 'newspaper', 'sunday_report'));

insert into public.report_schedules (key, kind, cadence, weekday, run_time, period, event_type, enabled)
values ('sunday_report_weekly', 'sunday_report', 'weekly', 1, '18:00', 'previous_week', null, false)
on conflict (key) do nothing;
