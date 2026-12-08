"""Collection sources (strata-scraper's crawl targets) and project links."""

from __future__ import annotations

from psycopg.types.json import Jsonb

import db
from services.collection import source_types

SOURCE_TYPES = source_types.SOURCE_TYPES
SOURCE_COLUMNS = "id, url, name, enabled, source_type, limited, settings, created_by, created_at, updated_at"


def _clean(payload: dict, *, partial: bool) -> dict:
    out = {}
    if "url" in payload or not partial:
        url = str(payload.get("url") or "").strip()
        if not url:
            raise ValueError("source_url_required")
        out["url"] = url
    if "name" in payload:
        out["name"] = str(payload.get("name") or "").strip() or None
    if "source_type" in payload or not partial:
        source_type = str(payload.get("source_type") or "rss").strip().lower()
        if source_type not in SOURCE_TYPES:
            raise ValueError("source_type_invalid")
        out["source_type"] = source_type
    for flag in ("enabled", "limited"):
        if flag in payload:
            out[flag] = bool(payload[flag])
    if "settings" in payload:
        settings = payload.get("settings") or {}
        if not isinstance(settings, dict):
            raise ValueError("source_settings_invalid")
        out["settings"] = Jsonb(settings)
    return out


def create_source(payload: dict, *, created_by: int | None = None) -> dict:
    fields = _clean(source_types.prepare(payload), partial=False)
    fields["created_by"] = created_by
    columns = ", ".join(fields)
    placeholders = ", ".join(["%s"] * len(fields))
    return db.fetch_one(
        f"insert into sources ({columns}) values ({placeholders}) returning {SOURCE_COLUMNS}",
        tuple(fields.values()),
    )


def update_source(source_id: int, payload: dict) -> dict | None:
    existing = get_source(source_id)
    if existing is None:
        return None
    fields = _clean(source_types.prepare(payload, existing=existing), partial=True)
    if not fields:
        return get_source(source_id)
    sets = ", ".join(f"{name} = %s" for name in fields)
    return db.fetch_one(
        f"update sources set {sets} where id = %s returning {SOURCE_COLUMNS}",
        (*fields.values(), int(source_id)),
    )


def delete_source(source_id: int) -> bool:
    return db.fetch_one("delete from sources where id = %s returning id", (int(source_id),)) is not None


def get_source(source_id: int) -> dict | None:
    return db.fetch_one(f"select {SOURCE_COLUMNS} from sources where id = %s", (int(source_id),))


def list_sources(*, project_id: int | None = None, visible_project_ids: list[int] | None = None) -> list[dict]:
    """Sources with the projects they're linked to. A user without full
    access sees only the project links they can see (a source's existence is
    not project data; its links are)."""
    sources = db.fetch_all(f"select {SOURCE_COLUMNS} from sources order by id")
    links = db.fetch_all("select project_id, source_id from project_sources")
    by_source: dict[int, list[int]] = {}
    for link in links:
        if visible_project_ids is not None and int(link["project_id"]) not in set(visible_project_ids):
            continue
        by_source.setdefault(int(link["source_id"]), []).append(int(link["project_id"]))
    out = []
    for source in sources:
        project_ids = sorted(by_source.get(int(source["id"]), []))
        if project_id is not None and int(project_id) not in project_ids:
            continue
        out.append({**source, "project_ids": project_ids})
    return out


def link_source(project_id: int, source_id: int) -> bool:
    row = db.fetch_one(
        """
        insert into project_sources (project_id, source_id) values (%s, %s)
        on conflict do nothing returning project_id
        """,
        (int(project_id), int(source_id)),
    )
    return row is not None


def unlink_source(project_id: int, source_id: int) -> bool:
    row = db.fetch_one(
        "delete from project_sources where project_id = %s and source_id = %s returning project_id",
        (int(project_id), int(source_id)),
    )
    return row is not None


def list_project_sources(project_id: int) -> list[dict]:
    return db.fetch_all(
        f"""
        select {", ".join("s." + c.strip() for c in SOURCE_COLUMNS.split(","))}
        from project_sources ps join sources s on s.id = ps.source_id
        where ps.project_id = %s order by s.id
        """,
        (int(project_id),),
    )
