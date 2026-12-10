-- Cache of the per-theme prediction pipeline's batch digests
-- (services/reports/prediction_themes.py). Keyed by a hash of the digest's
-- exact input - prompt version, provider, model and the rendered batch - so
-- an entry can never be served for different evidence; unused entries are
-- pruned after 90 days.

create table if not exists public.report_prediction_digests (
    cache_key       text primary key,
    content         jsonb not null,
    model           text,
    prompt_version  text not null,
    created_at      timestamptz not null default now(),
    last_used_at    timestamptz not null default now()
);

create index if not exists report_prediction_digests_last_used_idx
    on public.report_prediction_digests (last_used_at);
