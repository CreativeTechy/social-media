-- Under Scope daily quota ledger. The quota used to be counted from
-- `verification_requests` itself, so a user could delete a check (their own
-- history) and get its use back. One row per check that counts toward the
-- quota, written in the same transaction as the check; deleting the check
-- only nulls `request_id`, so the use still counts. A check served from the
-- cache (no paid provider call) has its row removed by the job.

create table if not exists public.verification_usage (
    id          bigint generated always as identity primary key,
    user_id     bigint not null references public.users(id) on delete cascade,
    request_id  bigint references public.verification_requests(id) on delete set null,
    created_at  timestamptz not null default now()
);

create unique index if not exists verification_usage_request_idx
    on public.verification_usage (request_id);
create index if not exists verification_usage_user_created_idx
    on public.verification_usage (user_id, created_at desc);

-- Carry over the checks that already count, so the switch doesn't reset
-- anyone's quota for the day.
insert into public.verification_usage (user_id, request_id, created_at)
select user_id, id, created_at
from public.verification_requests
where user_id is not null and cached_from is null
on conflict do nothing;
