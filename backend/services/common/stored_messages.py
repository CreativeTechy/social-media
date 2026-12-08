"""Messages saved in a text column that a page shows to the user.

A document's `extraction_error`/`articles_error`, an analysis run's
`message`/`error`, a competitor analysis run's `error`, an evidence
generation's `error` and a locations backfill job's `error` are written by
background work and read back later, by whoever opens the page, in whatever
language their interface is in. So they are not stored as English sentences:
each is a JSON message,

    {"code": "doc_part_failed", "params": {"part": 3}, "cause": {...}}

or a JSON list of them, which the dashboard words in the interface language
through its `errors` catalog (dashboard/src/lib/storedMessage.js,
i18n/locales/*/errors.json) - `params` are interpolated and `cause`, itself a
message, is worded first and interpolated as `{{cause}}`. Rows written before
this, still plain English, are shown as they are.

`articles.analysis_error` keeps its own older convention instead - a bare
code with an optional `: detail` ("model_unavailable", "invalid_json: ...",
"save_failed") - which the same dashboard helper also words; see
`exception_code()`.

An exception's own text is only ever kept as `error_detail`'s `detail` param
(shown as written - a PDF library's message has no translation), and never
for a database error, whose text means nothing to a user.
"""

from __future__ import annotations

import json
import logging

from services.common.api_errors import CodedError, is_database_error

logger = logging.getLogger(__name__)

MAX_DETAIL_CHARS = 1000


def message(code: str, params: dict | None = None, cause: dict | str | None = None) -> dict:
    msg: dict = {"code": code}
    if params:
        msg["params"] = params
    if cause:
        msg["cause"] = cause
    return msg


def encode(*messages: dict | None) -> str | None:
    """One message as a JSON object, several as a JSON list, none as None
    (the column's "no error")."""
    kept = [m for m in messages if m]
    if not kept:
        return None
    return json.dumps(kept[0] if len(kept) == 1 else kept, ensure_ascii=False)


def encode_list(messages: list[dict]) -> str | None:
    return encode(*messages)


def _provider_code(exc: BaseException) -> str | None:
    """llm_client.LLMError's stable code (errors.json words every one).
    Duck-typed so this module doesn't import the LLM client."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code and hasattr(exc, "user_message"):
        return code
    return None


def exception_message(exc: BaseException) -> dict:
    if isinstance(exc, CodedError):
        return message(exc.code, exc.params)
    code = _provider_code(exc)
    if code:
        return message(code)
    if is_database_error(exc):
        return message("database_error")
    detail = str(exc).strip()[:MAX_DETAIL_CHARS]
    return message("error_detail", {"detail": detail}) if detail else message("unknown")


def exception_code(exc: BaseException, prefix: str | None = None) -> str:
    """An `articles.analysis_error` value: the provider's error code, or
    `database_error`, else `prefix` (default `analysis_failed`) plus the
    exception's text as its detail."""
    code = _provider_code(exc)
    if code:
        return code
    if is_database_error(exc):
        return "database_error"
    detail = str(exc).strip()[:MAX_DETAIL_CHARS]
    head = prefix or "analysis_failed"
    return f"{head}: {detail}" if detail else head


def decode(text: str | None):
    """The stored message(s), or None for a plain-text value (an older row)."""
    if not isinstance(text, str) or text[:1] not in "{[":
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    items = value if isinstance(value, list) else [value]
    if items and all(isinstance(item, dict) and isinstance(item.get("code"), str) for item in items):
        return value
    return None
