-- Where the news happens: an offline gazetteer plus the per-article location
-- mentions resolved against it (services/geo/). Nothing here is fetched at
-- runtime - scripts/import_geo_gazetteer.py loads operator-supplied GeoNames
-- dumps / OSM place exports once, the same offline-by-default posture as the
-- Iffy dataset (0027).
--
-- Versioned per country rather than as one global snapshot, so a country can
-- be added or refreshed on its own without re-importing the whole region.
create table if not exists public.geo_gazetteer_datasets (
    id            bigint generated always as identity primary key,
    country_code  text not null,
    version       text not null,
    sources       jsonb not null default '[]'::jsonb,
    license       text not null,
    checksum      text not null,
    place_count   integer not null,
    active        boolean not null default false,
    imported_at   timestamptz not null default now(),
    unique (country_code, version)
);

create unique index if not exists geo_gazetteer_datasets_active_idx
    on public.geo_gazetteer_datasets (country_code) where active;

-- `place_key` ("geonames:71137", "osm:node/123") is the stable identity:
-- row ids change on every re-import, so everything outside this table
-- (resolutions, operator overrides) points at place_key, never at id.
create table if not exists public.geo_places (
    id            bigint generated always as identity primary key,
    dataset_id    bigint not null references public.geo_gazetteer_datasets(id) on delete cascade,
    place_key     text not null,
    level         text not null check (level in ('country', 'governorate', 'district', 'city', 'village', 'neighborhood')),
    name          text not null,
    name_ar       text,
    name_en       text,
    alt_names     text[] not null default '{}',
    country_code  text not null,
    parent_key    text,
    lat           double precision not null,
    lon           double precision not null,
    population    integer,
    unique (dataset_id, place_key)
);

create index if not exists geo_places_dataset_idx on public.geo_places (dataset_id);
create index if not exists geo_places_place_key_idx on public.geo_places (place_key);

-- What an article's text says about places - the expensive half (one LLM
-- call), kept apart from the resolution below so re-geocoding after a
-- gazetteer refresh or an override never needs the model again.
create table if not exists public.article_location_mentions (
    id            bigint generated always as identity primary key,
    article_id    bigint not null references public.articles(id) on delete cascade,
    mention_text  text not null,
    parent_hint   text,
    country_hint  text,
    role          text not null default 'mentioned' check (role in ('event_site', 'mentioned', 'source_origin')),
    snippet       text,
    model         text,
    extracted_at  timestamptz not null default now()
);

create index if not exists article_location_mentions_article_idx
    on public.article_location_mentions (article_id);

-- When the location stage last ran for an article, successfully - whether
-- or not it found any place. Without it an article that genuinely names no
-- place would look "not located yet" to every backfill pass forever.
alter table public.articles
    add column if not exists locations_extracted_at timestamptz,
    add column if not exists locations_model text;

-- The cheap half: which gazetteer place a mention resolved to. place_key is
-- null for a mention that didn't resolve - kept, not deleted, so it can be
-- listed as unplaced and corrected.
create table if not exists public.article_location_resolutions (
    mention_id    bigint primary key references public.article_location_mentions(id) on delete cascade,
    place_key     text,
    dataset_id    bigint references public.geo_gazetteer_datasets(id) on delete set null,
    match_method  text not null,
    confidence    real not null default 0,
    resolved_at   timestamptz not null default now()
);

create index if not exists article_location_resolutions_place_idx
    on public.article_location_resolutions (place_key);

-- Operator corrections, keyed on the normalized mention (+ its normalized
-- parent hint) so one fix applies to every article that wrote the name the
-- same way. A separate table from geo_places, so a gazetteer refresh can
-- never clobber a hand-reviewed decision. place_key null = "not a place".
create table if not exists public.geo_place_overrides (
    id                 bigint generated always as identity primary key,
    country_code       text not null default '',
    normalized_mention text not null,
    normalized_parent  text not null default '',
    place_key          text,
    note               text,
    reviewed_by        bigint references public.users(id) on delete set null,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now(),
    constraint geo_place_overrides_key unique (country_code, normalized_mention, normalized_parent)
);

drop trigger if exists set_geo_place_overrides_updated_at on public.geo_place_overrides;
create trigger set_geo_place_overrides_updated_at
before update on public.geo_place_overrides
for each row
execute function public.set_updated_at();
