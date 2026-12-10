-- Operator-set ownership/alignment metadata for a project's sources - who an
-- outlet belongs to, as opposed to source_trust's "is it reliable". In Middle
-- East news the first question is usually whose outlet it is. Edited from the
-- Sources tab, on the same `real:<host>` / `document:<source_url>` grouping
-- as source_trust (0026), with the same project_id redaction (0028) and the
-- same current-row / append-only-audit split. See
-- services/articles/source_profile.py. Fully offline: no seeded defaults,
-- every source starts unassessed.
--
-- owner_type: who controls the outlet. 'foreign_state' is a state outlet
--   aimed at another country's audience (e.g. a government's foreign-language
--   channel), kept apart from 'state' because whose state it is matters as
--   much as that it is one. 'unknown' = not yet assessed.
-- home_country: ISO 3166-1 alpha-2, or null when not assessed.
-- alignment: an operator-chosen label ("Iran-aligned", "Gulf-aligned",
--   "Western", ...). Free text by design - the alignments that matter differ
--   per conflict - but grouped case/space-insensitively when compared
--   (source_profile.alignment_key()), so "Gulf-aligned" and "gulf aligned"
--   are one group.
create table if not exists public.source_profiles (
    id             bigint generated always as identity primary key,
    source_key     text not null unique,
    source_type    text not null,
    owner_type     text not null default 'unknown',
    home_country   text,
    alignment      text,
    reason         text,
    set_by_user_id bigint references public.users(id) on delete set null,
    set_by_name    text,
    project_id     bigint references public.projects(id) on delete set null,
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now(),
    constraint source_profiles_type_check check (source_type in ('real', 'document')),
    constraint source_profiles_owner_type_check
        check (owner_type in ('state', 'party_affiliated', 'independent', 'foreign_state', 'unknown')),
    constraint source_profiles_country_check check (home_country is null or home_country ~ '^[A-Z]{2}$')
);

drop trigger if exists set_source_profiles_updated_at on public.source_profiles;
create trigger set_source_profiles_updated_at before update on public.source_profiles
for each row execute function public.set_updated_at();

create table if not exists public.source_profile_reviews (
    id             bigint generated always as identity primary key,
    source_key     text not null,
    source_type    text not null,
    owner_type     text not null,
    home_country   text,
    alignment      text,
    reason         text not null,
    set_by_user_id bigint references public.users(id) on delete set null,
    set_by_name    text,
    project_id     bigint references public.projects(id) on delete set null,
    created_at     timestamptz not null default now()
);
create index if not exists source_profile_reviews_key_idx on public.source_profile_reviews (source_key, created_at desc);
