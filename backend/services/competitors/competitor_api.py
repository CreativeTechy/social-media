"""HTTP surface for the competitor study.

Kept in its own APIRouter rather than appended to main.py: this is a separate
experience from sentiment/opinions, and separating the routes is what keeps the
two from tangling as either one grows.

A study is built from uploaded documents: the files are extracted and split
into articles, the companies those articles are about are named by
document_analysis.py, and analysis writes one card per competitor. Both of the
long steps - extraction/splitting and analysis - run as background jobs the UI
polls, since either can run well past a gateway timeout.

Phase 05 adds strata-scraper's online workflow under the same router and the
same visibility rules (every route resolves its study and calls
ensure_project_visible, so a study outside the caller's projects is a 404):
business-website scrape, competitor discovery, channel discovery and account
validation, cultural analysis, the study's collection schedule. The online
routes (scrape, discover, discover-accounts, accounts/discover) answer 409
`collection_disabled` unless COLLECTION_ENABLED is on and never touch the
network otherwise; everything else only reads/writes the database or calls
the competitor model with business-profile metadata, so it works offline.
See docs/competitors.md.
"""

from __future__ import annotations

import json
import logging
import re

from services.projects.project_name_translations import localize_project_names
from fastapi import APIRouter, BackgroundTasks, Depends, File, Header, HTTPException, Response, UploadFile

import config
from services.auth import permissions_store
from services.competitors import analysis_runs_store
from services.competitors import business_profile_store
from services.competitors import competitor_analysis
from services.competitors import competitor_discovery
from services.competitors import competitor_document_articles
from services.competitors import competitor_documents_store
from services.competitors import competitors_store
from services.competitors import cultural_analysis_store
from services.competitors import discovery_runs
from services.competitors import document_analysis
from services.competitors.competitor_name_translations import (
    cached_translations, localize_competitors, localize_finding_names, translate_competitor_names,
)
from services.competitors.countries import validate_countries
from services.competitors.finding_translation import localize_finding, localize_findings
from services.pipeline.pipeline_runs import create_pipeline_run
from services.auth.auth import require_permission
from services.auth.authz import ensure_project_visible, visible_project_ids_or_none
from services.common.api_errors import api_error
from services.common.stored_messages import encode, message
from services.i18n.locales import UnsupportedLocaleError, normalize_locale
from services.projects.projects_store import delete_project, project_has_articles

router = APIRouter(prefix="/api/competitor", tags=["competitor"])
logger = logging.getLogger(__name__)


def _project_or_404(project_id: int, user: dict) -> dict:
    """Same "can't see it, so it doesn't exist" shape as main.py's project
    routes: 404 rather than 403 for a study outside this user's project_users
    links, not just a permission check on the route itself."""
    project = competitors_store.get_study(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    ensure_project_visible(project_id, user)
    return project


def _competitor_or_404(competitor_id: int, user: dict) -> dict:
    competitor = competitors_store.get_competitor(competitor_id)
    if not competitor:
        raise HTTPException(status_code=404, detail="Competitor not found")
    ensure_project_visible(competitor["project_id"], user)
    return competitor


def _document_or_404(document_id: int, user: dict) -> dict:
    """Same visibility check as _project_or_404, resolved from the document's
    own project_id - every document-id-scoped route below takes an id with no
    project_id in the path, so it can't rely on the caller having already
    proven visibility the way the study-id-scoped routes can."""
    document = competitor_documents_store.get_document(document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    ensure_project_visible(document["project_id"], user)
    return document


def _account_or_404(account_id: int, user: dict) -> dict:
    """An account resolved to its competitor's study - account -> competitor
    -> project -> ensure_project_visible - so an account id alone never
    reaches another study's channels."""
    account = competitors_store.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    competitor = competitors_store.get_competitor(account["competitor_id"])
    if not competitor:
        raise HTTPException(status_code=404, detail="Account not found")
    ensure_project_visible(competitor["project_id"], user)
    return {**account, "project_id": competitor["project_id"]}


def _require_collection() -> None:
    """The online competitor routes' gate: nothing reaches the network unless
    an operator enabled collection."""
    if not config.COLLECTION_ENABLED:
        raise HTTPException(status_code=409, detail="collection_disabled")


def _may_link_sources(user: dict) -> bool:
    """Linking an account as a collection source creates/links `sources` rows,
    which the Collection page guards with sources.create + sources.update."""
    return {"sources.create", "sources.update"}.issubset(permissions_store.user_permission_keys(user))


def _require_source_permissions(user: dict) -> None:
    if not _may_link_sources(user):
        raise HTTPException(status_code=403, detail="Insufficient permissions.")


def _request_locale(locale: str | None, accept_language: str | None) -> str:
    """An explicit `locale` (validated), else the Accept-Language's first
    supported language, else the default."""
    if locale:
        return _resolve_locale(locale)
    header = (accept_language or "").split(",")[0].split("-")[0].strip().lower()
    return header if header in config.SUPPORTED_LOCALES else config.DEFAULT_LOCALE


def online_status() -> dict:
    """What the dashboard needs to show (or explain the absence of) the online
    competitor features. Flags only - no hosts, keys or URLs."""
    return {
        "collection_enabled": bool(config.COLLECTION_ENABLED),
        "web_search": bool(config.PROJECT_DISCOVERY_SEARCH_ENGINES),
        "fetch_urls": bool(config.PROJECT_DISCOVERY_RESOLVE_URLS),
        "verify_x_handles": bool(config.PROJECT_DISCOVERY_VERIFY_X_HANDLES),
    }


# --------------------------------------------------------------------------- #
# Studies
# --------------------------------------------------------------------------- #
@router.get("/studies")
def list_studies(locale: str | None = None, user: dict = Depends(require_permission("competitors.view"))):
    """Competitor-mode projects with enough summary to render the index.
    `locale` adds a translated `display_name` to each study."""
    resolved_locale = _resolve_locale(locale)
    studies = competitors_store.list_studies(visible_project_ids=visible_project_ids_or_none(user))
    return {"studies": localize_project_names(studies, locale=resolved_locale)}


@router.get("/studies/{project_id}/findings/recent")
def list_recent_study_findings(
    project_id: int,
    limit: int = 10,
    offset: int = 0,
    locale: str | None = None,
    user: dict = Depends(require_permission("competitors.view")),
):
    """Paginated findings for one study, highest impact first — powers the Dashboard/Reports pulse card.
    `locale` adds a translated `competitor_display_name` to each finding."""
    _project_or_404(project_id, user)
    resolved_locale = _resolve_locale(locale)
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    findings, total = competitor_analysis.list_recent_findings(project_id, limit=limit, offset=offset)
    return {"findings": localize_finding_names(project_id, findings, locale=resolved_locale), "total": total}


@router.post("/studies")
def create_study(payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Create a competitor-mode project. The business profile is added next."""
    name = str((payload or {}).get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="A study name is required.")
    project = competitors_store.create_study(
        name,
        str((payload or {}).get("status") or "active"),
        str((payload or {}).get("description") or "").strip() or None,
    )
    if not project:
        raise HTTPException(status_code=500, detail="Could not create the study.")
    return {"study": project}


@router.get("/studies/{project_id}")
def get_study(project_id: int, locale: str | None = None, user: dict = Depends(require_permission("competitors.view"))):
    """`locale` adds a translated `display_name` to the study and to each
    competitor, and a `competitor_display_name` to each finding."""
    project = _project_or_404(project_id, user)
    resolved_locale = _resolve_locale(locale)
    return {
        "study": localize_project_names([project], locale=resolved_locale)[0],
        "profile": business_profile_store.get_profile(project_id),
        "competitors": localize_competitors(
            project_id, competitors_store.competitor_overview(project_id), locale=resolved_locale,
        ),
        "findings": localize_finding_names(
            project_id, competitor_analysis.list_findings(project_id), locale=resolved_locale,
        ),
        "cultural_analysis": cultural_analysis_store.get_analysis(project_id),
        "online": online_status(),
    }


@router.put("/studies/{project_id}")
def update_study(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    _project_or_404(project_id, user)
    payload = payload or {}
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="A study name is required.")
    project = competitors_store.update_study(
        project_id,
        name,
        str(payload.get("status") or "active"),
        str(payload.get("description") or "").strip() or None,
    )
    if not project:
        raise HTTPException(status_code=404, detail="Study not found")
    return {"study": project}


@router.delete("/studies/{project_id}")
def remove_study(project_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    _project_or_404(project_id, user)
    if not delete_project(project_id):
        raise HTTPException(status_code=500, detail="Unable to delete the study.")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Business profile
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/profile")
def get_profile(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    _project_or_404(project_id, user)
    return {"profile": business_profile_store.get_profile(project_id)}


@router.post("/studies/{project_id}/profile")
def build_profile(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Derive structured market context from what the user typed.

    Returns `ai_derived` alongside the profile so the UI can say whether the
    structuring step actually ran - a profile saved from raw input still works,
    but produces weaker competitor judgements, and that should be visible
    rather than inferred later from poor matches.
    """
    _project_or_404(project_id, user)
    payload = payload or {}
    if not str(payload.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="A business name is required.")
    if payload.get("target_countries") is not None and not isinstance(payload["target_countries"], list):
        raise HTTPException(status_code=400, detail="target_countries must be a list of ISO country codes.")
    return business_profile_store.build_profile(project_id, payload)


@router.put("/studies/{project_id}/profile")
def update_profile(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Save user edits to the profile without re-deriving it."""
    _project_or_404(project_id, user)
    payload = payload or {}
    if payload.get("target_countries") is not None and not isinstance(payload["target_countries"], list):
        raise HTTPException(status_code=400, detail="target_countries must be a list of ISO country codes.")
    existing = business_profile_store.get_profile(project_id) or {}
    merged = {**existing, **payload}
    profile = business_profile_store.upsert_profile(project_id, merged)
    if not profile:
        raise HTTPException(status_code=400, detail="Could not save the profile.")
    return {"profile": profile}


# --------------------------------------------------------------------------- #
# Documents (offline studies) - upload, then extract text in the background.
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/documents")
def list_documents(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """Poll this while any document's status is 'uploaded'/'processing' — that's
    the only progress signal extraction has, no separate run-tracking needed."""
    _project_or_404(project_id, user)
    return {"documents": competitor_documents_store.list_documents(project_id)}


@router.get("/documents/{document_id}/text")
def get_document_text(document_id: int, user: dict = Depends(require_permission("competitors.view"))):
    _document_or_404(document_id, user)
    text = competitor_documents_store.get_document_text(document_id)
    if text is None:
        raise HTTPException(status_code=404, detail="No extracted text for this document.")
    return {"text": text}


@router.get("/documents/{document_id}/chunks")
def list_document_chunks(document_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """Per-page/sheet detail behind a document's rolled-up status and
    extraction_error — which part failed and why, not just that something did."""
    _document_or_404(document_id, user)
    return {"chunks": competitor_documents_store.list_chunks(document_id)}


@router.post("/studies/{project_id}/documents")
async def upload_documents(
    project_id: int,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    user: dict = Depends(require_permission("competitors.manage")),
):
    """Save uploaded documents for an offline study and queue extraction for each.

    Extraction (especially OCR on a scanned PDF) can run well past a request's
    gateway timeout, so it happens as a background task rather than inline —
    same reasoning as competitor discovery below. The response returns as soon
    as files are saved; the wizard polls GET .../documents for extraction status.
    """
    _project_or_404(project_id, user)
    if not files:
        raise HTTPException(status_code=400, detail="Choose at least one file to upload.")
    if len(files) > competitor_documents_store.MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            status_code=400,
            detail=f"Upload at most {competitor_documents_store.MAX_FILES_PER_UPLOAD} files at a time.",
        )
    for upload in files:
        if not competitor_documents_store.extension_allowed(upload.filename):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"'{upload.filename}' isn't a supported type "
                    "(pdf, doc, docx, xls, xlsx, csv, png, jpg, jpeg, json, jsonl, ndjson)."
                ),
            )

    saved = []
    for upload in files:
        content = await upload.read()
        if len(content) > competitor_documents_store.MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"'{upload.filename}' is larger than {config.DOCUMENT_MAX_FILE_SIZE_MB} MB.",
            )
        record = competitor_documents_store.save_document(
            project_id, filename=upload.filename, content=content, mime_type=upload.content_type
        )
        if record:
            saved.append(record)
            background_tasks.add_task(competitor_documents_store.process_document, record["id"])

    if not saved:
        raise HTTPException(status_code=500, detail="Could not save the uploaded documents.")
    return {"documents": saved}


@router.delete("/documents/{document_id}")
def remove_document(document_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    _document_or_404(document_id, user)
    if not competitor_documents_store.delete_document(document_id):
        raise HTTPException(status_code=404, detail="Document not found")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Document articles - candidates split out of a document's extracted text,
# reviewed and approved before they become real articles.
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/document-articles")
def list_document_articles(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """Poll this while any document's articles_status is 'generating' — same
    shape as list_documents for extraction, no separate run-tracking needed."""
    _project_or_404(project_id, user)
    return {"articles": competitor_document_articles.list_candidates(project_id)}


@router.post("/document-articles/{candidate_id}/status")
def set_document_article_status(
    candidate_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))
):
    """Approving materializes the candidate into a real `articles` row
    (see competitor_document_articles._materialize); rejecting just marks it."""
    status = str((payload or {}).get("status") or "").strip().lower()
    existing = competitor_document_articles.get_candidate(candidate_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Document article not found")
    ensure_project_visible(existing["project_id"], user)

    candidate = competitor_document_articles.set_status(candidate_id, status)
    if not candidate:
        raise HTTPException(status_code=400, detail="status must be pending, approved, or rejected.")
    return {"article": candidate}


@router.post("/studies/{project_id}/document-articles/approve-all")
def approve_all_document_articles(project_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    _project_or_404(project_id, user)
    return {"articles": competitor_document_articles.approve_all(project_id)}


@router.post("/studies/{project_id}/analyze-documents")
def analyze_documents(project_id: int, user: dict = Depends(require_permission("competitors.analyze"))):
    """Offline studies have no competitors to name until their evidence exists.

    Names the companies the approved document articles are actually about,
    tracks them, then runs the same `generate_findings` an online study uses -
    see document_analysis.py for why that ordering has to happen here rather
    than at upload time.
    """
    _project_or_404(project_id, user)
    result = document_analysis.analyze_documents(project_id)
    if result.get("error"):
        status = 502 if result.get("error_code") else 400
        raise HTTPException(status_code=status, detail=result["error"])
    return {
        **result,
        "findings": competitor_analysis.list_findings(project_id),
    }


# --------------------------------------------------------------------------- #
# Competitors
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/competitors")
def list_competitors(project_id: int, locale: str | None = None, force: bool = False,
                     include_accounts: bool = False,
                     user: dict = Depends(require_permission("competitors.view"))):
    """`locale` adds a translated `display_name` to each competitor (see
    services/competitors/competitor_name_translations.py). `force` is the
    competitors card's own language switch: translate missing names now,
    even if the provider failed within the last few minutes.
    `include_accounts` attaches each competitor's channels (`accounts`)."""
    _project_or_404(project_id, user)
    resolved_locale = _resolve_locale(locale)
    competitors = localize_competitors(
        project_id, competitors_store.competitor_overview(project_id), locale=resolved_locale, force=force,
    )
    if include_accounts:
        by_competitor: dict[int, list] = {}
        for account in competitors_store.list_accounts_for_project(project_id):
            by_competitor.setdefault(int(account["competitor_id"]), []).append(account)
        competitors = [{**c, "accounts": by_competitor.get(int(c["id"]), [])} for c in competitors]
    return {"competitors": competitors}


@router.post("/studies/{project_id}/competitors")
def add_competitor(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    _project_or_404(project_id, user)
    payload = payload or {}
    if not str(payload.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="A competitor name is required.")
    record = competitors_store.upsert_competitor(
        project_id, {**payload, "discovery_source": payload.get("discovery_source") or "manual"}
    )
    if not record:
        raise HTTPException(status_code=400, detail="Could not save the competitor.")
    competitors_store.rerank_competitors(project_id)
    return {"competitor": record}


@router.post("/studies/{project_id}/competitors/import")
async def import_competitors(
    project_id: int, file: UploadFile = File(...), user: dict = Depends(require_permission("competitors.manage"))
):
    """Import competitors from the scraper app's JSONL export
    (`GET /api/competitors/export` there - see its CLAUDE.md's Handoff section).

    A competitor list the scraper already confirmed by tracking real channels
    doesn't need to be re-guessed here by document_analysis.py's LLM pass or
    re-typed by hand - this just upserts each row the same way add_competitor
    does. A study's tracked-competitor list is at most a few dozen rows, small
    enough to read and upsert inline rather than as a background job like
    document extraction below.
    """
    _project_or_404(project_id, user)
    raw = (await file.read()).decode("utf-8", errors="replace")
    if not raw.strip():
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if raw.lstrip()[:1] == "[":
        raise HTTPException(
            status_code=400, detail="Expected JSON Lines (one competitor object per line), not a JSON array."
        )

    received = saved = 0
    errors: list[str] = []
    for lineno, line in enumerate(raw.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            if len(errors) < 50:
                errors.append(f"line {lineno}: invalid JSON")
            continue
        if not isinstance(entry, dict) or not str(entry.get("name") or "").strip():
            if len(errors) < 50:
                errors.append(f"line {lineno}: missing name")
            continue
        received += 1
        record = competitors_store.upsert_competitor(
            project_id, {**entry, "discovery_source": entry.get("discovery_source") or "scraper_import"}
        )
        if record:
            saved += 1
        elif len(errors) < 50:
            errors.append(f"line {lineno}: could not save '{entry.get('name')}'")

    if received == 0:
        raise HTTPException(status_code=400, detail="Nothing to import.")
    if saved == 0:
        raise HTTPException(status_code=400, detail=f"All {received} rows were rejected by the database.")

    competitors_store.rerank_competitors(project_id)
    return {"received": received, "saved": saved, "skipped": received - saved, "errors": errors}


@router.put("/competitors/{competitor_id}")
def update_competitor(competitor_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Edit a competitor in place: name, website, description, country,
    aliases, operates_in_countries (only the fields sent). 400 for an empty
    name or unknown country, 409 `competitor_duplicate` when the change would
    match another competitor of the same study."""
    competitor = _competitor_or_404(competitor_id, user)
    try:
        record = competitors_store.update_competitor(competitor_id, payload or {})
    except competitors_store.CompetitorEditError as error:
        code = str(error)
        raise HTTPException(status_code=409 if code == "competitor_duplicate" else 400, detail=code) from error
    if not record:
        raise HTTPException(status_code=404, detail="Competitor not found")
    competitors_store.rerank_competitors(competitor["project_id"])
    return {"competitor": record}


@router.post("/competitors/{competitor_id}/status")
def set_status(competitor_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Track or ignore a competitor.

    Only tracked competitors get a finding: analysis is one LLM call each, and
    a study named from documents can surface companies that are mentioned but
    are not who the user is watching.

    Tracking links the competitor's valid accounts as collection sources of
    the study (when the caller may link sources); untracking unlinks them.
    The first time an AI-suggested competitor is tracked with collection on,
    it is also corroborated against the web (site reachable / known to
    search, each tier opt-in) - recorded on it, never blocking the track.
    """
    competitor = _competitor_or_404(competitor_id, user)
    status = str((payload or {}).get("status") or "").strip().lower()
    record = competitors_store.set_competitor_status(competitor_id, status)
    if not record:
        raise HTTPException(status_code=400, detail="status must be suggested, tracked, or ignored.")

    verification = None
    signals = record.get("size_signals") or {}
    if (status == "tracked" and record.get("discovery_source") == "ai" and config.COLLECTION_ENABLED
            and not signals.get("checked_live")):
        verification = competitor_discovery.verify_competitor(record["name"], record.get("website"))
        if verification["checked"]:
            record = competitors_store.upsert_competitor(competitor["project_id"], {
                **record,
                "website": verification["resolved_website"] or record.get("website"),
                "size_signals": {**signals, "checked_live": True, "site_reachable": verification["reachable"],
                                 "search_hits": verification["search_hits"]},
            }) or record
    sources = competitors_store.sync_project_sources(
        competitor["project_id"], link=_may_link_sources(user), created_by=user.get("id"))
    return {"competitor": record, "sources": sources, "verification": verification}


@router.delete("/competitors/{competitor_id}")
def remove_competitor(competitor_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    competitor = _competitor_or_404(competitor_id, user)
    competitors_store.delete_competitor(competitor_id)
    competitors_store.rerank_competitors(competitor["project_id"])
    return {"ok": True}


@router.post("/studies/{project_id}/competitors/translate-names")
def translate_names(project_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    """Render every competitor name in every non-default locale now, retrying
    names that failed a moment ago (the card's own language switch). Written
    to competitor_name_translations, the one store for display names."""
    _project_or_404(project_id, user)
    names = [row["name"] for row in competitors_store.list_competitors(project_id)]
    by_locale = {}
    for locale in config.SUPPORTED_LOCALES:
        if locale == config.DEFAULT_LOCALE:
            continue
        by_locale[locale] = translate_competitor_names(project_id, names, locale=locale, force=True)
    return {"competitors": [
        {"id": row["id"], "name": row["name"],
         "display_names": {locale: mapping.get(row["name"], row["name"]) for locale, mapping in by_locale.items()}}
        for row in competitors_store.list_competitors(project_id)
    ]}


@router.post("/studies/{project_id}/competitors/manual")
def add_competitor_manual(project_id: int, payload: dict,
                          user: dict = Depends(require_permission("competitors.manage"))):
    """Create (or merge into) a tracked competitor with channels the person
    typed in themselves, valid immediately - there is no attribution risk to
    guard against. Every channel is checked before anything is written, so a
    bad one fails the whole request. Channels need sources.create/update
    (they become collection sources of this study)."""
    _project_or_404(project_id, user)
    payload = payload or {}
    if not str(payload.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="A competitor name is required.")
    raw_sources = payload.get("sources") or []
    if not isinstance(raw_sources, list):
        raise HTTPException(status_code=400, detail="sources must be a list.")
    if raw_sources:
        _require_source_permissions(user)
    channels = []
    for index, source in enumerate(raw_sources, start=1):
        source = source if isinstance(source, dict) else {}
        platform = str(source.get("platform") or "").strip().lower()
        if platform not in competitors_store.PLATFORM_SOURCE_TYPE:
            raise HTTPException(status_code=400, detail=f"account_platform_invalid:{index}")
        handle = str(source.get("handle") or "").strip().lstrip("@")
        kind = str(source.get("kind") or "").strip().lower() or None
        url = competitors_store.resolve_account_url(platform, source.get("url"), handle, kind)
        if not url:
            raise HTTPException(status_code=400, detail=f"account_url_invalid:{index}")
        channels.append({"platform": platform, "url": url, "handle": handle or None})

    competitor = competitors_store.upsert_competitor(
        project_id, {**payload, "status": "tracked", "discovery_source": "manual"})
    if not competitor:
        raise HTTPException(status_code=400, detail="Could not save the competitor.")
    accounts = [
        account for account in (
            competitors_store.upsert_account(
                competitor["id"], {**channel, "validation_status": "valid", "confidence": 1.0,
                                   "validation_reason": "Added by hand."},
                created_by=user.get("id"))
            for channel in channels
        ) if account
    ]
    competitors_store.rerank_competitors(project_id)
    return {"competitor": competitor, "accounts": accounts}


# --------------------------------------------------------------------------- #
# Accounts (channels) - database only, so they work with collection off; a
# valid account is linked as a collection source of the study's own project.
# --------------------------------------------------------------------------- #
@router.get("/competitors/{competitor_id}/accounts")
def list_accounts(competitor_id: int, user: dict = Depends(require_permission("competitors.view"))):
    _competitor_or_404(competitor_id, user)
    return {"accounts": competitors_store.list_accounts(competitor_id)}


@router.post("/competitors/{competitor_id}/accounts")
def add_account(competitor_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Add one channel by hand. It is saved `pending` unless the payload says
    `validation_status: valid` (which needs sources.create/update, since a
    valid account of a tracked competitor is linked as a source)."""
    _competitor_or_404(competitor_id, user)
    payload = dict(payload or {})
    status = str(payload.get("validation_status") or "pending").strip().lower()
    if status not in competitors_store.ACCOUNT_STATUSES:
        raise HTTPException(status_code=400, detail="validation_status_invalid")
    if status == "valid":
        _require_source_permissions(user)
    platform = str(payload.get("platform") or "").strip().lower()
    if platform not in competitors_store.PLATFORM_SOURCE_TYPE:
        raise HTTPException(status_code=400, detail="account_platform_invalid")
    account = competitors_store.upsert_account(
        competitor_id, {**payload, "validation_status": status}, created_by=user.get("id"))
    if not account:
        raise HTTPException(status_code=400, detail="account_url_invalid")
    return {"account": account}


@router.post("/accounts/{account_id}/validate")
def validate_account(account_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Accept (`valid`), reject or reset (`pending`) a channel. Accepting links
    it as a collection source of this study only (an existing source with the
    same URL is reused untouched); rejecting removes only the link this
    account made. Nothing is collected on a guess: a misattributed account
    puts another company's activity into a report someone plans against."""
    _account_or_404(account_id, user)
    status = str((payload or {}).get("status") or "").strip().lower()
    if status not in competitors_store.ACCOUNT_STATUSES:
        raise HTTPException(status_code=400, detail="status must be pending, valid, or rejected.")
    if status == "valid":
        _require_source_permissions(user)
    account = competitors_store.set_account_validation(
        account_id, status, str((payload or {}).get("reason") or ""), created_by=user.get("id"))
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"account": account}


@router.put("/accounts/{account_id}")
def update_account(account_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Edit a channel's platform and URL or handle (`url` / `handle`, as on
    add). The validation status is kept; a valid channel whose URL changes is
    re-linked as a source under the new URL, so editing one needs
    sources.create/update like validating it. 400 `account_platform_invalid` /
    `account_url_invalid`, 409 `account_duplicate`."""
    account = _account_or_404(account_id, user)
    if account.get("validation_status") == "valid":
        _require_source_permissions(user)
    try:
        record = competitors_store.update_account(account_id, payload or {}, created_by=user.get("id"))
    except competitors_store.AccountEditError as error:
        code = str(error)
        raise HTTPException(status_code=409 if code == "account_duplicate" else 400, detail=code) from error
    if not record:
        raise HTTPException(status_code=404, detail="Account not found")
    return {"account": record}


@router.delete("/accounts/{account_id}")
def remove_account(account_id: int, user: dict = Depends(require_permission("competitors.manage"))):
    _account_or_404(account_id, user)
    competitors_store.delete_account(account_id)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Online: business-website scrape, competitor discovery, channel discovery.
# Each answers 409 collection_disabled before doing anything when
# COLLECTION_ENABLED is off.
# --------------------------------------------------------------------------- #
def _validate_profile_payload(payload: dict) -> None:
    if not str(payload.get("name") or "").strip():
        raise HTTPException(status_code=400, detail="A business name is required.")
    if payload.get("target_countries") is not None and not isinstance(payload["target_countries"], list):
        raise HTTPException(status_code=400, detail="target_countries must be a list of ISO country codes.")


@router.post("/studies/{project_id}/profile/scrape")
def scrape_profile(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    """Read the business's own website (up to 6 pages / 18k characters) and
    derive the profile from it. The explicit, online counterpart of
    POST .../profile (typed text only, offline). Returns the scrape outcome
    so the UI can say how many pages were read."""
    _require_collection()
    _project_or_404(project_id, user)
    payload = payload or {}
    _validate_profile_payload(payload)
    if not str(payload.get("website") or "").strip():
        raise HTTPException(status_code=400, detail="website_required")
    return business_profile_store.build_profile_from_website(project_id, payload)


@router.post("/studies/{project_id}/discover")
def discover(
    project_id: int,
    background_tasks: BackgroundTasks,
    payload: dict | None = None,
    locale: str | None = None,
    user: dict = Depends(require_permission("competitors.analyze")),
    accept_language: str | None = Header(default=None),
):
    """Queue competitor discovery (optionally with channels) as a background
    job; poll GET .../discover/{run_id}. A second request while one is queued
    or running attaches to it."""
    _require_collection()
    _project_or_404(project_id, user)
    profile = business_profile_store.get_profile(project_id)
    if not profile:
        raise HTTPException(status_code=400, detail="profile_required")
    payload = payload or {}
    try:
        limit = max(3, min(int(payload.get("limit") or competitor_discovery.MAX_COMPETITORS), 20))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="limit_invalid")
    with_accounts = bool(payload.get("with_accounts"))
    output_locale = _request_locale(locale or payload.get("locale"), accept_language)
    run, created = discovery_runs.create_run(
        project_id, "competitors", output_language=output_locale,
        options={"limit": limit, "with_accounts": with_accounts}, created_by=user.get("id"))
    if created:
        background_tasks.add_task(
            competitor_discovery.run_discovery_job, run["id"], project_id, profile, limit, with_accounts,
            output_locale, _may_link_sources(user), user.get("id"))
    return {"run": run, "run_id": run["id"], "status": run["status"], "deduplicated": not created}


@router.get("/studies/{project_id}/discover")
def latest_discovery(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """The study's most recent discovery job (any kind), for a page reload."""
    _project_or_404(project_id, user)
    return {"run": discovery_runs.latest_run(project_id), "online": online_status()}


@router.get("/studies/{project_id}/discover/{run_id}")
def discover_status(project_id: int, run_id: str, user: dict = Depends(require_permission("competitors.view"))):
    _project_or_404(project_id, user)
    run = discovery_runs.get_run(run_id)
    if not run or int(run["project_id"]) != int(project_id):
        raise HTTPException(status_code=404, detail="Discovery run not found.")
    return {"run": run}


@router.post("/studies/{project_id}/discover-accounts")
def discover_accounts_bulk(
    project_id: int,
    background_tasks: BackgroundTasks,
    locale: str | None = None,
    payload: dict | None = None,
    user: dict = Depends(require_permission("competitors.analyze")),
    accept_language: str | None = Header(default=None),
):
    """Find channels for every tracked competitor that has none yet, as a
    background job - LLM/search calls are spent only on companies the user
    chose to track.

    A competitor named by the analysis of uploaded documents
    (`discovery_source = 'document'`) is left out unless the request lists
    its id in `competitor_ids` (phase 06): its name and website came out of
    private material, and searching the web for them is a choice a person
    makes, not a side effect of a bulk button. Even then its website stays
    pending until confirmed."""
    _require_collection()
    _project_or_404(project_id, user)
    raw_ids = (payload or {}).get("competitor_ids")
    try:
        chosen = {int(i) for i in raw_ids} if isinstance(raw_ids, list) else set()
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="competitor_ids must be integers.")
    targets = [
        {"id": c["id"], "name": c["name"], "website": c.get("website"),
         "discovery_source": c.get("discovery_source")}
        for c in competitors_store.competitor_overview(project_id)
        if c["status"] == "tracked" and not c.get("account_count")
        and (not chosen or int(c["id"]) in chosen)
        and (c.get("discovery_source") != "document" or int(c["id"]) in chosen)
    ]
    if not targets:
        return {"run": None, "run_id": None, "status": "success", "message": "no_targets"}
    output_locale = _request_locale(locale, accept_language)
    run, created = discovery_runs.create_run(
        project_id, "accounts", output_language=output_locale,
        options={"competitor_ids": [t["id"] for t in targets]}, created_by=user.get("id"))
    if created:
        background_tasks.add_task(
            competitor_discovery.run_accounts_discovery_job, run["id"], project_id, targets, output_locale,
            _may_link_sources(user), user.get("id"))
    return {"run": run, "run_id": run["id"], "status": run["status"], "deduplicated": not created}


@router.post("/competitors/{competitor_id}/accounts/discover")
def discover_competitor_accounts(
    competitor_id: int,
    locale: str | None = None,
    user: dict = Depends(require_permission("competitors.analyze")),
    accept_language: str | None = Header(default=None),
):
    """Find one competitor's channels now (synchronous: one competitor's
    searches and one model call)."""
    _require_collection()
    competitor = _competitor_or_404(competitor_id, user)
    profile = business_profile_store.get_profile(competitor["project_id"]) or {}
    arabic = cached_translations(competitor["project_id"], "ar", [competitor["name"]]).get(competitor["name"], "")
    found = competitor_discovery.discover_accounts(
        competitor["name"], competitor.get("website"), validate_countries(profile.get("target_countries")),
        locale=_request_locale(locale, accept_language), arabic_name=arabic,
        website_confirmed=competitor.get("discovery_source") != "document",
    )
    link = _may_link_sources(user)
    for account in found:
        competitors_store.upsert_account(competitor_id, account, link_sources=link, created_by=user.get("id"))
    return {"accounts": competitors_store.list_accounts(competitor_id)}


# --------------------------------------------------------------------------- #
# Cultural analysis - the competitor model over the business profile only.
# Not an online feature: works with collection off.
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/cultural-analysis")
def get_cultural_analysis(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    _project_or_404(project_id, user)
    return {"cultural_analysis": cultural_analysis_store.get_analysis(project_id)}


@router.post("/studies/{project_id}/cultural-analysis")
def run_cultural_analysis(
    project_id: int,
    locale: str | None = None,
    user: dict = Depends(require_permission("competitors.analyze")),
    accept_language: str | None = Header(default=None),
):
    """Assess how well the business fits the culture(s) it targets. Needs a
    profile with target countries (400 `profile_required` /
    `target_countries_required`); a failed model call is a 502 and leaves the
    previous analysis in place."""
    _project_or_404(project_id, user)
    try:
        analysis = cultural_analysis_store.build_analysis(project_id, _request_locale(locale, accept_language))
    except cultural_analysis_store.CulturalAnalysisError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if analysis.get("regeneration_failed"):
        raise HTTPException(status_code=502, detail="cultural_analysis_failed")
    return {"cultural_analysis": analysis}


# --------------------------------------------------------------------------- #
# Schedule - the study's collection schedule, which lives in
# project_collection_settings (services/collection/schedule.py) like any
# project's: these are thin wrappers with competitor permissions, the same
# rules as the Collection page's schedule card. Saving is allowed with
# collection off; it only fires once collection is enabled and a worker runs.
# --------------------------------------------------------------------------- #
@router.get("/studies/{project_id}/schedule")
def get_schedule(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    from services.collection import schedule

    _project_or_404(project_id, user)
    return {"schedule": schedule.get_settings(project_id), "online": online_status()}


@router.put("/studies/{project_id}/schedule")
def set_schedule(project_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    from services.collection import schedule

    _project_or_404(project_id, user)
    try:
        return {"schedule": schedule.update_schedule(project_id, payload or {})}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
ANALYSIS_SCOPES = {"pending", "all", "selected"}


@router.get("/studies/{project_id}/analysis-scope")
def analysis_scope(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """This study's documents annotated with approved-article counts and
    whether a completed run already analyzed each - what the run-analysis
    dialog renders its scope choices (and the hand-pick checklist) from."""
    _project_or_404(project_id, user)
    from services.competitors import evidence_scope

    return {
        "documents": analysis_runs_store.documents_with_scope(project_id),
        # Articles this study's project collected online that a run may add
        # with include_collected (services/competitors/evidence_scope.py).
        "collected_articles": evidence_scope.collected_count(project_id),
    }


@router.get("/studies/{project_id}/analysis-runs")
def list_analysis_runs(project_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """This study's analysis-run history, newest first - the "Analysis run"
    filter's source, and what "Analysis #N" is numbered from."""
    _project_or_404(project_id, user)
    return {"runs": analysis_runs_store.list_runs(project_id)}


@router.post("/studies/{project_id}/analyze")
def analyze(
    project_id: int,
    background_tasks: BackgroundTasks,
    payload: dict = None,
    user: dict = Depends(require_permission("competitors.analyze")),
):
    """Queue analysis as a background job and return immediately.

    Analysis reads evidence that is already stored - the articles this study's
    uploaded documents were split into - so there is nothing to gather first.
    `scope` picks which documents' evidence this run draws from: 'pending'
    (documents no completed run has analyzed yet, the default), 'all', or
    'selected' (an explicit `document_ids` list from the dialog's checklist).

    One LLM call per competitor runs for minutes, which used to be minutes of
    an open request showing an undifferentiated spinner. The checks that can
    fail immediately stay here so they still answer with a real status code;
    everything slow moves into the job, and the UI polls
    GET .../analyze/{run_id} for live progress.
    """
    _project_or_404(project_id, user)
    payload = payload or {}
    scope = str(payload.get("scope") or "pending").strip().lower()
    if scope not in ANALYSIS_SCOPES:
        raise HTTPException(status_code=400, detail="scope must be pending, all, or selected.")
    document_ids = payload.get("document_ids") if scope == "selected" else None
    include_collected = payload.get("include_collected") is True
    if scope == "selected" and not document_ids and not include_collected:
        raise HTTPException(status_code=400, detail="Select at least one document.")

    if not project_has_articles(project_id):
        raise HTTPException(
            status_code=400,
            detail="No evidence yet. Upload documents and approve their articles before running analysis.",
        )

    # Double-clicking "Run analysis" attaches to the run already in flight
    # rather than starting a second one against the same competitors.
    active = analysis_runs_store.get_active_run(project_id)
    if active:
        return {"run_id": active["id"], "status": active["status"]}

    run = analysis_runs_store.create_run(project_id, scope, include_collected=include_collected)
    # Mirrored into pipeline_runs (same id, pipeline='competitor-analysis') so
    # this run shows up on the main Analysis Runs dashboard alongside
    # opinion-monitor runs instead of only in this study's own run history.
    create_pipeline_run(run_id=str(run["id"]), pipeline="competitor-analysis", project_id=project_id,
                        status="queued", stage="queued", message=encode(message("run_queued")))
    background_tasks.add_task(
        competitor_analysis.run_analysis_job, run["id"], project_id, scope, document_ids,
        include_collected,
    )
    return {"run_id": run["id"], "sequence_number": run["sequence_number"], "status": "queued"}


@router.get("/studies/{project_id}/analyze/{run_id}")
def analyze_status(project_id: int, run_id: int, locale: str | None = None,
                   user: dict = Depends(require_permission("competitors.view"))):
    """Progress for one analysis job, including its live `logs`.

    Findings are returned on the terminal poll so the workspace can render the
    new cards without a second round trip, matching what the old synchronous
    endpoint handed back. `locale` adds translated competitor names to those
    findings and to the run's `skipped` entries - only on that terminal poll,
    so the in-progress polls never wait on the LLM.
    """
    _project_or_404(project_id, user)
    resolved_locale = _resolve_locale(locale)
    run = analysis_runs_store.get_run(run_id)
    if not run or run["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Analysis run not found.")
    if run["status"] in ("success", "failed"):
        findings = competitor_analysis.list_findings(project_id)
        skipped = [item for item in (run.get("skipped") or []) if isinstance(item, dict)]
        names = translate_competitor_names(
            project_id,
            [f.get("competitor_name") for f in findings] + [item.get("name") for item in skipped],
            locale=resolved_locale,
        )

        def display(name):
            return names.get(str(name or "").strip(), name)

        run = {
            **run,
            "findings": [{**f, "competitor_display_name": display(f.get("competitor_name"))} for f in findings],
            "skipped": [{**item, "display_name": display(item.get("name"))} for item in skipped],
        }
    return {"run": run}


def _resolve_locale(locale: str | None) -> str:
    try:
        return normalize_locale(locale)
    except UnsupportedLocaleError:
        raise api_error(400, "unsupported_locale", {"locale": str(locale), "supported": list(config.SUPPORTED_LOCALES)})


@router.get("/studies/{project_id}/findings")
def list_findings(project_id: int, impact: str | None = None, competitor_id: int | None = None,
                  history: bool = False, search: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  pipeline_run_id: str | None = None, analysis_run_id: int | None = None,
                  locale: str | None = None,
                  user: dict = Depends(require_permission("competitors.view"))):
    """`locale`, when given, renders each finding's LLM-generated output
    fields (headline, whats_up, impact, confidence_reason, signals, actions)
    into that locale - validated against config.SUPPORTED_LOCALES, same as
    /articles/{id}/analysis. See services/competitors/finding_translation.py.
    It also adds a translated `competitor_display_name` to each finding (see
    services/competitors/competitor_name_translations.py)."""
    _project_or_404(project_id, user)
    resolved_locale = _resolve_locale(locale)
    findings = competitor_analysis.list_findings(
        project_id, competitor_id=competitor_id, impact_level=impact, latest_only=not history,
        search=search, date_from=date_from, date_to=date_to, pipeline_run_id=pipeline_run_id,
        analysis_run_id=analysis_run_id,
    )
    if resolved_locale != config.DEFAULT_LOCALE:
        findings = localize_findings(findings, locale=resolved_locale)
    return {"findings": localize_finding_names(project_id, findings, locale=resolved_locale)}


@router.get("/findings/{finding_id}")
def get_finding(finding_id: int, locale: str | None = None,
                user: dict = Depends(require_permission("competitors.view"))):
    """One finding as a full report, including the evidence it was filtered
    from. `locale`, when given, renders the finding's (and its history
    entries') output fields into that locale - rejected_evidence stays
    canonical, since it's the source article's own text, not LLM-authored
    output for this card - and adds a translated `competitor_display_name`."""
    finding = competitor_analysis.get_finding(finding_id)
    if not finding:
        raise HTTPException(status_code=404, detail="Finding not found")
    ensure_project_visible(finding["project_id"], user)
    resolved_locale = _resolve_locale(locale)
    history = competitor_analysis.list_findings(
        finding["project_id"], competitor_id=finding["competitor_id"], latest_only=False,
    )
    if resolved_locale != config.DEFAULT_LOCALE:
        finding = localize_finding(finding, locale=resolved_locale)
        history = localize_findings(history, locale=resolved_locale)
    # The finding and its history are all the same competitor - one lookup.
    finding, *history = localize_finding_names(finding["project_id"], [finding, *history], locale=resolved_locale)
    return {
        "finding": finding,
        "rejected_evidence": competitor_analysis.rejected_evidence(finding["competitor_id"]),
        "history": history,
    }


@router.get("/findings/{finding_id}/citations")
def finding_citations(finding_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """Each citation of a finding as it was cited (the stored snapshot: origin,
    scope, review state) next to where it stands now - still linked to the
    study, still eligible, its current review state - so a citation to an
    article excluded or rejected since keeps working and says so. `open`
    is the article page a citation opens; every cited article belongs to the
    finding's own project, which the caller can already see."""
    from services.competitors import evidence_scope

    finding = competitor_analysis.get_finding(finding_id)
    if not finding:
        raise HTTPException(status_code=404, detail="Finding not found")
    ensure_project_visible(finding["project_id"], user)
    cited = [item for item in (finding.get("evidence") or []) if isinstance(item, dict)]
    ids = [int(item["article_id"]) for item in cited if item.get("article_id") is not None]
    live = evidence_scope.citation_context(int(finding["project_id"]), ids)
    citations = []
    for item in cited:
        article_id = item.get("article_id")
        now = live.get(int(article_id)) if article_id is not None else None
        citations.append({
            "article_id": article_id,
            "title": item.get("title"),
            "url": item.get("url"),
            "cited": {key: item.get(key) for key in ("origin", "scope", "review", "origin_key")},
            "current": now,
            "exists": now is not None,
            "still_eligible": bool(now and now["scope"]["kinds"]),
            "open": f"/articles/{article_id}" if now is not None else None,
        })
    return {
        "finding_id": finding["id"],
        "independent_origins": finding.get("independent_origins"),
        "citations": citations,
    }


@router.post("/findings/{finding_id}/report.pdf")
def export_finding_report_pdf(finding_id: int, user: dict = Depends(require_permission("competitors.view"))):
    """Competitor Report page's "Export report (PDF)" button - the same
    local, no-network PDF path as the Reports page's Export Summary
    (services/reports/pdf_renderer.py's fitz.Story pipeline), plus an
    evidence appendix so the hand-off keeps the documents/excerpts a
    screenshot would drop."""
    finding = competitor_analysis.get_finding(finding_id)
    if not finding:
        raise HTTPException(status_code=404, detail="Finding not found")
    ensure_project_visible(finding["project_id"], user)

    from services.reports.pdf_renderer import render_competitor_report_pdf

    rejected = competitor_analysis.rejected_evidence(finding["competitor_id"])
    try:
        pdf_bytes = render_competitor_report_pdf(finding, rejected)
    except Exception:
        logger.exception("Failed to render competitor report PDF for finding %s", finding_id)
        raise HTTPException(status_code=500, detail="Failed to generate the report PDF.")

    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "-", finding.get("competitor_name") or f"competitor-{finding['competitor_id']}").strip("-")
    safe_name = safe_name or f"competitor-{finding['competitor_id']}"
    filename = f"{safe_name}-report-{finding_id}.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/studies/{project_id}/analysis-runs/{run_id}/report.pdf")
def export_analysis_run_report_pdf(
    project_id: int, run_id: int, user: dict = Depends(require_permission("competitors.view")),
):
    """Competitor Workspace's "Export consolidated report (PDF)" button - every
    finding from one analysis run combined into a single PDF (cover/table of
    contents plus one full competitor report per finding), reusing the same
    local, no-network render path as the single-finding export."""
    _project_or_404(project_id, user)
    run = analysis_runs_store.get_run(run_id)
    if not run or run["project_id"] != project_id:
        raise HTTPException(status_code=404, detail="Analysis run not found.")

    findings = competitor_analysis.list_findings(project_id, analysis_run_id=run_id)
    if not findings:
        raise HTTPException(status_code=400, detail="This run has no findings to export yet.")

    rejected_by_competitor = {
        competitor_id: competitor_analysis.rejected_evidence(competitor_id)
        for competitor_id in {f["competitor_id"] for f in findings}
    }

    from services.reports.pdf_renderer import render_consolidated_competitor_report_pdf

    try:
        pdf_bytes = render_consolidated_competitor_report_pdf(run, findings, rejected_by_competitor)
    except Exception:
        logger.exception("Failed to render consolidated competitor report PDF for run %s", run_id)
        raise HTTPException(status_code=500, detail="Failed to generate the consolidated report PDF.")

    filename = f"competitor-analysis-{run.get('sequence_number') or run_id}-consolidated.pdf"

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/findings/{finding_id}/validate")
def validate_finding(finding_id: int, payload: dict, user: dict = Depends(require_permission("competitors.manage"))):
    existing = competitor_analysis.get_finding(finding_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Finding not found")
    ensure_project_visible(existing["project_id"], user)

    status = str((payload or {}).get("status") or "").strip().lower()
    finding = competitor_analysis.set_finding_validation(
        finding_id, status, str((payload or {}).get("notes") or "")
    )
    if not finding:
        raise HTTPException(status_code=400, detail="status must be pending, validated, or rejected.")
    return {"finding": finding}
