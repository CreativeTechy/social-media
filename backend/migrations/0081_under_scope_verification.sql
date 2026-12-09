-- Under Scope (phase 05): media (AI-generated / provenance) and claim
-- verification, ported from strata-scraper's 0011 + 0012. See
-- backend/services/verify/ and docs/under-scope.md.
--
-- Differences from the source app:
--   * `use_external_providers` records whether the requester explicitly asked
--     for material to go to external providers, and `external_calls` lists
--     which providers actually received what (provider names and what kind of
--     material - never the payload itself).
--   * `article_id` optionally ties a claim check to an article, so the article
--     page can show it next to (never inside) the analyst's evidence
--     assessment; the verdict never touches evidence_provenance_reviews.
--   * `verification_reviews` is an append-only history of reviewer overrides
--     (the latest one stays on the request row, as in the source app).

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
    constraint media_assets_media_type_check check (media_type in ('image', 'video')),
    constraint media_assets_sha256_check check (sha256 ~ '^[0-9a-f]{64}$')
);

create index if not exists media_assets_phash_idx on public.media_assets (phash);

create table if not exists public.verification_requests (
    id                      bigint generated always as identity primary key,
    user_id                 bigint references public.users(id) on delete set null,
    project_id              bigint references public.projects(id) on delete set null,
    article_id              bigint references public.articles(id) on delete set null,
    kind                    text not null,
    input_type              text not null,
    -- The URL checked, the uploaded file's name, or the article URL a claim
    -- was taken from. Free text, display only.
    input_ref               text,
    -- The claim text for kind='claim'.
    input_text              text,
    media_sha256            text references public.media_assets(sha256) on delete set null,
    media_type              text,
    language                text not null default 'en',
    use_external_providers  boolean not null default false,
    external_calls          jsonb not null default '[]'::jsonb,
    status                  text not null default 'queued',
    stage                   text,
    logs                    jsonb not null default '[]'::jsonb,
    error                   text,
    error_code              text,
    verdict                 text,
    confidence              double precision,
    result                  jsonb not null default '{}'::jsonb,
    cached_from             bigint references public.verification_requests(id) on delete set null,
    review_verdict          text,
    review_note             text,
    reviewed_by             bigint references public.users(id) on delete set null,
    reviewed_at             timestamptz,
    created_at              timestamptz not null default now(),
    updated_at              timestamptz not null default now(),
    completed_at            timestamptz,
    constraint verification_requests_kind_check check (kind in ('media', 'claim')),
    constraint verification_requests_input_type_check check (input_type in ('upload', 'url', 'text', 'article')),
    constraint verification_requests_status_check check (status in ('queued', 'running', 'success', 'failed'))
);

create index if not exists verification_requests_user_created_idx
    on public.verification_requests (user_id, created_at desc);
create index if not exists verification_requests_project_idx
    on public.verification_requests (project_id);
create index if not exists verification_requests_article_idx
    on public.verification_requests (article_id);
create index if not exists verification_requests_sha_idx
    on public.verification_requests (media_sha256);
create index if not exists verification_requests_created_idx
    on public.verification_requests (created_at desc);
create index if not exists verification_requests_active_idx
    on public.verification_requests (updated_at) where status in ('queued', 'running');

drop trigger if exists set_verification_requests_updated_at on public.verification_requests;
create trigger set_verification_requests_updated_at
before update on public.verification_requests
for each row
execute function public.set_updated_at();

-- Daily quota ledger. One row per check that counts toward the quota, written
-- in the same transaction as the check; deleting the check only nulls
-- `request_id`, so the use still counts. A check served from the cache (no
-- provider call) has its row removed by the job.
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

-- Append-only audit trail of reviewer overrides. Deliberately no foreign keys:
-- the trail outlives a deleted check or user (the reviewer's name is copied),
-- and an FK's `on delete set null` would be an UPDATE the trigger refuses.
create table if not exists public.verification_reviews (
    id                bigint generated always as identity primary key,
    request_id        bigint not null,
    reviewer_id       bigint,
    reviewer_name     text,
    previous_verdict  text,
    new_verdict       text,
    note              text,
    created_at        timestamptz not null default now()
);

create index if not exists verification_reviews_request_idx
    on public.verification_reviews (request_id, created_at, id);

create or replace function public.verification_reviews_append_only()
returns trigger
language plpgsql
as $$
begin
    raise exception 'verification_reviews is append-only';
end;
$$;

drop trigger if exists verification_reviews_no_update on public.verification_reviews;
create trigger verification_reviews_no_update
before update or delete on public.verification_reviews
for each row
execute function public.verification_reviews_append_only();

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
