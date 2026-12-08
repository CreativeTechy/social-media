"""The default source pack: an opt-in set of collection sources for a project.

Ported from strata-scraper's `services/sources/default_sources.py` and its
`default_sources.json` (next to this file, so it ships in the backend image):
a curated set of Middle East / international news RSS feeds - partly from
github.com/ramyatrouny/leb-news-monitor's feed list (MIT), partly Google News
search feeds per country, plus "indicator" feeds (gold, crude, fuel prices,
the LBP rate, shipping lanes, global markets) whose articles the Sunday
Report's indicators read.

Differences from strata-scraper:

* **Opt-in, never automatic.** B linked the pack to every new project unless
  the wizard opted out. Here nothing happens until someone applies it to a
  project (`POST /api/projects/{id}/collection-sources/defaults`), which
  records `project_collection_settings.uses_default_sources = true`.
* **Idempotent re-apply instead of a startup backfill.** B's startup
  `backfill_default_sources()` linked newly added (`added`-dated) entries to
  every opted-in project. Here re-applying the pack links whatever is missing
  - including entries added to the file since - and nothing runs at startup.
* Sources are created through `sources_store.create_source()` so whatever
  validation it applies covers the pack too; an existing source with the
  same URL is linked as it is (a rename or a disable made on the Sources page
  is kept).
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

import db
from services.collection import sources_store

logger = logging.getLogger(__name__)

DEFAULT_SOURCES_PATH = Path(__file__).resolve().parent / "default_sources.json"


@lru_cache(maxsize=1)
def load_default_sources() -> tuple[dict, ...]:
    try:
        entries = json.loads(DEFAULT_SOURCES_PATH.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Could not read %s", DEFAULT_SOURCES_PATH)
        return ()
    cleaned, seen = [], set()
    for entry in entries if isinstance(entries, list) else []:
        url = str((entry or {}).get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        cleaned.append({
            "name": str(entry.get("name") or "").strip() or url,
            "url": url,
            "source_type": "rss",
            "language": str(entry.get("language") or "").strip() or None,
            "region": str(entry.get("region") or "").strip() or None,
            "added": str(entry.get("added") or "").strip() or None,
        })
    return tuple(cleaned)


def _existing_ids(urls: list[str]) -> dict[str, int]:
    if not urls:
        return {}
    rows = db.fetch_all("select id, url from sources where url = any(%s)", (urls,))
    return {row["url"]: int(row["id"]) for row in rows}


def default_sources_status(project_id: int) -> dict:
    """{uses_default_sources, total, linked}: whether the project opted in
    (None = never decided) and how much of the current pack it has."""
    pack = load_default_sources()
    ids = list(_existing_ids([s["url"] for s in pack]).values())
    linked = 0
    if ids:
        row = db.fetch_one(
            "select count(*) as n from project_sources where project_id = %s and source_id = any(%s)",
            (int(project_id), ids),
        )
        linked = int(row["n"]) if row else 0
    setting = db.fetch_one(
        "select uses_default_sources from project_collection_settings where project_id = %s", (int(project_id),)
    )
    return {
        "uses_default_sources": setting["uses_default_sources"] if setting else None,
        "total": len(pack),
        "linked": linked,
    }


def apply_default_sources(project_id: int, *, created_by: int | None = None) -> dict:
    """Create the pack's missing sources, link every one to the project and
    record the opt-in. Safe to repeat: the second call creates and links
    nothing. Returns {created, newly_linked, already_linked, skipped} plus
    the status after applying ({uses_default_sources, total, linked})."""
    pack = load_default_sources()
    existing = _existing_ids([s["url"] for s in pack])
    created = 0
    skipped = []
    for entry in pack:
        if entry["url"] in existing:
            continue
        payload = {
            "url": entry["url"],
            "name": entry["name"],
            "source_type": entry["source_type"],
            "enabled": True,
            "settings": {k: v for k, v in (("default_pack", True), ("language", entry["language"]),
                                            ("region", entry["region"])) if v is not None},
        }
        try:
            source = sources_store.create_source(payload, created_by=created_by)
            existing[entry["url"]] = int(source["id"])
            created += 1
        except ValueError as exc:
            skipped.append({"url": entry["url"], "error": str(exc)})
        except Exception as exc:  # created concurrently (unique url)
            again = _existing_ids([entry["url"]])
            if entry["url"] in again:
                existing.update(again)
            else:
                logger.warning("default sources: could not create %s (%s)", entry["url"], type(exc).__name__)
                skipped.append({"url": entry["url"], "error": "source_create_failed"})

    ids = sorted(existing.values())
    newly_linked = 0
    with db.transaction() as cur:
        if ids:
            cur.execute(
                """
                insert into project_sources (project_id, source_id)
                select %s, id from sources where id = any(%s)
                on conflict do nothing
                """,
                (int(project_id), ids),
            )
            newly_linked = cur.rowcount or 0
        cur.execute(
            """
            insert into project_collection_settings (project_id, uses_default_sources)
            values (%s, true)
            on conflict (project_id) do update set uses_default_sources = true
            """,
            (int(project_id),),
        )
    return {
        "created": created,
        "newly_linked": newly_linked,
        "already_linked": len(ids) - newly_linked,
        "skipped": skipped,
        **default_sources_status(project_id),
    }
