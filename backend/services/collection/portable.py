"""Portable (export/import) form of collection provenance.

A JSONL export is an archive that must re-import into *another* database, so
nothing in the portable form may be a database-local id: no article id,
source id or project id. Collection runs are identified by their uuid-hex run
id (globally unique, the same convention strata-scraper's
`source_run_snapshot.id` uses), sources by their URL.

    "collection_origin": {
        "first_seen_kind": "collection" | "upload" | "import" | "legacy",
        "first_seen_at": "...",
        "collection_run_id": "<uuid hex>" | null,
        "source_url": "https://feed.example/rss" | null,
        "source_type": "rss" | null
    }

On import (services/documents/records.py) it rides into
`source_provenance.collection_origin`, alongside the scraper-format
`source_run_snapshot`, and never becomes a foreign key: the run it names does
not exist in the importing database.
"""

from __future__ import annotations

import logging
from itertools import islice

import config
import db


logger = logging.getLogger(__name__)


def chunked(iterable, size):
    iterator = iter(iterable)
    while True:
        chunk = list(islice(iterator, size))
        if not chunk:
            return
        yield chunk


def collection_origins(article_ids) -> dict:
    ids = sorted({int(i) for i in article_ids if i is not None})
    if not ids or not config.DATABASE_URL:
        return {}
    try:
        rows = db.fetch_all(
            """
            select article_id, first_seen_kind, first_seen_at, first_seen_collection_run_id,
                   first_seen_source_url, first_seen_source_type
            from article_origins where article_id = any(%s)
            """,
            (ids,),
        )
    except Exception:
        # A database without migration 0075 yet: export without it rather
        # than failing the whole export.
        logger.warning("collection origin lookup failed; exporting without it", exc_info=True)
        return {}
    return {int(row["article_id"]): portable_origin(row) for row in rows}


def portable_origin(row: dict) -> dict:
    first_seen_at = row.get("first_seen_at")
    return {
        "first_seen_kind": row.get("first_seen_kind"),
        "first_seen_at": first_seen_at.isoformat() if hasattr(first_seen_at, "isoformat") else first_seen_at,
        "collection_run_id": row.get("first_seen_collection_run_id"),
        "source_url": row.get("first_seen_source_url"),
        "source_type": row.get("first_seen_source_type"),
    }


def parse_portable_origin(value) -> dict | None:
    """Validate an imported `collection_origin` (see module docstring)."""
    if not isinstance(value, dict):
        return None
    kind = str(value.get("first_seen_kind") or "").strip()
    if kind not in {"collection", "upload", "import", "legacy"}:
        return None
    out = {"first_seen_kind": kind}
    for key in ("first_seen_at", "collection_run_id", "source_url", "source_type"):
        item = value.get(key)
        out[key] = str(item) if item not in (None, "") else None
    return out
