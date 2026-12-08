"""Locations-only backfill: run just the location stage over a project's
already-analyzed articles - one short LLM call each instead of the whole
stage pipeline a scope="all" analysis run would repeat.

A background job held in process memory, the same shape as
services/reports/summary_export_jobs.py (and relying on the same single
uvicorn process), rather than a pipeline_runs row: it produces no analysis
snapshot, so as a "run" it would show up as an empty, unselectable entry on
the dashboard's run picker. Its work set is every analyzed article with no
locations_extracted_at, so a cancelled or crashed backfill simply resumes
where it stopped the next time it is started.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import threading
import time
import uuid

import config
from core.logging import reset_job_id, set_job_id
from services.articles.analysis_defaults import FATAL_ANALYSIS_ERRORS
from services.geo import article_locations
from services.geo.geocoder import shared_geocoder

from services.common.stored_messages import encode, exception_message, message

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 60 * 60

_jobs: dict[str, dict] = {}
_lock = threading.Lock()


class _Cancelled(Exception):
    pass


class _Fatal(Exception):
    pass


def _purge_expired(now: float) -> None:
    for job_id in [jid for jid, job in _jobs.items()
                   if job["status"] != "running" and now - job["updated_at"] > JOB_TTL_SECONDS]:
        _jobs.pop(job_id, None)


def public_view(job: dict) -> dict:
    return {
        "job_id": job["id"],
        "project_id": job["project_id"],
        "status": job["status"],
        "total": job["total"],
        "done": job["done"],
        "located": job["located"],
        "failed": job["failed"],
        "places_resolved": job["places_resolved"],
        "error": job["error"],
        # A stop lands only once in-flight model calls return, so the page
        # needs to know one was asked for in the meantime.
        "cancel_requested": bool(job.get("cancel")),
    }


def _update(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job:
            job.update(fields, updated_at=time.monotonic())


def _record(job_id: str, result: dict) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job["done"] += 1
        if result.get("ok"):
            job["located"] += 1
            job["places_resolved"] += int(result.get("resolved") or 0)
        else:
            job["failed"] += 1
        job["updated_at"] = time.monotonic()


def active_job_for_project(project_id: int) -> dict | None:
    with _lock:
        for job in _jobs.values():
            if job["project_id"] == int(project_id) and job["status"] == "running":
                return public_view(job)
    return None


def get_job(job_id: str, *, project_id: int) -> dict | None:
    with _lock:
        _purge_expired(time.monotonic())
        job = _jobs.get(job_id)
        if not job or job["project_id"] != int(project_id):
            return None
        return public_view(job)


def cancel_job(job_id: str, *, project_id: int) -> bool:
    with _lock:
        job = _jobs.get(job_id)
        if not job or job["project_id"] != int(project_id):
            return False
        if job["status"] == "running":
            job["cancel"] = True
            job["updated_at"] = time.monotonic()
        return True


def _is_cancelled(job_id: str) -> bool:
    with _lock:
        job = _jobs.get(job_id)
        return bool(job and job.get("cancel"))


def _run(job_id: str, article_ids: list[int]) -> None:
    token = set_job_id(job_id)
    started = time.monotonic()
    try:
        _run_job(job_id, article_ids)
    finally:
        with _lock:
            job = dict(_jobs.get(job_id) or {})
        logger.info(
            "Location backfill %s in %.1fs: %s/%s done, %s located, %s failed",
            job.get("status", "ended"), time.monotonic() - started,
            job.get("done"), job.get("total"), job.get("located"), job.get("failed"),
        )
        reset_job_id(token)


def _run_job(job_id: str, article_ids: list[int]) -> None:
    logger.info("Location backfill started: %s articles", len(article_ids))
    geocoder = shared_geocoder()

    def locate(article_id: int) -> None:
        if _is_cancelled(job_id):
            raise _Cancelled()
        # Pool workers do not inherit the spawning thread's contextvars.
        token = set_job_id(job_id)
        try:
            try:
                result = article_locations.locate_article(article_id, geocoder=geocoder)
            except FATAL_ANALYSIS_ERRORS as exc:
                # Provider unusable - every remaining article would fail the
                # same way, same rule as an analysis run (pipeline.py). The
                # cancel flag stops the other workers' queued articles too,
                # and the recorded error keeps the job "failed" whichever
                # worker's exception surfaces first.
                with _lock:
                    job = _jobs.get(job_id)
                    if job:
                        job["cancel"] = True
                        # The provider's error, as a message the map page words.
                        job["fatal_error"] = encode(exception_message(exc))
                raise _Fatal(str(exc))
            except Exception as exc:
                logger.warning("Location backfill: article %s failed: %s", article_id, exc)
                result = {"ok": False, "error": str(exc)}
            _record(job_id, result)
        finally:
            reset_job_id(token)

    try:
        workers = max(1, int(config.ANALYSIS_CONCURRENCY))
        if workers == 1:
            for article_id in article_ids:
                locate(article_id)
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="locations") as pool:
                list(pool.map(locate, article_ids))
    except (_Cancelled, _Fatal):
        with _lock:
            fatal_error = (_jobs.get(job_id) or {}).get("fatal_error")
        if fatal_error:
            _update(job_id, status="failed", error=fatal_error)
        else:
            _update(job_id, status="cancelled")
    except Exception:
        logger.exception("Location backfill failed")
        _update(job_id, status="failed", error=encode(message("backfill_failed")))
    else:
        _update(job_id, status="done")
    # Whatever ended the job, the articles it did locate have new event
    # sites - regroup for them rather than leaving incidents stale until
    # the next analysis run.
    _recompute_incidents(job_id)


def _recompute_incidents(job_id: str) -> None:
    """New event sites move incidents (services/incidents), which group by
    place - regroup once the backfill is done. Best-effort: the backfill
    itself already succeeded."""
    with _lock:
        job = _jobs.get(job_id) or {}
        project_id, located = job.get("project_id"), job.get("located") or 0
    if project_id is None or not located:
        return
    try:
        from services.incidents.incidents import compute_project_incidents

        compute_project_incidents(project_id)
    except Exception:
        logger.exception("Location backfill %s: incident recompute failed", job_id)


def _spawn(job_id: str, article_ids: list[int]) -> None:
    threading.Thread(target=_run, args=(job_id, article_ids),
                     name=f"location-backfill-{job_id}", daemon=True).start()


def start_backfill(project_id: int, *, user_id=None) -> dict:
    """Start (or hand back the already-running) backfill for a project.
    Raises ValueError when there is no gazetteer to resolve against -
    every LLM call would be wasted."""
    existing = active_job_for_project(project_id)
    if existing:
        return existing
    if not article_locations.is_ready():
        raise ValueError("No gazetteer has been imported yet - run scripts/import_geo_gazetteer.py first.")
    article_ids = article_locations.articles_needing_locations(project_id)
    now = time.monotonic()
    job = {
        "id": uuid.uuid4().hex, "project_id": int(project_id), "user_id": user_id,
        "status": "running" if article_ids else "done", "total": len(article_ids), "done": 0,
        "located": 0, "failed": 0, "places_resolved": 0, "error": None, "cancel": False, "updated_at": now,
    }
    with _lock:
        _purge_expired(now)
        # Re-checked under the lock: two requests racing past the check at
        # the top must still produce one job.
        for other in _jobs.values():
            if other["project_id"] == int(project_id) and other["status"] == "running":
                return public_view(other)
        _jobs[job["id"]] = job
        view = public_view(job)
    if article_ids:
        _spawn(job["id"], article_ids)
    return view
