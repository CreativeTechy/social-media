"""Process-wide logging configuration.

Every module gets its logger the normal way (`logging.getLogger(__name__)`)
and just logs - this module's only job is to configure *how* those records
are rendered (one dictConfig, applied once from main.py at startup) and to
carry three correlation ids through them:

- `request_id` - one per inbound HTTP request, set by main.py's middleware.
- `run_id` - one per analysis run, set by reanalyze_article() (the point
  where both the pipeline's worker threads and single-article background
  tasks actually execute) so it is present regardless of which caller
  started the work.
- `job_id` - one per in-memory background job that is not an analysis run
  (summary exports, the locations backfill), set inside the job's own thread
  and, for the backfill, again inside each pool worker.

Environment (read once at import, after config.py has loaded backend/.env):

- `LOG_LEVEL` (`INFO`) - root and uvicorn level.
- `LOG_FORMAT` (`text`, or `json`) - `json` renders one object per line for a
  log aggregator; the correlation ids become fields.
- `LOG_FILE` (unset) - also write to this file through a rotating handler
  (`LOG_FILE_MAX_MB`, default 10; `LOG_FILE_BACKUPS`, default 5). Unset means
  stdout only, which is what `podman compose logs` reads.

All three live in contextvars rather than being threaded through every function
signature. contextvars are not inherited by threads spawned directly (e.g.
concurrent.futures.ThreadPoolExecutor workers), so anything that fans work
out across threads must set the value again inside the worker itself -
reanalyze_article() does exactly that.
"""

from __future__ import annotations

import contextvars
import json
import logging
import logging.config
import os
from pathlib import Path

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
run_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("run_id", default="-")
job_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("job_id", default="-")


class _ContextFilter(logging.Filter):
    """Stamps every record with the current request_id/run_id/job_id."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.run_id = run_id_var.get()
        record.job_id = job_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Correlation ids that are unset ("-") are
    omitted rather than emitted as noise."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("request_id", "run_id", "job_id"):
            value = getattr(record, key, "-")
            if value != "-":
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def set_request_id(request_id: str | None) -> contextvars.Token:
    return request_id_var.set(request_id or "-")


def reset_request_id(token: contextvars.Token) -> None:
    request_id_var.reset(token)


def set_run_id(run_id: str | None) -> contextvars.Token:
    return run_id_var.set(run_id or "-")


def reset_run_id(token: contextvars.Token) -> None:
    run_id_var.reset(token)


def set_job_id(job_id: str | None) -> contextvars.Token:
    return job_id_var.set(job_id or "-")


def reset_job_id(token: contextvars.Token) -> None:
    job_id_var.reset(token)


LOG_LEVEL = (os.environ.get("LOG_LEVEL") or "INFO").strip().upper() or "INFO"
LOG_FORMAT = (os.environ.get("LOG_FORMAT") or "text").strip().lower()
LOG_FILE = (os.environ.get("LOG_FILE") or "").strip()


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        return default


# Third-party libraries that are chatty at DEBUG (per-request connection
# lines, model-loading progress) and would bury the app's own records when
# LOG_LEVEL=DEBUG. They stay at WARNING regardless of LOG_LEVEL.
_NOISY_LOGGERS = (
    "urllib3", "requests", "httpx", "httpcore", "huggingface_hub", "filelock",
    "transformers", "sentence_transformers", "PIL", "pytesseract", "matplotlib",
    "multipart", "asyncio",
)


def _build_config() -> dict:
    handlers = {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json" if LOG_FORMAT == "json" else "default",
            "filters": ["context"],
        },
    }
    if LOG_FILE:
        log_path = Path(LOG_FILE)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "formatter": "json" if LOG_FORMAT == "json" else "default",
            "filters": ["context"],
            "filename": str(log_path),
            "maxBytes": _int_env("LOG_FILE_MAX_MB", 10) * 1024 * 1024,
            "backupCount": _int_env("LOG_FILE_BACKUPS", 5),
            "encoding": "utf-8",
        }
    active = list(handlers)
    # uvicorn installs its own handlers on these loggers before main.py runs;
    # routing them through the same handlers keeps access/error lines in the
    # same format (and carrying the same request_id) as app logs.
    loggers = {
        name: {"handlers": active, "level": LOG_LEVEL, "propagate": False}
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
    }
    for name in _NOISY_LOGGERS:
        loggers[name] = {"level": "WARNING"}
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "context": {"()": _ContextFilter},
        },
        "formatters": {
            "default": {
                "format": (
                    "%(asctime)s %(levelname)s "
                    "[request_id=%(request_id)s run_id=%(run_id)s job_id=%(job_id)s] "
                    "%(name)s: %(message)s"
                ),
            },
            "json": {"()": JsonFormatter},
        },
        "handlers": handlers,
        "root": {"handlers": active, "level": LOG_LEVEL},
        "loggers": loggers,
    }


_configured = False


def configure_logging() -> None:
    """Idempotent: safe to call once at import time and again at startup."""
    global _configured
    logging.config.dictConfig(_build_config())
    _configured = True
