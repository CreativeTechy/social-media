-- Phase 09: one Run section. A unified run is the analysis `pipeline_runs`
-- row; `collection_run_id` links it to the collection run doing its crawl.
-- A collection run whose `options.analyze` is true continues into screening
-- and analysis when it finishes (`options.analysis_scope`: pending | all):
-- the backend adopts it into a pipeline run (services/pipeline/unified_run.py).
-- Set for every manual full run and every scheduled run.

alter table public.pipeline_runs
    add column if not exists collection_run_id text references public.collection_runs(id) on delete set null;

-- A collection run is adopted by at most one pipeline run.
create unique index if not exists pipeline_runs_collection_run_uidx
    on public.pipeline_runs (collection_run_id) where collection_run_id is not null;
