"""The Articles page's filter options for one project: every value its
filters can take, with how many articles each matches.

Counted over evidence_links.matching_rows() with no scope - the same rows
and bucketing functions the filters themselves resolve through - so the
count beside an option is the total the list shows once it is picked.
"""
from __future__ import annotations

from collections import Counter
import logging

import db
from services.intelligence import evidence_links
from services.intelligence.intelligence import event_type_of, is_market_report

logger = logging.getLogger(__name__)

# The actor dropdown lists the busiest ones; a project's long tail of
# one-mention names would make it unusable.
MAX_ACTORS = 100
MAX_THEMES = 100


def _counted(counter: Counter) -> list[dict]:
    return [{"value": value, "count": count} for value, count in counter.most_common() if value]


def _themes(project_id: int, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    rows = db.fetch_all(
        """
        select c.id, c.idea, count(distinct ica.article_id)::int as count
        from idea_clusters c
        join idea_cluster_articles ica on ica.idea_cluster_id = c.id
        where c.project_id = %s and ica.article_id = any(%s)
        group by c.id, c.idea
        order by count desc, c.id
        limit %s
        """,
        (int(project_id), ids, MAX_THEMES),
    ) or []
    return [{"value": f"idea:{row['id']}", "label": row.get("idea") or f"#{row['id']}", "count": row["count"]} for row in rows]


def project_article_facets(project_id: int) -> dict:
    from services.actors.resolver import shared_resolver
    from services.geo.map_data import article_ids_located
    from services.intelligence.wording_comparison import alignment_by_article

    from services.intelligence.intelligence import is_analyzed

    # Trust and alignment filters also match articles still waiting for
    # analysis (evidence_links.includes_unassessed), so they are counted over
    # every article; everything else only exists once analysis has run.
    all_rows = evidence_links.matching_rows(project_id, include_unassessed=True)
    rows = [row for row in all_rows if is_analyzed(row)]
    ids = [int(row["id"]) for row in rows if row.get("id") is not None]

    languages = Counter(evidence_links._language(row) for row in rows)
    regions = Counter(evidence_links._bucket_text("region", row.get("region")) for row in rows)
    event_types = Counter(event_type_of(row) for row in rows)
    trust = Counter(evidence_links._trust_tiers(all_rows, project_id).values()) if all_rows else Counter()

    alignments: Counter = Counter()
    alignment_labels: dict[str, str | None] = {}
    for key, label in (alignment_by_article(all_rows, project_id).values() if all_rows else ()):
        alignments[key] += 1
        alignment_labels.setdefault(key, label)

    resolver = shared_resolver()
    actors: Counter = Counter()
    actor_meta: dict[str, dict] = {}
    for row in rows:
        for item in evidence_links._insight_of(row).get("actors") or []:
            if not isinstance(item, dict):
                continue
            resolution = resolver.resolve(str(item.get("name") or "").strip())
            if resolution is None:
                continue
            actor_meta.setdefault(resolution.actor_key, {
                "label": resolution.label, "name_en": resolution.name_en, "name_ar": resolution.name_ar,
            })
        for key in evidence_links.article_actor_keys(row, resolver):
            actors[key] += 1

    has = {
        "event": sum(1 for row in rows if event_type_of(row) is not None),
        "casualties": sum(1 for row in rows if evidence_links.has_casualties(row)),
        "incident": len(evidence_links._incident_article_ids(project_id, ids)) if ids else 0,
        "located": len(article_ids_located(ids)) if ids else 0,
        "market_report": sum(1 for row in rows if is_market_report(row)),
    }

    return {
        "total": len(rows),
        "languages": _counted(languages),
        "regions": _counted(regions),
        "event_types": _counted(event_types),
        "trust": _counted(trust),
        "alignments": [
            {"value": key, "label": alignment_labels.get(key), "count": count}
            for key, count in alignments.most_common()
        ],
        "actors": [
            {"value": key, **actor_meta.get(key, {"label": key}), "count": count}
            for key, count in actors.most_common(MAX_ACTORS)
        ],
        "themes": _themes(project_id, ids),
        "has": has,
    }
