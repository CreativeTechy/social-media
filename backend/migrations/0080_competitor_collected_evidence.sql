-- Phase 05: collected articles as competitor evidence.
--
-- A competitor-analysis run can now draw on the study project's eligible
-- collected articles (article_origins.first_seen_kind = 'collection', still
-- linked to the project, not excluded by a human, not a rejected document
-- mirror) alongside its approved document articles. The run records that it
-- did, and each finding records how many independent origins its citations
-- come from. Citations themselves stay in competitor_findings.evidence (a
-- snapshot, as before) and now carry origin, scope and review state.

alter table public.competitor_analysis_runs
    add column if not exists include_collected boolean not null default false;

alter table public.competitor_findings
    add column if not exists independent_origins integer;

comment on column public.competitor_analysis_runs.include_collected is
    'The run also used the study''s eligible collected articles (services/competitors/evidence_scope.py).';
comment on column public.competitor_findings.independent_origins is
    'Distinct origins among the cited articles (services/articles/certainty.origin_components); null on findings generated before phase 05.';
