"""Background Export Summary jobs, so the Reports page can show what a slow
export is doing (generating the executive summary, translating N articles,
building the PDF) instead of one opaque spinner.

An export runs in a daemon thread, the same way pipeline.py runs analysis,
and the finished PDF is held in memory until it is downloaded or expires.
In-memory is enough because the backend runs as one uvicorn process; a job
does not survive a restart, and the dialog just reports it as gone.

Stage keys (the dashboard's reports.json `export.stages.*` translates them):
  collecting, executive_summary, translating_top_articles,
  translating_article_list, idea_comparisons, translating_idea_comparisons,
  predictions, comparison, map, rendering
(The Incidents page's PDF export runs here too: collecting,
translating_incidents, rendering - its own incidents.json `export.stages.*`.
So does the Events page's: collecting, translating_events, rendering -
events.json `export.stages.*`.)
"""

import logging
import threading
import time
import uuid

from core.logging import reset_job_id, set_job_id

logger = logging.getLogger(__name__)

JOB_TTL_SECONDS = 30 * 60

_jobs: dict[str, dict] = {}
_lock = threading.Lock()


def _purge_expired(now: float) -> None:
    for job_id in [jid for jid, job in _jobs.items() if now - job["updated_at"] > JOB_TTL_SECONDS]:
        _jobs.pop(job_id, None)


def public_view(job: dict) -> dict:
    return {
        "export_id": job["id"],
        "status": job["status"],
        "stage": job["stage"],
        "done": job["done"],
        "total": job["total"],
        "error": job["error"],
        "filename": job["filename"],
    }


def _update(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job:
            job.update(fields, updated_at=time.monotonic())


def start_export(*, project_id: int, user_id, work, dedupe_key: str | None = None) -> dict:
    """Runs `work(progress)` in a background thread and returns the new job's
    public view. `work` returns (pdf_bytes, filename); `progress(stage,
    done=None, total=None)` is what it calls as it moves through stages.
    With a `dedupe_key`, a job with the same key that the same user started
    for the same project and is still running is returned instead
    (`deduplicated: true`), so leaving the page and exporting again doesn't
    start a second copy of a slow export."""
    now = time.monotonic()
    job = {
        "id": uuid.uuid4().hex, "project_id": int(project_id), "user_id": user_id,
        "status": "running", "stage": "collecting", "done": None, "total": None,
        "error": None, "filename": None, "pdf": None, "updated_at": now,
        "dedupe_key": dedupe_key,
    }
    with _lock:
        _purge_expired(now)
        if dedupe_key is not None:
            for existing in _jobs.values():
                if (existing.get("dedupe_key") == dedupe_key and existing["status"] == "running"
                        and existing["project_id"] == int(project_id) and existing["user_id"] == user_id):
                    return {**public_view(existing), "deduplicated": True}
        _jobs[job["id"]] = job
        view = public_view(job)

    def progress(stage, done=None, total=None):
        _update(job["id"], stage=stage, done=done, total=total)

    def run():
        # A fresh thread starts with empty contextvars, so the job id has to
        # be set here for every log line the export emits to carry it.
        token = set_job_id(job["id"])
        started = time.monotonic()
        try:
            logger.info("Report summary export started for project %s", project_id)
            try:
                pdf_bytes, filename = work(progress)
            except Exception:
                logger.exception("Report summary export failed for project %s", project_id)
                _update(job["id"], status="failed", error="Failed to generate the report PDF.")
                return
            _update(job["id"], status="done", stage="done", done=None, total=None, pdf=pdf_bytes, filename=filename)
            logger.info(
                "Report summary export finished for project %s in %.1fs (%s bytes)",
                project_id, time.monotonic() - started, len(pdf_bytes or b""),
            )
        finally:
            reset_job_id(token)

    threading.Thread(target=run, name=f"report-export-{job['id']}", daemon=True).start()
    return view


def get_export(export_id: str, *, project_id: int, user_id) -> dict | None:
    """The job, only for the user and project that started it."""
    with _lock:
        _purge_expired(time.monotonic())
        job = _jobs.get(export_id)
        if not job or job["project_id"] != int(project_id) or job["user_id"] != user_id:
            return None
        return dict(job)
