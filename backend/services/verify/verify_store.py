"""Postgres storage for Under Scope checks (`verification_requests`), the
media they were run on (`media_assets`), the quota ledger
(`verification_usage`) and the reviewer-override history
(`verification_reviews`, append-only).

Checks are persisted rather than kept in a process-memory registry: the
history is part of the product (who checked what, what was sent to which
provider, and what a reviewer overrode), progress lines are appended to the
row itself and the dashboard polls GET /api/verify/{id}.

Visibility filters (`scope_*`) take the caller's (user_id, project_ids):
project_ids None = no restriction (a reviewer / full-access user); otherwise
the caller sees their own checks plus checks filed under one of
`project_ids`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

import db


def _json_dumps(value):
    """Results carry timestamps (previous checks' created_at): stored as ISO text."""
    return json.dumps(value, default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o))

REQUEST_COLUMNS = (
    "id, user_id, project_id, article_id, kind, input_type, input_ref, input_text, media_sha256, media_type, "
    "language, use_external_providers, external_calls, status, stage, logs, error, error_code, verdict, "
    "confidence, result, cached_from, review_verdict, review_note, reviewed_by, reviewed_at, created_at, "
    "updated_at, completed_at"
)

LIST_COLUMNS = (
    "r.id, r.user_id, u.username, r.project_id, r.article_id, r.kind, r.input_type, r.input_ref, "
    "left(r.input_text, 280) as input_text, r.media_type, r.language, r.use_external_providers, "
    "r.status, r.stage, r.verdict, r.confidence, r.review_verdict, r.cached_from, r.error_code, "
    "r.created_at, r.completed_at"
)

MAX_LOG_LINES = 200
INTERRUPTED_MESSAGE = "The check was interrupted (the server restarted or stopped responding). Run it again."


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _visibility_clause(user_id, project_ids, alias: str = "r") -> tuple[str, list]:
    """(sql, params) restricting `alias` rows to what the caller may see.
    project_ids None and user_id None = no restriction."""
    if user_id is None and project_ids is None:
        return "true", []
    if project_ids is None:
        return "true", []
    if project_ids:
        return f"({alias}.user_id = %s or {alias}.project_id = any(%s))", [user_id, list(project_ids)]
    return f"{alias}.user_id = %s", [user_id]


# --- media assets ------------------------------------------------------------


def upsert_media_asset(*, sha256, mime, media_type, size_bytes, storage_path, thumb_path=None, phash=None):
    db.execute(
        """
        insert into media_assets (sha256, mime, media_type, size_bytes, storage_path, thumb_path, phash)
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (sha256) do update set
            storage_path = coalesce(excluded.storage_path, media_assets.storage_path),
            thumb_path = coalesce(excluded.thumb_path, media_assets.thumb_path),
            phash = coalesce(excluded.phash, media_assets.phash),
            last_used_at = now()
        """,
        (sha256, mime, media_type, size_bytes, storage_path, thumb_path, phash),
    )


def get_media_asset(sha256):
    if not sha256:
        return None
    return db.fetch_one("select * from media_assets where sha256 = %s", (sha256,))


def update_media_asset(sha256, **fields):
    allowed = {"thumb_path", "phash", "storage_path"}
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = %s")
            params.append(value)
    if not sets:
        return
    params.append(sha256)
    db.execute(f"update media_assets set {', '.join(sets)}, last_used_at = now() where sha256 = %s", tuple(params))


def expired_media_assets(retention_days: int):
    """Assets whose stored file no request has used within the retention window."""
    return db.fetch_all(
        """
        select sha256, storage_path, thumb_path from media_assets
        where (storage_path is not null or thumb_path is not null)
          and last_used_at < now() - make_interval(days => %s)
        """,
        (int(retention_days),),
    )


def clear_media_paths(sha256):
    db.execute("update media_assets set storage_path = null, thumb_path = null where sha256 = %s", (sha256,))


def media_still_referenced(sha256) -> bool:
    row = db.fetch_one("select 1 as found from verification_requests where media_sha256 = %s limit 1", (sha256,))
    return bool(row)


# --- requests ----------------------------------------------------------------


class QuotaExceededError(Exception):
    def __init__(self, limit: int):
        super().__init__(f"Daily quota of {limit} checks reached")
        self.limit = limit


# First key of the two-int advisory lock that serializes one user's quota
# check + insert (the second key is the user id).
_QUOTA_LOCK_CLASS = 0x5645_5249  # "VERI"
QUOTA_WINDOW_HOURS = 24


def _count_usage(cur, user_id, hours: int = QUOTA_WINDOW_HOURS) -> int:
    cur.execute(
        """
        select count(*)::int as total from verification_usage
        where user_id = %s and created_at > now() - make_interval(hours => %s)
        """,
        (user_id, int(hours)),
    )
    row = cur.fetchone()
    return (row or {}).get("total", 0)


def create_request(*, user_id, kind, input_type, input_ref=None, input_text=None, project_id=None,
                   article_id=None, media_sha256=None, media_type=None, language="en",
                   use_external_providers=False, quota_limit: int = 0):
    """Insert the check and record its use in `verification_usage`, in one
    transaction. With `quota_limit` > 0, the user's usage is counted first
    under a per-user advisory lock, so parallel submissions can't both slip
    under the limit; raises QuotaExceededError (nothing written) at the limit."""
    with db.transaction() as cur:
        if user_id is not None:
            cur.execute("select pg_advisory_xact_lock(%s, %s)", (_QUOTA_LOCK_CLASS, int(user_id)))
            if quota_limit > 0 and _count_usage(cur, user_id) >= quota_limit:
                raise QuotaExceededError(quota_limit)
        cur.execute(
            """
            insert into verification_requests
                (user_id, project_id, article_id, kind, input_type, input_ref, input_text, media_sha256,
                 media_type, language, use_external_providers, stage)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued')
            returning id
            """,
            (user_id, project_id, article_id, kind, input_type, input_ref, input_text, media_sha256,
             media_type, language, bool(use_external_providers)),
        )
        row = cur.fetchone()
        request_id = row["id"] if row else None
        if user_id is not None and request_id is not None:
            cur.execute("insert into verification_usage (user_id, request_id) values (%s, %s)", (user_id, request_id))
    return request_id


def release_usage(request_id):
    """Give back the quota use of a check that was served from the cache."""
    db.execute("delete from verification_usage where request_id = %s", (request_id,))


def get_request(request_id):
    return db.fetch_one(
        f"""
        select {', '.join('r.' + c.strip() for c in REQUEST_COLUMNS.split(','))},
               u.username, rv.username as reviewed_by_username
        from verification_requests r
        left join users u on u.id = r.user_id
        left join users rv on rv.id = r.reviewed_by
        where r.id = %s
        """,
        (request_id,),
    )


def update_request(request_id, **fields):
    allowed = {"status", "stage", "error", "error_code", "verdict", "confidence", "result", "media_sha256",
               "media_type", "cached_from", "completed_at", "input_ref"}
    sets, params = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = %s")
        params.append(Jsonb(value, dumps=_json_dumps) if key == "result" else value)
    if not sets:
        return
    params.append(request_id)
    db.execute(f"update verification_requests set {', '.join(sets)} where id = %s", tuple(params))


def append_log(request_id, message: str, code: str | None = None, params: dict | None = None):
    """`message` is the English line; `code`/`params` let the dashboard show
    it in the viewer's language (verify.json `logs.<code>`)."""
    item = {"ts": _now_iso(), "message": str(message)[:500]}
    if code:
        item["code"] = code
        if params:
            item["params"] = params
    entry = json.dumps([item], default=str)
    # Keep only the newest MAX_LOG_LINES so a pathological job can't grow the row forever.
    db.execute(
        """
        update verification_requests
        set logs = (
            select coalesce(jsonb_agg(e order by ord), '[]'::jsonb) from (
                select e, ord from jsonb_array_elements(logs || %s::jsonb) with ordinality as t(e, ord)
                order by ord desc limit %s
            ) newest
        )
        where id = %s
        """,
        (entry, MAX_LOG_LINES, request_id),
    )


def record_external_call(request_id, entry: dict):
    """Append {provider, sent, count, at} to the request's `external_calls` -
    provider names and the kind of material only, never the material."""
    item = {**entry, "at": _now_iso()}
    db.execute(
        "update verification_requests set external_calls = external_calls || %s::jsonb where id = %s",
        (json.dumps([item]), request_id),
    )


def set_translation(request_id, language: str, texts: dict):
    """Merge one language's written texts into `result.translations` without
    touching the rest of the result."""
    db.execute(
        """
        update verification_requests
        set result = jsonb_set(
            coalesce(result, '{}'::jsonb), '{translations}',
            coalesce(result->'translations', '{}'::jsonb) || jsonb_build_object(%s::text, %s::jsonb)
        )
        where id = %s and status = 'success'
        """,
        (language, json.dumps(texts, ensure_ascii=False), request_id),
    )


def set_review(request_id, *, verdict, note, reviewer_id, reviewer_name=None):
    """Set (or, with verdict None, clear) the reviewer override on the row and
    append the change to verification_reviews, in one transaction. Returns
    the history entry written, or None when nothing changed."""
    with db.transaction() as cur:
        cur.execute(
            "select review_verdict, review_note from verification_requests where id = %s for update",
            (request_id,),
        )
        current = cur.fetchone()
        if current is None:
            return None
        previous = current.get("review_verdict")
        if previous == verdict and (current.get("review_note") or None) == (note or None):
            return None
        cur.execute(
            """
            update verification_requests
            set review_verdict = %s, review_note = %s, reviewed_by = %s,
                reviewed_at = case when %s::text is null then null else now() end
            where id = %s
            """,
            (verdict, note, reviewer_id if verdict else None, verdict, request_id),
        )
        cur.execute(
            """
            insert into verification_reviews (request_id, reviewer_id, reviewer_name, previous_verdict, new_verdict, note)
            values (%s, %s, %s, %s, %s, %s)
            returning id, request_id, reviewer_id, reviewer_name, previous_verdict, new_verdict, note, created_at
            """,
            (request_id, reviewer_id, reviewer_name, previous, verdict, note),
        )
        return cur.fetchone()


def review_history(request_id):
    return db.fetch_all(
        """
        select id, reviewer_id, reviewer_name, previous_verdict, new_verdict, note, created_at
        from verification_reviews where request_id = %s order by created_at, id
        """,
        (request_id,),
    ) or []


def delete_request(request_id):
    row = db.fetch_one("delete from verification_requests where id = %s returning media_sha256", (request_id,))
    return (row or {}).get("media_sha256")


def list_requests(*, user_id=None, project_ids=None, kind=None, status=None, search=None, article_id=None,
                  limit=20, offset=0):
    """Checks the caller may see (see the module docstring), newest first."""
    visible_sql, params = _visibility_clause(user_id, project_ids)
    clauses = [visible_sql]
    if kind in {"media", "claim"}:
        clauses.append("r.kind = %s")
        params.append(kind)
    if status in {"queued", "running", "success", "failed"}:
        clauses.append("r.status = %s")
        params.append(status)
    if article_id is not None:
        clauses.append("r.article_id = %s")
        params.append(int(article_id))
    if search:
        clauses.append("(r.input_ref ilike %s or r.input_text ilike %s)")
        like = f"%{search.strip()}%"
        params.extend([like, like])
    where = f"where {' and '.join(clauses)}"
    limit = max(1, min(int(limit or 20), 100))
    offset = max(0, int(offset or 0))
    total = db.fetch_one(f"select count(*)::int as total from verification_requests r {where}", tuple(params))
    rows = db.fetch_all(
        f"""
        select {LIST_COLUMNS}
        from verification_requests r
        left join users u on u.id = r.user_id
        {where}
        order by r.created_at desc, r.id desc
        limit %s offset %s
        """,
        tuple(params) + (limit, offset),
    )
    return {"items": rows or [], "total": (total or {}).get("total", 0), "limit": limit, "offset": offset}


def count_recent_for_user(user_id, hours: int = QUOTA_WINDOW_HOURS) -> int:
    """Checks this user started in the last `hours`, from the usage ledger -
    so deleting a check doesn't give its use back."""
    with db.transaction() as cur:
        return _count_usage(cur, user_id, hours)


def find_cached_media_result(sha256, cache_days: int, *, external: bool):
    """The newest successful media check on the same bytes within the cache
    window. A check that used external providers may only be reused by one
    that also opted in (else it would show provider results the requester
    never agreed to obtain); a local-only result is reusable by either, but
    an opted-in check reuses only an opted-in result so it gets what it asked
    for."""
    if not sha256 or cache_days <= 0:
        return None
    return db.fetch_one(
        """
        select id, verdict, confidence, result from verification_requests
        where kind = 'media' and media_sha256 = %s and status = 'success' and cached_from is null
          and use_external_providers = %s
          and completed_at > now() - make_interval(days => %s)
        order by completed_at desc limit 1
        """,
        (sha256, bool(external), int(cache_days)),
    )


def find_requests_by_phash(phash, *, exclude_id=None, user_id=None, project_ids=None, limit=5):
    """Earlier checks on a visually identical picture (same perceptual hash,
    possibly different bytes) - only those the caller may see."""
    if not phash:
        return []
    visible_sql, params = _visibility_clause(user_id, project_ids)
    return db.fetch_all(
        f"""
        select r.id, r.verdict, r.review_verdict, r.created_at from verification_requests r
        join media_assets m on m.sha256 = r.media_sha256
        where m.phash = %s and r.status = 'success' and (%s::bigint is null or r.id <> %s)
          and {visible_sql}
        order by r.created_at asc limit %s
        """,
        tuple([phash, exclude_id, exclude_id] + params + [limit]),
    ) or []


def visible_ids(request_ids, *, user_id=None, project_ids=None) -> set[int]:
    """The subset of `request_ids` the caller may see."""
    ids = [int(i) for i in request_ids or [] if i is not None]
    if not ids:
        return set()
    visible_sql, params = _visibility_clause(user_id, project_ids)
    rows = db.fetch_all(
        f"select r.id from verification_requests r where r.id = any(%s) and {visible_sql}",
        tuple([ids] + params),
    )
    return {int(row["id"]) for row in rows or []}


def fail_stale_running(minutes: int) -> int:
    """Mark failed the queued/running checks whose row has not moved for
    `minutes` - their process died. A live job touches its row (stage, log
    lines) as it goes, so only abandoned ones match; restarting one backend
    never fails another process's work in flight."""
    rows = db.fetch_all(
        """
        update verification_requests
        set status = 'failed', stage = 'failed', error = %s, error_code = 'interrupted', completed_at = now()
        where status in ('queued', 'running') and updated_at < now() - make_interval(mins => %s)
        returning id
        """,
        (INTERRUPTED_MESSAGE, int(minutes)),
    )
    return len(rows or [])
