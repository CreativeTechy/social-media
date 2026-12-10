-- Step-by-step progress for a running AI Predictions generation
-- (services/reports/predictions.py's _GenerationProgress), so the Reports
-- page can show which steps this generation will take and how far the
-- current one is - "digesting 3 of 8 batches" - instead of one spinner.
--
-- {"steps": ["collecting", "digesting", ...], "done": 3, "total": 8,
--  "items": 120, "themes": 4}; done/total are null while the current step
-- has no countable parts. Only meaningful while status = 'running'.
alter table public.report_prediction_versions
    add column if not exists progress jsonb;
