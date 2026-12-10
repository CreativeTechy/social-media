-- Whether a project opted into the default source pack at creation (the
-- wizard's "include default sources" toggle). `backfill_default_sources()`
-- links newly added defaults only to projects where this is true. NULL means
-- the project predates this column; the backfill settles it once, from how
-- much of the original pack the project is linked to.
alter table public.projects
    add column if not exists uses_default_sources boolean;
