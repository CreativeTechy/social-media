-- Per-article certainty label (services/articles/certainty.py): how well the
-- project's own uploaded material backs the ideas an article states - not
-- whether they are true. Keyed per project because idea_clusters are
-- project-scoped, so the same article can be corroborated in one project and
-- not in another. Rebuilt wholesale on every recompute (an article's label
-- moves as other articles arrive), so there is no history here.
create table if not exists public.article_certainty (
    project_id          bigint not null references public.projects(id) on delete cascade,
    article_id          bigint not null references public.articles(id) on delete cascade,
    level               text not null,
    independent_sources integer not null default 0,
    score               numeric(6, 2) not null default 0,
    hedged              boolean not null default false,
    reasons             jsonb not null default '[]'::jsonb,
    ideas               jsonb not null default '[]'::jsonb,
    rules_version       text not null,
    run_id              text,
    computed_at         timestamptz not null default now(),
    primary key (project_id, article_id),
    constraint article_certainty_level_check
        check (level in ('confirmed', 'likely', 'unverified', 'disputed', 'not_checkable'))
);

create index if not exists article_certainty_project_level_idx
    on public.article_certainty (project_id, level);
