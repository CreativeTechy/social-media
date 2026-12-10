-- Incidents (services/incidents/incidents.py): one real event - same place,
-- date window and actors - reported by many outlets. Built by rules from
-- what analysis already produced (event sites, event dates, resolved actors,
-- embeddings as a tie-breaker), no LLM call. Rebuilt wholesale per project
-- at the end of every analysis run, like article_certainty, so there is no
-- history here.
--
-- incident_key is "inc-<lowest member article id>": stable across
-- recomputes as long as that article stays in the incident, so a link to an
-- incident page survives the next run in the common case, and a key that no
-- longer exists is a plain 404 rather than a different incident.
create table if not exists public.incidents (
    project_id           bigint not null references public.projects(id) on delete cascade,
    incident_key         text not null,
    title                text not null default '',
    event_type           text,
    event_date_start     date,
    event_date_end       date,
    place_key            text,
    place_label          text,
    country_code         text,
    first_article_id     bigint references public.articles(id) on delete set null,
    first_published_at   timestamptz,
    last_published_at    timestamptz,
    article_count        integer not null default 0,
    independent_sources  integer not null default 0,
    certainty_level      text not null,
    has_conflicts        boolean not null default false,
    detail               jsonb not null default '{}'::jsonb,
    rules_version        text not null,
    run_id               text,
    computed_at          timestamptz not null default now(),
    primary key (project_id, incident_key),
    constraint incidents_certainty_level_check
        check (certainty_level in ('confirmed', 'likely', 'unverified', 'disputed'))
);

create index if not exists incidents_project_place_idx
    on public.incidents (project_id, place_key);

-- An article belongs to at most one incident per project.
create table if not exists public.incident_articles (
    project_id    bigint not null references public.projects(id) on delete cascade,
    article_id    bigint not null references public.articles(id) on delete cascade,
    incident_key  text not null,
    match         jsonb not null default '{}'::jsonb,
    primary key (project_id, article_id),
    foreign key (project_id, incident_key)
        references public.incidents(project_id, incident_key) on delete cascade
);

create index if not exists incident_articles_incident_idx
    on public.incident_articles (project_id, incident_key);
