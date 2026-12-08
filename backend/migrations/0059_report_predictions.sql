-- AI Predictions on the Reports page (services/reports/predictions.py).
--
-- One row per generation attempt. A row is both the background job (status,
-- heartbeat_at) and, once it succeeds, an immutable prediction version: the
-- canonical (English) structured output plus enough input provenance (which
-- articles, which summary text hashes, which dates, how evidence was selected)
-- to say exactly what the forecast was built on. A failed regeneration is its
-- own failed row, so the scope's last successful version is never replaced
-- by it.
--
-- scope_key is "period:<7d|30d|all>" or "run:<run id>". run_id is a real
-- foreign key so deleting a run removes the outlooks built on its snapshot.
create table if not exists public.report_prediction_versions (
    id                   bigint generated always as identity primary key,
    project_id           bigint not null references public.projects(id) on delete cascade,
    scope_key            text not null,
    period               text,
    run_id               text references public.pipeline_runs(id) on delete cascade,
    horizon_days         integer not null,
    status               text not null default 'running',
    stage                text,
    outcome              text,
    forecast_anchor      date,
    forecast_start       date,
    forecast_end         date,
    evidence_start       date,
    evidence_cutoff      date,
    is_run_snapshot      boolean not null default false,
    input_fingerprint    text,
    settings_fingerprint text,
    input_provenance     jsonb,
    output               jsonb,
    validation           jsonb,
    provider             text,
    model                text,
    prompt_version       text,
    schema_version       integer,
    requested_locale     text,
    requested_by         bigint,
    error_code           text,
    error                text,
    created_at           timestamptz not null default now(),
    started_at           timestamptz not null default now(),
    heartbeat_at         timestamptz not null default now(),
    finished_at          timestamptz,
    constraint report_prediction_versions_status_check
        check (status in ('running', 'success', 'failed')),
    constraint report_prediction_versions_outcome_check
        check (outcome is null or outcome in ('predictions', 'insufficient_evidence')),
    constraint report_prediction_versions_horizon_check
        check (horizon_days in (7, 30, 90))
);

create index if not exists report_prediction_versions_scope_idx
    on public.report_prediction_versions (project_id, scope_key, horizon_days, id desc);

-- At most one generation in flight per scope and horizon - the race-safe half
-- of duplicate-request handling (the service also reuses an in-flight row).
create unique index if not exists report_prediction_versions_one_running
    on public.report_prediction_versions (project_id, scope_key, horizon_days)
    where status = 'running';

-- Display renderings of one saved version - only the free-text fields, never
-- article ids, dates or enum values, so every language shows the same
-- forecast rather than an independently generated one.
create table if not exists public.report_prediction_translations (
    id          bigint generated always as identity primary key,
    version_id  bigint not null references public.report_prediction_versions(id) on delete cascade,
    locale      text not null,
    content     jsonb not null,
    model       text,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    constraint report_prediction_translations_key unique (version_id, locale)
);

drop trigger if exists set_report_prediction_translations_updated_at on public.report_prediction_translations;
create trigger set_report_prediction_translations_updated_at
before update on public.report_prediction_translations
for each row
execute function public.set_updated_at();
