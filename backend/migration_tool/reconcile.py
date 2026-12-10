"""Read-only reconciliation of a finished (or partial) migration against its sources."""

from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import DA, SC, SECRET_KEY_RE, q, sha256_file

SOURCE_TABLES = {"user": "users", "project": "projects", "article": "articles", "source": "sources",
                 "competitor": "competitors", "document": "project_documents",
                 "competitor_finding": "competitor_findings", "verification_request": "verification_requests",
                 "pipeline_run": "pipeline_runs", "collection_run": "collection_runs"}
# strata-scraper's pipeline_runs are collection runs here
SC_TABLE_OVERRIDE = {"collection_run": "pipeline_runs", "pipeline_run": None}
DA_TABLE_OVERRIDE = {"collection_run": None}


def _perms(conn, role_id) -> set[str]:
    return {r["key"] for r in conn.execute(
        "select p.key from public.role_permissions rp join public.permissions p on p.id=rp.permission_id where rp.role_id=%s",
        (role_id,))}


def reconcile(target_url: str, da_url: str | None, sc_url: str | None, *, target_storage: Path | None = None) -> dict:
    tgt = psycopg.connect(target_url, row_factory=dict_row)
    src: dict[str, psycopg.Connection] = {}
    for system, url in ((DA, da_url), (SC, sc_url)):
        if url:
            src[system] = psycopg.connect(url, row_factory=dict_row, options="-c default_transaction_read_only=on")
    checks: list[dict] = []

    def add(name: str, ok: bool, detail=None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    def one(sql: str, params: tuple = ()):
        row = tgt.execute(sql, params).fetchone()
        return next(iter(row.values())) if row else None

    def has_table(conn, table: str) -> bool:
        return bool(conn.execute("select 1 from information_schema.tables where table_schema='public' and table_name=%s", (table,)).fetchone())

    # 1. per-entity counts: every source row is created, merged, reused or listed as unresolved
    counts: dict[str, dict] = {}
    for etype, default in SOURCE_TABLES.items():
        per = {}
        for system, conn in src.items():
            override = (SC_TABLE_OVERRIDE if system == SC else DA_TABLE_OVERRIDE)
            table = override.get(etype, default) if etype in override else default
            if table is None or not has_table(conn, table):
                continue
            total = conn.execute(f"select count(*) c from public.{q(table)}").fetchone()["c"]
            by = {r["action"]: r["n"] for r in tgt.execute(
                "select action, count(*) n from public.migration_id_map where source_system=%s and entity_type=%s group by action",
                (system, etype))}
            unresolved = one("select count(distinct legacy_id) from public.migration_unresolved where source_system=%s and entity_type=%s "
                             "and reason not in ('reference_dropped','citations_unmapped','file_missing','file_hash_mismatch')", (system, etype))
            accounted = sum(by.values()) + unresolved
            per[system] = {"source": total, "created": by.get("created", 0), "merged": by.get("merged", 0),
                           "reused": by.get("reused", 0), "unresolved": unresolved}
            add(f"count:{system}:{etype}", accounted == total, {**per[system], "accounted": accounted})
        counts[etype] = per

    # 2. orphans
    for etype, table in (("user", "users"), ("project", "projects"), ("article", "articles"), ("source", "sources"),
                         ("competitor", "competitors"), ("document", "project_documents"), ("pipeline_run", "pipeline_runs"),
                         ("collection_run", "collection_runs"), ("competitor_finding", "competitor_findings"),
                         ("verification_request", "verification_requests")):
        missing = one(f"select count(*) from public.migration_id_map m where m.entity_type=%s and m.action<>'reused' and not exists "
                      f"(select 1 from public.{q(table)} t where t.id::text = m.new_id)", (etype,))
        add(f"orphan:id_map->{table}", missing == 0, {"missing": missing})
    for name, sql in {
        "migrated articles without an origin row": "select count(*) from public.migration_id_map m where m.entity_type='article' and not exists (select 1 from public.article_origins o where o.article_id=m.new_id::bigint)",
        "article_projects pointing nowhere": "select count(*) from public.article_projects l where not exists (select 1 from public.articles a where a.id=l.article_id) or not exists (select 1 from public.projects p where p.id=l.project_id)",
        "article linked to a project it was removed from": "select count(*) from public.article_projects l join public.removed_article_projects r using (article_id, project_id)",
        "finding citations to a missing article": "select count(*) from public.competitor_findings f, jsonb_array_elements(case when jsonb_typeof(f.evidence)='array' then f.evidence else '[]'::jsonb end) e where e->>'article_id' is not null and not exists (select 1 from public.articles a where a.id=(e->>'article_id')::bigint)",
        "verification requests whose media row is missing": "select count(*) from public.verification_requests v where v.media_sha256 is not null and not exists (select 1 from public.media_assets m where m.sha256=v.media_sha256)",
    }.items():
        n = one(sql)
        add(f"orphan:{name}", n == 0, {"rows": n})

    # 3. timestamps preserved (created_at of created rows)
    for system, conn in src.items():
        bad = sampled = 0
        for table, etype in (("articles", "article"), ("projects", "project"), ("users", "user")):
            if not has_table(conn, table):
                continue
            for row in conn.execute(f"select id, created_at from public.{table} order by id limit 1000").fetchall():
                m = tgt.execute("select new_id, action from public.migration_id_map where source_system=%s and entity_type=%s and legacy_id=%s",
                                (system, etype, str(row["id"]))).fetchone()
                if m and m["action"] == "created":
                    sampled += 1
                    bad += one(f"select created_at from public.{table} where id=%s", (int(m["new_id"]),)) != row["created_at"]
        add(f"timestamps:{system}:created_at preserved", bad == 0, {"sampled": sampled, "different": bad})

    # 4. permissions: roles never widen, project access never grows
    widened = []
    for system, conn in src.items():
        for m in tgt.execute("select legacy_id, new_id from public.migration_id_map where source_system=%s and entity_type='user' and action='created'", (system,)).fetchall():
            u = conn.execute("select r.id, r.full_access from public.users x join public.roles r on r.id=x.role_id where x.id=%s", (int(m["legacy_id"]),)).fetchone()
            t = tgt.execute("select r.id, r.full_access from public.users x join public.roles r on r.id=x.role_id where x.id=%s", (int(m["new_id"]),)).fetchone()
            if not u or not t:
                continue
            extra = _perms(tgt, t["id"]) - _perms(conn, u["id"])
            if (t["full_access"] and not u["full_access"]) or (not t["full_access"] and not u["full_access"] and extra):
                widened.append({"system": system, "legacy_user": m["legacy_id"], "extra": sorted(extra)})
    add("permissions:no role widening", not widened, widened[:20])
    expected = set()
    for system, conn in src.items():
        if not has_table(conn, "project_users"):
            continue
        for e in conn.execute("select user_id, project_id from public.project_users").fetchall():
            u = tgt.execute("select new_id from public.migration_id_map where source_system=%s and entity_type='user' and legacy_id=%s", (system, str(e["user_id"]))).fetchone()
            p = tgt.execute("select new_id from public.migration_id_map where source_system=%s and entity_type='project' and legacy_id=%s", (system, str(e["project_id"]))).fetchone()
            if u and p:
                expected.add((int(u["new_id"]), int(p["new_id"])))
    users = {int(r["new_id"]) for r in tgt.execute("select new_id from public.migration_id_map where entity_type='user'")}
    projects = {int(r["new_id"]) for r in tgt.execute("select new_id from public.migration_id_map where entity_type='project'")}
    extra_edges = [(r["user_id"], r["project_id"]) for r in tgt.execute("select user_id, project_id from public.project_users")
                   if r["user_id"] in users and r["project_id"] in projects and (r["user_id"], r["project_id"]) not in expected]
    add("permissions:no project access beyond the sources", not extra_edges, extra_edges[:20])
    add("sessions:none left (reset at cutover)", one("select count(*) from public.sessions") == 0)
    add("schedules:imported report schedules disabled", one(
        "select count(*) from public.migration_id_map m join public.report_schedules s on s.id=m.new_id::bigint "
        "where m.entity_type='report_schedule' and m.action='created' and s.enabled") == 0)
    add("schedules:collection repeat and News Collector off for migrated projects", one(
        "select count(*) from public.project_collection_settings c where (c.repeat_enabled or c.news_collector_enabled) and exists "
        "(select 1 from public.migration_id_map m where m.entity_type='project' and m.new_id=c.project_id::text)") == 0)
    add("secrets:no secret-like setting copied", not [r["key"] for r in tgt.execute(
        "select key from public.runtime_settings where set_by_name='migration'") if SECRET_KEY_RE.search(r["key"])])

    # 5. files
    files = tgt.execute("select * from public.migration_files").fetchall()
    bad_files = []
    for f in files:
        p = Path(f["target_path"])
        if not p.is_absolute() and target_storage:
            p = target_storage / p
        if not p.is_file() or sha256_file(p) != f["sha256"]:
            bad_files.append(f["target_path"])
    add("files:every copied file matches its recorded sha256", not bad_files, {"checked": len(files), "bad": bad_files[:20]})
    missing_ok = {r["legacy_id"] for r in tgt.execute("select legacy_id from public.migration_unresolved where entity_type='document' and reason='file_missing'")}
    no_hash = []
    for d in tgt.execute("select d.id, d.storage_path, m.legacy_id from public.project_documents d join public.migration_id_map m "
                         "on m.entity_type='document' and m.new_id=d.id::text").fetchall():
        hashed = tgt.execute("select 1 from public.migration_files f where f.entity_type='document' and f.legacy_id=%s", (d["legacy_id"],)).fetchone()
        if not hashed and d["legacy_id"] not in missing_ok:
            no_hash.append(d["id"])
    add("files:every migrated document has a hashed file or a file_missing entry", not no_hash, no_hash[:20])

    unresolved = tgt.execute("select source_system, entity_type, legacy_id, reason, detail from public.migration_unresolved order by id").fetchall()
    merges = tgt.execute("select source_system, entity_type, legacy_id, new_id, note from public.migration_id_map where action='merged' order by entity_type, source_system, legacy_id").fetchall()
    for conn in [tgt, *src.values()]:
        conn.close()
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "counts": counts, "unresolved": unresolved, "merges": merges}
