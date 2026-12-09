"""Under Scope HTTP API (integration phase 05): media checks (AI-generated?
where did it first appear?) and claim checks. See services/verify/ and
docs/under-scope.md.

Every check is queued and runs as a background task; POST returns the new
check's id at once and the dashboard polls GET /api/verify/{id}.

Visibility (same as strata-scraper):
- a reviewer (full access or `verify.review`) sees every check, has no quota;
- the owner sees their own check;
- a member of the project a check was filed under sees it and may have its
  summary written in their language (POST .../translations), but not delete
  or review it;
- anyone else gets 404, exactly as for a check that doesn't exist - for the
  check, its thumbnail and every other per-check route.

Permissions: reading needs `verify.view`; starting and deleting a check
`verify.run`; overriding a verdict `verify.review`. Writing a translation
needs only `verify.view` plus visibility: it renders a result the caller can
already read into their interface language through the configured LLM - no
external provider is ever called for it.

External providers are used only when the request carries
`use_external_providers: true` (see providers.py); the response of every
POST says which providers the check may use (`external_providers`).
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

import config
import db
from services.auth import permissions_store
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none
from services.common.api_errors import api_error
from ssrf_guard import UnsafeUrlError, check_url_is_safe

from . import claims as claims_mod
from . import forensics, ingest, jobs, providers, verdict, verify_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["under-scope"])

UPLOAD_CHUNK_BYTES = 1024 * 1024
CLAIM_MIN_CHARS = 10
CLAIM_MAX_CHARS = 5000
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _not_found() -> HTTPException:
    return api_error(404, "verify.not_found")


def _is_reviewer(user: dict) -> bool:
    return permissions_store.user_is_full_access(user) or "verify.review" in permissions_store.user_permission_keys(user)


def _scope(user: dict) -> tuple[int, list[int] | None]:
    """(user_id, project_ids) for verify_store's visibility filters."""
    if _is_reviewer(user):
        return user["id"], None
    return user["id"], list(visible_project_ids_or_none(user) or [])


def _language(request: Request, explicit=None) -> str:
    if explicit:
        return claims_mod.resolve_language(explicit)
    header = request.headers.get("accept-language") or ""
    for part in header.split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in config.SUPPORTED_LOCALES:
            return code
    return config.DEFAULT_LOCALE


def _quota_limit(user: dict) -> int:
    """0 = unlimited (reviewers, or no quota configured)."""
    limit = config.VERIFY_DAILY_QUOTA_PER_USER
    return 0 if limit <= 0 or _is_reviewer(user) else limit


def _quota_error(limit: int) -> HTTPException:
    return api_error(429, "verify.quota_exceeded", {"limit": limit})


def _check_quota(user: dict):
    """Early refusal before any work (reading an upload). The binding check is
    the one create_request makes atomically."""
    limit = _quota_limit(user)
    if limit and verify_store.count_recent_for_user(user["id"]) >= limit:
        raise _quota_error(limit)


def _create_request(user: dict, **fields) -> int:
    try:
        return verify_store.create_request(user_id=user["id"], quota_limit=_quota_limit(user), **fields)
    except verify_store.QuotaExceededError as exc:
        raise _quota_error(exc.limit)


def _stale_check(row: dict) -> dict:
    """A queued/running check nobody has touched for VERIFY_STALE_MINUTES is
    marked failed when it is read (its process is gone)."""
    if row.get("status") in ("queued", "running"):
        if verify_store.fail_stale_running(config.VERIFY_STALE_MINUTES):
            return verify_store.get_request(row["id"]) or row
    return row


def _visible_or_404(request_id: int, user: dict) -> dict:
    row = verify_store.get_request(request_id)
    if not row:
        raise _not_found()
    if _is_reviewer(user) or row.get("user_id") == user["id"]:
        return row
    project_ids = visible_project_ids_or_none(user)
    if row.get("project_id") and (project_ids is None or row["project_id"] in set(project_ids)):
        return row
    raise _not_found()


def _public(row: dict) -> dict:
    out = dict(row)
    out["confidence_level"] = verdict.confidence_level(out.get("confidence"))
    return out


def _visible_previous(row: dict, user: dict) -> dict:
    """`result.previous_checks` lists earlier checks on a similar picture as
    the requester could see them; another viewer (a project member) gets only
    the ones they can see too."""
    result = row.get("result") or {}
    previous = result.get("previous_checks") or []
    if not previous:
        return row
    user_id, project_ids = _scope(user)
    allowed = verify_store.visible_ids([p.get("id") for p in previous], user_id=user_id, project_ids=project_ids)
    return {**row, "result": {**result, "previous_checks": [p for p in previous if p.get("id") in allowed]}}


def _detail(row: dict, user: dict) -> dict:
    row = _visible_previous(_stale_check(row), user)
    return {
        "verification": _public(row),
        "review_history": verify_store.review_history(row["id"]),
        "can_review": _is_reviewer(user),
        "can_delete": row.get("user_id") == user["id"] or _is_reviewer(user),
    }


def _project_id_or_none(project_id, user):
    if project_id in (None, ""):
        return None
    try:
        project_id = int(project_id)
    except (TypeError, ValueError):
        raise api_error(400, "verify.invalid_project")
    ensure_project_visible(project_id, user)
    return project_id


def _article_id_or_none(article_id, user):
    """A claim check may be tied to an article the caller can see (an article
    linked to one of their projects, or any article for full access)."""
    if article_id in (None, ""):
        return None
    try:
        article_id = int(article_id)
    except (TypeError, ValueError):
        raise api_error(400, "verify.invalid_article")
    visible = visible_project_ids_or_none(user)
    if visible is None:
        row = db.fetch_one("select id from articles where id = %s", (article_id,))
    else:
        row = db.fetch_one(
            "select a.id from articles a where a.id = %s and exists (select 1 from article_projects ap "
            "where ap.article_id = a.id and ap.project_id = any(%s))",
            (article_id, list(visible)),
        )
    if not row:
        raise api_error(404, "verify.article_not_found")
    return article_id


def _wants_external(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _external_or_error(wanted: bool, kind: str, input_type: str) -> list[str]:
    """The providers this check may use. Asking for external providers when
    none apply is refused, so the UI never shows a consent that does
    nothing."""
    if not wanted:
        return []
    planned = providers.planned(kind, input_type)
    if not planned:
        raise api_error(409, "verify.external_unavailable")
    return planned


@router.get("/api/verify/capabilities")
def capabilities(user: dict = Depends(require_permission("verify.view"))):
    """Which signals this deployment can produce, and which external providers
    a check could send material to if the requester opts in."""
    available = providers.available()
    return {
        "external_enabled": providers.external_enabled(),
        "providers": available,
        "planned": {
            "media_upload": providers.planned("media", "upload"),
            "media_url": providers.planned("media", "url"),
            "claim": providers.planned("claim", "text"),
        },
        "sends": {name: info["sends"] for name, info in providers.PROVIDERS.items()},
        "detector": providers.detector_provider(),
        "reverse_search": providers.reverse_search_provider(),
        "url_fetch": available["url_fetch"],
        "local": {
            "forensics": True,
            "c2pa": providers.c2pa_installed(),
            "ffmpeg": forensics.ffmpeg_available(),
            "local_articles": True,
            "llm": bool(config.LLM_API_KEY and config.LLM_CHAT_BASE_URL),
        },
        "limits": {
            "max_upload_mb": config.VERIFY_MAX_UPLOAD_MB,
            "max_video_seconds": config.VERIFY_MAX_VIDEO_SECONDS,
            "daily_quota": config.VERIFY_DAILY_QUOTA_PER_USER,
            "quota_exempt": _is_reviewer(user),
            "used_today": verify_store.count_recent_for_user(user["id"]),
            "claim_min_chars": CLAIM_MIN_CHARS,
            "claim_max_chars": CLAIM_MAX_CHARS,
            "retention_days": config.VERIFY_MEDIA_RETENTION_DAYS,
        },
    }


@router.post("/api/verify/media", status_code=202)
async def verify_media(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile | None = File(None),
    url: str | None = Form(None),
    project_id: str | None = Form(None),
    language: str | None = Form(None),
    use_external_providers: str | None = Form(None),
    user: dict = Depends(require_permission("verify.run")),
):
    url = (url or "").strip() or None
    has_file = file is not None and bool(file.filename)
    if not has_file and not url:
        raise api_error(400, "verify.input_required")
    if has_file and url:
        raise api_error(400, "verify.input_ambiguous")
    project_id = _project_id_or_none(project_id, user)
    wants_external = _wants_external(use_external_providers)
    lang = _language(request, language)

    if url:
        # Fetching a link is itself network access: it needs the opt-in.
        if not wants_external:
            raise api_error(400, "verify.url_needs_external")
        if not providers.available().get("url_fetch"):
            raise api_error(409, "verify.url_fetch_disabled")
        planned = _external_or_error(True, "media", "url")
        _check_quota(user)
        try:
            check_url_is_safe(url)
        except UnsafeUrlError:
            raise api_error(400, "verify.unsafe_url")
        request_id = _create_request(
            user, kind="media", input_type="url", input_ref=url[:2000], project_id=project_id,
            language=lang, use_external_providers=True,
        )
        background_tasks.add_task(jobs.run_media_job, request_id, url, lang)
        return {"id": request_id, "status": "queued", "external_providers": planned}

    planned = _external_or_error(wants_external, "media", "upload")
    _check_quota(user)
    limit = ingest.max_bytes()
    chunks, total = [], 0
    while True:
        chunk = await file.read(UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise api_error(413, "verify.file_too_large", {"limit_mb": config.VERIFY_MAX_UPLOAD_MB})
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise api_error(400, "verify.empty_file")
    if not ingest.media_type_of(ingest.sniff_mime(data[:64]) or ""):
        raise api_error(400, "verify.unsupported_type")
    try:
        media = ingest.ingest_bytes(data, filename=file.filename or "")
    except ingest.IngestError:
        raise api_error(400, "verify.unsupported_type")
    verify_store.upsert_media_asset(
        sha256=media.sha256, mime=media.mime, media_type=media.media_type,
        size_bytes=media.size_bytes, storage_path=str(media.path),
    )
    request_id = _create_request(
        user, kind="media", input_type="upload", input_ref=(file.filename or "")[:300], project_id=project_id,
        media_sha256=media.sha256, media_type=media.media_type, language=lang,
        use_external_providers=bool(planned),
    )
    background_tasks.add_task(jobs.run_media_job, request_id, None, lang)
    return {"id": request_id, "status": "queued", "external_providers": planned}


@router.post("/api/verify/claim", status_code=202)
def verify_claim(
    payload: dict,
    request: Request,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("verify.run")),
):
    payload = payload or {}
    text = str(payload.get("text") or "").strip()
    if len(text) < CLAIM_MIN_CHARS:
        raise api_error(400, "verify.claim_too_short", {"min": CLAIM_MIN_CHARS})
    if len(text) > CLAIM_MAX_CHARS:
        raise api_error(400, "verify.claim_too_long", {"max": CLAIM_MAX_CHARS})
    project_id = _project_id_or_none(payload.get("project_id"), user)
    article_id = _article_id_or_none(payload.get("article_id"), user)
    source_url = str(payload.get("source_url") or "").strip() or None
    planned = _external_or_error(_wants_external(payload.get("use_external_providers")), "claim", "text")
    _check_quota(user)
    lang = _language(request, payload.get("language"))
    request_id = _create_request(
        user, kind="claim", input_type="article" if (source_url or article_id) else "text",
        input_ref=source_url[:2000] if source_url else None, input_text=text,
        project_id=project_id, article_id=article_id, language=lang, use_external_providers=bool(planned),
    )
    background_tasks.add_task(jobs.run_claim_job, request_id, text, lang, project_id)
    return {"id": request_id, "status": "queued", "external_providers": planned}


@router.get("/api/verify")
def list_verifications(
    kind: str | None = None,
    status: str | None = None,
    search: str | None = None,
    article_id: int | None = None,
    limit: int = 20,
    offset: int = 0,
    user: dict = Depends(require_permission("verify.view")),
):
    user_id, project_ids = _scope(user)
    result = verify_store.list_requests(
        user_id=user_id, project_ids=project_ids, kind=kind, status=status, search=search,
        article_id=article_id, limit=limit, offset=offset,
    )
    result["items"] = [_public(r) for r in result["items"]]
    return result


@router.get("/api/verify/{request_id}")
def get_verification(request_id: int, user: dict = Depends(require_permission("verify.view"))):
    return _detail(_visible_or_404(request_id, user), user)


@router.get("/api/verify/{request_id}/thumbnail")
def get_thumbnail(request_id: int, user: dict = Depends(require_permission("verify.view"))):
    """The only route that serves stored media. Same visibility as the check;
    the file is located from the check's own media hash (never from a path
    or hash the client supplies) and must resolve inside VERIFY_STORAGE_DIR."""
    row = _visible_or_404(request_id, user)
    sha = str(row.get("media_sha256") or "")
    if not _SHA_RE.match(sha):
        raise api_error(404, "verify.no_thumbnail")
    asset = verify_store.get_media_asset(sha)
    if not asset or not asset.get("thumb_path"):
        raise api_error(404, "verify.no_thumbnail")
    path = jobs.inside_storage(jobs.thumb_path_for(sha))
    if path is None or not path.is_file():
        raise api_error(404, "verify.no_thumbnail")
    return FileResponse(str(path), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


def _translation_complete(row: dict, language: str) -> bool:
    texts = ((row.get("result") or {}).get("translations") or {}).get(language)
    if not texts or not texts.get("summary"):
        return False
    if row.get("kind") == "claim" and language != "en":
        return isinstance(texts.get("reasonings"), list)
    return True


@router.post("/api/verify/{request_id}/translations")
def translate_verification(request_id: int, payload: dict | None = None,
                           user: dict = Depends(require_permission("verify.view"))):
    """Write a finished check's summary (and, for claims, its reasonings) in
    another interface language, once, and keep it on the result. Visibility
    as for reading the check; the configured LLM only."""
    row = _visible_or_404(request_id, user)
    language = str((payload or {}).get("language") or "").strip().lower()
    if language not in config.SUPPORTED_LOCALES:
        raise api_error(400, "verify.invalid_language")
    if row.get("status") != "success" or not row.get("result"):
        raise api_error(409, "verify.not_ready")
    if not _translation_complete(row, language):
        texts = jobs.localize_texts(row["result"], row["kind"], language)
        if not texts or not texts.get("summary"):
            raise api_error(503, "verify.translation_failed")
        verify_store.set_translation(request_id, language, texts)
        row = verify_store.get_request(request_id)
    return _detail(row, user)


@router.post("/api/verify/{request_id}/review")
def review_verification(request_id: int, payload: dict, user: dict = Depends(require_permission("verify.review"))):
    """Override (or, with verdict null, clear the override of) a check's
    verdict. The automated verdict stays as it was; every change is appended
    to verification_reviews."""
    row = _visible_or_404(request_id, user)
    if row.get("status") != "success":
        raise api_error(409, "verify.not_ready")
    payload = payload or {}
    review = payload.get("verdict") or None
    allowed = verdict.MEDIA_VERDICTS if row["kind"] == "media" else verdict.CLAIM_VERDICTS
    if review is not None and review not in allowed:
        raise api_error(400, "verify.invalid_review_verdict")
    note = str(payload.get("note") or "").strip()[:2000] or None
    verify_store.set_review(request_id, verdict=review, note=note if review else None,
                            reviewer_id=user["id"], reviewer_name=user.get("username"))
    return _detail(verify_store.get_request(request_id), user)


@router.delete("/api/verify/{request_id}")
def delete_verification(request_id: int, user: dict = Depends(require_permission("verify.run"))):
    row = _visible_or_404(request_id, user)
    if row.get("user_id") != user["id"] and not _is_reviewer(user):
        raise api_error(403, "verify.delete_forbidden")
    sha = verify_store.delete_request(request_id)
    # The uploaded file goes with the last check that used it.
    if sha and not verify_store.media_still_referenced(sha):
        asset = verify_store.get_media_asset(sha)
        if asset:
            try:
                jobs.remove_media_files(asset)
            except Exception:
                logger.warning("Could not remove a deleted check's media", exc_info=True)
    return {"ok": True}


def startup_housekeeping():
    """Called once at API startup: checks whose process died long ago are
    failed (only those past VERIFY_STALE_MINUTES - another process may still
    be running fresh ones), and expired media files go."""
    if not config.DATABASE_URL:
        return
    try:
        failed = verify_store.fail_stale_running(config.VERIFY_STALE_MINUTES)
        if failed:
            logger.info("Marked %d abandoned Under Scope check(s) failed", failed)
        jobs.purge_expired_media()
    except Exception:
        logger.warning("Under Scope startup housekeeping failed", exc_info=True)
    if not forensics.ffmpeg_available():
        logger.info("ffmpeg not found - Under Scope video checks will skip frame analysis.")
