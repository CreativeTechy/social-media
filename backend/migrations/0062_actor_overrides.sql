-- Operator corrections to the actor registry (services/actors/). The
-- registry itself is a seed file shipped with the code, not a table - this is
-- only the hand-made half, kept apart so a registry refresh can never undo a
-- reviewed merge or split, the same split as geo_places / geo_place_overrides.
--
-- `source_key` is what is being redirected:
--   'name:<actor_name_key>'  one spelling (a split, or pinning a name)
--   'actor:<actor_key>'      a whole actor, every spelling of it (a merge)
-- `actor_key` is where it goes: a registry key ("hezbollah") or a raw
-- unknown actor's key ("raw:<actor_name_key>"). Global, like the place
-- overrides: one merge applies to every project that wrote the name.
create table if not exists public.actor_overrides (
    id            bigint generated always as identity primary key,
    source_key    text not null unique,
    actor_key     text not null,
    -- The label a raw target actor shows (a registry actor has its own).
    display_name  text,
    note          text,
    project_id    bigint references public.projects(id) on delete set null,
    reviewed_by   bigint references public.users(id) on delete set null,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    constraint actor_overrides_source_key_prefix check (source_key like 'name:%' or source_key like 'actor:%')
);

create index if not exists actor_overrides_actor_key_idx on public.actor_overrides (actor_key);

drop trigger if exists set_actor_overrides_updated_at on public.actor_overrides;
create trigger set_actor_overrides_updated_at
before update on public.actor_overrides
for each row
execute function public.set_updated_at();
