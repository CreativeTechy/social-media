-- Under Scope: media (AI-generated / provenance) and claim verification.
-- See services/verify/. One row per check a user runs; the whole structured
-- outcome (signals, provenance, evidence, per-claim verdicts) lives in
-- `result` so the shape can grow without a migration per field.

create table if not exists public.media_assets (
    sha256        text primary key,
    mime          text not null,
    media_type    text not null,
    size_bytes    bigint not null default 0,
    storage_path  text,
    thumb_path    text,
    -- Perceptual (difference) hash of the image / first keyframe, hex - lets
    -- a re-encoded copy of the same picture be recognized later.
    phash         text,
    created_at    timestamptz not null default now(),
    last_used_at  timestamptz not null default now(),
    constraint media_assets_media_type_check check (media_type in ('image', 'video'))
);

create table if not exists public.verification_requests (
    id              bigint generated always as identity primary key,
    user_id         bigint references public.users(id) on delete set null,
    project_id      bigint references public.projects(id) on delete set null,
    kind            text not null,
    input_type      text not null,
    -- The URL checked, the uploaded file's name, or the article URL a claim
    -- was taken from. Free text, display only.
    input_ref       text,
    -- The claim text for kind='claim'.
    input_text      text,
    media_sha256    text references public.media_assets(sha256) on delete set null,
    media_type      text,
    language        text not null default 'en',
    status          text not null default 'queued',
    stage           text,
    logs            jsonb not null default '[]'::jsonb,
    error           text,
    verdict         text,
    confidence      double precision,
    result          jsonb not null default '{}'::jsonb,
    cached_from     bigint references public.verification_requests(id) on delete set null,
    review_verdict  text,
    review_note     text,
    reviewed_by     bigint references public.users(id) on delete set null,
    reviewed_at     timestamptz,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    completed_at    timestamptz,
    constraint verification_requests_kind_check check (kind in ('media', 'claim')),
    constraint verification_requests_input_type_check check (input_type in ('upload', 'url', 'text', 'article')),
    constraint verification_requests_status_check check (status in ('queued', 'running', 'success', 'failed'))
);

create index if not exists verification_requests_user_created_idx
    on public.verification_requests (user_id, created_at desc);
create index if not exists verification_requests_project_idx
    on public.verification_requests (project_id);
create index if not exists verification_requests_sha_idx
    on public.verification_requests (media_sha256);
create index if not exists verification_requests_created_idx
    on public.verification_requests (created_at desc);

drop trigger if exists set_verification_requests_updated_at on public.verification_requests;
create trigger set_verification_requests_updated_at
before update on public.verification_requests
for each row
execute function public.set_updated_at();

insert into public.permissions (key, description) values
    ('verify.view', 'View Under Scope verification results'),
    ('verify.run', 'Run Under Scope media and claim checks'),
    ('verify.review', 'Override Under Scope verdicts and see every user''s checks')
on conflict (key) do nothing;

insert into public.role_permissions (role_id, permission_id)
select r.id, p.id
from (values
    ('editor', 'verify.view'), ('editor', 'verify.run'), ('editor', 'verify.review'),
    ('operator', 'verify.view'), ('operator', 'verify.run'),
    ('viewer', 'verify.view')
) as seed(role_name, perm_key)
join public.roles r on r.name = seed.role_name
join public.permissions p on p.key = seed.perm_key
on conflict do nothing;
