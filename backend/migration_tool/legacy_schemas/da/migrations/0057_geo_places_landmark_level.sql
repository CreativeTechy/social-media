-- `landmark` (straits, ports, airports, islands, oil fields - news names them
-- as places in their own right: "the port of Ras Isa") joined
-- services/geo/gazetteer.LEVELS after 0056 had already been applied, so the
-- level check there rejects every landmark row and fails the whole import.
-- Kept in step with LEVELS by tests/test_geo_gazetteer.py's
-- LevelConstraintTests.
alter table public.geo_places drop constraint if exists geo_places_level_check;
alter table public.geo_places add constraint geo_places_level_check
    check (level in ('country', 'governorate', 'district', 'city', 'village', 'neighborhood', 'landmark'));
