-- Collection worker health and single-active-run guarantee (integration
-- phase 04).

-- At most one queued/running collection run per project. The API, the
-- scheduler and a retry all create runs; this makes "is one already active?"
-- atomic across processes instead of a read-then-insert race. Any existing
-- duplicates (none are expected) are cancelled first, keeping the oldest.
update public.collection_runs r
set status = 'cancelled', stage = 'cancelled', message = 'Superseded: another run was already active.',
    finished_at = coalesce(finished_at, now())
where r.status in ('queued', 'running')
  and exists (
      select 1 from public.collection_runs o
      where o.project_id = r.project_id and o.status in ('queued', 'running')
        and (o.created_at, o.id) < (r.created_at, r.id)
  );

create unique index if not exists collection_runs_one_active_per_project
    on public.collection_runs (project_id)
    where status in ('queued', 'running') and project_id is not null;

-- One row per collector worker process: what it is doing and when it last
-- proved it was alive. GET /api/collection/health reads it; a row whose
-- heartbeat is older than a few poll intervals is reported as stopped.
create table if not exists public.collection_workers (
    worker_id      text primary key,
    hostname       text,
    pid            integer,
    started_at     timestamptz not null default now(),
    heartbeat_at   timestamptz not null default now(),
    current_run_id text,
    state          text not null default 'idle',
    runs_completed integer not null default 0,
    last_error     text,
    constraint collection_workers_state_check
        check (state in ('idle', 'running', 'stopping', 'stopped'))
);
