#!/usr/bin/env python3
"""Bring stored figures up to the {kind, min, max, approximate} shape.

The free half of updating articles analyzed before figures were parsed:
re-reads each stored figure's own text (analysis/figure_counts.py) and
rewrites insight_json.figures in place - no model call, nothing leaves the
machine. `kind` comes from the stored label ("killed", "جرحى"), since old
figures have no model-given kind, and `attributed_to` stays "" because the
old extraction never asked who cited the number.

What this can't fill in is event.type: that needs the model to read the
article again, so those articles still need a re-analysis ("Run analysis"
over all articles) before they show on the events-by-type chart and the
map's event-type filter.

Usage (from backend/):
    python scripts/backfill_figure_counts.py                 # every project
    python scripts/backfill_figure_counts.py --project 3     # one project
    python scripts/backfill_figure_counts.py --dry-run       # count, write nothing
    python scripts/backfill_figure_counts.py --snapshots     # also each run's article_analyses
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402,F401 - loads backend/.env before database access
import db  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from analysis.structured_extraction import MAX_FIGURES, normalize_figure  # noqa: E402

BATCH = 500


def renormalized(figures) -> list | None:
    """The figures in the current shape, or None when nothing changes."""
    if not isinstance(figures, list) or not figures:
        return None
    updated = [figure for figure in map(normalize_figure, figures) if figure][:MAX_FIGURES]
    return None if updated == figures else updated


# Each table's own primary key columns: pagination and every update go
# through the primary-key index, never a computed expression (which would
# scan the whole table once per updated row).
TABLE_KEYS = {
    "articles": ("id",),
    "article_analyses": ("run_id", "article_id"),
}


def _rows(table: str, project_id: int | None, after: tuple | None):
    keys = TABLE_KEYS[table]
    key_list = ", ".join(f"t.{key}" for key in keys)
    article_column = "t.article_id" if table == "article_analyses" else "t.id"
    project_clause = (
        f" and {article_column} in (select article_id from article_projects where project_id = %s)"
        if project_id is not None else ""
    )
    after_clause = f" and ({key_list}) > ({', '.join(['%s'] * len(keys))})" if after is not None else ""
    params = ([project_id] if project_id is not None else []) + (list(after) if after is not None else []) + [BATCH]
    return db.fetch_all(
        f"""
        select {key_list}, t.insight_json -> 'figures' as figures
        from {table} t
        where jsonb_typeof(t.insight_json -> 'figures') = 'array'
          and jsonb_array_length(t.insight_json -> 'figures') > 0
          {project_clause}
          {after_clause}
        order by {key_list}
        limit %s
        """,
        params,
    ) or []


def _write(table: str, key_values: tuple, original: list, updated: list) -> bool:
    """Writes the renormalized figures only while the stored ones are still
    the ones that were read - an analysis run saving this row in between has
    newer figures, which must not be replaced by these. True when written."""
    keys = TABLE_KEYS[table]
    where_keys = " and ".join(f"t.{key} = %s" for key in keys)
    row = db.execute(
        f"""
        update {table} t set insight_json = jsonb_set(t.insight_json, '{{figures}}', %s)
        where {where_keys} and t.insight_json -> 'figures' = %s
        returning 1
        """,
        (Jsonb(updated), *key_values, Jsonb(original)),
    )
    return row is not None


def backfill(table: str, project_id: int | None, dry_run: bool) -> tuple[int, int, int]:
    """(rows seen, rows changed, rows skipped because they changed meanwhile)."""
    keys = TABLE_KEYS[table]
    seen = changed = skipped = 0
    after = None
    while True:
        rows = _rows(table, project_id, after)
        if not rows:
            return seen, changed, skipped
        for row in rows:
            seen += 1
            after = tuple(row[key] for key in keys)
            updated = renormalized(row["figures"])
            if updated is None:
                continue
            if dry_run or _write(table, after, row["figures"], updated):
                changed += 1
            else:
                skipped += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", type=int, help="only this project's articles")
    parser.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    parser.add_argument("--snapshots", action="store_true", help="also rewrite every run's article_analyses snapshot")
    args = parser.parse_args()

    tables = ["articles"] + (["article_analyses"] if args.snapshots else [])
    for table in tables:
        seen, changed, skipped = backfill(table, args.project, args.dry_run)
        verb = "would update" if args.dry_run else "updated"
        note = f", skipped {skipped} changed by a concurrent analysis" if skipped else ""
        print(f"{table}: {seen} rows with figures, {verb} {changed}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
