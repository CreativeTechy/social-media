"""Postgres-backed project helpers.

A project here owns documents, articles, and the users who can see it. It has
no sources and no schedule: nothing is fetched, so there is nothing to fetch on
a cadence - `last_run_at`/`last_run_status` record the project's most recent
analysis run and that is the whole of its run state.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from typing import Iterable

import config
import db
from services.auth import users_store
from embeddings import build_project_embedding_text, get_embedding
from psycopg.types.json import Jsonb
import logging

logger = logging.getLogger(__name__)


PROJECT_SELECT = (
    "id,name,mode,status,description,location,location_type,target_audience,hashtags,keywords,usernames,"
    "start_date,end_date,embedding_json,embedding_model,embedding_source,embedded_at,"
    "last_run_at,last_run_status,"
    "created_at,updated_at"
)

PROJECT_SELECT_FIELDS = tuple(PROJECT_SELECT.split(","))
PROJECT_MUTABLE_FIELDS = (
    "name",
    "status",
    "description",
    "location",
    "location_type",
    "target_audience",
    "hashtags",
    "keywords",
    "usernames",
    "start_date",
    "end_date",
)
PROJECT_EMBEDDING_FIELDS = ("embedding_json", "embedding_model", "embedding_source", "embedded_at")

LOCATION_TYPES = ("on_site", "remote", "hybrid")


@lru_cache(maxsize=1)
def _project_table_columns():
    if not config.DATABASE_URL:
        return set()

    try:
        rows = db.fetch_all(
            """
            select column_name
            from information_schema.columns
            where table_schema = 'public'
              and table_name = 'projects'
            """
        )
    except Exception:
        logger.warning("_project_table_columns() failed; using fallback", exc_info=True)
        return set()

    columns = set()
    for row in rows or []:
        column_name = str((row or {}).get("column_name") or "").strip()
        if column_name:
            columns.add(column_name)
    return columns


def _project_columns():
    columns = _project_table_columns()
    if columns:
        return columns
    return set(PROJECT_SELECT_FIELDS)


def _project_select_sql():
    columns = _project_columns()
    selected = [field for field in PROJECT_SELECT_FIELDS if field in columns]
    return ",".join(selected or ["id", "name", "status", "start_date", "end_date", "created_at", "updated_at"])


def _project_write_fields():
    columns = _project_columns()
    return [field for field in PROJECT_MUTABLE_FIELDS if field in columns]


def _project_embedding_fields():
    columns = _project_columns()
    return [field for field in PROJECT_EMBEDDING_FIELDS if field in columns]


def _jsonb_param(value):
    return Jsonb(value if value is not None else [])


def _clean_ids(values: Iterable) -> list[int]:
    cleaned = []
    seen = set()
    for value in values or []:
        try:
            item = int(value)
        except Exception:
            logger.debug("_clean_ids(): ignored error, using fallback", exc_info=True)
            continue
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


def _clean_terms(values: Iterable) -> list[str]:
    cleaned = []
    seen = set()
    for value in values or []:
        text = str(value or "").strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(text)
    return cleaned


def _normalize_project(row, user_ids=None):
    row = row or {}
    hashtags = row.get("hashtags") or []
    keywords = row.get("keywords") or []
    usernames = row.get("usernames") or []
    if isinstance(hashtags, str):
        hashtags = [hashtags]
    if isinstance(keywords, str):
        keywords = [keywords]
    if isinstance(usernames, str):
        usernames = [usernames]
    return {
        "id": row.get("id"),
        "name": (row.get("name") or "").strip(),
        "mode": (row.get("mode") or "sentiment").strip().lower() or "sentiment",
        "status": (row.get("status") or "draft").strip().lower() or "draft",
        "description": (row.get("description") or "").strip(),
        "location": (row.get("location") or "").strip(),
        "location_type": (row.get("location_type") or "").strip().lower(),
        "target_audience": (row.get("target_audience") or "").strip(),
        "hashtags": _clean_terms(hashtags),
        "keywords": _clean_terms(keywords),
        "usernames": _clean_terms(usernames),
        "start_date": row.get("start_date"),
        "end_date": row.get("end_date"),
        "embedding_json": row.get("embedding_json") or [],
        "embedding_model": (row.get("embedding_model") or "").strip(),
        "embedding_source": (row.get("embedding_source") or "").strip(),
        "embedded_at": row.get("embedded_at"),
        "last_run_at": row.get("last_run_at"),
        "last_run_status": (row.get("last_run_status") or "").strip(),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "user_ids": _clean_ids(user_ids or []),
    }


def _fetch_rows(query, params=None):
    if not config.DATABASE_URL:
        return []
    try:
        return db.fetch_all(query, params or ())
    except Exception:
        logger.warning("_fetch_rows() failed; using fallback", exc_info=True)
        return []


def _fetch_project_user_map():
    rows = _fetch_rows("select project_id, user_id from project_users order by project_id asc, user_id asc")
    mapping = defaultdict(list)
    for row in rows:
        try:
            project_id = int(row.get("project_id"))
            user_id = int(row.get("user_id"))
        except Exception:
            logger.debug("_fetch_project_user_map(): ignored error, using fallback", exc_info=True)
            continue
        mapping[project_id].append(user_id)
    return mapping


def _fetch_user_project_map():
    rows = _fetch_rows("select project_id, user_id from project_users order by user_id asc, project_id asc")
    mapping = defaultdict(list)
    for row in rows:
        try:
            project_id = int(row.get("project_id"))
            user_id = int(row.get("user_id"))
        except Exception:
            logger.debug("_fetch_user_project_map(): ignored error, using fallback", exc_info=True)
            continue
        mapping[user_id].append(project_id)
    return mapping


def _fetch_article_project_map(project_id):
    rows = _fetch_rows(
        "select article_id from article_projects where project_id = %s order by article_id asc",
        (int(project_id),),
    )
    ids = []
    seen = set()
    for row in rows:
        try:
            article_id = int(row.get("article_id"))
        except Exception:
            logger.debug("_fetch_article_project_map(): ignored error, using fallback", exc_info=True)
            continue
        if article_id not in seen:
            seen.add(article_id)
            ids.append(article_id)
    return ids


def _persist_project_embedding(project):
    if not config.DATABASE_URL:
        return {}

    embedding_fields = _project_embedding_fields()
    if not embedding_fields:
        return {}

    text = build_project_embedding_text(project)
    if not text:
        return {}

    embedding = get_embedding(text, role="query")
    if not embedding:
        return {}

    try:
        project_id = int(project.get("id"))
    except Exception:
        logger.warning("_persist_project_embedding() failed; using fallback", exc_info=True)
        return {}

    try:
        assignments = []
        params = []
        if "embedding_json" in embedding_fields:
            assignments.append("embedding_json = %s")
            params.append(_jsonb_param(embedding.get("embedding_json") or []))
        if "embedding_model" in embedding_fields:
            assignments.append("embedding_model = %s")
            params.append(embedding.get("embedding_model") or "")
        if "embedding_source" in embedding_fields:
            assignments.append("embedding_source = %s")
            params.append(embedding.get("embedding_source") or "")
        if "embedded_at" in embedding_fields:
            assignments.append("embedded_at = %s")
            params.append(embedding.get("embedded_at"))
        if not assignments:
            return {}
        assignments.append("updated_at = now()")
        params.append(project_id)
        row = db.fetch_one(
            f"""
            update projects
            set {", ".join(assignments)}
            where id = %s
            returning {_project_select_sql()}
            """,
            params,
        )
        if isinstance(row, dict):
            return {
                "embedding_json": row.get("embedding_json") or embedding.get("embedding_json") or [],
                "embedding_model": (row.get("embedding_model") or embedding.get("embedding_model") or "").strip(),
                "embedding_source": (row.get("embedding_source") or embedding.get("embedding_source") or "").strip(),
                "embedded_at": row.get("embedded_at") or embedding.get("embedded_at"),
            }
    except Exception:
        logger.warning("_persist_project_embedding() failed; using fallback", exc_info=True)
        return embedding

    return embedding


def list_projects(visible_project_ids=None):
    """`visible_project_ids=None` returns every project (admin/full_access
    view); otherwise only the given ids are returned, e.g. to scope non-admin
    users to the projects they're linked to via project_users."""
    if not config.DATABASE_URL:
        return []

    try:
        where_sql = ""
        params = ()
        if visible_project_ids is not None:
            ids = _clean_ids(visible_project_ids)
            if not ids:
                return []
            where_sql = "where id = any(%s)"
            params = (ids,)
        rows = db.fetch_all(
            f"""
            select {_project_select_sql()}
            from projects
            {where_sql}
            order by created_at asc
            """,
            params,
        )
        user_map = _fetch_project_user_map()
        return [_normalize_project(row, user_map.get(row.get("id"), [])) for row in rows]
    except Exception:
        logger.warning("list_projects() failed; using fallback", exc_info=True)
        return []


def list_projects_page(limit=25, offset=0, visible_project_ids=None):
    if not config.DATABASE_URL:
        return {"projects": [], "total": 0, "limit": int(limit or 0), "offset": int(offset or 0)}

    limit = max(1, min(int(limit or 25), 100))
    offset = max(0, int(offset or 0))

    try:
        where_sql = ""
        count_where_sql = ""
        list_params = []
        count_params = []
        if visible_project_ids is not None:
            ids = _clean_ids(visible_project_ids)
            if not ids:
                return {"projects": [], "total": 0, "limit": limit, "offset": offset}
            where_sql = "where id = any(%s)"
            count_where_sql = "where id = any(%s)"
            list_params = [ids]
            count_params = [ids]

        rows = db.fetch_all(
            f"""
            select {_project_select_sql()}
            from projects
            {where_sql}
            order by created_at asc
            limit %s offset %s
            """,
            (*list_params, limit, offset),
        )
        total_row = db.fetch_one(
            f"select count(*)::int as total from projects {count_where_sql}", tuple(count_params)
        )
        user_map = _fetch_project_user_map()
        projects = [
            _normalize_project(row, user_map.get(row.get("id"), []))
            for row in rows
            if isinstance(row, dict)
        ]
        total = int((total_row or {}).get("total") or len(projects))
        return {"projects": projects, "total": total, "limit": limit, "offset": offset}
    except Exception:
        logger.warning("list_projects_page() failed; using fallback", exc_info=True)
        return {"projects": [], "total": 0, "limit": limit, "offset": offset}


def get_project(project_id):
    if not config.DATABASE_URL:
        return None

    try:
        rows = db.fetch_all(
            f"""
            select {_project_select_sql()}
            from projects
            where id = %s
            limit 1
            """,
            (int(project_id),),
        )
        if not rows:
            return None
        user_map = _fetch_project_user_map()
        return _normalize_project(rows[0], user_map.get(rows[0].get("id"), []))
    except Exception:
        logger.warning("get_project() failed; using fallback", exc_info=True)
        return None


def _validate_location_type(value):
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text not in LOCATION_TYPES:
        raise ValueError(f"location_type must be one of {', '.join(LOCATION_TYPES)}.")
    return text


def _project_payload(project):
    if not isinstance(project, dict):
        project = {}

    hashtags = project.get("hashtags")
    keywords = project.get("keywords")
    usernames = project.get("usernames")
    if isinstance(hashtags, str):
        hashtags = [part.strip() for part in hashtags.replace("\n", ",").split(",")]
    if isinstance(keywords, str):
        keywords = [part.strip() for part in keywords.replace("\n", ",").split(",")]
    if isinstance(usernames, str):
        usernames = [part.strip() for part in usernames.replace("\n", ",").split(",")]

    return {
        "name": (project.get("name") or "").strip(),
        "status": (project.get("status") or "draft").strip().lower() or "draft",
        "description": (project.get("description") or "").strip() or None,
        "location": (project.get("location") or "").strip() or None,
        "location_type": _validate_location_type(project.get("location_type")),
        "target_audience": (project.get("target_audience") or "").strip() or None,
        "hashtags": _clean_terms(hashtags or []),
        "keywords": _clean_terms(keywords or []),
        "usernames": _clean_terms(usernames or []),
        "start_date": project.get("start_date") or None,
        "end_date": project.get("end_date") or None,
    }


def record_run_completion(project_id, *, status, completed_at=None):
    """Stamp the project with how its most recent analysis run ended."""
    if not config.DATABASE_URL or project_id is None:
        return None

    completed_at = completed_at or datetime.now(timezone.utc)
    if not get_project(project_id):
        return None

    assignments = ["last_run_at = %s", "last_run_status = %s"]
    params = [completed_at, str(status or "").strip().lower(), int(project_id)]
    try:
        row = db.fetch_one(
            f"""
            update projects
            set {", ".join(assignments)}
            where id = %s
            returning {_project_select_sql()}
            """,
            params,
        )
        return _normalize_project(row) if row else None
    except Exception:
        logger.warning("record_run_completion() failed; using fallback", exc_info=True)
        return None


def _set_project_users(project_id, user_ids):
    project_id = int(project_id)
    user_ids = _clean_ids(user_ids)
    try:
        db.execute("delete from project_users where project_id = %s", (project_id,))
        for user_id in user_ids:
            db.execute(
                """
                insert into project_users (project_id, user_id)
                values (%s, %s)
                on conflict (project_id, user_id) do nothing
                """,
                (project_id, user_id),
            )
        return user_ids
    except Exception:
        logger.warning("_set_project_users() failed; using fallback", exc_info=True)
        return []


def persist_project_embedding_for_id(project_id):
    if not config.DATABASE_URL:
        return {}

    project = get_project(project_id)
    if not project:
        return {}
    return _persist_project_embedding(project)


def create_project(project, *, embed=True):
    if not config.DATABASE_URL:
        return None

    payload = _project_payload(project)
    if not payload["name"]:
        return None

    # Every project is linked to the admin (full_access) user(s) by default,
    # on top of whatever users were explicitly selected at creation time.
    user_ids = _clean_ids(list(project.get("user_ids") or []) + users_store.list_full_access_user_ids())
    try:
        write_fields = _project_write_fields()
        if not write_fields:
            return None
        insert_columns = ", ".join(write_fields)
        insert_values = ", ".join(["%s"] * len(write_fields))
        params = [
            _jsonb_param(payload[field]) if field in {"hashtags", "keywords", "usernames"} else payload[field]
            for field in write_fields
        ]
        row = db.fetch_one(
            f"""
            insert into projects ({insert_columns})
            values ({insert_values})
            returning {_project_select_sql()}
            """,
            params,
        )
        if not row:
            return None
        created = _normalize_project(row)
        if embed:
            created.update(_persist_project_embedding(created))
        if user_ids:
            created["user_ids"] = set_project_users(created["id"], user_ids)
        else:
            created["user_ids"] = []
        return created
    except Exception as e:
        raise RuntimeError(f"Database request failed: {e}") from e


def update_project(project_id, project, *, embed=True):
    if not config.DATABASE_URL:
        return None

    payload = _project_payload(project)
    user_ids = project.get("user_ids") if isinstance(project, dict) else None
    try:
        write_fields = _project_write_fields()
        if not write_fields:
            return None
        assignments = ", ".join(f"{field} = %s" for field in write_fields)
        params = [
            _jsonb_param(payload[field]) if field in {"hashtags", "keywords", "usernames"} else payload[field]
            for field in write_fields
        ]
        params.append(int(project_id))
        row = db.fetch_one(
            f"""
            update projects
            set {assignments},
                updated_at = now()
            where id = %s
            returning {_project_select_sql()}
            """,
            params,
        )
        if not row:
            return None
        normalized = _normalize_project(row)
        if embed:
            normalized.update(_persist_project_embedding(normalized))
        if user_ids is not None:
            # Keep admin (full_access) users linked even if they weren't in
            # the submitted selection, so the "admin sees every project"
            # invariant survives edits to the linkage.
            merged_user_ids = _clean_ids(list(user_ids or []) + users_store.list_full_access_user_ids())
            normalized["user_ids"] = _set_project_users(project_id, merged_user_ids)
        else:
            normalized["user_ids"] = list_project_user_ids(project_id)
        return normalized
    except Exception as e:
        raise RuntimeError(f"Database request failed: {e}") from e


def delete_project(project_id):
    if not config.DATABASE_URL:
        return False

    try:
        db.execute("delete from projects where id = %s", (int(project_id),))
        return True
    except Exception:
        logger.warning("delete_project() failed; using fallback", exc_info=True)
        return False


def set_project_users(project_id, user_ids):
    if not config.DATABASE_URL:
        return []
    return _set_project_users(project_id, user_ids)


def list_project_user_ids(project_id):
    if not config.DATABASE_URL:
        return []

    try:
        rows = _fetch_rows(
            "select user_id from project_users where project_id = %s order by user_id asc",
            (int(project_id),),
        )
        ids = []
        seen = set()
        for row in rows:
            try:
                user_id = int(row.get("user_id"))
            except Exception:
                logger.debug("list_project_user_ids(): ignored error, using fallback", exc_info=True)
                continue
            if user_id not in seen:
                seen.add(user_id)
                ids.append(user_id)
        return ids
    except Exception:
        logger.warning("list_project_user_ids() failed; using fallback", exc_info=True)
        return []


def project_ids_by_user_map():
    """Bulk project_id lookup for every linked user, e.g. for the linkage UI roster."""
    if not config.DATABASE_URL:
        return {}
    return dict(_fetch_user_project_map())


def list_project_ids_for_user(user_id):
    """Project ids a non-admin user is linked to, i.e. the projects visible to them."""
    if not config.DATABASE_URL:
        return []

    try:
        rows = _fetch_rows(
            "select project_id from project_users where user_id = %s order by project_id asc",
            (int(user_id),),
        )
        ids = []
        seen = set()
        for row in rows:
            try:
                project_id = int(row.get("project_id"))
            except Exception:
                logger.debug("list_project_ids_for_user(): ignored error, using fallback", exc_info=True)
                continue
            if project_id not in seen:
                seen.add(project_id)
                ids.append(project_id)
        return ids
    except Exception:
        logger.warning("list_project_ids_for_user() failed; using fallback", exc_info=True)
        return []


def project_has_articles(project_id):
    """Whether the project has any article at all.

    Used to tell "nothing has been uploaded yet" apart from "documents are
    uploaded but nothing has been approved into an article", which read the
    same from an empty findings/analysis result otherwise.
    """
    if not config.DATABASE_URL or project_id is None:
        return False
    try:
        row = db.fetch_one(
            "select exists(select 1 from article_projects where project_id = %s) as has_articles",
            (int(project_id),),
        )
        return bool((row or {}).get("has_articles"))
    except Exception:
        logger.warning("project_has_articles() failed; using fallback", exc_info=True)
        return False


def set_article_projects(article_ids, project_id, similarity_scores=None):
    if not config.DATABASE_URL:
        return 0

    article_ids = _clean_ids(article_ids)
    if not article_ids:
        return 0

    project_id = int(project_id)
    score_map = {}
    if isinstance(similarity_scores, dict):
        for key, value in similarity_scores.items():
            try:
                article_key = int(key)
            except Exception:
                logger.debug("set_article_projects(): ignored error, using fallback", exc_info=True)
                continue
            try:
                score_map[article_key] = float(value)
            except Exception:
                logger.debug("set_article_projects(): ignored error, using fallback", exc_info=True)
                continue

    try:
        db.execute("delete from article_projects where project_id = %s and article_id = any(%s)", (project_id, article_ids))
        for article_id in article_ids:
            db.execute(
                """
                insert into article_projects (article_id, project_id, similarity_score)
                values (%s, %s, %s)
                on conflict (article_id, project_id) do update
                set similarity_score = excluded.similarity_score,
                    created_at = article_projects.created_at
                """,
                (article_id, project_id, score_map.get(article_id)),
            )
        return len(article_ids)
    except Exception:
        logger.warning("set_article_projects() failed; using fallback", exc_info=True)
        return 0


def list_article_similarity_scores_for_project(project_id):
    if not config.DATABASE_URL:
        return {}

    try:
        rows = _fetch_rows(
            "select article_id, similarity_score from article_projects where project_id = %s order by article_id asc",
            (int(project_id),),
        )
    except Exception:
        logger.warning("list_article_similarity_scores_for_project() failed; using fallback", exc_info=True)
        return {}

    scores = {}
    for row in rows:
        try:
            article_id = int(row.get("article_id"))
        except Exception:
            logger.debug("list_article_similarity_scores_for_project(): ignored error, using fallback", exc_info=True)
            continue
        try:
            scores[article_id] = float(row.get("similarity_score"))
        except Exception:
            logger.debug("list_article_similarity_scores_for_project(): ignored error, using fallback", exc_info=True)
            continue
    return scores


def list_article_ids_for_project(project_id):
    """Every article linked to the project, via `article_projects`.

    That link is now the only way an article belongs to a project - it is
    written when a document candidate is approved (or an import is scoped to a
    project), rather than being inferred from which source fetched it.
    """
    if not config.DATABASE_URL:
        return []
    return list(_fetch_article_project_map(project_id))


def diagnose_project_setup() -> str:
    """Why a project write may have failed, as an api_error code -
    `database_not_configured`, `database_unavailable`, or "" when the
    database answers (the failure was something else). The database's own
    message is logged here, never returned: it reached the dashboard before."""
    if not config.DATABASE_URL:
        return "database_not_configured"

    try:
        row = db.fetch_one("select 1 as ok")
        if not row:
            return "database_unavailable"
        return ""
    except Exception:
        logger.warning("Database health check failed", exc_info=True)
        return "database_unavailable"
