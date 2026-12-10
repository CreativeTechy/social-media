-- Operator-added event types (services/events/event_types.py), on top of the
-- built-in taxonomy in analysis/labels.py VALID_EVENT_TYPES, which stays in
-- code and can't be edited or removed here. Global, like actor_overrides:
-- one list for every project.
--
-- `key` is what structured extraction writes into insight_json.event.type,
-- so it never changes once created. A removed type is archived, not deleted:
-- analysis stops offering it, but articles already labelled with it keep
-- showing its name and can still be filtered by it.
create table if not exists public.event_types (
    key          text primary key,
    label_en     text not null,
    label_ar     text not null default '',
    -- What the model is told the type covers (one line in the prompt).
    description  text not null default '',
    -- Other words a model may answer for it, stored folded like the key.
    aliases      text[] not null default '{}',
    color        text not null default '',
    archived_at  timestamptz,
    created_by   bigint references public.users(id) on delete set null,
    updated_by   bigint references public.users(id) on delete set null,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now(),
    constraint event_types_key_format check (key ~ '^[a-z][a-z0-9_]{1,39}$')
);

drop trigger if exists set_event_types_updated_at on public.event_types;
create trigger set_event_types_updated_at
before update on public.event_types
for each row
execute function public.set_updated_at();
