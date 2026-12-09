"""An article's origin as the Articles page filters and labels it.

Two values, read from `article_origins.first_seen_kind` (migration 0075) -
how the article first entered this database:

- `collected`: first seen through online collection (`collection`).
- `document`: everything else - an upload or records import through the
  document flow (`upload`/`import`), or a row that predates collection
  (`legacy`, which could only have come in that way).

First seen, not "ever": an uploaded article that a crawl later observes stays
`document`, and the other way round. That is the same rule competitor
evidence uses (services/competitors/evidence_scope.py), so an article reads
as one origin everywhere. Per-run detail stays on the article page
(collection provenance).
"""

from __future__ import annotations

import db

ORIGINS = ("document", "collected")


def normalize_origin(value) -> str | None:
    """None for no filter ('', 'all'); ValueError for anything unknown."""
    text = str(value or "").strip().lower()
    if text in ("", "all"):
        return None
    if text not in ORIGINS:
        raise ValueError(f"origin takes {', '.join(ORIGINS)}.")
    return text


def article_ids_for_origin(origin: str, *, project_id: int | None = None) -> list[int]:
    """Ids of articles with this origin, within one project when given."""
    collected = origin == "collected"
    if project_id is not None:
        rows = db.fetch_all(
            """
            select ap.article_id as id
            from article_projects ap
            left join article_origins o on o.article_id = ap.article_id
            where ap.project_id = %s
              and (coalesce(o.first_seen_kind, 'legacy') = 'collection') = %s
            """,
            (int(project_id), collected),
        )
    else:
        rows = db.fetch_all(
            """
            select a.id
            from articles a
            left join article_origins o on o.article_id = a.id
            where (coalesce(o.first_seen_kind, 'legacy') = 'collection') = %s
            """,
            (collected,),
        )
    return [int(row["id"]) for row in rows or []]


def origins_by_article(article_ids) -> dict[int, str]:
    ids = [int(i) for i in article_ids if i is not None]
    if not ids:
        return {}
    rows = db.fetch_all(
        "select article_id, first_seen_kind from article_origins where article_id = any(%s)", (ids,),
    ) or []
    kinds = {int(row["article_id"]): row["first_seen_kind"] for row in rows}
    return {i: ("collected" if kinds.get(i) == "collection" else "document") for i in ids}


def attach_origins(rows) -> list:
    """Adds `origin` to each article row in place."""
    labels = origins_by_article([row.get("id") for row in rows if isinstance(row, dict)])
    for row in rows:
        if isinstance(row, dict) and row.get("id") is not None:
            row["origin"] = labels.get(int(row["id"]), "document")
    return rows
