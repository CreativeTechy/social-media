"""The two background jobs: `run_media_job` and `run_claim_job`.

Both are queued by verify_api.py as FastAPI BackgroundTasks (run in the
threadpool) and report progress by writing `stage` and log lines onto their
`verification_requests` row, which the dashboard polls. A failure anywhere
ends the row as `failed` with a message safe to show the user and an
`error_code` the dashboard translates; optional signals that are unavailable
(no detector, no ffmpeg, external providers not requested, ...) are listed in
`result.unavailable` instead of failing the check.

External providers: each job builds a providers.ExternalUse from the row's
`use_external_providers` and asks it before every outbound call; each call
is recorded on the row's `external_calls` before it is made.
"""

from __future__ import annotations

import copy
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import config
import llm_client
from core.logging import reset_job_id, set_job_id
from ssrf_guard import UnsafeUrlError

from . import claims as claims_mod
from . import detectors, evidence, forensics, ingest, pages, providers, provenance, reverse_search, verdict, verify_store

logger = logging.getLogger(__name__)

GENERIC_FAILURE = "The check failed unexpectedly. Try again, or contact your administrator if it keeps failing."
EVIDENCE_SNIPPET_CHARS = 400


def _now():
    return datetime.now(timezone.utc)


class _Progress:
    def __init__(self, request_id):
        self.request_id = request_id

    def stage(self, name, message=None, code=None):
        verify_store.update_request(self.request_id, stage=name, status="running")
        if message:
            self.log(message, code=code)

    def log(self, message, code=None, **params):
        """`code` (+ `params`) names the line in the dashboard's `logs.*`
        translations; `message` stays as the English text on the raw row."""
        try:
            verify_store.append_log(self.request_id, message, code, params or None)
        except Exception:
            logger.warning("Could not append verification log line", exc_info=True)


def _finish(request_id, *, result, decision):
    verify_store.update_request(
        request_id, status="success", stage="done", result=result,
        verdict=decision.get("verdict"), confidence=decision.get("confidence"), completed_at=_now(),
    )


def _fail(request_id, message, code="failed"):
    verify_store.update_request(request_id, status="failed", stage="failed", error=message, error_code=code,
                                completed_at=_now())


def _external_use(request_id, opted_in: bool) -> providers.ExternalUse:
    return providers.ExternalUse(request_id, opted_in, recorder=verify_store.record_external_call)


def _visible_scope(user_id):
    """The requester's (user_id, project_ids) for visibility-scoped reads made
    on their behalf: None project_ids = no restriction (full access / reviewer)."""
    from services.auth import permissions_store, users_store
    from services.auth.authz import visible_project_ids_or_none

    user = users_store.get_user_by_id(user_id) if user_id is not None else None
    if not user:
        return user_id, []
    keys = permissions_store.user_permission_keys(user)
    if permissions_store.user_is_full_access(user) or "verify.review" in keys:
        return user_id, None
    return user_id, list(visible_project_ids_or_none(user) or [])


def storage_root() -> Path:
    return Path(config.VERIFY_STORAGE_DIR).resolve()


def thumb_path_for(sha256: str) -> Path:
    return Path(config.VERIFY_STORAGE_DIR) / sha256[:2] / f"{sha256}_thumb.jpg"


def inside_storage(path) -> Path | None:
    """`path` resolved, if it lies inside VERIFY_STORAGE_DIR; else None."""
    if not path:
        return None
    try:
        resolved = Path(path).resolve()
    except (OSError, ValueError):
        return None
    root = storage_root()
    return resolved if root in resolved.parents else None


# --- media ---------------------------------------------------------------------


def _media_from_asset(asset: dict) -> ingest.IngestedMedia:
    return ingest.IngestedMedia(
        sha256=asset["sha256"], mime=asset["mime"], media_type=asset["media_type"],
        size_bytes=asset.get("size_bytes") or 0, path=Path(asset["storage_path"]),
    )


def _register_asset(media: ingest.IngestedMedia):
    verify_store.upsert_media_asset(
        sha256=media.sha256, mime=media.mime, media_type=media.media_type,
        size_bytes=media.size_bytes, storage_path=str(media.path),
    )


def _detect_frames(paths: list[Path], provider: str) -> list[dict]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [r for r in pool.map(lambda p: detectors.detect_image(p, provider), paths) if r is not None]


def _no_fetch(urls):
    return [{"url": url} for url in urls]


def analyze_media(media: ingest.IngestedMedia, progress: _Progress, use: providers.ExternalUse, *,
                  request_id=None, scope=(None, [])) -> tuple[dict, dict]:
    """All media analysis for one stored file. Returns (result, decision)."""
    unavailable = []
    tmpdir = None
    try:
        progress.stage("forensics", "Reading metadata and Content Credentials", code="reading_metadata")
        markers = forensics.scan_raw_markers(media.path)
        c2pa = forensics.read_c2pa(media.path, media.mime)
        if c2pa.get("present") is None:
            unavailable.append("c2pa")
        metadata, probe, frames = None, None, []
        analysis_images: list[Path] = []
        if media.media_type == "image":
            metadata = forensics.read_image_metadata(media.path)
            analysis_images = [media.path]
        else:
            probe = forensics.probe_video(media.path)
            if not probe.get("available"):
                unavailable.append("ffmpeg")
                progress.log("ffmpeg is not installed - video frames can't be analyzed", code="no_ffmpeg")
            else:
                frames, tmpdir = forensics.extract_keyframes(media.path, probe.get("duration") or 0)
                analysis_images = [f["path"] for f in frames]
                progress.log(f"Extracted {len(frames)} keyframes", code="keyframes", total=len(frames))

        phash = forensics.dhash(analysis_images[0]) if analysis_images else None
        thumb = forensics.make_thumbnail(analysis_images[0], thumb_path_for(media.sha256)) if analysis_images else None
        verify_store.update_media_asset(media.sha256, phash=phash, thumb_path=str(thumb) if thumb else None)

        progress.stage("detect", "Running the AI-generation detector", code="detecting")
        detector = None
        provider = providers.detector_provider()
        if not provider or not use.allows(provider):
            unavailable.append("detector")
            progress.log("No AI detector is in use for this check - skipping", code="no_detector")
        elif analysis_images:
            use.record(provider, len(analysis_images))
            frame_results = _detect_frames(analysis_images, provider)
            detector = frame_results[0] if media.media_type == "image" and frame_results else detectors.aggregate_frames(frame_results)
            if detector and detector.get("error"):
                progress.log(f"Detector error: {detector['error']}", code="detector_error", error=detector["error"])

        progress.stage("trace", "Searching where this media appeared online", code="tracing")
        trace = None
        reverse = providers.reverse_search_provider()
        gate = {"google_vision": "google_vision", "serpapi": "serpapi_lens"}.get(reverse or "")
        if not gate or not use.allows(gate):
            unavailable.append("reverse_search")
            progress.log("No reverse image search is in use for this check - skipping", code="no_reverse_search")
        elif analysis_images:
            searched = analysis_images[: max(1, config.VERIFY_REVERSE_SEARCH_FRAMES)]
            source_url = media.source_url if media.media_type == "image" else None
            if gate == "serpapi_lens" and not source_url:
                trace = reverse_search.reverse_search(searched[0], None, reverse)  # an error result, no request
            else:
                use.record(gate, 1 if gate == "serpapi_lens" else len(searched))
                targets = searched[:1] if gate == "serpapi_lens" else searched
                trace = reverse_search.merge([reverse_search.reverse_search(p, source_url, reverse) for p in targets])
            found = len((trace or {}).get("pages") or [])
            progress.log(f"Found {found} pages with matching images", code="pages_found", total=found)
        fetch = _no_fetch
        if trace and trace.get("pages") and use.allows("page_fetch"):
            use.record("page_fetch", min(len(trace["pages"]), provenance.MAX_PAGES_TO_FETCH))
            fetch = pages.extract_pages
        prov = provenance.build_provenance(trace, origin=media.origin, fetch=fetch)
        previous = []
        try:
            user_id, project_ids = scope
            previous = [
                {"id": r["id"], "verdict": r.get("review_verdict") or r["verdict"], "created_at": r["created_at"]}
                for r in verify_store.find_requests_by_phash(phash, exclude_id=request_id, user_id=user_id,
                                                              project_ids=project_ids)
            ]
        except Exception:
            logger.warning("Earlier-check lookup failed", exc_info=True)

        progress.stage("verdict")
        signals = verdict.collect_media_signals(c2pa=c2pa, markers=markers, metadata=metadata, probe=probe, detector=detector)
        decision = verdict.decide_media(signals, detector)
        if prov.get("context_flag"):
            decision["context_flag"] = prov["context_flag"]

        result = {
            "media": {
                "mime": media.mime, "media_type": media.media_type, "size_bytes": media.size_bytes,
                "filename": media.filename, "source_url": media.source_url,
                "width": (metadata or probe or {}).get("width"), "height": (metadata or probe or {}).get("height"),
                "duration": (probe or {}).get("duration"), "has_thumbnail": bool(thumb),
                "frames": [{"t": f["t"]} for f in frames],
            },
            "origin": media.origin or None,
            "forensics": {"metadata": metadata, "video": probe, "c2pa": c2pa, "markers": markers, "phash": phash},
            "detector": detector,
            "provenance": prov,
            "previous_checks": previous,
            "signals": signals,
            "decision": decision,
            "unavailable": unavailable,
            "external": bool(use.opted_in),
        }
        return result, decision
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _explanation_input_media(result: dict) -> dict:
    prov = result.get("provenance") or {}
    return {
        "kind": "media",
        "media_type": (result.get("media") or {}).get("media_type"),
        "decision": result.get("decision"),
        "signals": result.get("signals"),
        "earliest_known_appearance": prov.get("earliest"),
        "trusted_appearances": prov.get("trusted_appearances"),
        "posted_by": result.get("origin"),
        "unavailable_signals": result.get("unavailable"),
    }


def _explanation_input_claim(result: dict) -> dict:
    claims = result.get("claims") or []
    return {
        "kind": "claim",
        "decision": result.get("decision"),
        "claims": [{k: c.get(k) for k in ("claim", "verdict", "confidence", "reasoning", "citations")} for c in claims],
        "evidence_titles": {e["id"]: [e.get("title"), e.get("domain"), e.get("rating")]
                            for c in claims for e in c.get("evidence") or []},
        "unavailable_sources": result.get("unavailable"),
    }


def localize_texts(result: dict, kind: str, language: str) -> dict | None:
    """The LLM-written texts of a finished result in one interface language:
    the summary and, for a claim check in a non-English language, the judge's
    (English) reasonings translated. Uses only the configured LLM. Coded
    fallback reasonings are left as None - the dashboard translates those
    itself. None when the model failed."""
    if kind == "media":
        return claims_mod.write_texts(_explanation_input_media(result), language)
    reasonings = None
    if language != "en":
        reasonings = [None if claims_mod.reasoning_code(c) else (c.get("reasoning") or None)
                      for c in result.get("claims") or []]
    return claims_mod.write_texts(_explanation_input_claim(result), language, reasonings)


def _store_texts(result: dict, language: str, texts: dict | None):
    result["summary"] = (texts or {}).get("summary")
    result["summary_language"] = language
    result["translations"] = {language: texts} if texts else {}


def result_from_cache(cached: dict, media: ingest.IngestedMedia, language: str) -> tuple[dict, dict]:
    """An earlier check's result on the same bytes, refitted to this request.

    The cache is keyed by file hash across every user, so only what was
    derived from the file itself (metadata, C2PA, detector, reverse-search
    hits) carries over. How *this* request supplied the file - its name, the
    link and post it came from - is this request's own, and so is the list of
    earlier checks on a similar picture (the earlier requester's list may
    name checks this user can't see; it is recomputed by the caller). The
    reuse flag depends on the post sharing the media, so it is recomputed
    against this request's post, and the summary is rewritten only when what
    it describes changed."""
    old = cached.get("result") or {}
    result = copy.deepcopy(old)
    origin = media.origin or None
    result["media"] = {**(old.get("media") or {}), "filename": media.filename, "source_url": media.source_url}
    result["origin"] = origin
    result["cached"] = True
    result["previous_checks"] = []

    prov = result.get("provenance")
    flag = provenance.context_flag(prov.get("earliest"), origin) if prov and prov.get("available") else None
    if prov:
        prov["context_flag"] = flag
    decision = dict(result.get("decision") or {
        "verdict": cached.get("verdict"), "confidence": cached.get("confidence"),
        "confidence_level": verdict.confidence_level(cached.get("confidence")),
    })
    decision.pop("context_flag", None)
    if flag:
        decision["context_flag"] = flag
    result["decision"] = decision

    if _explanation_input_media(result) != _explanation_input_media(old) or not result.get("translations"):
        _store_texts(result, language, localize_texts(result, "media", language))
    return result, decision


def run_media_job(request_id: int, url: str | None = None, language: str = "en"):
    progress = _Progress(request_id)
    token = set_job_id(f"verify-{request_id}")
    try:
        request = verify_store.get_request(request_id) or {}
        opted_in = bool(request.get("use_external_providers"))
        use = _external_use(request_id, opted_in)
        scope = _visible_scope(request.get("user_id"))
        if url:
            progress.stage("ingest", "Fetching the media", code="fetching_media")
            media = ingest.ingest_url(url, progress.log, use=use)
            _register_asset(media)
            verify_store.update_request(request_id, media_sha256=media.sha256, media_type=media.media_type)
            progress.log(f"Downloaded {media.media_type} ({media.size_bytes // 1024} KB)",
                         code=f"downloaded_{media.media_type}", kb=media.size_bytes // 1024)
        else:
            progress.stage("ingest", "Preparing the upload", code="preparing_upload")
            asset = verify_store.get_media_asset(request.get("media_sha256"))
            if not asset or not asset.get("storage_path"):
                _fail(request_id, "The uploaded file is no longer available. Upload it again.", "upload_missing")
                return
            media = _media_from_asset(asset)
            media.filename = request.get("input_ref") or ""

        cached = verify_store.find_cached_media_result(media.sha256, config.VERIFY_CACHE_DAYS, external=opted_in)
        if cached and cached["id"] != request_id:
            progress.log(f"Same file was checked recently (check #{cached['id']}) - reusing that result",
                         code="reused", id=cached["id"])
            result, decision = result_from_cache(cached, media, language)
            try:
                user_id, project_ids = scope
                phash = ((result.get("forensics") or {}).get("phash"))
                result["previous_checks"] = [
                    {"id": r["id"], "verdict": r.get("review_verdict") or r["verdict"], "created_at": r["created_at"]}
                    for r in verify_store.find_requests_by_phash(phash, exclude_id=request_id, user_id=user_id,
                                                                  project_ids=project_ids)
                ]
            except Exception:
                logger.warning("Earlier-check lookup failed", exc_info=True)
            verify_store.update_request(request_id, cached_from=cached["id"])
            # Served from cache: it costs no provider call, so it doesn't count toward the quota.
            verify_store.release_usage(request_id)
            _finish(request_id, result=result, decision=decision)
            return

        result, decision = analyze_media(media, progress, use, request_id=request_id, scope=scope)
        progress.stage("explain", "Writing the summary", code="writing_summary")
        _store_texts(result, language, localize_texts(result, "media", language))
        _finish(request_id, result=result, decision=decision)
        progress.log("Done", code="done")
    except ingest.LinkFetchNotAllowed as exc:
        _fail(request_id, str(exc), "external_not_allowed")
    except ingest.IngestError as exc:
        _fail(request_id, str(exc), "ingest_failed")
    except UnsafeUrlError as exc:
        _fail(request_id, str(exc), "unsafe_url")
    except Exception:
        logger.exception("Media verification %s failed", request_id)
        _fail(request_id, GENERIC_FAILURE)
    finally:
        reset_job_id(token)
        purge_expired_media()


# --- claims --------------------------------------------------------------------


def _slim_evidence(item: dict) -> dict:
    slim = {k: item.get(k) for k in ("id", "type", "url", "title", "domain", "date", "trusted", "rating",
                                     "publisher", "article_id")}
    slim["snippet"] = (item.get("snippet") or item.get("text") or "")[:EVIDENCE_SNIPPET_CHARS]
    return slim


def run_claim_job(request_id: int, text: str, language: str = "en", project_id: int | None = None):
    progress = _Progress(request_id)
    token = set_job_id(f"verify-{request_id}")
    try:
        request = verify_store.get_request(request_id) or {}
        opted_in = bool(request.get("use_external_providers"))
        use = _external_use(request_id, opted_in)
        _user_id, project_ids = _visible_scope(request.get("user_id"))
        if project_id is not None:
            # A check filed under a project searches that project only (the
            # route already checked the requester can see it).
            project_ids = [int(project_id)]

        progress.stage("decompose", "Identifying the checkable claims", code="finding_claims")
        parsed = claims_mod.decompose(text)
        progress.log(f"{len(parsed['claims'])} claim(s) to check", code="claims_found", total=len(parsed["claims"]))
        unavailable = [name for name in ("google_factcheck", "serpapi_web", "gdelt") if not use.allows(name)]

        results = []
        for index, item in enumerate(parsed["claims"], start=1):
            progress.stage("evidence")
            progress.log(f"Gathering evidence for claim {index}", code="gathering_evidence", n=index)
            items = evidence.gather(item["queries"], use=use, project_ids=project_ids,
                                    language=parsed.get("language"), log=progress.log)
            progress.stage("judge")
            progress.log(f"Weighing {len(items)} pieces of evidence for claim {index}", code="weighing_evidence",
                         n=index, total=len(items))
            judgment = claims_mod.judge(item["claim"], items)
            cited = {c["evidence_id"] for c in judgment["citations"]}
            results.append({
                "claim": item["claim"],
                "queries": item["queries"],
                **judgment,
                "confidence_level": verdict.confidence_level(judgment.get("confidence")),
                # Cited evidence first, then the rest, so the UI leads with what mattered.
                "evidence": [_slim_evidence(e) for e in sorted(items, key=lambda e: e["id"] not in cited)],
            })

        decision = verdict.aggregate_claims(results)
        result = {"input_language": parsed.get("language"), "claims": results, "decision": decision,
                  "unavailable": unavailable, "external": bool(use.opted_in)}
        progress.stage("explain", "Writing the summary", code="writing_summary")
        _store_texts(result, language, localize_texts(result, "claim", language))
        _finish(request_id, result=result, decision=decision)
        progress.log("Done", code="done")
    except llm_client.LLMError as exc:
        _fail(request_id, exc.user_message, "llm_unavailable")
    except Exception:
        logger.exception("Claim verification %s failed", request_id)
        _fail(request_id, GENERIC_FAILURE)
    finally:
        reset_job_id(token)


# --- retention ---------------------------------------------------------------


def remove_media_files(asset: dict) -> None:
    for key in ("storage_path", "thumb_path"):
        path = inside_storage(asset.get(key))
        if path is not None:
            path.unlink(missing_ok=True)
    verify_store.clear_media_paths(asset["sha256"])


def purge_expired_media():
    """Delete stored media nobody has checked within VERIFY_MEDIA_RETENTION_DAYS.
    Results stay; only the file (and thumbnail) goes."""
    try:
        expired = verify_store.expired_media_assets(config.VERIFY_MEDIA_RETENTION_DAYS)
    except Exception:
        logger.warning("Could not list expired verification media", exc_info=True)
        return
    for asset in expired or []:
        try:
            remove_media_files(asset)
        except Exception:
            logger.warning("Could not remove expired verification media", exc_info=True)
