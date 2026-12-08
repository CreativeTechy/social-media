#!/usr/bin/env python3
"""Re-read every article's publish date with the current parser.

The free fix for articles saved before a date format was understood (Arabic
month names, Hijri dates, Arabic-Indic digits): re-parses each one's own
`published` text (or `published_original`, the Arabic text it was saved as)
through `timestamps.parse_published`, rewrites `published_at` /
`published_precision`, and stores an Arabic date in English (ISO 8601) with
the original moved to `published_original` - the same thing `store.py` now
does on every save. No model call, nothing leaves the machine. Run after
migration 0068.

Usage (from backend/):
    python scripts/backfill_published_dates.py                # every article
    python scripts/backfill_published_dates.py --project 3    # one project
    python scripts/backfill_published_dates.py --dry-run      # count, write nothing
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

from timestamps import english_published, parse_published  # noqa: E402

BATCH = 500


def reparsed(row: dict) -> dict | None:
    """The row's date columns as the current parser writes them, or None when
    nothing changes."""
    original = row.get("published_original")
    raw = original if original else row.get("published")
    if raw is None or not str(raw).strip():
        return None
    parsed, precision = parse_published(raw)
    english = english_published(raw)
    target = {
        "published": english if english is not None else raw,
        "published_original": raw if english is not None else None,
        "published_at": parsed,
        "published_precision": precision,
    }
    current = {key: row.get(key) for key in target}
    return None if current == target else target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", type=int, help="only this project's articles")
    parser.add_argument("--dry-run", action="store_true", help="count changes, write nothing")
    args = parser.parse_args(argv)

    project_clause = (
        " and id in (select article_id from article_projects where project_id = %s)"
        if args.project is not None else ""
    )
    after, seen, changed, dated = 0, 0, 0, 0
    while True:
        params = ([args.project] if args.project is not None else []) + [after, BATCH]
        rows = db.fetch_all(
            f"""
            select id, published, published_original, published_at, published_precision
            from articles
            where nullif(btrim(coalesce(published_original, published)), '') is not null
              {project_clause}
              and id > %s
            order by id
            limit %s
            """,
            params,
        ) or []
        if not rows:
            break
        for row in rows:
            seen += 1
            update = reparsed(row)
            if update is None:
                continue
            changed += 1
            if update["published_at"] is not None:
                dated += 1
            if not args.dry_run:
                db.execute(
                    """
                    update articles
                    set published = %s, published_original = %s,
                        published_at = %s, published_precision = %s
                    where id = %s
                    """,
                    (update["published"], update["published_original"],
                     update["published_at"], update["published_precision"], row["id"]),
                )
        after = rows[-1]["id"]

    verb = "would change" if args.dry_run else "changed"
    print(f"{seen} dated articles read, {verb} {changed} ({dated} with a readable date)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
