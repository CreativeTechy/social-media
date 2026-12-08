-- Per-project watchlists and the alerts checked against them at the end of
-- every analysis run (services/alerts/). In-app only: nothing here is ever
-- sent anywhere - the app stays offline.
--
-- project_watch_items: what an analyst asked to be told about.
--   kind 'actor'   item_key = a resolved actor_key (services/actors/), so
--                  every spelling of the actor counts
--   kind 'place'   item_key = a gazetteer place_key; an event site anywhere
--                  under it (a neighborhood of a watched city/governorate)
--                  counts
--   kind 'theme'   item_key = 'idea:<idea_clusters.id>' (stable ids)
--   kind 'keyword' item_key = the folded keyword (alerts.watchlist.fold_keyword),
--                  label = as typed
create table if not exists public.project_watch_items (
    id          bigint generated always as identity primary key,
    project_id  bigint not null references public.projects(id) on delete cascade,
    kind        text not null,
    item_key    text not null,
    label       text not null,
    created_by  bigint references public.users(id) on delete set null,
    created_at  timestamptz not null default now(),
    constraint project_watch_items_kind_check check (kind in ('actor', 'place', 'theme', 'keyword')),
    constraint project_watch_items_unique unique (project_id, kind, item_key)
);

-- One row per alert. `dedupe_key` names what the alert is about
-- ('surge:actor:hezbollah', 'figures:geonames:71137:2026-10-30:killed', ...):
-- a condition alert (a surge, a negative spike) that is still `active` from
-- the previous evaluation is updated rather than raised again, and an event
-- alert (a new event site, conflicting figures) is never raised twice.
-- `details` is the structured reason the dashboard renders in the reader's
-- language; `article_ids` are the articles behind it (the Articles page's
-- `watch=alert:<id>` link).
create table if not exists public.project_alerts (
    id              bigint generated always as identity primary key,
    project_id      bigint not null references public.projects(id) on delete cascade,
    rule            text not null,
    dedupe_key      text not null,
    severity        text not null default 'info',
    watch_item_id   bigint references public.project_watch_items(id) on delete set null,
    subject_label   text,
    details         jsonb not null default '{}'::jsonb,
    article_ids     bigint[] not null default '{}',
    active          boolean not null default true,
    status          text not null default 'new',
    first_run_id    text references public.pipeline_runs(id) on delete set null,
    last_run_id     text references public.pipeline_runs(id) on delete set null,
    acknowledged_at timestamptz,
    acknowledged_by bigint references public.users(id) on delete set null,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    constraint project_alerts_rule_check
        check (rule in ('coverage_surge', 'new_event_site', 'casualty_conflict', 'negative_spike')),
    constraint project_alerts_severity_check check (severity in ('info', 'warning', 'high')),
    constraint project_alerts_status_check check (status in ('new', 'acknowledged'))
);

create index if not exists project_alerts_project_idx on public.project_alerts (project_id, created_at desc);
create index if not exists project_alerts_dedupe_idx on public.project_alerts (project_id, dedupe_key);

drop trigger if exists set_project_alerts_updated_at on public.project_alerts;
create trigger set_project_alerts_updated_at before update on public.project_alerts
for each row execute function public.set_updated_at();

-- "What changed since last run": one summary per evaluated run, rewritten
-- when the run is re-evaluated (a watchlist edit + "Check now").
create table if not exists public.project_run_changes (
    run_id      text primary key references public.pipeline_runs(id) on delete cascade,
    project_id  bigint not null references public.projects(id) on delete cascade,
    summary     jsonb not null,
    created_at  timestamptz not null default now()
);

create index if not exists project_run_changes_project_idx on public.project_run_changes (project_id, created_at desc);
