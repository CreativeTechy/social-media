"""Legacy-data migration (phase 07): data-analysis + strata-scraper -> strata-unified.

Modes (see docs/migration.md):
  dry-run    the same engine as apply, inside one transaction that is rolled back;
             reports what would be created / merged / left unresolved. Copies no file.
  apply      migrates step by step, each step in its own transaction, recording every
             legacy row in `migration_id_map`. Running it again changes nothing.
  resume     continues the latest interrupted/failed apply, skipping finished steps.
  reconcile  read-only checks of the result against the sources (migration_tool.reconcile).

Rules the code enforces:
  * sources are opened read-only; the target must differ from both sources;
  * IDs are mapped by (source system, entity type, legacy id); equal names/ids alone
    never merge users or projects - an explicit entry in the resolutions file is needed;
  * data-analysis is the canonical lineage: its rows are migrated first and win merges;
  * a role is reused only when the unified role grants no more than the legacy one;
  * schedules are imported disabled; provider secrets are never copied; sessions are
    cleared at the end of apply (users sign in again);
  * every copied file is hashed at source and target; a mismatch is an error.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

logger = logging.getLogger(__name__)

DA = "data-analysis"
SC = "strata-scraper"
MODES = ("dry-run", "apply", "resume", "reconcile")

SECRET_KEY_RE = re.compile(r"(secret|token|password|passwd|api[_-]?key|credential|private[_-]?key)", re.I)
ANALYSIS_PREFIXES = ("sentiment", "category", "writer_tone", "article_tone", "classification", "analysis",
                     "analyzed", "extraction", "reprocess")
ANALYSIS_NAMES = {"summary", "relevance_score", "insight_json", "organizations", "entities", "topics",
                  "key_points", "risks", "opportunities", "brands", "car_models", "gender", "age_range",
                  "region", "region_confidence", "segment", "embedding", "embedding_json", "embedding_model"}


class Interrupted(RuntimeError):
    """Raised after a step finished when --stop-after asked for an interruption."""


class MigrationError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load_resolutions(path: str | Path | None) -> dict:
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _cast_id(parent: str, value: str):
    return int(value) if value.lstrip("-").isdigit() and parent not in ("pipeline_run", "collection_run") else value


class Migration:
    def __init__(self, *, target_url: str, da_url: str | None = None, sc_url: str | None = None,
                 da_storage: Path | None = None, sc_storage: Path | None = None,
                 sc_verify_storage: Path | None = None,
                 target_storage: Path | None = None, verify_storage: Path | None = None,
                 resolutions: dict | None = None, dry_run: bool = False,
                 stop_after: str | None = None, reset_sessions: bool = True):
        if target_url in (da_url, sc_url):
            raise MigrationError("the target database must not be one of the source databases")
        self.target_url = target_url
        self.urls = {DA: da_url, SC: sc_url}
        self.storage = {DA: Path(da_storage) if da_storage else None, SC: Path(sc_storage) if sc_storage else None}
        self.sc_verify_storage = Path(sc_verify_storage) if sc_verify_storage else None
        self.target_storage = Path(target_storage) if target_storage else None
        self.verify_storage = Path(verify_storage) if verify_storage else None
        self.resolutions = resolutions or {}
        self.dry_run = dry_run
        self.stop_after = stop_after
        self.reset_sessions = reset_sessions
        self.tgt = psycopg.connect(target_url, row_factory=dict_row)
        self.src: dict[str, psycopg.Connection] = {}
        for system, url in self.urls.items():
            if url:
                self.src[system] = psycopg.connect(url, row_factory=dict_row,
                                                   options="-c default_transaction_read_only=on")
        self.map: dict[tuple[str, str, str], tuple[str, str]] = {}
        self.stats: dict[str, Counter] = defaultdict(Counter)
        self._cols_cache: dict[str, dict[str, tuple[str, bool]]] = {}

    # ------------------------------------------------------------------ plumbing
    def close(self) -> None:
        for conn in [self.tgt, *self.src.values()]:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _target_cols(self, table: str) -> dict[str, tuple[str, bool]]:
        if table not in self._cols_cache:
            rows = self.tgt.execute(
                """select column_name, udt_name, is_generated, identity_generation
                   from information_schema.columns where table_schema = 'public' and table_name = %s""",
                (table,),
            ).fetchall()
            self._cols_cache[table] = {
                r["column_name"]: (r["udt_name"], not (r["is_generated"] == "ALWAYS" or r["identity_generation"] == "ALWAYS"))
                for r in rows
            }
        return self._cols_cache[table]

    def _src_has(self, system: str, table: str) -> bool:
        conn = self.src.get(system)
        if not conn:
            return False
        return bool(conn.execute("select 1 from information_schema.tables where table_schema='public' and table_name=%s",
                                 (table,)).fetchone())

    def _src_rows(self, system: str, sql: str, params: tuple = ()) -> list[dict]:
        if system not in self.src:
            return []
        return self.src[system].execute(sql, params).fetchall()

    def _src_table(self, system: str, table: str, order: str = "") -> Iterator[dict]:
        if not self._src_has(system, table):
            return iter(())
        return iter(self._src_rows(system, f"select * from public.{q(table)} {order}"))

    def _reload_map(self) -> None:
        self.map = {(r["source_system"], r["entity_type"], r["legacy_id"]): (r["new_id"], r["action"])
                    for r in self.tgt.execute("select * from public.migration_id_map").fetchall()}

    def mapped(self, system: str, etype: str, legacy_id) -> str | None:
        hit = self.map.get((system, etype, str(legacy_id)))
        return hit[0] if hit else None

    def mapped_int(self, system: str, etype: str, legacy_id) -> int | None:
        value = self.mapped(system, etype, legacy_id)
        return int(value) if value is not None else None

    def _put(self, system: str, etype: str, legacy_id, new_id, action: str = "created", note: str | None = None) -> None:
        key = (system, etype, str(legacy_id))
        self.tgt.execute(
            """insert into public.migration_id_map (source_system, entity_type, legacy_id, new_id, action, note)
               values (%s,%s,%s,%s,%s,%s) on conflict (source_system, entity_type, legacy_id) do nothing""",
            (*key, str(new_id), action, note),
        )
        self.map[key] = (str(new_id), action)
        self.stats[etype][action] += 1

    def _unresolved(self, system: str, etype: str, legacy_id, reason: str, **detail) -> None:
        cur = self.tgt.execute(
            """insert into public.migration_unresolved (source_system, entity_type, legacy_id, reason, detail)
               values (%s,%s,%s,%s,%s) on conflict (source_system, entity_type, legacy_id, reason) do nothing
               returning id""",
            (system, etype, str(legacy_id), reason, Jsonb(detail)),
        )
        if cur.fetchone():
            self.stats[etype]["unresolved"] += 1

    def _insert(self, table: str, values: dict, returning: str | None = None, on_conflict: str = ""):
        cols = self._target_cols(table)
        names = [c for c in values if c in cols and cols[c][1]]
        params = []
        for c in names:
            v = values[c]
            if cols[c][0] in ("json", "jsonb") and v is not None and not isinstance(v, Jsonb):
                v = Jsonb(v)
            params.append(v)
        sql = (f"insert into public.{q(table)} ({', '.join(q(c) for c in names)}) "
               f"values ({', '.join(['%s'] * len(names))}) {on_conflict}")
        if returning:
            sql += f" returning {q(returning)}"
        cur = self.tgt.execute(sql, params)
        if returning:
            row = cur.fetchone()
            return row[returning] if row else None
        return cur.rowcount

    def _common(self, table: str, row: dict, exclude=()) -> dict:
        cols = self._target_cols(table)
        return {c: v for c, v in row.items() if c in cols and cols[c][1] and c not in exclude}

    def _one(self, sql: str, params: tuple = ()):
        row = self.tgt.execute(sql, params).fetchone()
        return str(next(iter(row.values()))) if row else None

    # ------------------------------------------------------ generic table copies
    def _copy_entity(self, system: str, src_table: str, tgt_table: str, etype: str, *, id_col: str = "id",
                     fk: dict | None = None, fk_optional: dict | None = None, exclude=(),
                     colmap: dict | None = None, find_existing: Callable[[dict], str | None] | None = None,
                     transform: Callable[[dict], dict | None] | None = None, order: str | None = None,
                     explicit_id: bool = False, after: Callable[[dict, str, str], None] | None = None) -> None:
        fk, fk_optional, colmap = fk or {}, fk_optional or {}, colmap or {}
        for row in self._src_table(system, src_table, f"order by {q(order or id_col)}"):
            lid = str(row[id_col])
            if (system, etype, lid) in self.map:
                self.stats[etype]["already"] += 1
                continue
            values = self._common(tgt_table, {colmap.get(k, k): v for k, v in row.items()}, exclude)
            if not explicit_id:
                values.pop(id_col, None)
            skip = False
            for col, parent in fk.items():
                if row.get(col) is None:
                    continue
                new = self.mapped(system, parent, row[col])
                if new is None:
                    self._unresolved(system, etype, lid, "parent_unresolved", parent=parent, parent_id=str(row[col]))
                    skip = True
                    break
                values[colmap.get(col, col)] = _cast_id(parent, new)
            if skip:
                continue
            for col, parent in fk_optional.items():
                if row.get(col) is None:
                    continue
                new = self.mapped(system, parent, row[col])
                if new is None:
                    self._unresolved(system, etype, lid, "reference_dropped", column=col, parent=parent, parent_id=str(row[col]))
                    values[colmap.get(col, col)] = None
                else:
                    values[colmap.get(col, col)] = _cast_id(parent, new)
            if transform:
                values["__row__"] = row
                values = transform(values)
                if values is None:
                    continue
                values.pop("__row__", None)
            try:
                with self.tgt.transaction():
                    existing = find_existing(values) if find_existing else None
                    if existing is not None:
                        self._put(system, etype, lid, existing, "merged", f"matched existing {tgt_table} {existing}")
                        new_id = existing
                    else:
                        has_id = id_col in self._target_cols(tgt_table)
                        new_id = self._insert(tgt_table, values, returning=id_col if has_id else None)
                        self._put(system, etype, lid, new_id if new_id is not None else lid, "created")
                    if after:
                        after(row, str(new_id), "merged" if existing is not None else "created")
            except psycopg.Error as exc:
                self._unresolved(system, etype, lid, "insert_failed", error=str(exc).splitlines()[0][:300])

    def _copy_link(self, system: str, src_table: str, tgt_table: str, etype: str, *, fk: dict,
                   fk_optional: dict | None = None, exclude=(), colmap: dict | None = None,
                   where: Callable[[dict], bool] | None = None) -> None:
        """Rows with a composite key and no surrogate id: idempotent through ON CONFLICT DO NOTHING."""
        colmap, fk_optional = colmap or {}, fk_optional or {}
        for row in self._src_table(system, src_table):
            if where and not where(row):
                continue
            ident = "|".join(str(row.get(c)) for c in fk)
            values = self._common(tgt_table, {colmap.get(k, k): v for k, v in row.items()}, exclude)
            skip = False
            for col, parent in fk.items():
                new = self.mapped(system, parent, row[col]) if row.get(col) is not None else None
                if new is None:
                    self._unresolved(system, etype, ident, "parent_unresolved", parent=parent, parent_id=str(row.get(col)))
                    skip = True
                    break
                values[colmap.get(col, col)] = _cast_id(parent, new)
            if skip:
                continue
            for col, parent in fk_optional.items():
                if row.get(col) is not None:
                    new = self.mapped(system, parent, row[col])
                    values[colmap.get(col, col)] = _cast_id(parent, new) if new else None
                    if new is None:
                        self._unresolved(system, etype, ident, "reference_dropped", column=col)
            try:
                with self.tgt.transaction():
                    n = self._insert(tgt_table, values, on_conflict="on conflict do nothing")
                self.stats[etype]["created" if n else "already"] += 1
            except psycopg.Error as exc:
                self._unresolved(system, etype, ident, "insert_failed", error=str(exc).splitlines()[0][:300])

    # ----------------------------------------------------------------- files
    def _copy_file(self, system: str, etype: str, lid, source: Path | None, target: Path, *,
                   expect_sha: str | None = None) -> str | None:
        """Copy and hash; returns the sha256, or None when the source file is missing/mismatched."""
        if source is None or not source.is_file():
            self._unresolved(system, etype, lid, "file_missing", source=str(source) if source else None)
            return None
        digest = sha256_file(source)
        if expect_sha and digest != expect_sha:
            self._unresolved(system, etype, lid, "file_hash_mismatch", expected=expect_sha, actual=digest)
            return None
        if not self.dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if sha256_file(target) != digest:
                raise MigrationError(f"checksum mismatch after copying {source} -> {target}")
            self.tgt.execute(
                """insert into public.migration_files (source_system, entity_type, legacy_id, source_path, target_path, sha256, size_bytes)
                   values (%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
                (system, etype, str(lid), source.as_posix(), target.as_posix(), digest, target.stat().st_size),
            )
        self.stats[etype + ":file"]["copied"] += 1
        return digest

    # ================================================================== STEPS
    def step_roles(self) -> None:
        overrides = self.resolutions.get("roles", {})
        target_perms: dict[str, set[str]] = defaultdict(set)
        for r in self.tgt.execute(
                "select r.name, p.key from public.roles r left join public.role_permissions rp on rp.role_id=r.id "
                "left join public.permissions p on p.id=rp.permission_id").fetchall():
            if r["key"]:
                target_perms[r["name"]].add(r["key"])
        target_roles = {r["name"]: r for r in self.tgt.execute("select * from public.roles").fetchall()}
        all_keys = {r["key"] for r in self.tgt.execute("select key from public.permissions").fetchall()}
        for system in (DA, SC):
            for role in self._src_table(system, "roles", "order by id"):
                lid = str(role["id"])
                if (system, "role", lid) in self.map:
                    self.stats["role"]["already"] += 1
                    continue
                src_perms = {r["key"] for r in self._src_rows(
                    system, "select p.key from public.role_permissions rp join public.permissions p on p.id=rp.permission_id "
                            "where rp.role_id=%s", (role["id"],))}
                forced = overrides.get(f"{system}:{role['name']}")
                if forced and forced in target_roles:
                    self._put(system, "role", lid, target_roles[forced]["id"], "reused", "operator-chosen role (resolutions)")
                    continue
                existing = target_roles.get(role["name"])
                if existing and (role["full_access"] or (not existing["full_access"] and target_perms[existing["name"]] <= src_perms)):
                    self._put(system, "role", lid, existing["id"], "reused", "unified role grants no more than the legacy one")
                    continue
                name = f"legacy-{'da' if system == DA else 'sc'}-{role['name']}"
                created = target_roles.get(name)
                if created:
                    self._put(system, "role", lid, created["id"], "reused", "legacy role created earlier")
                    continue
                new_id = self._insert("roles", {"name": name, "description": f"Imported from {system}: {role['name']}",
                                                "is_system": False, "full_access": role["full_access"]}, returning="id")
                for key in sorted(src_perms & all_keys):
                    self.tgt.execute("insert into public.role_permissions (role_id, permission_id) "
                                     "select %s, id from public.permissions where key=%s on conflict do nothing", (new_id, key))
                target_roles[name] = {"id": new_id, "name": name, "full_access": role["full_access"]}
                missing = sorted(src_perms - all_keys)
                self._put(system, "role", lid, new_id, "created",
                          "legacy role kept at its own permissions" + (f"; unknown to unified: {missing}" if missing else ""))

    def _resolution(self, section: str, da_id, sc_id) -> dict | None:
        for item in self.resolutions.get(section, []):
            if str(item.get(DA, item.get("da"))) == str(da_id) and str(item.get(SC, item.get("sc"))) == str(sc_id):
                return item
        return None

    def step_users(self) -> None:
        da_ident: dict[str, int] = {}
        for u in self._src_table(DA, "users"):
            da_ident[u["username"].lower()] = u["id"]
            if u.get("email"):
                da_ident["mail:" + u["email"].lower()] = u["id"]
        taken = {r["username"].lower() for r in self.tgt.execute("select username from public.users").fetchall()}
        taken_mail = {r["email"].lower() for r in self.tgt.execute("select email from public.users where email is not null").fetchall()}
        for system in (DA, SC):
            for user in self._src_table(system, "users", "order by id"):
                lid = str(user["id"])
                if (system, "user", lid) in self.map:
                    self.stats["user"]["already"] += 1
                    continue
                role_id = self.mapped(system, "role", user["role_id"])
                if role_id is None:
                    self._unresolved(system, "user", lid, "parent_unresolved", parent="role", parent_id=str(user["role_id"]))
                    continue
                values = {**self._common("users", user, ("id",)), "role_id": int(role_id), "last_login_at": None}
                if system == SC:
                    twin = da_ident.get(user["username"].lower()) or (da_ident.get("mail:" + user["email"].lower()) if user.get("email") else None)
                    if twin is not None:
                        res = self._resolution("users", twin, user["id"])
                        if res is None:
                            self._unresolved(system, "user", lid, "ambiguous_identity", other_system=DA, other_id=str(twin),
                                             username=user["username"], note="same username/email in both systems; add a resolution")
                            continue
                        if res.get("decision") == "merge":
                            target = self.mapped(DA, "user", twin)
                            if target is None:
                                self._unresolved(system, "user", lid, "parent_unresolved", parent="user", parent_id=str(twin))
                                continue
                            self._put(system, "user", lid, target, "merged", "same person (resolution); data-analysis role and password kept")
                            continue
                        values["username"] = f"{user['username']}-sc"
                        values["email"] = None
                if values["username"].lower() in taken or (values.get("email") and values["email"].lower() in taken_mail):
                    self._unresolved(system, "user", lid, "target_user_exists", username=values["username"],
                                     note="a different user with this username/email already exists in the target")
                    continue
                try:
                    with self.tgt.transaction():
                        new_id = self._insert("users", values, returning="id")
                        self._put(system, "user", lid, new_id, "created")
                    taken.add(values["username"].lower())
                    if values.get("email"):
                        taken_mail.add(values["email"].lower())
                except psycopg.Error as exc:
                    self._unresolved(system, "user", lid, "insert_failed", error=str(exc).splitlines()[0][:300])

    def step_projects(self) -> None:
        da_names = {p["name"].lower(): p["id"] for p in self._src_table(DA, "projects")}
        for system in (DA, SC):
            for project in self._src_table(system, "projects", "order by id"):
                lid = str(project["id"])
                if (system, "project", lid) in self.map:
                    self.stats["project"]["already"] += 1
                    continue
                values = self._common("projects", project, ("id",))
                if system == SC and project["name"].lower() in da_names:
                    da_id = da_names[project["name"].lower()]
                    res = self._resolution("projects", da_id, project["id"])
                    if res is None:
                        self._unresolved(system, "project", lid, "ambiguous_project", other_id=str(da_id), name=project["name"],
                                         note="same name in both systems; add a resolution (merge or separate)")
                        continue
                    if res.get("decision") == "merge":
                        target = self.mapped(DA, "project", da_id)
                        if target is None:
                            self._unresolved(system, "project", lid, "parent_unresolved", parent="project", parent_id=str(da_id))
                            continue
                        self._put(system, "project", lid, target, "merged", "same project (resolution)")
                        self._collection_settings(project, int(target))
                        continue
                    values["name"] = f"{project['name']} (strata-scraper)"
                try:
                    with self.tgt.transaction():
                        new_id = self._insert("projects", values, returning="id")
                        self._put(system, "project", lid, new_id, "created")
                        if system == SC:
                            self._collection_settings(project, new_id)
                except psycopg.Error as exc:
                    self._unresolved(system, "project", lid, "insert_failed", error=str(exc).splitlines()[0][:300])
        for system in (DA, SC):
            self._copy_entity(system, "business_profiles", "business_profiles", "business_profile", fk={"project_id": "project"},
                              find_existing=lambda v: self._one("select id from public.business_profiles where project_id=%s", (v.get("project_id"),)))

    def _collection_settings(self, project: dict, new_id: int) -> None:
        """strata-scraper's per-project schedule/briefing fields -> project_collection_settings, everything OFF."""
        if "repeat_enabled" not in project:
            return
        self._insert("project_collection_settings", {
            "project_id": new_id, "repeat_enabled": False,
            "repeat_interval_value": project.get("repeat_interval_value"), "repeat_interval_unit": project.get("repeat_interval_unit"),
            "repeat_weekdays": project.get("repeat_weekdays") or [], "first_run_at": project.get("first_run_at"),
            "next_run_at": None, "uses_default_sources": project.get("uses_default_sources"),
            "news_collector_enabled": False, "news_collector_language": project.get("ai_briefing_language") or "en",
            "news_collector_count": project.get("ai_briefing_count") or 5, "news_collector_date": project.get("ai_briefing_date"),
            "news_collector_timezone": project.get("ai_briefing_timezone") or "UTC",
            "news_collector_topics": project.get("ai_briefing_topics"),
            "last_collection_at": project.get("last_run_at"), "last_collection_status": project.get("last_run_status"),
        }, on_conflict="on conflict do nothing")
        self.stats["collection_settings"]["created"] += 1

    def step_project_users(self) -> None:
        for system in (DA, SC):
            self._copy_link(system, "project_users", "project_users", "project_user", fk={"project_id": "project", "user_id": "user"})

    def step_sources(self) -> None:
        self._copy_entity(SC, "sources", "sources", "source",
                          find_existing=lambda v: self._one("select id from public.sources where url=%s", (v["url"],)))
        self._copy_link(SC, "project_sources", "project_sources", "project_source", fk={"project_id": "project", "source_id": "source"})

    def _run_id_transform(self, table: str, system: str, extra: Callable[[dict, dict], None] | None = None):
        def fn(values: dict) -> dict:
            row = values["__row__"]
            new_id = row["id"]
            if self._one(f"select id from public.{table} where id=%s", (new_id,)) is not None:
                new_id = f"legacy-{'da' if system == DA else 'sc'}-{row['id']}"
            values["id"] = new_id
            if extra:
                extra(values, row)
            return values
        return fn

    def step_runs(self) -> None:
        def da_extra(values: dict, row: dict) -> None:
            if row.get("status") in ("queued", "running"):
                values["status"] = "failed"
                values["error"] = row.get("error") or "interrupted before migration"

        self._copy_entity(DA, "pipeline_runs", "pipeline_runs", "pipeline_run", fk_optional={"project_id": "project"},
                          explicit_id=True, transform=self._run_id_transform("pipeline_runs", DA, da_extra), order="created_at")
        status_map = {"success": "success", "partial": "partial", "failed": "failed", "cancelled": "cancelled",
                      "completed": "success", "done": "success"}

        def sc_extra(values: dict, row: dict) -> None:
            was = row.get("status")
            values.update({
                "project_name": self._one("select name from public.projects where id=%s", (values.get("project_id"),)) if values.get("project_id") else None,
                "trigger": "migration", "status": status_map.get(was, "failed"), "stage": row.get("stage") or "done",
                "items_seen": row.get("articles_scraped", 0), "articles_new": row.get("articles_saved", 0),
                "error": row.get("error") or ("interrupted before migration" if was not in status_map else None),
                "options": {"migrated_from": SC, "legacy_status": was},
            })

        self._copy_entity(SC, "pipeline_runs", "collection_runs", "collection_run", fk_optional={"project_id": "project"},
                          explicit_id=True, transform=self._run_id_transform("collection_runs", SC, sc_extra), order="created_at")
        for row in self._src_table(SC, "pipeline_run_sources"):
            run = self.mapped(SC, "collection_run", row["run_id"])
            ident = f"{row['run_id']}|{row['source']}"
            if run is None:
                self._unresolved(SC, "collection_run_source", ident, "parent_unresolved", parent="collection_run", parent_id=row["run_id"])
                continue
            try:
                with self.tgt.transaction():
                    n = self._insert("collection_run_sources", {
                        "run_id": run, "source_key": row["source"], "source_url": row.get("source_url"), "source_name": row["source"],
                        "status": "success", "items_seen": row.get("scraped", 0), "duplicate": row.get("duplicate", 0),
                        "content_filtered": row.get("content_filtered", 0), "date_filtered": row.get("date_filtered", 0),
                        "articles_new": row.get("saved", 0), "articles_existing": row.get("skipped_existing", 0),
                        "http_status": row.get("http_status"), "network_blocked": row.get("network_blocked", False),
                        "fetch_note": row.get("fetch_note"), "created_at": row.get("created_at")},
                        on_conflict="on conflict do nothing")
                self.stats["collection_run_source"]["created" if n else "already"] += 1
            except psycopg.Error as exc:
                self._unresolved(SC, "collection_run_source", ident, "insert_failed", error=str(exc).splitlines()[0][:300])

    def _first_link_project(self, system: str, article_id) -> int | None:
        for row in self._src_rows(system, "select project_id from public.article_projects where article_id=%s order by project_id", (article_id,)):
            new = self.mapped_int(system, "project", row["project_id"])
            if new is not None:
                return new
        return None

    def step_articles(self) -> None:
        for system in (DA, SC):
            self._migrate_articles(system)
        for system in (DA, SC):
            self._copy_entity(system, "story_groups", "story_groups", "story_group", fk_optional={"project_id": "project"},
                              exclude=("canonical_article_id",))
            for row in self._src_table(system, "articles", "order by id"):
                if row.get("story_id") is None:
                    continue
                sg, art = self.mapped(system, "story_group", row["story_id"]), self.mapped(system, "article", row["id"])
                if sg and art:
                    self.tgt.execute("update public.articles set story_id=%s where id=%s and story_id is null", (int(sg), int(art)))

    def _migrate_articles(self, system: str) -> None:
        def values_fix(values: dict) -> dict:
            row = values["__row__"]
            values.pop("pipeline_run_id", None)
            values.pop("story_id", None)
            if system == DA and row.get("pipeline_run_id"):
                run = self.mapped(DA, "pipeline_run", row["pipeline_run_id"])
                if run:
                    values["pipeline_run_id"] = run
            return values

        def after(row: dict, new_id: str, action: str) -> None:
            aid = int(new_id)
            if action == "merged":
                self._merge_article(system, row, aid)
            if system != SC:
                return
            project = self._first_link_project(SC, row["id"])
            run = self.mapped(SC, "collection_run", row.get("pipeline_run_id")) if row.get("pipeline_run_id") else None
            seen_at = row.get("fetched_at") or row.get("created_at")
            if action == "created":
                self.tgt.execute(
                    """insert into public.article_origins (article_id, first_seen_kind, first_seen_at, first_seen_project_id,
                           first_seen_collection_run_id, first_seen_source_url)
                       values (%s,'collection',%s,%s,%s,%s)
                       on conflict (article_id) do update set first_seen_kind='collection', first_seen_at=excluded.first_seen_at,
                           first_seen_project_id=excluded.first_seen_project_id,
                           first_seen_collection_run_id=excluded.first_seen_collection_run_id,
                           first_seen_source_url=excluded.first_seen_source_url""",
                    (aid, seen_at, project, run, row.get("source_url")))
            self.tgt.execute(
                """insert into public.collection_observations (article_id, project_id, collection_run_id, source_key, source_url,
                       observed_url, title, author, published_raw, published_at, content_hash, origin_metadata, observed_at)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, coalesce(%s, now()))""",
                (aid, project, run, row.get("source") or row.get("source_url") or "legacy", row.get("source_url"), row["url"],
                 row.get("title"), row.get("author"), row.get("published"), row.get("published_at"), row.get("content_hash"),
                 Jsonb({"migrated_from": SC, "legacy_article_id": row["id"], "legacy_article_action": action}), seen_at))

        self._copy_entity(system, "articles", "articles", "article",
                          find_existing=lambda v: self._one("select id from public.articles where url=%s", (v["url"],)),
                          transform=values_fix, after=after)

    def _merge_article(self, system: str, row: dict, target_id: int) -> None:
        """Same URL already in the target: documented merge. Analysis transfers only when the body is identical."""
        cur = self.tgt.execute("select content_hash, analysis_status from public.articles where id=%s", (target_id,)).fetchone()
        note = ["same url"]
        if cur and row.get("content_hash") and cur["content_hash"] and cur["content_hash"] != row["content_hash"]:
            note.append("content differs: canonical text kept, incoming analysis not transferred")
        elif cur and cur["analysis_status"] != "success" and row.get("analysis_status") == "success":
            cols = self._target_cols("articles")
            fields = [c for c in row if c in cols and cols[c][1] and (c in ANALYSIS_NAMES or c.startswith(ANALYSIS_PREFIXES))]
            if fields:
                self.tgt.execute(
                    f"update public.articles set {', '.join(f'{q(c)} = %s' for c in fields)} where id=%s",
                    [Jsonb(row[c]) if cols[c][0] in ("json", "jsonb") and row[c] is not None else row[c] for c in fields] + [target_id])
                note.append("analysis taken from the legacy row (existing row was not analyzed)")
        else:
            note.append("existing analysis kept")
        self.tgt.execute("update public.migration_id_map set note=%s where source_system=%s and entity_type='article' and legacy_id=%s",
                         ("; ".join(note), system, str(row["id"])))

    def step_article_links(self) -> None:
        self._copy_entity(DA, "removed_article_projects", "removed_article_projects", "removal",
                          fk={"article_id": "article", "project_id": "project"}, fk_optional={"manual_relevance_reviewer_id": "user"})
        removed = {(r["article_id"], r["project_id"]) for r in self.tgt.execute("select article_id, project_id from public.removed_article_projects")}
        for system in (DA, SC):
            def not_removed(row, system=system):
                a, p = self.mapped_int(system, "article", row["article_id"]), self.mapped_int(system, "project", row["project_id"])
                if a is not None and p is not None and (a, p) in removed:
                    self.stats["article_project"]["removal_respected"] += 1
                    return False
                return True
            self._copy_link(system, "article_projects", "article_projects", "article_project",
                            fk={"article_id": "article", "project_id": "project"},
                            fk_optional={"manual_relevance_reviewer_id": "user"}, where=not_removed)
        for row in self._src_table(SC, "project_article_relevance"):
            project = self.mapped_int(SC, "project", row["project_id"])
            art = self._one("select id from public.articles where url=%s", (row["url"],))
            if project is None or art is None:
                self._unresolved(SC, "article_relevance", f"{row['project_id']}|{row['url']}", "parent_unresolved")
                continue
            self.tgt.execute(
                """update public.article_projects set relevance_decision=%s, relevance_source=%s, similarity_score=%s,
                       relevance_explanation=%s, relevance_scope_hash=%s, relevance_content_hash=%s, relevance_model=%s,
                       relevance_rules_version=%s, relevance_screened_at=%s, manual_relevance_override=%s,
                       manual_relevance_reason=%s, manual_relevance_reviewer_name=%s, manual_relevance_updated_at=%s
                   where article_id=%s and project_id=%s and relevance_decision is null""",
                (row.get("decision"), row.get("decision_source"), row.get("similarity_score"), row.get("explanation"),
                 row.get("scope_hash"), row.get("content_hash"), row.get("model"), row.get("rules_version"), row.get("screened_at"),
                 row.get("manual_override"), row.get("manual_reason"), row.get("manual_reviewer_name"), row.get("manual_updated_at"),
                 int(art), project))

    def step_analysis_history(self) -> None:
        self._copy_link(DA, "article_analyses", "article_analyses", "article_analysis",
                        fk={"article_id": "article", "run_id": "pipeline_run"})

    def _document_transform(self, system: str, etype: str):
        def fn(values: dict) -> dict:
            row = values["__row__"]
            name = Path(str(row["storage_path"])).name or row["original_filename"]
            rel = Path("migrated") / "da" / etype / str(row["id"]) / name
            root = self.storage[system]
            self._copy_file(system, etype, row["id"], (root / row["storage_path"]) if root else None,
                            (self.target_storage / rel) if self.target_storage else rel)
            values["storage_path"] = str(rel).replace("\\", "/")
            return values
        return fn

    def step_documents(self) -> None:
        for table, etype in (("project_documents", "document"), ("competitor_documents", "competitor_document")):
            self._copy_entity(DA, table, table, etype, fk={"project_id": "project"},
                              fk_optional={"source_project_document_id": "document"} if table == "competitor_documents" else None,
                              transform=self._document_transform(DA, etype))
        self._copy_entity(DA, "project_document_articles", "project_document_articles", "document_article",
                          fk={"document_id": "document", "project_id": "project"}, fk_optional={"article_id": "article"})
        self._copy_entity(DA, "competitor_document_articles", "competitor_document_articles", "competitor_document_article",
                          fk={"document_id": "competitor_document", "project_id": "project"}, fk_optional={"article_id": "article"})
        self._copy_link(DA, "pipeline_run_documents", "pipeline_run_documents", "run_document", fk={"run_id": "pipeline_run"},
                        fk_optional={"document_id": "document"})

    def step_competitors(self) -> None:
        def find(values: dict) -> str | None:
            if values.get("domain"):
                return self._one("select id from public.competitors where project_id=%s and domain=%s", (values["project_id"], values["domain"]))
            return self._one("select id from public.competitors where project_id=%s and domain is null and lower(name)=lower(%s)",
                             (values["project_id"], values["name"]))
        for system in (DA, SC):
            self._copy_entity(system, "competitors", "competitors", "competitor", fk={"project_id": "project"}, find_existing=find)
        self._copy_entity(SC, "competitor_accounts", "competitor_accounts", "competitor_account", fk={"competitor_id": "competitor"},
                          fk_optional={"source_id": "source"})
        self._copy_entity(DA, "competitor_analysis_runs", "competitor_analysis_runs", "competitor_analysis_run", fk={"project_id": "project"})
        self._copy_link(DA, "competitor_articles", "competitor_articles", "competitor_article",
                        fk={"competitor_id": "competitor", "article_id": "article"})

        def remap_evidence(system: str):
            def fn(values: dict) -> dict:
                evidence = values.get("evidence")
                dropped = 0
                if isinstance(evidence, list):
                    fixed = []
                    for item in evidence:
                        if isinstance(item, dict) and item.get("article_id") is not None:
                            new = self.mapped_int(system, "article", item["article_id"])
                            item = {**item, "legacy_article_id": item["article_id"], "legacy_system": system, "article_id": new}
                            dropped += new is None
                        fixed.append(item)
                    values["evidence"] = fixed
                if dropped:
                    self._unresolved(system, "competitor_finding", values["__row__"]["id"], "citations_unmapped", count=dropped)
                return values
            return fn
        for system in (DA, SC):
            optional = {"analysis_run_id": "competitor_analysis_run"}
            if system == DA:
                optional["pipeline_run_id"] = "pipeline_run"
            self._copy_entity(system, "competitor_findings", "competitor_findings", "competitor_finding",
                              fk={"project_id": "project", "competitor_id": "competitor"}, fk_optional=optional,
                              exclude=("pipeline_run_id",) if system == SC else (), transform=remap_evidence(system))

    def step_under_scope(self) -> None:
        root = self.sc_verify_storage
        for asset in self._src_table(SC, "media_assets"):
            sha = asset["sha256"]
            if (SC, "media_asset", sha) in self.map:
                self.stats["media_asset"]["already"] += 1
                continue
            values = self._common("media_assets", asset)
            found = None
            if root and asset.get("storage_path"):
                for cand in (root / sha[:2] / Path(asset["storage_path"]).name, root / Path(asset["storage_path"]).name):
                    if cand.is_file():
                        found = cand
                        break
            target = (self.verify_storage / sha[:2] / (found.name if found else f"{sha}.bin")) if self.verify_storage else Path(f"{sha}.bin")
            digest = self._copy_file(SC, "media_asset", sha, found, target, expect_sha=sha)
            values["storage_path"] = str(target) if digest else None
            thumb_src = (root / sha[:2] / f"{sha}_thumb.jpg") if root else None
            values["thumb_path"] = None
            if thumb_src and thumb_src.is_file():
                thumb_target = (self.verify_storage / sha[:2] / f"{sha}_thumb.jpg") if self.verify_storage else Path(f"{sha}_thumb.jpg")
                self._copy_file(SC, "media_thumb", sha, thumb_src, thumb_target)
                values["thumb_path"] = str(thumb_target)
            try:
                with self.tgt.transaction():
                    self._insert("media_assets", values, on_conflict="on conflict (sha256) do nothing")
                    self._put(SC, "media_asset", sha, sha, "created", None if digest else "file missing at source")
            except psycopg.Error as exc:
                self._unresolved(SC, "media_asset", sha, "insert_failed", error=str(exc).splitlines()[0][:300])
        self._copy_entity(SC, "verification_requests", "verification_requests", "verification_request",
                          fk_optional={"user_id": "user", "project_id": "project", "reviewed_by": "user"}, exclude=("cached_from",))
        for row in self._src_table(SC, "verification_requests"):
            if row.get("cached_from") is not None:
                new, parent = self.mapped(SC, "verification_request", row["id"]), self.mapped(SC, "verification_request", row["cached_from"])
                if new and parent:
                    self.tgt.execute("update public.verification_requests set cached_from=%s where id=%s and cached_from is null", (int(parent), int(new)))
        self._copy_entity(SC, "verification_usage", "verification_usage", "verification_usage",
                          fk={"user_id": "user"}, fk_optional={"request_id": "verification_request"})

    def step_news_collector(self) -> None:
        def transform(values: dict) -> dict | None:
            row = values["__row__"]
            run = self.mapped(SC, "collection_run", row["pipeline_run_id"]) if row.get("pipeline_run_id") else None
            interrupted = row["status"] in ("running", "queued")
            if run is None:
                run = f"legacy-sc-briefing-{row['id']}"
                self._insert("collection_runs", {"id": run, "project_id": values.get("project_id"), "trigger": "migration",
                                                "status": "failed" if interrupted else "success", "stage": "done",
                                                "message": "News Collector run imported from strata-scraper",
                                                "options": {"migrated_from": SC}, "started_at": row.get("started_at"),
                                                "finished_at": row.get("finished_at")}, on_conflict="on conflict (id) do nothing")
            values["collection_run_id"] = run
            if interrupted:
                values["status"] = "failed"
                values["error"] = values.get("error") or "interrupted before migration"
            return values
        self._copy_entity(SC, "briefing_runs", "news_collector_runs", "news_collector_run", fk={"project_id": "project"},
                          transform=transform)
        self._copy_link(SC, "briefing_items", "news_collector_items", "news_collector_item",
                        fk={"briefing_run_id": "news_collector_run", "article_id": "article"},
                        colmap={"briefing_run_id": "news_collector_run_id"})

    def step_schedules_and_settings(self) -> None:
        for row in self._src_table(DA, "report_schedules", "order by id"):
            lid = str(row["id"])
            if (DA, "report_schedule", lid) in self.map:
                self.stats["report_schedule"]["already"] += 1
                continue
            existing = self._one("select id from public.report_schedules where key=%s", (row["key"],))
            if existing:
                self._put(DA, "report_schedule", lid, existing, "reused", "schedule key already present; left unchanged")
                continue
            projects = [p for p in (self.mapped_int(DA, "project", x) for x in (row.get("project_ids") or [])) if p is not None]
            new_id = self._insert("report_schedules", {**self._common("report_schedules", row, ("id",)), "enabled": False,
                                                       "project_ids": projects, "updated_by": None}, returning="id")
            self._put(DA, "report_schedule", lid, new_id, "created", "imported disabled")
        allowed: set[str] = set()
        try:
            from services.settings.runtime_settings import SETTINGS_SCHEMA  # type: ignore
            allowed = set(SETTINGS_SCHEMA)
        except Exception:  # noqa: BLE001
            logger.warning("unified settings schema not importable; no setting will be migrated")
        for system, table in ((DA, "runtime_settings"), (SC, "app_settings")):
            for row in self._src_table(system, table, "order by key"):
                key = row["key"]
                if (system, "setting", key) in self.map:
                    self.stats["setting"]["already"] += 1
                elif SECRET_KEY_RE.search(key):
                    self._unresolved(system, "setting", key, "secret_not_copied")
                elif key not in allowed:
                    self._unresolved(system, "setting", key, "not_in_unified_settings")
                else:
                    n = self.tgt.execute("insert into public.runtime_settings (key, value, set_by_name) values (%s,%s,'migration') "
                                         "on conflict (key) do nothing", (key, row["value"])).rowcount
                    if n:
                        self._put(system, "setting", key, key, "created")
                    else:
                        self._put(system, "setting", key, key, "reused", "already set; value kept")
                        if self._one("select value from public.runtime_settings where key=%s", (key,)) != row["value"]:
                            self._unresolved(system, "setting", key, "setting_conflict", note="a different value is already set; kept")
        self._copy_entity(DA, "source_trust", "source_trust", "source_trust", fk_optional={"project_id": "project", "set_by_user_id": "user"})
        self._copy_entity(DA, "source_profiles", "source_profiles", "source_profile", fk_optional={"project_id": "project", "set_by_user_id": "user"})
        self._copy_entity(DA, "evidence_provenance_reviews", "evidence_provenance_reviews", "evidence_review",
                          fk={"project_id": "project", "article_id": "article"}, fk_optional={"reviewer_id": "user"})

    def step_cutover(self) -> None:
        if self.reset_sessions:
            self.stats["session"]["reset"] += self.tgt.execute("delete from public.sessions").rowcount or 0

    STEPS = [
        ("roles", step_roles), ("users", step_users), ("projects", step_projects), ("project_users", step_project_users),
        ("sources", step_sources), ("runs", step_runs), ("articles", step_articles), ("article_links", step_article_links),
        ("analysis_history", step_analysis_history), ("documents", step_documents), ("competitors", step_competitors),
        ("under_scope", step_under_scope), ("news_collector", step_news_collector),
        ("schedules_and_settings", step_schedules_and_settings), ("cutover", step_cutover),
    ]

    # =================================================================== runner
    def run(self, mode: str) -> dict:
        if not self.tgt.execute("select to_regclass('public.migration_id_map') as t").fetchone()["t"]:
            raise MigrationError("target has no migration ledger; run `python migrate.py` on the target first")
        self.tgt.commit()
        self._reload_map()
        run_id, done = None, []
        if mode == "resume":
            row = self.tgt.execute("select * from public.migration_runs where status in ('interrupted','failed') order by id desc limit 1").fetchone()
            if not row:
                raise MigrationError("nothing to resume: no interrupted or failed run")
            run_id, done = row["id"], list(row["steps_done"])
            self.tgt.execute("update public.migration_runs set status='running', error=null where id=%s", (run_id,))
            self.tgt.commit()
        elif not self.dry_run:
            run_id = self.tgt.execute("insert into public.migration_runs (mode) values ('apply') returning id").fetchone()["id"]
            self.tgt.commit()
        try:
            for name, fn in self.STEPS:
                if name in done:
                    continue
                logger.info("step %s", name)
                fn(self)
                if not self.dry_run:
                    done.append(name)
                    self.tgt.execute("update public.migration_runs set steps_done=%s where id=%s", (Jsonb(done), run_id))
                    self.tgt.commit()
                if self.stop_after == name:
                    raise Interrupted(name)
        except Interrupted:
            if run_id:
                self.tgt.execute("update public.migration_runs set status='interrupted', finished_at=now() where id=%s", (run_id,))
                self.tgt.commit()
            raise
        except Exception as exc:
            self.tgt.rollback()
            self._reload_map()
            if run_id:
                self.tgt.execute("update public.migration_runs set status='failed', error=%s, finished_at=now() where id=%s",
                                 (str(exc)[:500], run_id))
                self.tgt.commit()
            raise
        unresolved = self.tgt.execute("select source_system, entity_type, legacy_id, reason, detail from public.migration_unresolved order by id").fetchall()
        merges = self.tgt.execute("select source_system, entity_type, legacy_id, new_id, note from public.migration_id_map where action='merged' order by entity_type, legacy_id").fetchall()
        if self.dry_run:
            self.tgt.rollback()
        elif run_id:
            self.tgt.execute("update public.migration_runs set status='complete', finished_at=now() where id=%s", (run_id,))
            self.tgt.commit()
        return {"mode": "dry-run" if self.dry_run else "apply", "entities": {k: dict(v) for k, v in sorted(self.stats.items())},
                "unresolved": unresolved, "merges": merges}
