-- A project's sentiment point of view (services/projects/sentiment_pov.py):
-- the one country, government, organization or company whose interests a
-- second sentiment reading is judged from - "is what this article reports
-- good or bad for Lebanon?" - next to the general reading. Set from the
-- Settings page; no row means the project has none and analysis gives only
-- the general reading.
create table if not exists public.project_sentiment_pov (
    project_id   bigint primary key references public.projects(id) on delete cascade,
    name_en      text not null default '',
    name_ar      text not null default '',
    -- ISO alpha-2, optional; helps the model when the point of view is a country.
    country      text not null default '',
    -- Other names, leaders or institutions that stand for it.
    aliases      text[] not null default '{}',
    -- Whose interests count, in a few words ("Lebanon's people, state and economy").
    description  text not null default '',
    updated_by   bigint references public.users(id) on delete set null,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

drop trigger if exists set_project_sentiment_pov_updated_at on public.project_sentiment_pov;
create trigger set_project_sentiment_pov_updated_at
before update on public.project_sentiment_pov
for each row
execute function public.set_updated_at();
