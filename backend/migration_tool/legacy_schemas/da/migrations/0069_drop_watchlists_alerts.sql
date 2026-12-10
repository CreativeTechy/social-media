-- The watchlist/alerts feature (0065, 0066) was removed: drop its tables.
-- project_alerts references project_watch_items, so it goes first; the
-- update triggers go with their tables.
drop table if exists public.project_alerts;
drop table if exists public.project_watch_items;
drop table if exists public.project_run_changes;
