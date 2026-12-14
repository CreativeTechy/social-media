"""FastAPI service behind the dashboard.

Everything the app analyzes is uploaded, not fetched: documents come in through
services/projects/project_documents_api.py (opinion monitor) and
services/competitors/competitor_api.py (competitor studies), are split into
articles, and are analyzed by the AI stage pipeline in backend/analysis/.

This module owns auth, users/roles, projects, articles, analysis runs, and the
Intelligence Copilot; the two document domains keep their own routers.
"""

import base64
import binascii
import json
import logging
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import config
import db
import migrate
from core.logging import configure_logging, reset_request_id, set_request_id
from prompt_loader import load_prompt
from services.competitors import analysis_runs_store, competitor_api
from services.collection import collection_api, portable
from services.news_collector import news_collector_api
from services.projects import project_documents_api
from services.projects import sentiment_pov
from services.auth import permissions_store
from services.auth import sessions_store
from services.auth import users_store
from services.auth.auth import clear_auth_cookies, get_current_user, require_any_permission, require_permission, set_auth_cookies
from services.auth.authz import ensure_project_visible as _ensure_project_visible
from services.auth.authz import visible_project_ids_or_none
from services.auth.authz import visible_project_ids_or_none as _visible_project_ids_or_none
from services.auth.authz import ensure_article_visible as _ensure_article_visible
from services.auth.authz import filter_visible_article_ids as _filter_visible_article_ids
from services.auth.authz import visible_article_ids as _visible_article_ids
from services.articles import article_origin
from services.projects.projects_ai import suggest_project_metadata
from services.settings import runtime_settings
from services.events import event_types as event_type_registry
from services.events import event_order
from services.articles.articles_store import (
    compute_overall_tone,
    export_articles,
    get_analysis_status_counts,
    get_article_analysis,
    get_article_stats,
    list_analysis_errors,
    list_articles,
    list_articles_for_idea_cluster,
    list_idea_clusters_for_project,
    list_project_source_keys,
    list_project_sources,
)
from services.actors import project_actors
from services.geo import place_search
from services.articles import certainty as article_certainty
from services.incidents import incidents as project_incidents
from services.articles.source_trust import set_tier as set_source_trust_tier
from services.articles.source_profile import set_profile as set_source_profile
from services.articles.translation import localize_article_analysis
from services.articles.article_analyses import fetch_run_article_rows
from services.articles.reanalyze import (
    load_article_for_reanalysis,
    mark_processing,
    mark_reprocess_requested,
    reanalyze_article,
    reanalyze_articles,
)
from services.articles.relevance_screening import set_relevance_override
from llm_client import LLMError, chat_completion
from services.common.api_errors import api_error, api_error_from, error_body, unique_violation
from services.common.stored_messages import encode, exception_message, message
from services.i18n.locales import UnsupportedLocaleError, language_instruction, normalize_locale
from services.i18n.label_translation import clean_labels, translate_labels
from services.i18n.text_translation import clean_texts, translate_texts as translate_article_texts
from services.projects.projects_store import (
    create_project,
    delete_project,
    diagnose_project_setup,
    get_project,
    list_projects,
    list_projects_page,
    persist_project_embedding_for_id,
    project_ids_by_user_map,
    record_run_completion,
    set_project_users,
    update_project,
)
from services.intelligence.intelligence import PERIOD_DAYS, get_project_intelligence, get_project_keyword_existence, normalize_period
from services.intelligence import evidence_links
from services.intelligence.feedback_translation import localize_categorized_feedback
from services.intelligence.idea_translation import localize_frequent_ideas
from services.projects.project_name_translations import localize_project_names
from services.articles.idea_comparison_translation import localize_idea_comparison_detail, localize_idea_comparisons
from services.articles.idea_comparisons import (
    create_comparison_fact, delete_comparison_fact, generate_idea_comparisons_detailed,
    get_idea_comparison, has_run_generation_attempt, list_idea_comparisons,
    regenerate_idea_comparison, update_comparison_fact,
)
from services.intelligence.trend_summary import generate_trend_summary
from services.reports import newspaper as report_newspaper
from services.reports import sunday_report as report_sunday
from services.reports import predictions as report_predictions
from services.pipeline import unified_run
from services.reports import page_exports, scheduled_reports, summary_export_jobs
from services.geo import article_locations, location_backfill, map_data, place_corrections
from services.intelligence import wording_comparison
from services.geo.geocoder import warm_shared_geocoder
from services.reports.report_data import build_report_data
from services.reports.yesterday_comparison import build_variation_from_last_run
from services.pipeline.pipeline import cancel_pipeline_run, run_analysis_pipeline
from services.pipeline.pipeline_runs import (
    ACTIVE_STATUSES,
    create_pipeline_run,
    delete_pipeline_run,
    get_active_run_for_project,
    get_pipeline_run,
    get_pipeline_run_documents,
    get_pipeline_run_screenings,
    list_pipeline_runs,
    update_pipeline_run,
)
from services.evidence.workspace import (
    compare_runs as compare_evidence_runs,
    generate_for_run as generate_evidence_for_run,
    get_claim as get_evidence_claim,
    get_run_scope as get_evidence_run_scope,
    list_workspace as list_evidence_workspace,
    publish_generation as publish_evidence_generation,
    review_claim as save_evidence_review,
    review_relevance as save_evidence_relevance_review,
    review_article_screening as save_evidence_article_screening_review,
    review_provenance as save_provenance_review,
    update_run_scope as update_evidence_run_scope,
)

configure_logging()

BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = BASE_DIR.parent / "storage"

COPILOT_SYSTEM_PROMPT = load_prompt("copilot_system_prompt.txt")

logger = logging.getLogger(__name__)

app = FastAPI(title="Strata Analysis API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _request_id_middleware(request: Request, call_next):
    """One correlation id per inbound request - reused from X-Request-ID when
    a caller (e.g. nginx, another service) already set one, otherwise minted
    here. Every log line emitted while handling this request carries it (see
    core/logging.py), and it is echoed back so a client can quote it when
    reporting an issue."""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    token = set_request_id(request_id)
    try:
        response = await call_next(request)
    finally:
        reset_request_id(token)
    response.headers["X-Request-ID"] = request_id
    return response


# The competitor study is a separate experience from sentiment/opinions, so its
# routes live in their own module rather than growing this one.
app.include_router(competitor_api.router)
# Offline (document-upload) opinion-monitor projects - same reasoning as above.
app.include_router(project_documents_api.router)
# Project discovery, the default source pack and source diagnostics (phase 04).
# Mounted before collection_api so `.../collection-sources/defaults` is not
# taken for that router's `.../collection-sources/{source_id}`.
from services.projects import project_discovery_api  # noqa: E402
app.include_router(project_discovery_api.router)
# Collection persistence/ingestion contract (integration phase 02): sources,
# project links, collection runs and article provenance reads.
app.include_router(collection_api.router)
app.include_router(news_collector_api.router)  # AI News Collector (phase 04)
# Under Scope media/claim verification (phase 05) - local-only unless an
# operator enables external providers and the requester opts in per check.
from services.verify import verify_api  # noqa: E402
app.include_router(verify_api.router)
# The unified Runs view (phase 06): analysis and collection runs in one typed
# list, each entry linking to its own kind's detail page.
from services.pipeline import runs_api  # noqa: E402
app.include_router(runs_api.router)


@app.exception_handler(HTTPException)
async def _http_exception_handler(request: Request, exc: HTTPException):
    # Shape every raised HTTPException (401/403/404/...) like this API's
    # existing ad hoc error bodies ({"error": ...}) so the dashboard's
    # shared formatApiError() handles them without special-casing.
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    # Anything that reaches here escaped every route's own try/except - log it
    # with a full traceback (unlike the HTTPException handler above, this is
    # always a bug, not an expected 4xx) and return a generic body rather than
    # leaking internals to the client.
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"error": "Internal server error."})


def _format_project_context(project: dict | None) -> str:
    if not isinstance(project, dict):
        return ""

    parts = []
    name = (project.get("name") or "").strip()
    if name:
        parts.append(f"Name: {name}")

    status = (project.get("status") or "").strip()
    if status:
        parts.append(f"Status: {status}")

    start_date = project.get("start_date")
    if start_date:
        parts.append(f"Start date: {start_date}")

    end_date = project.get("end_date")
    if end_date:
        parts.append(f"End date: {end_date}")

    location = (project.get("location") or "").strip()
    if location:
        parts.append(f"Location: {location}")

    location_type = (project.get("location_type") or "").strip()
    if location_type:
        parts.append(f"Location type: {location_type}")

    target_audience = (project.get("target_audience") or "").strip()
    if target_audience:
        parts.append(f"Target audience: {target_audience}")

    keywords = project.get("keywords") or []
    if isinstance(keywords, str):
        keywords = [keywords]
    keywords = [str(item).strip() for item in keywords if str(item).strip()]
    if keywords:
        parts.append(f"Topics of interest: {', '.join(keywords)}")

    description = (project.get("description") or "").strip()
    if description:
        parts.append(f"Description: {description}")

    return "\n".join(parts)


@app.on_event("startup")
async def _apply_migrations():
    """Bring the schema up to date before anything reads or writes it.

    Registered ahead of the admin bootstrap on purpose: that depends on roles the
    baseline migration seeds. Failures are deliberately fatal — a backend serving
    requests against a schema it does not match returns wrong answers silently,
    which is worse than refusing to start. Set MIGRATE_ON_STARTUP=false to manage
    migrations out of band (`python migrate.py`) instead.
    """
    if not config.MIGRATE_ON_STARTUP:
        logger.info("Startup migrations disabled (MIGRATE_ON_STARTUP=false).")
        return
    if not config.DATABASE_URL:
        logger.warning("DATABASE_URL is missing; skipping migrations.")
        return
    migrate.run_on_startup()


@app.on_event("startup")
async def _bootstrap_admin():
    users_store.bootstrap_admin()


@app.on_event("startup")
async def _load_runtime_settings():
    """Re-apply persisted Settings-page overrides on top of the .env defaults
    config.py already loaded at import - runs after _apply_migrations so the
    runtime_settings table is guaranteed to exist."""
    if not config.DATABASE_URL:
        return
    runtime_settings.load_overrides_on_startup()


@app.on_event("startup")
async def _verify_housekeeping():
    """Under Scope: fail checks abandoned longer than VERIFY_STALE_MINUTES
    (never ones another process may still be running) and purge media past
    retention. After _apply_migrations, which creates the tables."""
    verify_api.startup_housekeeping()


@app.on_event("startup")
async def _warm_geocoder():
    """Index the gazetteer in the background rather than inside the first
    request or analysis run that needs it - several seconds per country."""
    warm_shared_geocoder()


@app.on_event("startup")
async def _start_report_scheduler():
    """Scheduled PDF reports (services/reports/scheduled_reports.py) - after
    the migrations above, since the scheduler reads report_schedules."""
    scheduled_reports.start_scheduler()


@app.on_event("shutdown")
async def _stop_report_scheduler():
    scheduled_reports.stop_scheduler()


@app.on_event("startup")
async def _start_unified_run_poller():
    """Adopts scheduled collection runs into unified runs and re-attaches the
    driver of a run still collecting after a restart (pipeline/unified_run.py)."""
    unified_run.start_poller()


@app.on_event("shutdown")
async def _stop_unified_run_poller():
    unified_run.stop_poller()


@app.get("/")
def root():
    return {"service": "Strata Analysis API", "ok": True, "see": "/api/health"}


@app.get("/api/health")
def health_check():
    try:
        db.fetch_one("select 1")
    except Exception:
        logger.exception("Health check failed: database is unreachable.")
        raise HTTPException(status_code=503, detail="Database unavailable.")
    return {"status": "healthy", "service": "Strata Analysis API"}


# --- Auth --------------------------------------------------------------


def _public_user(user: dict) -> dict:
    return {
        "id": user.get("id"),
        "username": user.get("username"),
        "email": user.get("email"),
        "role": user.get("role"),
        "status": user.get("status"),
        "permissions": sorted(permissions_store.user_permission_keys(user)),
    }


@app.post("/api/auth/login")
def login(payload: dict, response: Response):
    payload = payload or {}
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not username or not password:
        raise api_error(400, "login_credentials_required")

    row = users_store.get_user_by_login(username)
    if not row or row.get("status") != "active" or not users_store.verify_password(password, row["password_hash"]):
        raise api_error(401, "login_invalid_credentials")

    raw_token, csrf_token, expires_at = sessions_store.create_session(row["id"])
    users_store.record_login(row["id"])
    set_auth_cookies(response, raw_token, csrf_token, expires_at)
    return {"user": _public_user(row)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, user: dict = Depends(require_permission())):
    raw_token = request.cookies.get(config.SESSION_COOKIE_NAME)
    sessions_store.delete_session(raw_token)
    clear_auth_cookies(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return {"user": _public_user(user)}


# --- User management ------------------------------------------------------
# Every failure here is an api_error() code (dashboard/src/i18n/locales/*/
# errors.json words it per language); a database exception's own text is
# logged, never sent - it used to reach the Users page verbatim.

MIN_PASSWORD_LENGTH = 8

# Postgres' default names for schema.sql's `unique` columns.
_USER_UNIQUE_CODES = {
    "users_username_key": "username_taken",
    "users_email_key": "email_taken",
}


def _role_write_error(exc: Exception, name: str, fallback_code: str) -> HTTPException:
    if unique_violation(exc) is not None:
        return api_error(409, "role_name_taken", {"name": name})
    logger.exception("Saving role %r failed", name)
    return api_error(500, fallback_code)


@app.get("/api/users/linkable")
def get_linkable_users(user: dict = Depends(require_permission("projects.link_users"))):
    """Roster used by the project<->user linkage UI - gated only by
    projects.link_users so it works for admins who manage linkage without
    also holding users.view."""
    project_ids_by_user = project_ids_by_user_map()
    users = [
        {**candidate, "project_ids": project_ids_by_user.get(int(candidate["id"]), [])}
        for candidate in users_store.list_users()
    ]
    return {"users": users}


@app.get("/api/users")
def get_users(user: dict = Depends(require_permission("users.view"))):
    return {"users": users_store.list_users()}


@app.post("/api/users")
def add_user(payload: dict, user: dict = Depends(require_permission("users.create"))):
    payload = payload or {}
    username = str(payload.get("username") or "").strip()
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    role_name = str(payload.get("role") or "viewer").strip().lower()

    if not username or not password:
        raise api_error(400, "user_credentials_required")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise api_error(400, "password_too_short", {"min": MIN_PASSWORD_LENGTH})
    role = permissions_store.get_role_by_name(role_name)
    if not role:
        raise api_error(400, "unknown_role", {"role": role_name})

    try:
        created = users_store.create_user(username, email, password, role["id"])
    except Exception as e:
        # Never echo the database's own message (constraint names, SQL
        # detail) - name the field that clashed, or log and say it failed.
        constraint = unique_violation(e)
        if constraint is not None:
            code = _USER_UNIQUE_CODES.get(constraint, "user_already_exists")
            raise api_error(409, code, {"username": username, "email": email})
        logger.exception("Creating user %r failed", username)
        raise api_error(500, "user_create_failed")
    if not created:
        raise api_error(500, "user_create_failed")
    return {"user": created}


@app.patch("/api/users/{user_id}")
def edit_user(user_id: int, payload: dict, user: dict = Depends(require_permission("users.update"))):
    payload = payload or {}
    role_name = payload.get("role")
    status = payload.get("status")
    if role_name is not None:
        role_name = str(role_name).strip().lower()
    if status is not None:
        status = str(status).strip().lower()

    if user_id == user["id"] and (role_name is not None or status == "disabled"):
        raise api_error(400, "cannot_change_own_role")

    role_id = None
    if role_name is not None:
        role = permissions_store.get_role_by_name(role_name)
        if not role:
            raise api_error(400, "unknown_role", {"role": role_name})
        role_id = role["id"]

    try:
        updated = users_store.update_user(user_id, role_id=role_id, status=status)
    except ValueError as e:
        raise api_error_from(e)
    except Exception:
        logger.exception("Updating user %s failed", user_id)
        raise api_error(500, "user_update_failed")
    if not updated:
        raise api_error(404, "user_not_found")
    if status == "disabled":
        sessions_store.delete_sessions_for_user(user_id)
    return {"user": updated}


@app.delete("/api/users/{user_id}")
def remove_user(user_id: int, user: dict = Depends(require_permission("users.delete"))):
    if user_id == user["id"]:
        raise api_error(400, "cannot_delete_self")
    try:
        sessions_store.delete_sessions_for_user(user_id)
        deleted = users_store.delete_user(user_id)
    except Exception:
        logger.exception("Deleting user %s failed", user_id)
        raise api_error(500, "user_delete_failed")
    if not deleted:
        raise api_error(404, "user_not_found")
    return {"ok": True}


# --- Role management --------------------------------------------------------


@app.get("/api/permissions")
def get_permissions(user: dict = Depends(require_permission("roles.view"))):
    return {"permissions": permissions_store.list_permissions()}


@app.get("/api/roles")
def get_roles(user: dict = Depends(require_permission("roles.view"))):
    return {"roles": permissions_store.list_roles_with_permissions()}


@app.post("/api/roles")
def add_role(payload: dict, user: dict = Depends(require_permission("roles.create"))):
    payload = payload or {}
    name = str(payload.get("name") or "").strip()
    description = str(payload.get("description") or "").strip()
    permission_keys = payload.get("permissions") or []
    if not name:
        raise api_error(400, "role_name_required")

    try:
        role = permissions_store.create_role(name, description, permission_keys)
    except ValueError as e:
        raise api_error_from(e)
    except Exception as e:
        raise _role_write_error(e, name, "role_create_failed")
    if not role:
        raise api_error(500, "role_create_failed")
    return {"role": role}


@app.patch("/api/roles/{role_id}")
def edit_role(role_id: int, payload: dict, user: dict = Depends(require_permission("roles.update"))):
    payload = payload or {}
    name = payload.get("name")
    description = payload.get("description")
    permission_keys = payload.get("permissions")

    role = permissions_store.get_role_by_id(role_id)
    if not role:
        raise api_error(404, "role_not_found")

    try:
        if name is not None or description is not None:
            permissions_store.update_role(role_id, name=name, description=description)
        if permission_keys is not None and not role.get("full_access"):
            permissions_store.set_role_permissions(role_id, permission_keys)
    except ValueError as e:
        raise api_error_from(e)
    except Exception as e:
        role_name = str(name).strip() if name is not None else str(role.get("name") or "")
        raise _role_write_error(e, role_name, "role_update_failed")

    return {"role": permissions_store.get_role_with_permissions(role_id)}


@app.get("/api/settings")
def get_runtime_settings(user: dict = Depends(require_permission("settings.view"))):
    """Runtime Settings page: a small allowlist of tuning knobs that
    otherwise only live in backend/.env (see services/settings/
    runtime_settings.py for why the allowlist stops well short of every env
    var - provider selection, API keys, and DB credentials stay .env-only)."""
    return {"settings": runtime_settings.resolve_all()}


@app.get("/api/ui/page-visibility")
def get_page_visibility(user: dict = Depends(require_permission())):
    """Which optional pages (Newspaper, Sunday Report, Incidents, Events,
    Event types, Scheduled reports) the sidebar shows - any signed-in user,
    since every sidebar reads it. Set on the Settings page."""
    return {"pages": runtime_settings.page_visibility()}


@app.patch("/api/settings/{key}")
def update_runtime_setting(
    key: str, payload: dict,
    user: dict = Depends(require_permission("settings.update")),
):
    value = (payload or {}).get("value")
    try:
        setting = runtime_settings.set_value(key, value, user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"key": key, "setting": setting}


@app.delete("/api/settings/{key}")
def reset_runtime_setting(key: str, user: dict = Depends(require_permission("settings.update"))):
    """Delete the operator override, reverting the key to its .env default."""
    try:
        setting = runtime_settings.reset_value(key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"key": key, "setting": setting}


@app.get("/api/event-types")
def get_event_types(user: dict = Depends(require_permission())):
    """Built-in + custom event types (services/events/event_types.py), for
    every chart, filter and label that names one - any signed-in user."""
    return event_type_registry.list_for_api()


@app.get("/api/admin/event-types")
def get_event_types_admin(user: dict = Depends(require_permission("settings.view"))):
    """The editor's view: the same list plus how many articles (across all
    projects) carry each custom type."""
    return event_type_registry.list_for_api(include_usage=True)


def _event_type_call(fn, *args):
    try:
        return {"event_type": fn(*args)}
    except LookupError:
        raise HTTPException(status_code=404, detail="Event type not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/event-types")
def add_event_type(payload: dict, user: dict = Depends(require_permission("settings.update"))):
    return _event_type_call(event_type_registry.create, payload, user)


@app.patch("/api/event-types/{key}")
def edit_event_type(key: str, payload: dict, user: dict = Depends(require_permission("settings.update"))):
    return _event_type_call(event_type_registry.update, key, payload, user)


@app.delete("/api/event-types/{key}")
def archive_event_type(key: str, user: dict = Depends(require_permission("settings.update"))):
    """Archive, never delete: articles already labelled with it keep it."""
    return _event_type_call(event_type_registry.archive, key, user)


@app.post("/api/event-types/{key}/restore")
def restore_event_type(key: str, user: dict = Depends(require_permission("settings.update"))):
    return _event_type_call(event_type_registry.restore, key, user)


# --- Scheduled reports (services/reports/scheduled_reports.py) -----------------
# Admin > Scheduled reports: the timetabled Incidents/Events PDFs, their
# projects/language/on-off switch, run history and the saved files.

def _schedule_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except scheduled_reports.ScheduleNotFound:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    except scheduled_reports.ScheduleBusy:
        raise HTTPException(status_code=409, detail="This schedule is already generating a report.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/admin/report-schedules")
def get_report_schedules(user: dict = Depends(require_permission("settings.view"))):
    """Every schedule with its next due time and latest run, the projects a
    schedule can target, and the timezone the times are in."""
    return scheduled_reports.list_schedules(visible_ids=visible_project_ids_or_none(user))


@app.patch("/api/admin/report-schedules/{schedule_id}")
def edit_report_schedule(schedule_id: int, payload: dict,
                         user: dict = Depends(require_permission("settings.update"))):
    """Body: any of `enabled` (bool), `locale` ("en"/"ar"), `project_ids`."""
    return {"schedule": _schedule_call(scheduled_reports.update_schedule, schedule_id, payload, user,
                                       visible_ids=visible_project_ids_or_none(user))}


@app.post("/api/admin/report-schedules/{schedule_id}/run", status_code=202)
def run_report_schedule_now(schedule_id: int, user: dict = Depends(require_permission("settings.update"))):
    """Generates the schedule's most recent report again, now, for each of
    its projects (in the background; the runs list shows progress)."""
    return _schedule_call(scheduled_reports.run_now, schedule_id, user,
                          visible_ids=visible_project_ids_or_none(user))


@app.get("/api/admin/report-schedules/{schedule_id}/runs")
def get_report_schedule_runs(schedule_id: int, limit: int = 20, offset: int = 0,
                             user: dict = Depends(require_permission("settings.view"))):
    return _schedule_call(scheduled_reports.list_runs, schedule_id, limit=limit, offset=offset,
                          visible_ids=visible_project_ids_or_none(user))


@app.get("/api/admin/report-schedule-runs/{run_id}/file")
def download_report_schedule_run(run_id: int, user: dict = Depends(require_permission("settings.view"))):
    found = scheduled_reports.run_file(run_id, visible_ids=visible_project_ids_or_none(user))
    if not found:
        raise HTTPException(status_code=404, detail="Report file not found.")
    path, filename = found
    return FileResponse(path, media_type="application/pdf", filename=filename)


@app.delete("/api/roles/{role_id}")
def remove_role(role_id: int, user: dict = Depends(require_permission("roles.delete"))):
    try:
        deleted = permissions_store.delete_role(role_id)
    except ValueError as e:
        raise api_error_from(e)
    except Exception:
        logger.exception("Deleting role %s failed", role_id)
        raise api_error(500, "role_delete_failed")
    if not deleted:
        raise api_error(404, "role_not_found")
    return {"ok": True}


@app.get("/api/projects")
def get_projects(
    limit: int | None = None,
    offset: int = 0,
    locale: str | None = None,
    user: dict = Depends(require_permission("projects.view")),
):
    """`locale`, when given, adds a `display_name` to each project: its name
    rendered into that locale (see services/projects/project_name_translations.py).
    `name` stays the canonical text."""
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    visible_ids = _visible_project_ids_or_none(user)
    if limit is None:
        result = {"projects": list_projects(visible_project_ids=visible_ids)}
    else:
        result = list_projects_page(limit=limit, offset=offset, visible_project_ids=visible_ids)
    result["projects"] = localize_project_names(result["projects"], locale=resolved_locale)
    return result


def _strip_unauthorized_user_ids(payload: dict, user: dict) -> dict:
    """Drop `user_ids` from a project payload unless the caller holds
    projects.link_users, so link management stays gated to that permission
    even though project create/update itself only needs projects.create/update."""
    if not isinstance(payload, dict) or "user_ids" not in payload:
        return payload or {}
    if "projects.link_users" in permissions_store.user_permission_keys(user):
        return payload
    payload = dict(payload)
    payload.pop("user_ids", None)
    return payload


def _project_write_error(fallback_code: str) -> dict:
    """The 200 `{"error": ...}` body project create/update/delete answer a
    failed write with (the dashboard's requestSoftError() reads it), as an
    error code: the database being unconfigured/unreachable, else the
    action's own failure. diagnose_project_setup() logs the database's
    message; it is never sent."""
    return {"error": error_body(diagnose_project_setup() or fallback_code)}


@app.post("/api/projects")
def add_project(background_tasks: BackgroundTasks, payload: dict, user: dict = Depends(require_permission("projects.create"))):
    payload = _strip_unauthorized_user_ids(payload, user)
    try:
        project = create_project(payload or {}, embed=False)
    except ValueError as e:
        return {"error": "Invalid project payload.", "detail": str(e)}
    except Exception:
        logger.exception("Creating a project failed")
        return _project_write_error("project_create_failed")
    if not project:
        return _project_write_error("project_create_failed")
    background_tasks.add_task(persist_project_embedding_for_id, project.get("id"))
    return {"project": project}


@app.get("/api/projects/{project_id}/evidence")
def project_evidence_workspace(
    project_id: int,
    run_id: str | None = None,
    generation: int | None = None,
    topic: str | None = None,
    search: str | None = None,
    assessment: str | None = None,
    claim_type: str | None = None,
    publisher: str | None = None,
    review_status: str | None = None,
    provenance_status: str | None = None,
    coverage: str | None = None,
    relevance: str | None = None,
    limit: int = 50,
    offset: int = 0,
    user: dict = Depends(require_permission("projects.view")),
):
    _ensure_project_visible(project_id, user)
    return list_evidence_workspace(
        project_id, run_id=run_id, generation=generation, topic=topic, search=search, assessment=assessment,
        claim_type=claim_type, publisher=publisher, review_status=review_status,
        provenance_status=provenance_status, coverage=coverage, relevance_filter=relevance,
        limit=limit, offset=offset,
    )


@app.get("/api/projects/{project_id}/evidence/claims/{claim_id}")
def project_evidence_claim(
    project_id: int, claim_id: int,
    user: dict = Depends(require_permission("projects.view")),
):
    _ensure_project_visible(project_id, user)
    claim = get_evidence_claim(project_id, claim_id)
    if not claim:
        raise HTTPException(status_code=404, detail="Evidence claim not found.")
    return {"claim": claim}


@app.get("/api/projects/{project_id}/evidence/compare")
def compare_project_evidence_runs(
    project_id: int, base_run_id: str, target_run_id: str,
    user: dict = Depends(require_permission("projects.view")),
):
    _ensure_project_visible(project_id, user)
    comparison = compare_evidence_runs(project_id, base_run_id, target_run_id)
    if comparison is None:
        raise HTTPException(status_code=404, detail="One or both analysis runs were not found in this project.")
    return {"comparison": comparison}


@app.post("/api/projects/{project_id}/evidence/claims/{claim_id}/review")
def review_project_evidence_claim(
    project_id: int, claim_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        claim = save_evidence_review(
            project_id, claim_id, str(payload.get("decision") or ""), str(payload.get("reason") or ""), user,
            confidence=str(payload.get("confidence") or "high"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not claim:
        raise HTTPException(status_code=404, detail="Evidence claim not found.")
    return {"claim": claim}


@app.post("/api/projects/{project_id}/evidence/claims/{claim_id}/relevance-review")
def review_project_evidence_claim_relevance(
    project_id: int, claim_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        claim = save_evidence_relevance_review(
            project_id, claim_id, str(payload.get("decision") or ""), str(payload.get("reason") or ""), user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not claim:
        raise HTTPException(status_code=404, detail="Evidence claim not found.")
    return {"claim": claim}


@app.put("/api/projects/{project_id}/evidence/runs/{run_id}/scope")
def edit_project_evidence_scope(
    project_id: int, run_id: str, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    run = get_pipeline_run(run_id)
    if not run or int(run.get("project_id") or 0) != int(project_id):
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    try:
        return update_evidence_run_scope(run_id, project_id, payload or {})
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/projects/{project_id}/evidence/runs/{run_id}/scope")
def project_evidence_scope(
    project_id: int, run_id: str,
    user: dict = Depends(require_permission("projects.view")),
):
    _ensure_project_visible(project_id, user)
    run = get_pipeline_run(run_id)
    if not run or int(run.get("project_id") or 0) != int(project_id):
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    return get_evidence_run_scope(run_id, project_id)


@app.post("/api/projects/{project_id}/evidence/runs/{run_id}/generations/{generation}/publish")
def publish_project_evidence_generation(
    project_id: int, run_id: str, generation: int,
    user: dict = Depends(require_permission("pipeline.run")),
):
    _ensure_project_visible(project_id, user)
    try:
        return publish_evidence_generation(run_id, project_id, generation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/projects/{project_id}/evidence/articles/{article_id}/provenance-review")
def review_project_evidence_provenance(
    project_id: int, article_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        result = save_provenance_review(
            project_id, article_id, str(payload.get("status") or ""), str(payload.get("reason") or ""), user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not result:
        raise HTTPException(status_code=404, detail="Evidence article not found.")
    return {"article": result}


@app.post("/api/projects/{project_id}/evidence/runs/{run_id}/articles/{article_id}/screening-review")
def review_project_evidence_article_screening(
    project_id: int, run_id: str, article_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        result = save_evidence_article_screening_review(
            project_id, run_id, article_id, str(payload.get("decision") or ""),
            str(payload.get("reason") or ""), user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not result:
        raise HTTPException(status_code=404, detail="Evidence source screening was not found.")
    return {"article": result, "applies_on_next_rebuild": True}


@app.post("/api/projects/{project_id}/evidence/runs/{run_id}/retry")
def retry_project_evidence(
    project_id: int, run_id: str, background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("pipeline.run")),
):
    _ensure_project_visible(project_id, user)
    run = get_pipeline_run(run_id)
    if not run or int(run.get("project_id") or 0) != int(project_id):
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    if run.get("status") in {"queued", "running"}:
        raise HTTPException(
            status_code=409,
            detail="Wait for the analysis run to finish before rebuilding its evidence.",
        )
    status = db.fetch_one("select status from evidence_run_status where run_id=%s", (str(run_id),)) or {}
    if status.get("status") == "running":
        return {"queued": False, "status": "running"}
    db.execute("update evidence_run_status set status='pending',error=null where run_id=%s", (str(run_id),))
    background_tasks.add_task(generate_evidence_for_run, run_id, project_id)
    return {"queued": True, "status": "pending"}


@app.put("/api/projects/{project_id}")
def edit_project(project_id: int, background_tasks: BackgroundTasks, payload: dict, user: dict = Depends(require_permission("projects.update"))):
    _ensure_project_visible(project_id, user)
    payload = _strip_unauthorized_user_ids(payload, user)
    try:
        project = update_project(project_id, payload or {}, embed=False)
    except ValueError as e:
        return {"error": "Invalid project payload.", "detail": str(e)}
    except Exception:
        logger.exception("Updating project %s failed", project_id)
        return _project_write_error("project_update_failed")
    if not project:
        return _project_write_error("project_update_failed")
    background_tasks.add_task(persist_project_embedding_for_id, project_id)
    return {"project": project}


@app.post("/api/projects/suggest")
def suggest_project(payload: dict, user: dict = Depends(require_any_permission("projects.create", "projects.update"))):
    if not isinstance(payload, dict):
        payload = {}
    name = str(payload.get("name") or "").strip()
    description = str(payload.get("description") or "").strip()
    if not name:
        return {
            "error": "Project name is required.",
            "detail": "Provide the project name before requesting AI suggestions.",
        }
    return {"suggestions": suggest_project_metadata(name, description)}


@app.delete("/api/projects/{project_id}")
def remove_project(project_id: int, user: dict = Depends(require_permission("projects.delete"))):
    _ensure_project_visible(project_id, user)
    if not delete_project(project_id):
        return _project_write_error("project_delete_failed")
    return {"ok": True}


def _ensure_analysis_run_visible(run: dict, user: dict) -> None:
    """404 unless the caller can see the run's project. A run whose project
    was deleted is visible to full access only (as collection runs are)."""
    if run.get("project_id") is not None:
        _ensure_project_visible(run["project_id"], user)
    elif _visible_project_ids_or_none(user) is not None:
        raise HTTPException(status_code=404, detail="Analysis run not found.")


@app.get("/api/pipeline-runs")
def get_pipeline_runs(
    limit: int = 10,
    project_id: int | None = None,
    user: dict = Depends(require_permission("pipeline.view")),
):
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    return {"runs": list_pipeline_runs(limit=max(1, min(int(limit), 500)), project_id=project_id,
                                       project_ids=_visible_project_ids_or_none(user))}


@app.get("/api/pipeline-runs/{run_id}")
def get_pipeline_run_detail(run_id: str, user: dict = Depends(require_permission("pipeline.view"))):
    run = get_pipeline_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    _ensure_analysis_run_visible(run, user)
    return {
        "run": run,
        "documents": get_pipeline_run_documents(run_id) if run.get("has_detail") else [],
        "screenings": get_pipeline_run_screenings(run_id),
        "collection": unified_run.collection_summary(run, user),
    }


@app.post("/api/projects/{project_id}/articles/{article_id}/relevance-override")
def save_article_relevance_override(
    project_id: int,
    article_id: int,
    payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    """Include or exclude one project article on subsequent analysis runs."""
    _ensure_project_visible(project_id, user)
    try:
        saved = set_relevance_override(
            project_id,
            article_id,
            payload.get("decision"),
            payload.get("reason"),
            user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not saved:
        raise HTTPException(status_code=404, detail="Article is not linked to this project.")
    return {"override": saved}


@app.post("/api/pipeline-runs/{run_id}/stop")
def stop_pipeline_run(run_id: str, user: dict = Depends(require_permission("pipeline.stop"))):
    run = get_pipeline_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    _ensure_analysis_run_visible(run, user)

    if run["status"] not in ACTIVE_STATUSES:
        return {"run": run, "message": f"Run is already {run['status']}; nothing to stop."}

    # A competitor-analysis run has its own row in competitor_analysis_runs,
    # which is also its stop signal: its background job re-reads that status at
    # each checkpoint (between stages and before each competitor's LLM call),
    # so the stop lands at the next boundary, not mid-call. No in-memory flag.
    if run.get("pipeline") == "competitor-analysis":
        if analysis_runs_store.mark_cancelled(int(run_id)) is None:
            # The job already reached a terminal state; don't contradict it.
            return {"run": get_pipeline_run(run_id) or run,
                    "message": "Run already finished; nothing to stop."}
    else:
        cancel_pipeline_run(run_id)
        if run.get("collection_run_id"):
            # A unified run still collecting: stop the crawl as well.
            from services.collection import runs_store as _collection_runs

            _collection_runs.cancel_run(run["collection_run_id"])

    now = datetime.now(timezone.utc).isoformat()
    updated = update_pipeline_run(
        run_id,
        status="cancelled",
        stage="cancelled",
        message="Cancelled by user.",
        cancel_requested_at=now,
        cancelled_at=now,
        finished_at=now,
    )
    if run.get("project_id") is not None:
        record_run_completion(run["project_id"], status="cancelled", completed_at=datetime.now(timezone.utc))

    return {"run": updated or run, "message": "Analysis run cancelled."}


@app.delete("/api/pipeline-runs/{run_id}")
def delete_pipeline_run_endpoint(
    run_id: str,
    user: dict = Depends(require_permission("pipeline.delete")),
):
    """Remove an analysis run from the history.

    This deletes the run and what was recorded about it - its per-document
    breakdown and its per-article analysis snapshots - so it stops appearing as
    a comparison point on the dashboard. The articles and the analysis currently
    stored on them are left alone; see delete_pipeline_run() for why.

    A run that is still queued/running is refused rather than stopped
    implicitly: its worker thread would otherwise keep writing progress into a
    row that no longer exists.
    """
    from services.articles.article_analyses import run_article_count

    run = get_pipeline_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Analysis run not found.")

    _ensure_analysis_run_visible(run, user)

    snapshots = run_article_count(run_id)
    try:
        deleted = delete_pipeline_run(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not deleted:
        raise HTTPException(status_code=404, detail="Analysis run not found.")

    return {
        "message": "Analysis run deleted.",
        "run_id": run_id,
        "snapshots_deleted": snapshots,
    }


def _resolve_article_evidence(user: dict, project_id: int | None, period: str | None, run_id: str | None, filters: dict,
                              *, with_event_days: bool = False):
    """(project_id, EvidenceMatch | None) for an article listing/export.

    A dashboard metric or chart selection opens the Articles page carrying
    the dashboard's scope (`period`, or `run_id`) and the selected bucket
    (`sentiment`, `platform`, `region`, ...). Those resolve through
    evidence_links.resolve_evidence() - the same rows and bucketing the
    dashboard counted - rather than through SQL column filters, so the page
    lists exactly the articles behind the number. None when the request
    carries no scope and no dimension beyond a plain `sentiment`/`category`,
    which stay the ordinary column filters they always were.
    """
    dimensions = evidence_links.normalize_filters(filters)
    if "has" in dimensions and evidence_links.parse_has(dimensions["has"]) is None:
        raise HTTPException(status_code=400, detail=f"has takes {', '.join(evidence_links.HAS_FLAGS)}, each optionally prefixed with '-'.")
    if "theme" in dimensions and evidence_links.parse_theme(dimensions["theme"]) is None:
        raise HTTPException(status_code=400, detail="theme must be an idea cluster id (idea:<id>).")
    if "sentiment_view" in dimensions and dimensions["sentiment_view"].lower() not in evidence_links.SENTIMENT_VIEWS:
        raise HTTPException(status_code=400, detail=f"sentiment_view takes {', '.join(evidence_links.SENTIMENT_VIEWS)}.")
    # The general view is the default reading: no evidence scope of its own.
    if dimensions.get("sentiment_view", "").lower() == "general":
        dimensions.pop("sentiment_view")
    period = (period or "").strip() or None
    run_id = (run_id or "").strip() or None
    if not (period or run_id or set(dimensions) - {"sentiment", "category"}):
        return project_id, None

    if period and period not in PERIOD_DAYS:
        raise HTTPException(status_code=400, detail=f"Unknown period '{period}'.")
    if run_id:
        run = get_pipeline_run(run_id)
        if not run or run.get("project_id") is None:
            raise HTTPException(status_code=404, detail="Analysis run not found.")
        if project_id is not None and int(run["project_id"]) != int(project_id):
            raise HTTPException(status_code=400, detail="That analysis run belongs to a different project.")
        project_id = int(run["project_id"])
    if project_id is None:
        raise HTTPException(status_code=400, detail="A dashboard scope or chart filter needs a project_id.")

    _ensure_project_visible(project_id, user)
    # The Articles page's own published-date/trust/alignment filters also
    # cover articles still waiting for analysis (evidence_links.includes_unassessed).
    return project_id, evidence_links.resolve_evidence(
        project_id, period=period, run_id=run_id, filters=dimensions, include_unassessed=True,
        with_event_days=with_event_days,
    )


@app.get("/api/projects/{project_id}/wording-comparison")
def get_project_wording_comparison(
    project_id: int,
    period: str | None = None,
    run_id: str | None = None,
    event_type: str | None = None,
    sentiment: str | None = None,
    region: str | None = None,
    trust: str | None = None,
    limit: int = wording_comparison.MAX_CONCEPTS,
    offset: int = 0,
    user: dict = Depends(require_permission("articles.view")),
):
    """How outlets of each alignment described what this project's articles
    report - services/intelligence/wording_comparison.py. Same scope as the
    dashboard (`period`, or `run_id`) plus a few of its buckets, `event_type`
    above all ("how was each strike described"). Each cell opens on the
    Articles page through the `alignment`/`wording`/`wording_term` buckets.
    Concepts come a page at a time (`limit` from `offset`);
    `summary.concepts_total` is how many there are."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    period = (period or "").strip() or None
    run_id = (run_id or "").strip() or None
    if period and period not in PERIOD_DAYS:
        raise HTTPException(status_code=400, detail=f"Unknown period '{period}'.")
    if run_id:
        run = get_pipeline_run(run_id)
        if not run or run.get("project_id") is None:
            raise HTTPException(status_code=404, detail="Analysis run not found.")
        if int(run["project_id"]) != int(project_id):
            raise HTTPException(status_code=400, detail="That analysis run belongs to a different project.")
    return wording_comparison.get_wording_comparison(
        project_id, period=period, run_id=run_id,
        filters={"event_type": event_type, "sentiment": sentiment, "region": region, "trust": trust},
        limit=limit, offset=offset,
    )


@app.get("/api/projects/{project_id}/map")
def get_project_news_map(
    project_id: int,
    period: str | None = None,
    run_id: str | None = None,
    roles: str | None = None,
    locale: str | None = None,
    sentiment: str | None = None,
    category: str | None = None,
    platform: str | None = None,
    language: str | None = None,
    region: str | None = None,
    gender: str | None = None,
    age_range: str | None = None,
    segment: str | None = None,
    trust: str | None = None,
    emotion: str | None = None,
    date: str | None = None,
    event_date: str | None = None,
    event_type: str | None = None,
    precision: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Where the project's articles say things happened, as map points -
    see services/geo/map_data.py. Takes the dashboard's own scope (`period`,
    or `run_id`) and chart buckets; `roles` is "event_site" (default), a
    comma list, or "all"; `precision=exact` leaves out articles only placed
    at a city by falling back from a neighborhood the gazetteer doesn't
    know. A point opens on the Articles page with `place=<place_key>` (+
    `place_roles`, `place_precision`) and lists exactly its articles."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    period = (period or "").strip() or None
    run_id = (run_id or "").strip() or None
    if period and period not in PERIOD_DAYS:
        raise HTTPException(status_code=400, detail=f"Unknown period '{period}'.")
    if run_id:
        run = get_pipeline_run(run_id)
        if not run or run.get("project_id") is None:
            raise HTTPException(status_code=404, detail="Analysis run not found.")
        if int(run["project_id"]) != int(project_id):
            raise HTTPException(status_code=400, detail="That analysis run belongs to a different project.")
    filters = {
        "sentiment": sentiment, "category": category, "platform": platform, "language": language, "region": region,
        "gender": gender, "age_range": age_range, "segment": segment, "trust": trust,
        "emotion": emotion, "date": date, "event_date": event_date, "event_type": event_type,
    }
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    return map_data.get_project_map(
        project_id, period=period, run_id=run_id, filters=filters,
        roles=map_data.parse_roles(roles), locale=resolved_locale,
        precision=map_data.parse_precision(precision),
    )


def _with_certainty_filter(project_id: int | None, article_ids: list[int] | None, level: str | None):
    """Narrow an article listing/export to one certainty level
    (services/articles/certainty.py), on top of any evidence match."""
    level = (level or "").strip().lower()
    if not level:
        return article_ids
    if level not in article_certainty.LEVELS:
        raise HTTPException(status_code=400, detail=f"Unknown certainty level '{level}'.")
    if project_id is None:
        raise HTTPException(status_code=400, detail="A certainty filter needs a project_id.")
    level_ids = set(article_certainty.article_ids_for_level(project_id, level))
    return sorted(level_ids) if article_ids is None else [i for i in article_ids if i in level_ids]


def _with_incident_filter(project_id: int | None, article_ids: list[int] | None, incident_key: str | None):
    """Narrow an article listing/export to one incident's articles
    (services/incidents/), on top of any evidence/certainty match."""
    incident_key = (incident_key or "").strip()
    if not incident_key:
        return article_ids
    if project_id is None:
        raise HTTPException(status_code=400, detail="An incident filter needs a project_id.")
    incident_ids = set(project_incidents.article_ids_for_incident(project_id, incident_key))
    return sorted(incident_ids) if article_ids is None else [i for i in article_ids if i in incident_ids]


def _scope_articles(user: dict, project_id: int | None, article_ids: list[int] | None,
                    origin: str | None) -> list[int] | None:
    """Narrow an article listing/export to an origin (document/collected,
    services/articles/article_origin.py) and, when no project_id names the
    scope, to the caller's visible projects - an unscoped listing used to
    return every project's articles to any user with articles.view."""
    try:
        origin = article_origin.normalize_origin(origin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if origin:
        wanted = article_origin.article_ids_for_origin(origin, project_id=project_id)
        article_ids = wanted if article_ids is None else [i for i in article_ids if i in set(wanted)]
    if project_id is None:
        allowed = _visible_article_ids(user)
        if allowed is not None:
            allowed_set = set(allowed)
            article_ids = allowed if article_ids is None else [i for i in article_ids if i in allowed_set]
    return article_ids


@app.get("/api/articles")
def get_articles(
    search: str | None = None,
    sentiment: str | None = None,
    category: str | None = None,
    project_id: int | None = None,
    source_url: str | None = None,
    source_host: str | None = None,
    limit: int = 24,
    offset: int = 0,
    sort: str = "published.desc",
    added_from: str | None = None,
    added_to: str | None = None,
    period: str | None = None,
    run_id: str | None = None,
    platform: str | None = None,
    language: str | None = None,
    region: str | None = None,
    gender: str | None = None,
    age_range: str | None = None,
    segment: str | None = None,
    trust: str | None = None,
    emotion: str | None = None,
    date: str | None = None,
    event_date: str | None = None,
    place: str | None = None,
    place_roles: str | None = None,
    event_type: str | None = None,
    alignment: str | None = None,
    wording: str | None = None,
    wording_term: str | None = None,
    place_scope: str | None = None,
    place_precision: str | None = None,
    actor: str | None = None,
    theme: str | None = None,
    has: str | None = None,
    sentiment_view: str | None = None,
    search_in: str | None = None,
    status: str | None = None,
    certainty: str | None = None,
    incident: str | None = None,
    locale: str | None = None,
    search_event_types: str | None = None,
    origin: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    sort_field, _, sort_direction = (sort or "").strip().partition(".")
    by_event_date = sort_field == event_order.EVENT_DATE_SORT_FIELD
    project_id, match = _resolve_article_evidence(user, project_id, period, run_id, {
        "sentiment": sentiment, "category": category, "platform": platform, "language": language, "region": region,
        "gender": gender, "age_range": age_range, "segment": segment, "trust": trust,
        "emotion": emotion, "date": date, "event_date": event_date, "place": place, "place_roles": place_roles,
        "event_type": event_type, "alignment": alignment, "wording": wording, "wording_term": wording_term,
        "place_scope": place_scope, "place_precision": place_precision,
        "actor": actor, "theme": theme, "has": has, "sentiment_view": sentiment_view,
    }, with_event_days=by_event_date)
    article_ids = _with_certainty_filter(project_id, match.article_ids if match else None, certainty)
    article_ids = _with_incident_filter(project_id, article_ids, incident)
    article_ids = _scope_articles(user, project_id, article_ids, origin)
    # `sort=event_date.desc|asc` (the Events page): the day each event
    # happened is not a column, so the evidence match's ids are searched,
    # ordered and paged here. Only over an evidence match without the
    # SQL-side filters, which would change the total behind this paging;
    # otherwise it is the default published order.
    if (by_event_date and match is not None and article_ids is not None
            and not (status or source_url or source_host or added_from or added_to)):
        return _event_date_article_page(
            project_id, article_ids, match, run_id, search=search, locale=locale,
            search_event_types=_comma_list(search_event_types),
            descending=sort_direction != "asc", limit=limit, offset=offset,
        )
    if by_event_date:
        sort = "published.desc"
    result = list_articles(
        search=search,
        # Inside an evidence scope the sentiment bucket was already applied
        # by the resolver (against the run's snapshot, in run scope).
        sentiment=None if match else sentiment,
        category=None if match else category,
        project_id=project_id,
        source_url=source_url,
        source_host=source_host,
        limit=limit,
        offset=offset,
        sort=sort,
        added_from=added_from,
        added_to=added_to,
        article_ids=article_ids,
        status=status,
        search_in=search_in,
    )
    evidence_links.overlay_snapshots(result["articles"], match, (run_id or "").strip() or None)
    article_origin.attach_origins(result["articles"])
    if project_id is not None:
        labels = article_certainty.certainty_by_article(project_id, [row.get("id") for row in result["articles"]])
        for row in result["articles"]:
            row["certainty"] = labels.get(row.get("id"))
    return result


def _comma_list(value: str | None) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()][:100]


def _event_date_article_page(project_id: int, article_ids: list[int], match, run_id: str | None, *,
                             search: str | None, locale: str | None, search_event_types: list[str],
                             descending: bool, limit: int, offset: int) -> dict:
    """One page of `article_ids`, searched (the Events page's search over
    everything about an event - event_order.event_search_ids(); `locale` is
    the interface language its translated titles are searched in,
    `search_event_types` the event types whose label there matched) and
    ordered by event day (services/events/event_order.py), shaped like
    list_articles()."""
    limit = max(1, min(int(limit or 24), 100))
    offset = max(0, int(offset or 0))
    ids = list(article_ids)
    found = event_order.event_search_ids(
        project_id, [match.rows[article_id] for article_id in ids if article_id in match.rows], search,
        locale="ar" if (locale or "").strip().lower().startswith("ar") else "en", event_types=search_event_types,
    )
    if found is not None:
        ids = [article_id for article_id in ids if article_id in found]
    ordered = event_order.order_by_event_day(ids, match.event_days, descending=descending)
    page_ids = ordered[offset:offset + limit]
    rows = list_articles(project_id=project_id, article_ids=page_ids, limit=max(1, len(page_ids)), offset=0)["articles"]         if page_ids else []
    position = {article_id: index for index, article_id in enumerate(page_ids)}
    rows.sort(key=lambda row: position.get(int(row.get("id") or 0), len(position)))
    for row in rows:
        row["event_day"] = match.event_days.get(int(row.get("id") or 0))
    evidence_links.overlay_snapshots(rows, match, (run_id or "").strip() or None)
    labels = article_certainty.certainty_by_article(project_id, [row.get("id") for row in rows])
    for row in rows:
        row["certainty"] = labels.get(row.get("id"))
    article_origin.attach_origins(rows)
    return {
        "articles": rows, "total": len(ordered), "limit": limit, "offset": offset,
        "sort": f"{event_order.EVENT_DATE_SORT_FIELD}.{'desc' if descending else 'asc'}",
    }


@app.get("/api/projects/{project_id}/articles/facets")
def get_project_article_facets(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """Every value the Articles page's project filters (language, region,
    event type, trust, alignment, actor, theme, has) can take, with how many
    articles each matches - the same rows and bucketing the filters resolve
    through (services/articles/article_facets.py)."""
    from services.articles.article_facets import project_article_facets

    _ensure_project_visible(project_id, user)
    return project_article_facets(project_id)


@app.get("/api/articles/stats")
def get_articles_stats(
    search: str | None = None,
    category: str | None = None,
    project_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    elif _visible_project_ids_or_none(user) is not None:
        # A rollup over every project is an administrator's view; anyone
        # else names the project (the dashboard always does).
        raise HTTPException(status_code=400, detail="project_id is required.")
    return get_article_stats(search=search, category=category, project_id=project_id, date_from=date_from, date_to=date_to)


@app.post("/api/i18n/labels")
def translate_display_labels(payload: dict, user: dict = Depends(require_permission("articles.view"))):
    """Render open-ended analysis values (free-text demographic buckets,
    survey metadata) into `locale` for display. `values` is the list of raw
    values as the API returned them; the response maps each one to its
    label, falling back to the value itself when it can't be translated.
    Fixed vocabularies are translated by the dashboard's own catalogs and
    never need this. `project_id` names the project whose documents the
    values came from: the caller must be able to see it, and cached
    translations are scoped to it. See services/i18n/label_translation.py."""
    payload = payload or {}
    try:
        project_id = int(payload.get("project_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="project_id is required")
    _ensure_project_visible(project_id, user)
    try:
        resolved_locale = normalize_locale(payload.get("locale"))
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(payload.get("locale")), "supported": list(config.SUPPORTED_LOCALES)})
    try:
        labels = clean_labels(payload.get("values") or [])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"locale": resolved_locale, "labels": translate_labels(project_id, labels, resolved_locale)}


@app.post("/api/i18n/texts")
def translate_display_texts(payload: dict, user: dict = Depends(require_permission("articles.view"))):
    """Render article text - titles, summaries, a full body - into `locale`
    so it can be read in either language (the Articles page's Translate
    option, the article page's full-text translation). `texts` is the list of
    texts as the API returned them; `translations` maps each one to its
    rendering, and `incomplete` lists the texts some passage of which kept its
    original wording. Same project scoping and cache as /api/i18n/labels -
    see services/i18n/text_translation.py."""
    payload = payload or {}
    try:
        project_id = int(payload.get("project_id"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="project_id is required")
    _ensure_project_visible(project_id, user)
    try:
        resolved_locale = normalize_locale(payload.get("locale"))
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(payload.get("locale")), "supported": list(config.SUPPORTED_LOCALES)})
    try:
        texts = clean_texts(payload.get("texts") or [])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    translations, incomplete = translate_article_texts(project_id, texts, resolved_locale)
    return {"locale": resolved_locale, "translations": translations, "incomplete": incomplete}


@app.get("/api/projects/{project_id}/intelligence")
def get_project_intelligence_view(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """`locale`, when given, renders insights.frequent_ideas' idea text and
    insights.positive_feedback/negative_feedback's feedback text into that
    locale - validated against config.SUPPORTED_LOCALES, same as
    /trend-summary and /articles/{id}/analysis. See
    services/intelligence/idea_translation.py and
    services/intelligence/feedback_translation.py."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    # The project's sentiment point of view rides in on the project dict, so
    # the response also carries the "From <name>'s view" figures.
    project = {**project, "sentiment_pov": sentiment_pov.get_pov(project_id)}
    result = get_project_intelligence(project, normalize_period(period), run_id=run_id)
    if resolved_locale != config.DEFAULT_LOCALE:
        result = localize_frequent_ideas(result, project_id=project_id, locale=resolved_locale)
        result = localize_categorized_feedback(result, project_id=project_id, locale=resolved_locale)
    return result


@app.get("/api/projects/{project_id}/keyword-existence")
def get_project_keyword_existence_view(
    project_id: int,
    period: str = "30d",
    source_url: str | None = None,
    keyword: str | None = None,
    run_id: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    return get_project_keyword_existence(
        project, normalize_period(period), source_url=source_url, keyword=keyword, run_id=run_id,
    )


@app.get("/api/projects/{project_id}/trend-summary")
def get_project_trend_summary_view(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    regenerate: bool = False,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """LLM-generated "overall trend" paragraph for the Reports page -> the
    configured LLM provider, over the same period/run-scoped articles the
    rest of the intelligence endpoints use.

    Cached in `project_trend_summaries`: a plain load returns whatever is
    already stored for this project/period/run scope (generating it once if
    nothing is cached yet), and only `regenerate=true` - the Reports page's
    refresh button - spends another LLM call to replace it.

    `locale`, when given, is an explicit request for the summary's output
    language - validated against config.SUPPORTED_LOCALES. A non-default
    locale is generated and cached separately from the canonical English
    summary (see generate_trend_summary/services/intelligence/trend_summary.py)
    and never overwrites it."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    try:
        return generate_trend_summary(
            project, normalize_period(period), run_id=run_id, force=regenerate, locale=resolved_locale,
        )
    except LLMError as e:
        logger.warning("Trend summary generation failed (%s): %s", e.code, e.detail or e)
        return {"error": e.user_message, "error_code": e.code}
    except Exception:
        logger.exception("Trend summary generation failed unexpectedly")
        return {
            "error": "Something went wrong while generating the trend summary. Please try again.",
            "error_code": "llm_provider_error",
        }


@app.get("/api/projects/{project_id}/reports/variation")
def get_report_variation_from_last_run(
    project_id: int,
    run_id: str,
    previous_run_id: str | None = None,
    regenerate: bool = False,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The Reports page's selected-run versus another-run comparison.

    This uses the same frozen run snapshots, verified metrics, narrative, and
    cache as the PDF. `regenerate=true` bypasses the narrative cache without
    changing which two runs are compared. `previous_run_id`, if given, picks
    the comparison run explicitly instead of the immediately preceding one.

    `locale`, when given, is an explicit request for the narrative's output
    language - validated against config.SUPPORTED_LOCALES. A non-default
    locale is rendered and cached separately from the canonical English
    narrative (see build_variation_from_last_run/
    services/reports/yesterday_comparison.py) and never overwrites it.
    """
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})

    run = get_pipeline_run(run_id)
    if not run or run.get("project_id") is None or int(run["project_id"]) != project_id:
        raise HTTPException(status_code=400, detail="Selected analysis run does not belong to this project.")

    if previous_run_id is not None:
        previous_run = get_pipeline_run(previous_run_id)
        if not previous_run or previous_run.get("project_id") is None or int(previous_run["project_id"]) != project_id:
            raise HTTPException(status_code=400, detail="Comparison run does not belong to this project.")

    current_rows = [
        row for row in fetch_run_article_rows(project_id, run_id)
        if str(row.get("analysis_status") or "").lower() == "success"
    ]
    report_data = {
        "project": {"id": project_id, "name": project.get("name") or f"Project {project_id}"},
        "scope": {"type": "run", "run_id": run_id},
        "_analyzed_rows": current_rows,
    }
    return build_variation_from_last_run(
        project, report_data, run=run, force=regenerate, previous_run_id=previous_run_id, locale=resolved_locale,
    )


@app.get("/api/projects/{project_id}/certainty")
def get_project_certainty_counts(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """How many of the project's analyzed articles sit at each certainty level
    (services/articles/certainty.py)."""
    _ensure_project_visible(project_id, user)
    return {"levels": article_certainty.level_counts(project_id), "rules_version": article_certainty.RULES_VERSION}


@app.get("/api/projects/{project_id}/articles/{article_id}/certainty")
def get_article_certainty_view(project_id: int, article_id: int, user: dict = Depends(require_permission("articles.view"))):
    """One article's certainty label with the per-idea breakdown behind it.
    `certainty` is null until the project's first recompute (the end of an
    analysis run, or POST .../certainty/recompute)."""
    _ensure_project_visible(project_id, user)
    return {"certainty": article_certainty.get_article_certainty(project_id, article_id)}


@app.post("/api/projects/{project_id}/certainty/recompute")
def recompute_project_certainty(project_id: int, user: dict = Depends(require_permission("pipeline.run"))):
    """Rebuild every label now - rules only, no LLM call - for a project
    analyzed before this feature existed, or after an operator changed a
    source's trust tier."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    written = article_certainty.compute_project_certainty(project_id)
    return {"written": written, "levels": article_certainty.level_counts(project_id)}


@app.get("/api/projects/{project_id}/incidents")
def list_project_incidents(project_id: int, limit: int = 50, offset: int = 0, conflicts_only: bool = False,
                           q: str | None = None, event_types: str | None = None,
                           date_from: date | None = None, date_to: date | None = None,
                           user: dict = Depends(require_permission("articles.view"))):
    """The project's incidents (services/incidents/incidents.py), busiest
    first, one page (`limit` from `offset`) at a time. Empty until the first
    recompute (the end of an analysis run, a locations backfill, or POST
    .../incidents/recompute). `conflicts_only` keeps only incidents whose
    figures disagree; `q` searches title and place, widened by `event_types`
    (a comma list - the types whose label matches `q` in the caller's
    language). `date_from`/`date_to` (inclusive ISO dates, either may be
    left open) keep the incidents whose event days overlap that range - the
    page's week, month and custom range filters. `total` is how many match,
    to page through; `counts` is always the whole project."""
    _ensure_project_visible(project_id, user)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from must not be after date_to.")
    filters = {
        "conflicts_only": conflicts_only,
        "query": q,
        "event_types": [part for part in (event_types or "").split(",") if part.strip()],
        "date_from": date_from,
        "date_to": date_to,
    }
    return {"incidents": project_incidents.list_incidents(project_id, limit=limit, offset=offset, **filters),
            "total": project_incidents.count_matching_incidents(project_id, **filters),
            "counts": project_incidents.incident_counts(project_id),
            "rules_version": project_incidents.RULES_VERSION}


@app.get("/api/projects/{project_id}/incidents/{incident_key}")
def get_project_incident(project_id: int, incident_key: str,
                         user: dict = Depends(require_permission("articles.view"))):
    """One incident: first report, every outlet's version, figures and where
    they disagree, certainty, and the coverage timeline."""
    _ensure_project_visible(project_id, user)
    incident = project_incidents.get_incident(project_id, incident_key)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found.")
    return {"incident": incident}


@app.get("/api/projects/{project_id}/articles/{article_id}/incident")
def get_article_incident(project_id: int, article_id: int,
                         user: dict = Depends(require_permission("articles.view"))):
    """The incident this article is part of, or null."""
    _ensure_project_visible(project_id, user)
    return {"incident": project_incidents.incident_for_article(project_id, article_id)}


@app.post("/api/projects/{project_id}/incidents/exports", status_code=202)
def start_project_incidents_export(project_id: int, payload: dict | None = Body(None), conflicts_only: bool = False,
                                   q: str | None = None, event_types: str | None = None,
                                   date_from: date | None = None, date_to: date | None = None,
                                   locale: str | None = None,
                                   user: dict = Depends(require_permission("articles.view"))):
    """The Incidents page's "Export PDF", as a background job like the
    Reports page's summary export (services/reports/summary_export_jobs.py):
    in Arabic (or for Arabic sources in English) every title and unknown
    name goes through the local model first, which can take a while. The
    PDF covers the incidents the same query parameters as GET .../incidents
    list (busiest first, at most incidents.EXPORT_MAX_INCIDENTS), each with
    its dates, certainty, places, actors/people and member articles. The
    body may carry `event_type_labels` ({key: label}), the dashboard's own
    names for event types in `locale`, since the built-in labels live in its
    catalogs. Poll GET .../incidents/exports/{id}; download .../file.
    Validation errors are immediate 4xx responses, not failed jobs."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from must not be after date_to.")
    raw_labels = (payload or {}).get("event_type_labels")
    type_labels = {
        str(key)[:60]: str(value)[:120]
        for key, value in (raw_labels.items() if isinstance(raw_labels, dict) else [])
        if isinstance(value, str) and value.strip()
    }
    filters = {
        "conflicts_only": conflicts_only,
        "query": q,
        "event_types": [part for part in (event_types or "").split(",") if part.strip()],
        "date_from": date_from,
        "date_to": date_to,
    }
    # The same export already running for this user is reused rather than
    # started again - its translation step can hold the model for minutes.
    dedupe_key = "incidents:" + json.dumps(
        {"filters": filters, "locale": resolved_locale, "labels": type_labels}, sort_keys=True, default=str,
    )
    return summary_export_jobs.start_export(
        project_id=project_id,
        user_id=user.get("id"),
        work=lambda progress: page_exports.build_incidents_pdf(project, filters, resolved_locale, type_labels,
                                                               progress=progress),
        dedupe_key=dedupe_key,
    )


@app.get("/api/projects/{project_id}/incidents/exports/{export_id}")
def get_project_incidents_export(project_id: int, export_id: str,
                                 user: dict = Depends(require_permission("articles.view"))):
    return summary_export_jobs.public_view(_get_summary_export_or_404(project_id, export_id, user))


@app.get("/api/projects/{project_id}/incidents/exports/{export_id}/file")
def download_project_incidents_export(project_id: int, export_id: str,
                                      user: dict = Depends(require_permission("articles.view"))):
    job = _get_summary_export_or_404(project_id, export_id, user)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Export is not finished yet.")
    return _pdf_attachment(job["pdf"], job["filename"])


@app.get("/api/projects/{project_id}/events/types")
def get_project_event_types(project_id: int, date: str | None = None,
                            user: dict = Depends(require_permission("articles.view"))):
    """The event types this project's articles report, busiest first, with
    how many articles report each (`date`, an inclusive "from..to" range,
    narrows it to events that happened in it - evidence_links'
    `event_date` bucket) - the Events page's event type dropdown, which
    offers only types that have articles."""
    from services.events.events_export import event_type_counts

    _ensure_project_visible(project_id, user)
    date = (date or "").strip() or None
    if date and evidence_links.parse_day_range(date) is None:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD.")
    return {"types": event_type_counts(project_id, date=date)}


@app.post("/api/projects/{project_id}/events/exports", status_code=202)
def start_project_events_export(project_id: int, payload: dict | None = Body(None), event_type: str | None = None,
                                date: str | None = None, place: str | None = None, locale: str | None = None,
                                search: str | None = None, search_event_types: str | None = None,
                                user: dict = Depends(require_permission("articles.view"))):
    """The Events page's "Export PDF", as a background job like the
    Incidents export (services/reports/summary_export_jobs.py; stages
    collecting, translating_events, rendering). Takes the page's own
    filters: `event_type` (a key, or unset/"any" for every classified
    event), `date` (an inclusive "from..to" range over the day each event
    happened - the `event_date` bucket), `search` (the list's search box,
    with `search_event_types` - the types whose label matched it) and
    `place` (a
    place_key picked on the map). The body may carry `event_type_labels`
    ({key: label}, the dashboard's names in `locale`) and `map_images`
    (lib/mapSnapshots.js' pictures, validated like the summary export's).
    Poll GET .../events/exports/{id}; download .../file."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    event_type = (event_type or "").strip().lower() or None
    if event_type and not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", event_type):
        raise HTTPException(status_code=400, detail="Unknown event type.")
    date = (date or "").strip() or None
    if date and evidence_links.parse_day_range(date) is None:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD.")
    place = (place or "").strip()[:200] or None
    raw_labels = (payload or {}).get("event_type_labels")
    type_labels = {
        str(key)[:60]: str(value)[:120]
        for key, value in (raw_labels.items() if isinstance(raw_labels, dict) else [])
        if isinstance(value, str) and value.strip()
    }
    map_images = _map_images_from_payload(payload)
    search = (search or "").strip()[:200] or None
    filters = {"event_type": event_type if event_type != "any" else None, "date": date, "place": place,
               "search": search}
    if search and search_event_types:
        filters["search_event_types"] = _comma_list(search_event_types)
    # The same export already running for this user is reused - its
    # translation step can hold the model for minutes.
    dedupe_key = "events:" + json.dumps(
        {"filters": filters, "locale": resolved_locale, "labels": type_labels}, sort_keys=True, default=str,
    )
    return summary_export_jobs.start_export(
        project_id=project_id,
        user_id=user.get("id"),
        work=lambda progress: page_exports.build_events_pdf(project, filters, resolved_locale, type_labels,
                                                            map_images, progress=progress),
        dedupe_key=dedupe_key,
    )


@app.get("/api/projects/{project_id}/events/exports/{export_id}")
def get_project_events_export(project_id: int, export_id: str,
                              user: dict = Depends(require_permission("articles.view"))):
    return summary_export_jobs.public_view(_get_summary_export_or_404(project_id, export_id, user))


@app.get("/api/projects/{project_id}/events/exports/{export_id}/file")
def download_project_events_export(project_id: int, export_id: str,
                                   user: dict = Depends(require_permission("articles.view"))):
    job = _get_summary_export_or_404(project_id, export_id, user)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Export is not finished yet.")
    return _pdf_attachment(job["pdf"], job["filename"])


@app.post("/api/projects/{project_id}/incidents/recompute")
def recompute_project_incidents(project_id: int, user: dict = Depends(require_permission("pipeline.run"))):
    """Regroup the project's articles into incidents now - rules only, no LLM
    call - e.g. after merging actors or correcting a place."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"written": project_incidents.compute_project_incidents(project_id)}


@app.get("/api/projects/{project_id}/idea-comparisons")
def get_project_idea_comparisons_view(
    project_id: int,
    run_id: str | None = None,
    regenerate: bool = False,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Cross-source idea comparison cards - which of the project's recurring
    ideas (see services/articles/idea_clustering.py) more than one distinct
    source has talked about, and what each source specifically said.

    Cached in `idea_comparisons` per (project, run scope). The project-wide
    scope (run_id omitted) keeps refreshing automatically after each analysis
    run (see pipeline._regenerate_idea_comparisons) and, on demand, via
    `regenerate=true` (the card's Regenerate button) - the same cache-unless-
    asked shape as /trend-summary above. A specific run's scope has no such
    automatic refresh (that would double the LLM calls spent per run for a
    view most runs never get opened for), so it's instead generated lazily
    the first time it's requested - gated on has_run_generation_attempt
    rather than "nothing cached yet", since a run whose articles genuinely
    have fewer than two cross-source ideas caches as zero rows too, and would
    otherwise regenerate (and, during a provider outage, re-fail) on every
    single view instead of just the first.

    `regeneration_timed_out` on the happy-path response means
    generate_idea_comparisons_detailed() hit IDEA_COMPARISON_REGENERATE_TIMEOUT_SECONDS
    and stopped before every qualifying cluster was (re)synthesized - the
    clusters it did reach are saved and returned, this just tells the caller
    it's a partial pass so it can offer "regenerate again" rather than reading
    the result as final."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})

    def localized(rows: list[dict]) -> list[dict]:
        # idea/summary/source values rendered into `locale` and cached by text
        # (services/articles/idea_comparison_translation.py); a no-op for the
        # default locale.
        return localize_idea_comparisons(rows, project_id=project_id, locale=resolved_locale)

    cached = list_idea_comparisons(project_id, run_id=run_id)
    if regenerate or (run_id and not has_run_generation_attempt(project_id, run_id)):
        try:
            status = generate_idea_comparisons_detailed(project_id, run_id=run_id)
            cached = list_idea_comparisons(project_id, run_id=run_id)
            return {
                "comparisons": localized(cached),
                "regeneration_timed_out": status["truncated"],
                "regenerated_count": status["written"],
                "regeneration_total": status["total"],
            }
        except LLMError as e:
            logger.warning("Idea comparison generation failed (%s): %s", e.code, e.detail or e)
            # Whatever was already synthesized before the failure is committed
            # per-cluster (see generate_idea_comparisons_detailed), so
            # re-fetching here shows that partial progress instead of the
            # stale pre-attempt list fetched above.
            cached = list_idea_comparisons(project_id, run_id=run_id)
            return {"comparisons": localized(cached), "error": e.user_message, "error_code": e.code}
        except Exception:
            logger.exception("Idea comparison generation failed unexpectedly")
            cached = list_idea_comparisons(project_id, run_id=run_id)
            return {
                "comparisons": localized(cached),
                "error": "Something went wrong while regenerating idea comparisons. Please try again.",
                "error_code": "llm_provider_error",
            }
    return {"comparisons": localized(cached)}


@app.get("/api/projects/{project_id}/idea-comparisons/{idea_cluster_id}")
def get_project_idea_comparison_detail(
    project_id: int, idea_cluster_id: int, run_id: str | None = None, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    comparison = get_idea_comparison(project_id, idea_cluster_id, run_id=run_id)
    if not comparison:
        raise HTTPException(status_code=404, detail="Idea comparison not found.")
    # Rendered view only - the facts/regenerate endpoints keep working on the canonical text.
    return {"comparison": localize_idea_comparison_detail(comparison, project_id=project_id, locale=resolved_locale)}


@app.post("/api/projects/{project_id}/idea-comparisons/{idea_cluster_id}/facts")
def add_project_idea_comparison_fact(
    project_id: int, idea_cluster_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        fact = create_comparison_fact(project_id, idea_cluster_id, payload or {}, user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not fact:
        raise HTTPException(status_code=404, detail="Idea comparison not found.")
    return {"fact": fact}


@app.put("/api/projects/{project_id}/idea-comparisons/{idea_cluster_id}/facts/{fact_id}")
def edit_project_idea_comparison_fact(
    project_id: int, idea_cluster_id: int, fact_id: int, payload: dict,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        fact = update_comparison_fact(project_id, idea_cluster_id, fact_id, payload or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not fact:
        raise HTTPException(status_code=404, detail="User-provided fact not found.")
    return {"fact": fact}


@app.delete("/api/projects/{project_id}/idea-comparisons/{idea_cluster_id}/facts/{fact_id}")
def remove_project_idea_comparison_fact(
    project_id: int, idea_cluster_id: int, fact_id: int,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    if not delete_comparison_fact(project_id, idea_cluster_id, fact_id):
        raise HTTPException(status_code=404, detail="User-provided fact not found.")
    return {"deleted": True, "fact_id": fact_id}


@app.post("/api/projects/{project_id}/idea-comparisons/{idea_cluster_id}/regenerate")
def regenerate_project_idea_comparison(
    project_id: int, idea_cluster_id: int, run_id: str | None = None,
    user: dict = Depends(require_permission("projects.update")),
):
    _ensure_project_visible(project_id, user)
    try:
        comparison = regenerate_idea_comparison(project_id, idea_cluster_id, run_id=run_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=exc.user_message)
    if not comparison:
        raise HTTPException(status_code=404, detail="Idea comparison not found.")
    return {"comparison": comparison}


def _resolve_summary_export_scope(project_id: int, user: dict, run_id: str | None, locale: str | None):
    """Shared validation for both export routes below: (project, run, locale)
    or the same 404/400s the one-shot export always raised."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})

    run = None
    if run_id:
        run = get_pipeline_run(run_id)
        if not run or run.get("project_id") is None or int(run["project_id"]) != project_id:
            raise HTTPException(status_code=400, detail="Selected analysis run does not belong to this project.")
    return project, run, resolved_locale


def _check_export_prediction_version(project_id: int, run: dict | None, period: str, version_id: int | None) -> None:
    """A prediction version named for an export must be a saved version of
    the same project and report scope - a 400 up front, not a silently
    different forecast in the PDF."""
    if version_id is None:
        return
    try:
        report_predictions.check_version_scope(project_id, version_id, period=period, run=run)
    except report_predictions.PredictionScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _summary_map_data(project_id: int, run: dict | None, period: str, locale: str) -> dict | None:
    """The news map's points for the export's scope - the same call the
    map page makes, with its default event-sites-only view, but listing
    every article at each place for the per-country article tables. A
    failure here only leaves the map out of the PDF."""
    try:
        return map_data.get_project_map(
            project_id,
            period=None if run else normalize_period(period),
            run_id=run["id"] if run else None,
            locale=locale,
            article_limit=None,
        )
    except Exception:
        logger.warning("Loading the news map for project %s's summary PDF failed; leaving it out.", project_id, exc_info=True)
        return None


_MAX_MAP_IMAGES = 60
# A real picture is a few hundred KB of PNG at 1570x900 (lib/mapSnapshots.js:
# 785x450 CSS px at pixel ratio 2); the caps leave headroom without letting a
# tiny, highly compressed PNG declare a canvas that decodes to gigabytes.
_MAX_MAP_IMAGE_BASE64 = 6 * 1024 * 1024
_MAX_MAP_IMAGE_WIDTH = 2400
_MAX_MAP_IMAGE_HEIGHT = 1400
# A country ("YE", "other"), or one of its areas ("YE~geonames:71137").
_MAP_IMAGE_KEY = re.compile(r"^(?:[A-Z]{2}|other)(?:~[A-Za-z0-9:._-]{1,100})?$")


def _png_size(png: bytes) -> tuple[int, int] | None:
    """(width, height) from the PNG's IHDR chunk, without decoding the image;
    None when the first chunk isn't a well-formed IHDR."""
    if len(png) < 24 or png[8:12] != b"\x00\x00\x00\r" or png[12:16] != b"IHDR":
        return None
    return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")


def _map_images_from_payload(payload: dict | None) -> dict[str, bytes]:
    """The dashboard's own news map pictures (lib/mapSnapshots.js), one per
    country and, for a detailed export, per area of a country, keyed like
    pdf_renderer.map_regions(): {"YE": <PNG bytes>, "YE~geonames:71137": ...}.
    Anything malformed is dropped with a warning rather than failing the
    export - the PDF draws its own map for a country with no picture."""
    raw = (payload or {}).get("map_images")
    if not isinstance(raw, dict):
        return {}
    images = {}
    for key, value in list(raw.items())[:_MAX_MAP_IMAGES]:
        if not isinstance(key, str) or not _MAP_IMAGE_KEY.match(key) or not isinstance(value, str)                 or len(value) > _MAX_MAP_IMAGE_BASE64:
            logger.warning("Ignoring an invalid news map picture for %r in a summary export.", str(key)[:20])
            continue
        try:
            png = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            logger.warning("Ignoring a news map picture for %s that is not valid base64.", key)
            continue
        if not png.startswith(b"\x89PNG\r\n\x1a\n"):
            logger.warning("Ignoring a news map picture for %s that is not a PNG.", key)
            continue
        size = _png_size(png)
        if not size or not (0 < size[0] <= _MAX_MAP_IMAGE_WIDTH and 0 < size[1] <= _MAX_MAP_IMAGE_HEIGHT):
            logger.warning("Ignoring a news map picture for %s with dimensions %s outside the allowed size.", key, size)
            continue
        images[key] = png
    return images


def _summary_predictions(
    project: dict, run: dict | None, period: str, locale: str, prediction_version_id: int | None,
) -> dict:
    """The AI Predictions section for the PDF, never a fresh generation:
    exactly the saved version the page showed (`prediction_version_id`), or
    without one the scope's latest saved version (`source: "latest"`). With
    none saved the section says so - and whether one was still being
    generated; a failed load says so too rather than failing the export."""
    try:
        if prediction_version_id is not None:
            result = report_predictions.version_for_export(
                project, prediction_version_id, period=period, run=run, locale=locale,
            )
            return {"status": "included", "source": "shown", **result}
        result = report_predictions.latest_for_export(project, period=period, run=run, locale=locale)
    except Exception:
        logger.warning("Loading predictions version %s for project %s's summary PDF failed.",
                       prediction_version_id, project["id"], exc_info=True)
        return {"status": "unavailable"}
    if not result.get("version"):
        return {"status": "generating" if result.get("generating") else "absent"}
    return {"status": "included", "source": "latest", **result}


def _build_summary_pdf(
    project: dict, run: dict | None, period: str, locale: str, include_articles: bool, progress=None,
    map_images: dict[str, bytes] | None = None, detailed_maps: bool = False,
    prediction_version_id: int | None = None,
) -> tuple[bytes, str]:
    """(pdf_bytes, filename). Raises whatever rendering raises - the callers
    turn that into a 500 or a failed export job. `progress(stage, done,
    total)` is summary_export_jobs.py's stage reporter. `map_images` are the
    dashboard's map pictures (_map_images_from_payload); `detailed_maps`
    adds a closer map per area of each country. `prediction_version_id` is
    the AI Predictions version the page showed (_summary_predictions)."""
    def report(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    report_data = build_report_data(
        project, normalize_period(period), run=run, locale=locale,
        localize_source_articles=include_articles, progress=progress,
    )
    report("predictions")
    report_data["predictions"] = _summary_predictions(project, run, period, locale, prediction_version_id)
    report("comparison")
    comparison = build_variation_from_last_run(project, report_data, run=run, locale=locale)
    report("map")
    map_snapshot_data = _summary_map_data(project["id"], run, period, locale)

    from services.reports.pdf_renderer import render_summary_pdf
    report("rendering")
    pdf_bytes = render_summary_pdf(
        report_data, comparison, locale=locale, include_article_list=include_articles, map_data=map_snapshot_data,
        map_images=map_images, detailed_maps=detailed_maps,
    )

    project_id = project["id"]
    safe_project = re.sub(r"[^A-Za-z0-9_-]+", "-", project.get("name") or f"project-{project_id}").strip("-")
    safe_project = safe_project or f"project-{project_id}"
    scope_label = f"run-{run['id'][:8]}" if run else normalize_period(period)
    date_label = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return pdf_bytes, f"{safe_project}-summary-{scope_label}-{locale}-{date_label}.pdf"


def _pdf_attachment(pdf_bytes: bytes, filename: str) -> Response:
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/projects/{project_id}/reports/summary.pdf")
def export_report_summary_pdf(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    locale: str | None = None,
    include_articles: bool = True,
    detailed_maps: bool = False,
    prediction_version_id: int | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Reports page's "Export Summary" button: one PDF built from the exact
    same report-data snapshot (services/reports/report_data.py) the on-page
    report is derived from, plus an LLM-grounded "variation from last run"
    section. When `run_id` is selected, its frozen results are compared with
    the immediately preceding eligible analysis run regardless of elapsed time.
    `period`/`run_id`
    mirror /trend-summary and /idea-comparisons above so the same scope shown
    on screen is what gets exported. `locale` selects English or Arabic for
    the generated narrative, fixed PDF labels, and document direction; it is
    validated against the same output-locale allow-list as the on-screen
    report summaries. `include_articles` (on by default) appends the list of
    every in-scope article - id, title or summary, published date.
    `detailed_maps` (off by default) follows each country's news map with a
    closer map per area of nearby places, each over its own article table.
    `prediction_version_id` is the saved AI Predictions version shown on the
    page; the PDF renders that version (never a new generation), and says so
    when none is given.

    A rendering failure is a 500 (nothing partial to fall back to - the PDF
    itself is the whole response body), but an LLM failure inside either
    LLM-backed section is not: build_report_data's executive summary and
    build_variation_from_last_run's narrative both degrade to a disclosed
    "unavailable" state on their own (never raise), so a local model being
    down still yields a full export with just those two sections noting it.
    """
    project, run, resolved_locale = _resolve_summary_export_scope(project_id, user, run_id, locale)
    _check_export_prediction_version(project_id, run, period, prediction_version_id)
    try:
        pdf_bytes, filename = _build_summary_pdf(
            project, run, period, resolved_locale, include_articles, detailed_maps=detailed_maps,
            prediction_version_id=prediction_version_id,
        )
    except Exception:
        logger.exception("Failed to render report summary PDF for project %s", project_id)
        raise HTTPException(status_code=500, detail="Failed to generate the report PDF.")
    return _pdf_attachment(pdf_bytes, filename)


@app.post("/api/projects/{project_id}/reports/summary-exports", status_code=202)
def start_report_summary_export(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    locale: str | None = None,
    include_articles: bool = True,
    detailed_maps: bool = False,
    prediction_version_id: int | None = None,
    payload: dict | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Same export as summary.pdf above, run in the background so the Reports
    page can poll which step it is on (services/reports/summary_export_jobs.py)
    - an Arabic export of a large scope translates every listed article
    through the local model, which can take minutes with no other feedback.
    Validation errors are still immediate 4xx responses, not failed jobs.
    The optional JSON body's `map_images` are the news map pictures the
    dashboard drew with the /map page's own renderer (lib/mapSnapshots.js)."""
    project, run, resolved_locale = _resolve_summary_export_scope(project_id, user, run_id, locale)
    _check_export_prediction_version(project_id, run, period, prediction_version_id)
    map_images = _map_images_from_payload(payload)
    return summary_export_jobs.start_export(
        project_id=project_id,
        user_id=user.get("id"),
        work=lambda progress: _build_summary_pdf(
            project, run, period, resolved_locale, include_articles, progress=progress, map_images=map_images,
            detailed_maps=detailed_maps, prediction_version_id=prediction_version_id,
        ),
    )


def _get_summary_export_or_404(project_id: int, export_id: str, user: dict) -> dict:
    _ensure_project_visible(project_id, user)
    job = summary_export_jobs.get_export(export_id, project_id=project_id, user_id=user.get("id"))
    if not job:
        raise HTTPException(status_code=404, detail="Export not found or expired.")
    return job


@app.get("/api/projects/{project_id}/reports/summary-exports/{export_id}")
def get_report_summary_export(
    project_id: int, export_id: str, user: dict = Depends(require_permission("articles.view")),
):
    return summary_export_jobs.public_view(_get_summary_export_or_404(project_id, export_id, user))


@app.get("/api/projects/{project_id}/reports/summary-exports/{export_id}/file")
def download_report_summary_export(
    project_id: int, export_id: str, user: dict = Depends(require_permission("articles.view")),
):
    job = _get_summary_export_or_404(project_id, export_id, user)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Export is not finished yet.")
    return _pdf_attachment(job["pdf"], job["filename"])


def _prediction_scope(project_id: int, user: dict, run_id: str | None, locale: str | None, horizon_days):
    """(project, run, locale, horizon) with the same project-visibility, run
    ownership and locale checks as the summary export."""
    project, run, resolved_locale = _resolve_summary_export_scope(project_id, user, run_id, locale)
    try:
        horizon = report_predictions.normalize_horizon(horizon_days)
    except report_predictions.PredictionScopeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return project, run, resolved_locale, horizon


@app.get("/api/projects/{project_id}/reports/predictions")
def get_report_predictions(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    horizon_days: int = report_predictions.DEFAULT_HORIZON,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The report scope's latest saved AI Predictions version for this
    horizon (services/reports/predictions.py), whether it is still fresh, and
    any generation in flight. Read-only: it never starts a generation or a
    translation - a missing translation comes back as `translation.status:
    "missing"` with the English text."""
    project, run, resolved_locale, horizon = _prediction_scope(project_id, user, run_id, locale, horizon_days)
    return report_predictions.get_predictions_view(
        project, period=period, run=run, horizon_days=horizon, locale=resolved_locale,
    )


@app.post("/api/projects/{project_id}/reports/predictions", status_code=202)
def start_report_predictions(
    project_id: int,
    period: str = "30d",
    run_id: str | None = None,
    horizon_days: int = report_predictions.DEFAULT_HORIZON,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Generates (or regenerates) predictions for this scope and horizon in
    the background. A request while one is already running returns that
    generation with `deduplicated: true` instead of starting another. Poll
    .../predictions/generations/{id}; the previous successful version stays
    the one shown until a new one succeeds."""
    project, run, resolved_locale, horizon = _prediction_scope(project_id, user, run_id, locale, horizon_days)
    return report_predictions.start_generation(
        project, period=period, run=run, horizon_days=horizon, locale=resolved_locale, user_id=user.get("id"),
    )


@app.get("/api/projects/{project_id}/reports/predictions/generations/{generation_id}")
def get_report_prediction_generation(
    project_id: int, generation_id: int, user: dict = Depends(require_permission("articles.view")),
):
    _ensure_project_visible(project_id, user)
    generation = report_predictions.get_generation(project_id, generation_id)
    if not generation:
        raise HTTPException(status_code=404, detail="Prediction generation not found.")
    return generation


@app.post("/api/projects/{project_id}/reports/predictions/{version_id}/translations")
def translate_report_predictions(
    project_id: int, version_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Renders one saved version's text into `locale` and caches it - the
    same forecast in another language, never a new one. A translation that
    fails comes back as `translation.status: "fallback"` with the English."""
    _ensure_project_visible(project_id, user)
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    result = report_predictions.translate_version(project_id, version_id, resolved_locale)
    if not result:
        raise HTTPException(status_code=404, detail="Prediction version not found.")
    return result


def _newspaper_scope(project_id: int, user: dict, edition_date: str | None, locale: str | None,
                     period: str | None = None):
    """(project, period, locale) with the same project-visibility and locale
    checks as the other report routes; a bad date or period is a 400."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    try:
        edition_period = report_newspaper.parse_period(period, edition_date)
    except report_newspaper.NewspaperError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return project, edition_period, resolved_locale


@app.get("/api/projects/{project_id}/newspaper")
def get_project_newspaper(
    project_id: int,
    edition_date: str | None = Query(None, alias="date"),
    locale: str | None = None,
    period: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The Newspaper page (services/reports/newspaper.py): the latest saved
    edition for `period` = `day` (default; `date`, default yesterday in
    REPORT_TIMEZONE) or `week` (the Monday-Sunday week containing `date`,
    default the last complete one), whether it is still fresh, any generation
    in flight, a failure newer than it, and the project's focus nation.
    Read-only: it never starts a generation or a translation - a missing
    translation comes back as `translation.status: "missing"` with the
    English text."""
    project, edition_period, resolved_locale = _newspaper_scope(project_id, user, edition_date, locale, period)
    return report_newspaper.get_newspaper_view(project, period=edition_period, locale=resolved_locale)


@app.post("/api/projects/{project_id}/newspaper", status_code=202)
def start_project_newspaper(
    project_id: int,
    edition_date: str | None = Query(None, alias="date"),
    locale: str | None = None,
    period: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Writes (or rewrites) the day's or week's (`period`) edition in the
    background. A request while one is already running returns that
    generation with `deduplicated: true`. Poll .../newspaper/generations/{id};
    the previous edition stays the one shown until a new one succeeds."""
    project, edition_period, resolved_locale = _newspaper_scope(project_id, user, edition_date, locale, period)
    return report_newspaper.start_generation(project, period=edition_period, locale=resolved_locale,
                                             user_id=user.get("id"))


@app.get("/api/projects/{project_id}/newspaper/generations/{generation_id}")
def get_project_newspaper_generation(
    project_id: int, generation_id: int, user: dict = Depends(require_permission("articles.view")),
):
    _ensure_project_visible(project_id, user)
    generation = report_newspaper.get_generation(project_id, generation_id)
    if not generation:
        raise HTTPException(status_code=404, detail="Newspaper generation not found.")
    return generation


@app.get("/api/projects/{project_id}/newspaper/editions")
def list_project_newspaper_editions(project_id: int, period: str | None = None,
                                    user: dict = Depends(require_permission("articles.view"))):
    """The days (`period=day`) or weeks (`period=week`) that have a saved
    edition, newest first; every kind when unset."""
    _ensure_project_visible(project_id, user)
    if period not in (None, "", *report_newspaper.PERIOD_KINDS):
        raise HTTPException(status_code=400, detail="period must be 'day' or 'week'.")
    return {"editions": report_newspaper.list_editions(project_id, period=period or None)}


@app.get("/api/projects/{project_id}/sentiment-point-of-view")
def get_project_sentiment_pov(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """The project's sentiment point of view (services/projects/sentiment_pov.py):
    {name_en, name_ar, country, aliases, description, configured, key, updated_at}."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"point_of_view": sentiment_pov.get_pov(project_id)}


@app.put("/api/projects/{project_id}/sentiment-point-of-view")
def update_project_sentiment_pov(
    project_id: int, payload: dict = Body(...), user: dict = Depends(require_permission("projects.update")),
):
    """Sets the point of view: {point_of_view: {name_en, name_ar, country (ISO
    alpha-2, optional), aliases: [..], description}}. Both names empty clears
    it. Applies to articles analyzed from now on; a renamed or replaced point
    of view leaves earlier readings "not assessed from this view"."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        pov = sentiment_pov.save_pov(project_id, (payload or {}).get("point_of_view") or {}, user)
    except sentiment_pov.SentimentPovError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"point_of_view": pov}


@app.delete("/api/projects/{project_id}/sentiment-point-of-view")
def delete_project_sentiment_pov(project_id: int, user: dict = Depends(require_permission("projects.update"))):
    """Clears the point of view. Stored readings stay on the articles but no
    longer count anywhere; the general sentiment is untouched."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"point_of_view": sentiment_pov.clear_pov(project_id)}


@app.get("/api/projects/{project_id}/newspaper/settings")
def get_project_newspaper_settings(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """The focus nation of the newspaper's first section."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"nation": report_newspaper.get_nation(project_id)}


@app.put("/api/projects/{project_id}/newspaper/settings")
def update_project_newspaper_settings(
    project_id: int, payload: dict = Body(...), user: dict = Depends(require_permission("projects.update")),
):
    """Sets the focus nation: {nation: {name_en, name_ar, country (ISO
    alpha-2, optional), aliases: [..]}}. An empty name clears it. Saved
    editions keep the nation they were written for and show as stale."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        nation = report_newspaper.save_nation(project_id, (payload or {}).get("nation") or {}, user)
    except report_newspaper.NewspaperError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"nation": nation}


def _newspaper_translation(project_id: int, edition_id: int, locale: str | None, user: dict, *, start: bool):
    _ensure_project_visible(project_id, user)
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    result = report_newspaper.translate_edition(project_id, edition_id, resolved_locale, start=start)
    if not result:
        raise HTTPException(status_code=404, detail="Newspaper edition not found.")
    return result


@app.post("/api/projects/{project_id}/newspaper/{edition_id}/translations")
def translate_project_newspaper(
    project_id: int, edition_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Renders one saved edition's text into `locale` - the same edition in
    another language, never a new one - as a background job (it can take the
    local model minutes). Returns the cached output (`translation.status:
    "translated"`) or `"running"` with `output: null`; poll the GET. A job
    already running is joined, a failed one retried."""
    return _newspaper_translation(project_id, edition_id, locale, user, start=True)


@app.get("/api/projects/{project_id}/newspaper/{edition_id}/translations")
def get_project_newspaper_translation(
    project_id: int, edition_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The translation's state without starting one: `translated` (with the
    output), `running`, `failed` or `missing`."""
    return _newspaper_translation(project_id, edition_id, locale, user, start=False)


@app.post("/api/projects/{project_id}/newspaper/exports", status_code=202)
def start_project_newspaper_export(
    project_id: int, edition_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The Newspaper page's "Export PDF" for the edition it shows, as a
    background job (summary_export_jobs.py; stages translating, rendering).
    Translating an edition with no cached translation yet can hold the model
    for a while. Poll GET .../newspaper/exports/{id}; download .../file."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    if not report_newspaper.edition_exists(project_id, edition_id):
        raise HTTPException(status_code=404, detail="Newspaper edition not found.")
    return summary_export_jobs.start_export(
        project_id=project_id,
        user_id=user.get("id"),
        work=lambda progress: page_exports.build_newspaper_pdf(project, resolved_locale, edition_id=edition_id,
                                                               progress=progress),
        dedupe_key=f"newspaper:{int(edition_id)}:{resolved_locale}",
    )


@app.get("/api/projects/{project_id}/newspaper/exports/{export_id}")
def get_project_newspaper_export(project_id: int, export_id: str,
                                 user: dict = Depends(require_permission("articles.view"))):
    return summary_export_jobs.public_view(_get_summary_export_or_404(project_id, export_id, user))


@app.get("/api/projects/{project_id}/newspaper/exports/{export_id}/file")
def download_project_newspaper_export(project_id: int, export_id: str,
                                      user: dict = Depends(require_permission("articles.view"))):
    job = _get_summary_export_or_404(project_id, export_id, user)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Export is not finished yet.")
    return _pdf_attachment(job["pdf"], job["filename"])


def _resolved_locale(locale: str | None) -> str:
    try:
        return normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})


def _sunday_report_scope(project_id: int, user: dict, week: str | None, locale: str | None):
    """(project, week, locale) with the report routes' visibility and locale
    checks; a bad week is a 400."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    resolved_locale = _resolved_locale(locale)
    try:
        report_week = report_sunday.parse_week(week)
    except report_sunday.SundayReportError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return project, report_week, resolved_locale


@app.get("/api/projects/{project_id}/sunday-report")
def get_project_sunday_report(
    project_id: int,
    week: str | None = None,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The Sunday Report page (services/reports/sunday_report.py): the latest
    saved report for the Monday-Sunday week containing `week` (any day;
    default the last complete week in REPORT_TIMEZONE), its freshness, the
    week's daily newspaper editions as they stand, any generation in flight
    and a failure newer than the report. Read-only."""
    project, report_week, resolved_locale = _sunday_report_scope(project_id, user, week, locale)
    return report_sunday.get_view(project, week=report_week, locale=resolved_locale)


@app.post("/api/projects/{project_id}/sunday-report", status_code=202)
def start_project_sunday_report(
    project_id: int,
    week: str | None = None,
    locale: str | None = None,
    fill_missing: bool = True,
    user: dict = Depends(require_permission("articles.view")),
):
    """Writes (or rewrites) the week's report in the background - first
    writing every ended day's missing daily edition unless
    `fill_missing=false`. A request while one is running returns that
    generation with `deduplicated: true`. Poll .../sunday-report/generations/{id}."""
    project, report_week, resolved_locale = _sunday_report_scope(project_id, user, week, locale)
    return report_sunday.start_generation(project, week=report_week, locale=resolved_locale,
                                          user_id=user.get("id"), fill_missing=fill_missing)


@app.get("/api/projects/{project_id}/sunday-report/generations/{generation_id}")
def get_project_sunday_report_generation(
    project_id: int, generation_id: int, user: dict = Depends(require_permission("articles.view")),
):
    _ensure_project_visible(project_id, user)
    generation = report_sunday.get_generation(project_id, generation_id)
    if not generation:
        raise HTTPException(status_code=404, detail="Sunday Report generation not found.")
    return generation


@app.get("/api/projects/{project_id}/sunday-report/reports")
def list_project_sunday_reports(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """The weeks with a saved Sunday Report, newest first."""
    _ensure_project_visible(project_id, user)
    return {"reports": report_sunday.list_reports(project_id)}


def _sunday_report_translation(project_id: int, report_id: int, locale: str | None, user: dict, *, start: bool):
    _ensure_project_visible(project_id, user)
    result = report_sunday.translate_report(project_id, report_id, _resolved_locale(locale), start=start)
    if not result:
        raise HTTPException(status_code=404, detail="Sunday Report not found.")
    return result


@app.post("/api/projects/{project_id}/sunday-report/{report_id}/translations")
def translate_project_sunday_report(
    project_id: int, report_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Renders one saved report's text into `locale` as a background job;
    returns the cached output (`translated`) or `running`. Poll the GET."""
    return _sunday_report_translation(project_id, report_id, locale, user, start=True)


@app.get("/api/projects/{project_id}/sunday-report/{report_id}/translations")
def get_project_sunday_report_translation(
    project_id: int, report_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    return _sunday_report_translation(project_id, report_id, locale, user, start=False)


@app.post("/api/projects/{project_id}/sunday-report/exports", status_code=202)
def start_project_sunday_report_export(
    project_id: int, report_id: int, locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """The Sunday Report page's "Export PDF" for the report it shows, as a
    background job (summary_export_jobs.py; stages translating, rendering).
    Poll GET .../sunday-report/exports/{id}; download .../file."""
    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    resolved_locale = _resolved_locale(locale)
    if not report_sunday.report_exists(project_id, report_id):
        raise HTTPException(status_code=404, detail="Sunday Report not found.")
    return summary_export_jobs.start_export(
        project_id=project_id,
        user_id=user.get("id"),
        work=lambda progress: page_exports.build_sunday_report_pdf(project, resolved_locale, report_id=report_id,
                                                                   progress=progress),
        dedupe_key=f"sunday_report:{int(report_id)}:{resolved_locale}",
    )


@app.get("/api/projects/{project_id}/sunday-report/exports/{export_id}")
def get_project_sunday_report_export(project_id: int, export_id: str,
                                     user: dict = Depends(require_permission("articles.view"))):
    return summary_export_jobs.public_view(_get_summary_export_or_404(project_id, export_id, user))


@app.get("/api/projects/{project_id}/sunday-report/exports/{export_id}/file")
def download_project_sunday_report_export(project_id: int, export_id: str,
                                          user: dict = Depends(require_permission("articles.view"))):
    job = _get_summary_export_or_404(project_id, export_id, user)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Export is not finished yet.")
    return _pdf_attachment(job["pdf"], job["filename"])


@app.get("/api/articles/export")
def export_articles_jsonl(
    search: str | None = None,
    sentiment: str | None = None,
    status: str | None = None,
    certainty: str | None = None,
    incident: str | None = None,
    category: str | None = None,
    project_id: int | None = None,
    source_url: str | None = None,
    source_host: str | None = None,
    sort: str = "published.desc",
    added_from: str | None = None,
    added_to: str | None = None,
    period: str | None = None,
    run_id: str | None = None,
    platform: str | None = None,
    language: str | None = None,
    region: str | None = None,
    gender: str | None = None,
    age_range: str | None = None,
    segment: str | None = None,
    trust: str | None = None,
    emotion: str | None = None,
    date: str | None = None,
    event_date: str | None = None,
    place: str | None = None,
    place_roles: str | None = None,
    event_type: str | None = None,
    alignment: str | None = None,
    wording: str | None = None,
    wording_term: str | None = None,
    place_scope: str | None = None,
    place_precision: str | None = None,
    actor: str | None = None,
    theme: str | None = None,
    has: str | None = None,
    sentiment_view: str | None = None,
    search_in: str | None = None,
    origin: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    # Same evidence scope the listing applies, so exporting from an evidence
    # link exports what the page shows. The export keeps each article's own
    # stored analysis (no run-snapshot overlay): it is an article backup that
    # must re-import losslessly, not a report of what one run concluded.
    project_id, match = _resolve_article_evidence(user, project_id, period, run_id, {
        "sentiment": sentiment, "category": category, "platform": platform, "language": language, "region": region,
        "gender": gender, "age_range": age_range, "segment": segment, "trust": trust,
        "emotion": emotion, "date": date, "event_date": event_date, "place": place, "place_roles": place_roles,
        "event_type": event_type, "alignment": alignment, "wording": wording, "wording_term": wording_term,
        "place_scope": place_scope, "place_precision": place_precision,
        "actor": actor, "theme": theme, "has": has, "sentiment_view": sentiment_view,
    })

    article_ids = _with_certainty_filter(project_id, match.article_ids if match else None, certainty)
    article_ids = _with_incident_filter(project_id, article_ids, incident)
    article_ids = _scope_articles(user, project_id, article_ids, origin)

    def line_stream():
        # export_articles() is a generator, so rows are read a page at a time
        # as the response is written - no project's worth of articles (each
        # carrying its full text and embedding) is ever held in memory at once.
        rows = export_articles(
            search=search,
            sentiment=None if match else sentiment,
            status=status,
            category=None if match else category,
            project_id=project_id,
            source_url=source_url,
            source_host=source_host,
            sort=sort,
            added_from=added_from,
            added_to=added_to,
            article_ids=article_ids,
            search_in=search_in,
        )
        # Portable collection provenance (first-seen kind/time, collection run
        # id and source URL - never a numeric database id) is attached a page
        # at a time; see services/collection/portable.py.
        for chunk in portable.chunked(rows, 200):
            origins = portable.collection_origins([row.get("id") for row in chunk])
            for row in chunk:
                origin = origins.get(row.get("id"))
                if origin:
                    row = {**row, "collection_origin": origin}
                yield json.dumps(row, ensure_ascii=False, default=str) + "\n"

    filename = "articles-export.jsonl"
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Content-Type": "application/x-ndjson; charset=utf-8",
    }
    return StreamingResponse(line_stream(), headers=headers, media_type="application/x-ndjson")


# --- Analysis pipeline: on-demand (re)analysis, status, ideas -------------

MAX_BATCH_ANALYZE_IDS = 50


@app.post("/api/articles/{article_id}/analyze")
def analyze_article_endpoint(
    article_id: int,
    background_tasks: BackgroundTasks,
    payload: dict | None = None,
    user: dict = Depends(require_permission("pipeline.run")),
):
    """Run the analysis pipeline for one already-scraped article. Skips
    articles that already completed successfully unless force=true is
    passed - use POST .../reprocess to always force a fresh run regardless
    of current status."""
    _ensure_article_visible(article_id, user)
    force = bool((payload or {}).get("force"))
    article = load_article_for_reanalysis(article_id)
    if not article:
        raise HTTPException(status_code=404, detail="Article not found.")

    current = get_article_analysis(article_id)
    if current and current.get("analysis_status") == "success" and not force:
        return {"article_id": article_id, "status": "skipped", "reason": "already_analyzed", "analysis": current}

    mark_processing(article_id)
    background_tasks.add_task(reanalyze_article, article_id)
    return {"article_id": article_id, "status": "processing"}


@app.post("/api/articles/analyze")
def analyze_articles_endpoint(
    background_tasks: BackgroundTasks,
    payload: dict,
    user: dict = Depends(require_permission("pipeline.run")),
):
    """Batch version of the single-article analyze endpoint - queues
    analysis for up to MAX_BATCH_ANALYZE_IDS articles at once and returns
    immediately; poll GET /api/analysis/status or each article's
    GET .../analysis for progress."""
    payload = payload or {}
    raw_ids = payload.get("article_ids") or []
    force = bool(payload.get("force"))
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=400, detail="article_ids must be a non-empty list.")
    if len(raw_ids) > MAX_BATCH_ANALYZE_IDS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_BATCH_ANALYZE_IDS} article_ids per request.")
    try:
        article_ids = [int(i) for i in raw_ids]
    except Exception:
        raise HTTPException(status_code=400, detail="article_ids must be integers.")

    queued, skipped, not_found = [], [], []
    allowed = set(_filter_visible_article_ids(user, article_ids))
    for article_id in article_ids:
        if article_id not in allowed or not load_article_for_reanalysis(article_id):
            not_found.append(article_id)
            continue
        current = get_article_analysis(article_id)
        if current and current.get("analysis_status") == "success" and not force:
            skipped.append(article_id)
            continue
        mark_processing(article_id)
        queued.append(article_id)

    if queued:
        background_tasks.add_task(reanalyze_articles, queued)

    return {"queued": queued, "skipped": skipped, "not_found": not_found}


@app.post("/api/articles/{article_id}/reprocess")
def reprocess_article_endpoint(
    article_id: int,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("pipeline.run")),
):
    """Always forces a fresh analysis run, regardless of current
    analysis_status - distinct from POST .../analyze, which skips articles
    that already succeeded."""
    _ensure_article_visible(article_id, user)
    if not load_article_for_reanalysis(article_id):
        raise HTTPException(status_code=404, detail="Article not found.")

    reprocess_requested_at = mark_reprocess_requested(article_id)
    background_tasks.add_task(reanalyze_article, article_id)
    return {"article_id": article_id, "status": "processing", "reprocess_requested_at": reprocess_requested_at}


@app.get("/api/articles/{article_id}/analysis")
def get_article_analysis_endpoint(
    article_id: int,
    locale: str | None = None,
    user: dict = Depends(require_permission("articles.view")),
):
    """Full analysis detail for one article: sentiment/tone/category with
    their confidence scores, per-stage model identifiers, and
    analysis_status/analysis_error so a failed or low-confidence result is
    never mistaken for a confident real one.

    `locale`, when given, renders the LLM-generated output fields (summary,
    feedback lists, people opinions, frequent ideas) into that locale -
    validated against config.SUPPORTED_LOCALES, same as /trend-summary.
    sentiment/tone/category stay their canonical enum labels regardless (the
    dashboard's own i18n translates those for display); only the free-text
    extraction output is rendered. See services/articles/translation.py."""
    _ensure_article_visible(article_id, user)
    analysis = get_article_analysis(article_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="Article not found.")
    visible_projects = _visible_project_ids_or_none(user)
    if visible_projects is not None and isinstance(analysis.get("projects"), list):
        # The article's other projects are named only where the caller may see them.
        allowed = {int(p) for p in visible_projects}
        analysis = {**analysis, "projects": [
            p for p in analysis["projects"] if isinstance(p, dict) and int(p.get("id") or 0) in allowed]}
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    if resolved_locale != config.DEFAULT_LOCALE:
        analysis = localize_article_analysis(analysis, article_id=article_id, locale=resolved_locale)
        if isinstance(analysis.get("projects"), list):
            analysis = {**analysis, "projects": localize_project_names(analysis["projects"], locale=resolved_locale)}
    return {"analysis": analysis}


@app.get("/api/analysis/status")
def get_analysis_status_endpoint(
    project_id: int | None = None,
    user: dict = Depends(require_permission("pipeline.view")),
):
    """Aggregate analysis_status counts (pending/processing/success/failed/
    partial), optionally scoped to a project."""
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    counts = get_analysis_status_counts(project_id=project_id, project_ids=_visible_project_ids_or_none(user))
    return {"project_id": project_id, "counts": counts, "total": sum(counts.values())}


@app.get("/api/articles/analysis-errors")
def get_analysis_errors_endpoint(
    project_id: int | None = None,
    limit: int = 24,
    offset: int = 0,
    user: dict = Depends(require_permission("articles.view")),
):
    """Paginated list of articles whose most recent analysis run failed,
    with the stored error - the detail view behind the aggregate counts in
    GET /api/analysis/status."""
    if project_id is not None:
        _ensure_project_visible(project_id, user)
    return list_analysis_errors(project_id=project_id, limit=limit, offset=offset,
                                project_ids=_visible_project_ids_or_none(user))


@app.get("/api/projects/{project_id}/idea-clusters")
def get_project_idea_clusters(
    project_id: int,
    limit: int = 50,
    offset: int = 0,
    user: dict = Depends(require_permission("articles.view")),
):
    """Cross-article frequent-idea clusters for a project - the persisted,
    cross-run counterpart to the per-run rollup in insights.frequent_ideas."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return list_idea_clusters_for_project(project_id, limit=limit, offset=offset)


@app.get("/api/projects/{project_id}/sources")
def get_project_sources(
    project_id: int,
    limit: int = 20,
    offset: int = 0,
    user: dict = Depends(require_permission("articles.view")),
):
    """Every distinct source this project's articles came from - a real
    outlet (grouped by hostname) for an article whose own `url` isn't the
    document:// scheme project_document_articles.py writes for an LLM split,
    a document otherwise. The Sources tab. `limit`/`offset` page the source
    groups themselves (see list_project_sources()), not the articles."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    return list_project_sources(project_id, limit=limit, offset=offset)


def _recompute_certainty_quietly(project_id: int) -> None:
    try:
        article_certainty.compute_project_certainty(project_id)
    except Exception:
        logger.warning("Certainty recompute after a trust change failed: project=%s", project_id, exc_info=True)


@app.post("/api/projects/{project_id}/sources/trust")
def set_project_source_trust(
    project_id: int, payload: dict, background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("projects.update")),
):
    """Operator override for one Sources-tab group's trust tier (see
    services/articles/source_trust.py) - there is no separate trust-
    management page, this is the Sources tab's own control. `source_trust`
    is a global table, so this validates the key against this project's own
    current source groups first: a user who can only see `project_id` must
    not blind-write a tier for another project's document, or invent a
    "real:" host they have never actually seen in their own data."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    key = str(payload.get("key") or "").strip()
    known = list_project_source_keys(project_id)
    if key not in known:
        raise HTTPException(status_code=404, detail="Source not found in this project.")
    # The type is derived from `known` (this project's own current groups),
    # never trusted from the payload - a caller must not pair a "document:"
    # key with type="real" (or vice versa) and land a row source_trust's own
    # type/key-prefix pairing never actually holds for.
    source_type = known[key]["type"]
    try:
        row = set_source_trust_tier(
            key, source_type, str(payload.get("tier") or ""), str(payload.get("reason") or ""), user,
            project_id=project_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # Tiers feed every article's certainty label; refresh this project's
    # (others pick the change up at their next analysis run).
    background_tasks.add_task(_recompute_certainty_quietly, project_id)
    # Same shape GET .../sources already attaches as each group's `trust` -
    # one shape for the dashboard to handle either way.
    return {
        "tier": row.get("tier"),
        "reason": row.get("reason"),
        "set_by": row.get("set_by_name"),
        "updated_at": row.get("updated_at"),
        "is_default": False,
    }


@app.post("/api/projects/{project_id}/sources/profile")
def set_project_source_profile(
    project_id: int, payload: dict, user: dict = Depends(require_permission("projects.update")),
):
    """Owner type, home country and alignment for one Sources-tab group
    (services/articles/source_profile.py). Validated against this project's
    own source groups exactly like .../sources/trust, and the type comes
    from those groups, never from the payload. Display-only: nothing is
    recomputed, unlike a trust change (which feeds certainty)."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    key = str(payload.get("key") or "").strip()
    known = list_project_source_keys(project_id)
    if key not in known:
        raise HTTPException(status_code=404, detail="Source not found in this project.")
    try:
        return set_source_profile(
            key, known[key]["type"],
            owner_type=str(payload.get("owner_type") or "unknown"),
            home_country=payload.get("home_country"),
            alignment=payload.get("alignment"),
            reason=str(payload.get("reason") or ""),
            user=user, project_id=project_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/projects/{project_id}/actors")
def get_project_actors(project_id: int, user: dict = Depends(require_permission("articles.view"))):
    """The project's actors after resolution against the actor registry -
    "Hezbollah"/"Hizbullah"/"حزب الله" as one - with article counts and the
    spellings each was found under. See services/actors/project_actors.py."""
    _ensure_project_exists(project_id, user)
    return project_actors.list_project_actors(project_id)


def _project_actor_variant(project_id: int, name: str) -> str:
    """`name` if this project's articles actually name an actor that way -
    overrides are global, so a user who sees one project must not write
    them for names they have never seen."""
    name = str(name or "").strip()
    for actor in project_actors.project_actor_keys(project_id).values():
        for variant in actor["variants"]:
            if name in variant["spellings"]:
                return name
    raise HTTPException(status_code=404, detail="That actor name doesn't appear in this project.")


@app.post("/api/projects/{project_id}/actors/merge")
def merge_project_actor(project_id: int, payload: dict, user: dict = Depends(require_permission("projects.update"))):
    """Count `source_key` as `target_key` from now on (every spelling of
    it). The target may be one of this project's actors or any registry
    actor."""
    _ensure_project_exists(project_id, user)
    known = project_actors.project_actor_keys(project_id)
    source_key = str(payload.get("source_key") or "").strip()
    target_key = str(payload.get("target_key") or "").strip()
    if source_key not in known:
        raise HTTPException(status_code=404, detail="Actor not found in this project.")
    if not project_actors.is_valid_target(target_key, known):
        raise HTTPException(status_code=404, detail="Merge target not found.")
    try:
        return project_actors.merge_actor(
            source_key, target_key, target_label=(known.get(target_key) or {}).get("label"),
            user=user, project_id=project_id, note=str(payload.get("note") or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/projects/{project_id}/actors/unmerge")
def unmerge_project_actor(project_id: int, payload: dict, user: dict = Depends(require_permission("projects.update"))):
    """Undo a merge shown on this project's Actors page (`merged_from`)."""
    _ensure_project_exists(project_id, user)
    source_key = str(payload.get("source_key") or "").strip()
    merged = {source["actor_key"] for actor in project_actors.project_actor_keys(project_id).values()
              for source in actor["merged_from"]}
    if source_key not in merged:
        raise HTTPException(status_code=404, detail="No such merge in this project.")
    try:
        return project_actors.unmerge_actor(source_key)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/projects/{project_id}/actors/split")
def split_project_actor(project_id: int, payload: dict, user: dict = Depends(require_permission("projects.update"))):
    """Make one spelling (`name`) an actor of its own."""
    _ensure_project_exists(project_id, user)
    name = _project_actor_variant(project_id, payload.get("name"))
    try:
        return project_actors.split_variant(
            name, user=user, project_id=project_id, note=str(payload.get("note") or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/projects/{project_id}/actors/restore")
def restore_project_actor(project_id: int, payload: dict, user: dict = Depends(require_permission("projects.update"))):
    """Drop a spelling's split/pin - back to what the registry says."""
    _ensure_project_exists(project_id, user)
    name = _project_actor_variant(project_id, payload.get("name"))
    try:
        return project_actors.restore_variant(name)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/projects/{project_id}/places")
def search_project_places(project_id: int, q: str = "", user: dict = Depends(require_permission("articles.view"))):
    """Gazetteer places matching `q` for the Articles page's place filter
    (empty without an imported gazetteer)."""
    _ensure_project_visible(project_id, user)
    return {"places": place_search.search_places(q)}


@app.get("/api/projects/{project_id}/idea-clusters/{cluster_id}/articles")
def get_idea_cluster_articles(
    project_id: int,
    cluster_id: int,
    limit: int = 10,
    offset: int = 0,
    user: dict = Depends(require_permission("articles.view")),
):
    """Representative source articles for one idea cluster."""
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")
    page = list_articles_for_idea_cluster(cluster_id, project_id, limit=limit, offset=offset)
    if page is None:
        raise HTTPException(status_code=404, detail="Idea cluster not found.")
    return page


@app.post("/api/projects/{project_id}/users")
def replace_project_users(project_id: int, payload: dict, user: dict = Depends(require_permission("projects.link_users"))):
    _ensure_project_visible(project_id, user)
    user_ids = payload.get("user_ids") if isinstance(payload, dict) else []
    assigned = set_project_users(project_id, user_ids or [])
    return {"project_id": project_id, "user_ids": assigned}


def _ensure_project_exists(project_id: int, user: dict) -> None:
    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")


@app.post("/api/projects/{project_id}/locations/backfill", status_code=202)
def start_location_backfill(project_id: int, user: dict = Depends(require_permission("pipeline.run"))):
    """Run only the location stage over the project's analyzed articles that
    don't have locations yet. See services/geo/location_backfill.py.

    Refused while an analysis run is active for the project: that run
    already locates each article it analyzes, and both at once would
    double the load on the one local model server for no gain."""
    _ensure_project_exists(project_id, user)
    active_run = get_active_run_for_project(project_id)
    if active_run:
        raise HTTPException(status_code=409, detail="An analysis run is active for this project; it locates articles as it goes.")
    try:
        return location_backfill.start_backfill(project_id, user_id=user.get("id"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/projects/{project_id}/locations/backfill/{job_id}")
def get_location_backfill(project_id: int, job_id: str, user: dict = Depends(require_permission("pipeline.view"))):
    _ensure_project_visible(project_id, user)
    job = location_backfill.get_job(job_id, project_id=project_id)
    if not job:
        raise HTTPException(status_code=404, detail="Backfill not found or expired.")
    return job


@app.post("/api/projects/{project_id}/locations/backfill/{job_id}/cancel")
def cancel_location_backfill(project_id: int, job_id: str, user: dict = Depends(require_permission("pipeline.stop"))):
    _ensure_project_visible(project_id, user)
    if not location_backfill.cancel_job(job_id, project_id=project_id):
        raise HTTPException(status_code=404, detail="Backfill not found or expired.")
    return {"job_id": job_id, "cancel_requested": True}


@app.post("/api/projects/{project_id}/locations/reresolve")
def reresolve_project_locations(project_id: int, background_tasks: BackgroundTasks,
                                user: dict = Depends(require_permission("pipeline.run"))):
    """Re-match the project's stored location mentions against the current
    gazetteer and overrides. No model call - this is the free pass to run
    after importing a gazetteer or correcting a place."""
    _ensure_project_exists(project_id, user)
    if not article_locations.is_ready():
        raise HTTPException(status_code=400, detail="No gazetteer has been imported yet.")
    result = article_locations.reresolve(project_id=project_id)
    # Incidents group by event site; regroup against the new places.
    background_tasks.add_task(_recompute_incidents_quietly, project_id)
    return result


@app.get("/api/projects/{project_id}/locations/nearby")
def get_nearby_places(project_id: int, lat: float, lon: float, mention: str | None = None,
                      locale: str | None = None, user: dict = Depends(require_permission("articles.view"))):
    """The gazetteer places nearest a point clicked on the news map - the
    "Pick location" chooser for an unplaced mention. Places named like
    `mention` come first. See services/geo/place_corrections.py."""
    _ensure_project_exists(project_id, user)
    try:
        resolved_locale = normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})
    try:
        return {"places": place_corrections.nearby_places(lat, lon, mention=mention, locale=resolved_locale)}
    except place_corrections.CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/projects/{project_id}/locations/overrides")
def set_place_override(project_id: int, payload: dict, background_tasks: BackgroundTasks,
                       user: dict = Depends(require_permission("projects.update"))):
    """Correct an unplaced mention from the news map: `place_key` places it
    there, `place_key: null` marks it "not a place". Body: `mention`,
    `parent_hint`, `country_hint` (as the map's `unplaced` entry gave
    them), `place_key`, or `custom_place` ({name, lat, lon, level}) to place
    it exactly where the operator clicked when the gazetteer has nothing
    there. Overrides are global, so every article naming it is re-resolved
    at once, and the incidents of every project they belong to regroup in
    the background."""
    _ensure_project_exists(project_id, user)
    try:
        result = place_corrections.set_override(
            project_id,
            mention=payload.get("mention"),
            parent_hint=payload.get("parent_hint"),
            country_hint=payload.get("country_hint"),
            place_key=payload.get("place_key"),
            custom_place=payload.get("custom_place"),
            user_id=user.get("id"),
        )
    except place_corrections.CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for affected in result["reresolved"].get("project_ids") or []:
        background_tasks.add_task(_recompute_incidents_quietly, affected)
    return result


@app.delete("/api/projects/{project_id}/locations/overrides/{override_id}")
def undo_place_override(project_id: int, override_id: int, version: str, background_tasks: BackgroundTasks,
                        user: dict = Depends(require_permission("projects.update"))):
    """Undo a correction made from the news map: remove the override and
    re-resolve what it placed. `version` is the one the correction's own
    answer gave; only an override this project's articles name, still
    holding that decision, is removed (404 / 409 otherwise)."""
    _ensure_project_exists(project_id, user)
    try:
        result = place_corrections.undo_override(override_id, project_id, version)
    except place_corrections.CorrectionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Correction not found.")
    for affected in result["reresolved"].get("project_ids") or []:
        background_tasks.add_task(_recompute_incidents_quietly, affected)
    return result


def _recompute_incidents_quietly(project_id: int) -> None:
    try:
        project_incidents.compute_project_incidents(project_id)
    except Exception:
        logger.exception("Incident recompute for project %s failed", project_id)


@app.post("/api/analysis-runs")
def trigger_analysis_run(
    background_tasks: BackgroundTasks,
    payload: dict | None = None,
    user: dict = Depends(require_permission("pipeline.run")),
):
    """Start an analysis run for a project.

    `scope` is "pending" (default - only articles whose analysis hasn't
    succeeded yet) or "all" (re-analyze everything the project holds, e.g.
    after switching to a different local model).

    One run at a time per project: a second concurrent run would have both
    workers analyzing the same articles and writing over each other.
    """
    payload = payload or {}
    project_id = payload.get("project_id")
    try:
        project_id = int(project_id) if project_id is not None else None
    except Exception:
        logger.debug("trigger_analysis_run(): ignored error, using fallback", exc_info=True)
        project_id = None
    if project_id is None:
        projects = list_projects()
        if len(projects) == 1:
            project_id = projects[0].get("id")
        elif not projects:
            raise HTTPException(status_code=400, detail="Create a project before running an analysis.")
        else:
            raise HTTPException(status_code=400, detail="Select a project before running an analysis.")

    _ensure_project_visible(project_id, user)
    if not get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found.")

    scope = str(payload.get("scope") or "pending").strip().lower()
    if scope not in {"pending", "all"}:
        raise HTTPException(status_code=400, detail="scope must be 'pending' or 'all'.")

    active_run = get_active_run_for_project(project_id)
    if active_run:
        return {
            "message": "An analysis run is already active for this project.",
            "run_id": active_run["id"],
            "project_id": project_id,
        }

    run = create_pipeline_run(status="queued", stage="queued", message=encode(message("run_queued")), project_id=project_id)
    run_id = run["id"] if run else uuid.uuid4().hex
    background_tasks.add_task(run_analysis_pipeline, run_id, project_id, scope)
    return {
        "message": "Analysis run started.",
        "run_id": run_id,
        "project_id": project_id,
        "scope": scope,
    }


def _actor_name(user: dict):
    return user.get("username") or user.get("email") or user.get("id")


@app.delete("/api/articles")
def delete_articles(confirm: str = "", user: dict = Depends(require_permission("articles.delete"))):
    """Delete every project's articles. Admin-only, and only with the exact
    confirmation phrase - the dashboard no longer offers this at all (it
    removes one project's articles instead, see remove_project_articles_route
    below); this stays for an administrator doing a deliberate full reset."""
    from services.articles.store import ArticleRemovalConflict, DELETE_ALL_ARTICLES_CONFIRMATION, delete_all_articles

    if not permissions_store.user_is_full_access(user):
        raise HTTPException(status_code=403, detail="Only administrators can delete every project's articles.")
    if confirm != DELETE_ALL_ARTICLES_CONFIRMATION:
        raise HTTPException(
            status_code=400,
            detail=f'Pass ?confirm={DELETE_ALL_ARTICLES_CONFIRMATION.replace(" ", "%20")} to confirm this irreversible action.',
        )

    try:
        deleted = delete_all_articles(actor=_actor_name(user))
    except ArticleRemovalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if deleted is None:
        raise HTTPException(status_code=503, detail="Unable to delete articles. Check database connection settings.")
    return {"ok": True, "deleted": deleted}


def _active_run_summary(run):
    if not run:
        return None
    return {
        "id": run.get("id"),
        "status": run.get("status"),
        "articles_selected": run.get("articles_selected"),
        "articles_analyzed": run.get("articles_analyzed"),
    }


@app.get("/api/projects/{project_id}/articles/removal-preview")
def project_article_removal_preview(project_id: int, user: dict = Depends(require_permission("articles.delete"))):
    """What removing this project's articles would affect - the numbers its
    confirmation dialog shows before the user commits."""
    from services.articles.store import preview_project_article_removal

    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    counts = preview_project_article_removal(project_id)
    if counts is None:
        raise HTTPException(status_code=503, detail="Unable to read this project's articles.")
    return {
        "project": {"id": project.get("id"), "name": project.get("name")},
        **counts,
        "active_run": _active_run_summary(get_active_run_for_project(project_id)),
    }


@app.delete("/api/projects/{project_id}/articles")
def remove_project_articles_route(
    project_id: int,
    payload: dict | None = None,
    user: dict = Depends(require_permission("articles.delete")),
):
    """Remove every article from one project. Needs the project's exact name
    in `confirm` - checked here, not only by the dashboard's disabled button -
    and refuses while an analysis run for the project is in flight (its
    workers would be writing analysis for articles being removed)."""
    from services.articles.store import ArticleRemovalConflict, remove_project_articles

    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    expected = str(project.get("name") or "").strip()
    confirm = str((payload or {}).get("confirm") or "").strip()
    if not confirm or confirm != expected:
        raise HTTPException(status_code=400, detail="Type the project name exactly to confirm.")

    if get_active_run_for_project(project_id):
        raise HTTPException(
            status_code=409,
            detail="An analysis run is in progress for this project. Stop it before removing its articles.",
        )

    try:
        result = remove_project_articles(project_id, actor=_actor_name(user))
    except ArticleRemovalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=503, detail="Unable to remove this project's articles. Nothing was changed.")
    return {"ok": True, **result}


@app.delete("/api/projects/{project_id}/articles/{article_id}")
def remove_project_article_route(
    project_id: int,
    article_id: int,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("articles.delete")),
):
    """Remove one article from one project - the Article Detail page's
    ordinary delete action. Only unlinks this project (an article shared with
    other projects keeps its row and its other links; one that belonged only
    here becomes an orphan, never destroyed) and is always restorable via
    restore_project_article_route below. Permanently destroying the article's
    row is a separate, admin-only action (see delete_article_permanently_route)."""
    from services.articles.store import ArticleRemovalConflict, remove_article_from_project

    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    if get_active_run_for_project(project_id):
        raise HTTPException(
            status_code=409,
            detail="An analysis run is in progress for this project. Stop it before removing an article.",
        )

    try:
        result = remove_article_from_project(project_id, article_id, actor=_actor_name(user))
    except ArticleRemovalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="This article isn't linked to this project.")
    # The removal dropped the incident this article was in; regroup so its
    # other articles land in an incident again.
    background_tasks.add_task(_recompute_incidents_quietly, project_id)
    return {
        "ok": True,
        "project": {"id": project.get("id"), "name": project.get("name")},
        "restorable": True,
        **result,
    }


@app.post("/api/projects/{project_id}/articles/{article_id}/restore")
def restore_project_article_route(
    project_id: int,
    article_id: int,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_permission("articles.delete")),
):
    """Undoes remove_project_article_route above - re-links the article to
    this project with the relevance/override fields it had before removal."""
    from services.articles.store import ArticleRemovalConflict, restore_article_to_project

    _ensure_project_visible(project_id, user)
    project = get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    try:
        restored = restore_article_to_project(project_id, article_id, actor=_actor_name(user))
    except ArticleRemovalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not restored:
        raise HTTPException(status_code=404, detail="Nothing to restore for this article in this project.")
    # A restored article can rejoin (or recreate) the incident it was in.
    background_tasks.add_task(_recompute_incidents_quietly, project_id)
    return {"ok": True, "project": {"id": project.get("id"), "name": project.get("name")}}


@app.delete("/api/admin/articles/{article_id}")
def delete_article_permanently_route(
    article_id: int,
    background_tasks: BackgroundTasks,
    confirm: str = "",
    user: dict = Depends(require_permission("articles.delete")),
):
    """Permanently delete one article's row, everywhere, for every project it
    was linked to. Admin-only and only with the exact confirmation phrase -
    the dashboard's ordinary delete action is the project-scoped, restorable
    remove_project_article_route above; this is for an administrator who
    deliberately wants the row gone for good (e.g. purging an orphan nobody
    restored)."""
    from services.articles.store import DELETE_ARTICLE_PERMANENTLY_CONFIRMATION, delete_article_permanently

    if not permissions_store.user_is_full_access(user):
        raise HTTPException(status_code=403, detail="Only administrators can permanently delete an article.")
    if confirm != DELETE_ARTICLE_PERMANENTLY_CONFIRMATION:
        raise HTTPException(
            status_code=400,
            detail=f'Pass ?confirm={DELETE_ARTICLE_PERMANENTLY_CONFIRMATION.replace(" ", "%20")} to confirm this irreversible action.',
        )

    incident_projects = project_incidents.project_ids_for_article(article_id)
    if not delete_article_permanently(article_id, actor=_actor_name(user)):
        raise HTTPException(status_code=404, detail="Article not found.")
    # The delete dropped the incidents this article was in; regroup the rest.
    for affected_project_id in incident_projects:
        background_tasks.add_task(_recompute_incidents_quietly, affected_project_id)
    return {"ok": True}


@app.post("/api/chat")
async def chat(payload: dict, user: dict = Depends(require_permission())):
    """Intelligence Copilot -> the configured LLM provider, over the filtered articles.

    `locale`, when given, is an explicit request for the reply's output
    language (independent of the interface language and of any article's own
    detected source_language) - validated against config.SUPPORTED_LOCALES so
    an unsupported value is a clean 400 rather than reaching the prompt.
    Omitting it keeps the prior, unsteered behavior unchanged."""
    question = str(payload.get("question", "")).strip()[:2000]
    if not question:
        return {"error": "Empty question"}
    requested_locale = payload.get("locale")
    locale = None
    if requested_locale is not None:
        try:
            locale = normalize_locale(requested_locale)
        except UnsupportedLocaleError:
            raise api_error(
                400, "unsupported_locale",
                {"locale": str(requested_locale), "supported": list(config.SUPPORTED_LOCALES)},
            )
    articles = (payload.get("articles") or [])[:80]
    total = int(payload.get("total") or len(articles))
    project = payload.get("project") if isinstance(payload, dict) else None
    if not isinstance(project, dict):
        project_id = payload.get("project_id") if isinstance(payload, dict) else None
        try:
            project_id = int(project_id) if project_id is not None else None
        except Exception:
            logger.debug("chat(): ignored error, using fallback", exc_info=True)
            project_id = None
        project = None
        if project_id is not None:
            projects = list_projects()
            project = next((item for item in projects if int(item.get("id") or -1) == project_id), None)

    project_context = _format_project_context(project)

    def _article_tone_line(a):
        writer_tone = a.get('writer_tone') or (a.get('insight_json') or {}).get('writer_tone', 'neutral')
        article_tone = a.get('article_tone') or (a.get('insight_json') or {}).get('article_tone', 'neutral')
        overall_tone = compute_overall_tone(article_tone, writer_tone)
        return f"writer tone: {writer_tone} | article tone: {article_tone} | overall tone: {overall_tone}"

    context = "\n".join(
        f"{i + 1}. [{a.get('source', '?')} | {a.get('sentiment', 'neutral')} | "
        f"{a.get('article_category') or a.get('category', 'general_article')} | "
        f"{_article_tone_line(a)} | "
        f"score {a.get('relevance_score', '?')}] "
        f"{a.get('title', '')}\n   {a.get('summary', '') or (a.get('insight_json') or {}).get('summary', '')}"
        for i, a in enumerate(articles)
    )
    user_prompt = (
        (f"Project context:\n{project_context}\n\n" if project_context else "")
        + f"There are {total} articles in the current view.\n\n"
        + "Use the project context as background when interpreting sentiment, tone, and relevance.\n\n"
        + f"{context or '(none)'}\n\nQuestion: {question}"
    )

    system_prompt = COPILOT_SYSTEM_PROMPT
    if locale:
        system_prompt = f"{COPILOT_SYSTEM_PROMPT}\n\n{language_instruction(locale)}"

    try:
        reply = chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.3,
            max_tokens=700,
        )
        return {"reply": reply}
    except LLMError as e:
        logger.warning("Copilot chat failed (%s): %s", e.code, e.detail or e)
        return {"error": e.user_message, "error_code": e.code}
    except Exception:
        logger.exception("Copilot chat failed unexpectedly")
        return {
            "error": "Something went wrong while generating a response. Please try again.",
            "error_code": "llm_provider_error",
        }
