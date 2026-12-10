-- What one alert evaluation actually covered, so the next one can tell which
-- article_analyses snapshots it never saw (services/alerts/evaluate.py's
-- _run_article_ids).
--
-- covered_until: the database's now() at the statement that read the
--   project's snapshots - not when the change row was written, since rules
--   and persistence run after that read and a snapshot recorded in between
--   was never looked at.
-- excluded_run_ids: runs still queued/running at that read. Their snapshots
--   were deliberately left for a later evaluation, so they must not count as
--   covered even though they were recorded before covered_until (a "Check
--   now" during a run that is then cancelled).
--
-- Rows written before this migration fall back to created_at and no
-- excluded runs - the previous behavior.

alter table public.project_run_changes
    add column if not exists covered_until timestamptz,
    add column if not exists excluded_run_ids text[] not null default '{}';
