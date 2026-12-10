-- Article relevance screening (services/articles/relevance_screening.py),
-- ported from strata-analysis's 0036. Two differences from there, both
-- because "enforce" here deletes an excluded article rather than just
-- skipping it in analysis:
--
-- * The cached decision and any manual override live in their own table
--   keyed by (project, url), not on article_projects - the link row is gone
--   once an excluded article is removed, and the next crawl that sees the
--   same page must still find the decision (no second embedding or LLM call)
--   and any "include" a person set.
-- * The per-run audit trail keeps the url/title itself, with article_id
--   nullable (`on delete set null`), so a run still shows what it removed.
--   It also records AI-briefing search candidates (subject
--   'briefing_candidate'), which never become article rows at all.

create table if not exists public.project_article_relevance (
    project_id           bigint not null references public.projects(id) on delete cascade,
    url                  text not null,
    content_hash         text,
    scope_hash           text,
    rules_version        text,
    model                text,
    decision             text,
    decision_source      text,
    similarity_score     numeric,
    explanation          text,
    screened_at          timestamptz,
    manual_override      text,
    manual_reason        text,
    manual_reviewer_id   bigint references public.users(id) on delete set null,
    manual_reviewer_name text,
    manual_updated_at    timestamptz,
    primary key (project_id, url),
    constraint project_article_relevance_decision_check
        check (decision is null or decision in ('accepted', 'excluded', 'needs_review')),
    constraint project_article_relevance_override_check
        check (manual_override is null or manual_override in ('include', 'exclude'))
);

create table if not exists public.pipeline_run_article_screenings (
    id               bigint generated always as identity primary key,
    run_id           text not null references public.pipeline_runs(id) on delete cascade,
    project_id       bigint not null references public.projects(id) on delete cascade,
    subject          text not null default 'article',
    article_id       bigint references public.articles(id) on delete set null,
    url              text not null,
    title            text,
    source           text,
    topic            text,
    decision         text not null,
    included         boolean not null,
    -- What enforcement did: kept, deleted (no other project held it),
    -- unlinked (still in another project), or dropped (a briefing candidate
    -- removed before the triage call).
    action           text not null default 'kept',
    similarity_score numeric,
    decision_source  text not null,
    explanation      text,
    scope_hash       text,
    content_hash     text,
    rules_version    text,
    model            text,
    created_at       timestamptz not null default now(),
    constraint pipeline_run_article_screenings_unique unique (run_id, project_id, subject, url),
    constraint pipeline_run_article_screenings_subject_check
        check (subject in ('article', 'briefing_candidate')),
    constraint pipeline_run_article_screenings_decision_check
        check (decision in ('accepted', 'excluded', 'needs_review')),
    constraint pipeline_run_article_screenings_action_check
        check (action in ('kept', 'deleted', 'unlinked', 'dropped'))
);

create index if not exists pipeline_run_article_screenings_run_idx
    on public.pipeline_run_article_screenings (run_id, subject, included, decision);

alter table public.pipeline_runs
    add column if not exists articles_screened     integer not null default 0,
    add column if not exists articles_included     integer not null default 0,
    add column if not exists articles_excluded     integer not null default 0,
    add column if not exists articles_needs_review integer not null default 0,
    add column if not exists articles_removed      integer not null default 0,
    add column if not exists screening_mode        text;

alter table public.pipeline_runs drop constraint if exists pipeline_runs_screening_mode_check;
alter table public.pipeline_runs
    add constraint pipeline_runs_screening_mode_check
        check (screening_mode is null or screening_mode in ('off', 'observe', 'enforce'));

alter table public.briefing_runs
    add column if not exists candidates_screened integer not null default 0,
    add column if not exists candidates_excluded integer not null default 0,
    add column if not exists screening_mode      text;
