-- Weekly newspaper editions beside the daily ones (services/reports/newspaper.py).
-- An edition now covers a `period`: 'day' (edition_date is that day) or
-- 'week' (edition_date is the Monday of a Monday-Sunday week in
-- REPORT_TIMEZONE). Existing editions are all daily.
alter table public.newspaper_editions
    add column if not exists period text not null default 'day';

alter table public.newspaper_editions drop constraint if exists newspaper_editions_period_check;
alter table public.newspaper_editions
    add constraint newspaper_editions_period_check check (period in ('day', 'week'));

drop index if exists public.newspaper_editions_day_idx;
create index if not exists newspaper_editions_period_idx
    on public.newspaper_editions (project_id, period, edition_date, id desc);

-- At most one generation in flight per project, period kind and start date.
drop index if exists public.newspaper_editions_one_running;
create unique index if not exists newspaper_editions_one_running_period
    on public.newspaper_editions (project_id, period, edition_date)
    where status = 'running';

-- The weekly edition as a scheduled report: Monday morning, the previous
-- Monday-Sunday week. Seeded off, like the daily one.
insert into public.report_schedules (key, kind, cadence, weekday, run_time, period, event_type, enabled)
values ('newspaper_weekly', 'newspaper', 'weekly', 1, '07:30', 'previous_week', null, false)
on conflict (key) do nothing;
