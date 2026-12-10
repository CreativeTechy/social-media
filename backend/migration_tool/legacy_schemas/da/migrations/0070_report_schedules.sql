-- Scheduled PDF reports (services/reports/scheduled_reports.py): the
-- Incidents and Events pages' exports generated on a timetable, saved under
-- storage/scheduled_reports/ and listed on Admin > Scheduled reports.
--
-- Times are wall-clock times in REPORT_TIMEZONE, and so are the day/week
-- boundaries a report covers. A schedule runs once per project in
-- project_ids; an empty list means it produces nothing until projects are
-- picked. The fixed fields (kind, cadence, period, event_type) are seeded
-- here and not editable from the page in phase 1 - an operator toggles a
-- schedule and picks its projects and language.
create table if not exists public.report_schedules (
    id            bigserial primary key,
    key           text not null unique,
    -- Which page's PDF: 'incidents' or 'events'.
    kind          text not null,
    -- 'daily', or 'weekly' on `weekday` (ISO: 1 = Monday ... 7 = Sunday).
    cadence       text not null,
    weekday       smallint,
    run_time      time not null,
    -- The days a run covers, relative to the day it runs:
    -- 'same_day', 'previous_day', or 'previous_week' (Monday..Sunday).
    period        text not null,
    -- Events only: the event type key the report is limited to (null = any).
    event_type    text,
    locale        text not null default 'en',
    project_ids   bigint[] not null default '{}',
    enabled       boolean not null default true,
    -- Only occurrences after this run: enabling a schedule at 10:00 doesn't
    -- make it fire the 08:00 it was off for.
    active_since  timestamptz not null default now(),
    updated_by    bigint references public.users(id) on delete set null,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    constraint report_schedules_kind check (kind in ('incidents', 'events')),
    constraint report_schedules_cadence check (
        (cadence = 'daily' and weekday is null)
        or (cadence = 'weekly' and weekday between 1 and 7)
    ),
    constraint report_schedules_period check (period in ('same_day', 'previous_day', 'previous_week')),
    constraint report_schedules_locale check (locale in ('en', 'ar'))
);

drop trigger if exists set_report_schedules_updated_at on public.report_schedules;
create trigger set_report_schedules_updated_at
before update on public.report_schedules
for each row
execute function public.set_updated_at();

-- One row per (schedule, project, run). `period_start`/`period_end` are the
-- inclusive days the PDF covers. A scheduled run is claimed by inserting its
-- row first: the partial unique index makes a second claim for the same
-- occurrence fail, so a restart (or a second backend process) never
-- generates it twice. Manual "run now" rows are not constrained.
create table if not exists public.report_schedule_runs (
    id             bigserial primary key,
    schedule_id    bigint not null references public.report_schedules(id) on delete cascade,
    project_id     bigint references public.projects(id) on delete set null,
    period_start   date not null,
    period_end     date not null,
    scheduled_for  timestamptz not null,
    trigger        text not null default 'schedule',
    triggered_by   bigint references public.users(id) on delete set null,
    status         text not null default 'running',
    item_count     integer,
    file_path      text,
    filename       text,
    file_size      bigint,
    error          text,
    started_at     timestamptz not null default now(),
    finished_at    timestamptz,
    constraint report_schedule_runs_trigger check (trigger in ('schedule', 'manual')),
    constraint report_schedule_runs_status check (status in ('running', 'done', 'failed'))
);

create unique index if not exists report_schedule_runs_one_per_occurrence
    on public.report_schedule_runs (schedule_id, project_id, scheduled_for)
    where trigger = 'schedule';

create index if not exists report_schedule_runs_schedule_started
    on public.report_schedule_runs (schedule_id, started_at desc);

insert into public.report_schedules (key, kind, cadence, weekday, run_time, period, event_type)
values
    ('incidents_daily', 'incidents', 'daily', null, '08:00', 'previous_day', null),
    ('incidents_weekly', 'incidents', 'weekly', 1, '08:00', 'previous_week', null),
    ('events_airstrike_daily', 'events', 'daily', null, '23:30', 'same_day', 'airstrike_shelling'),
    ('events_airstrike_weekly', 'events', 'weekly', 1, '14:00', 'previous_week', 'airstrike_shelling')
on conflict (key) do nothing;
