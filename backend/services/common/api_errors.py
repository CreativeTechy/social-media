"""Stable, parameterized API error codes.

Existing endpoints raise `HTTPException(status_code=..., detail="Some English
sentence.")` throughout this codebase, and that stays as-is - retrofitting
every call site would be a large, unrelated change and would risk breaking
whatever already parses those plain-string responses (CLAUDE.md: "Maintain
backward compatibility with existing API responses where required"). This
module is additive: new endpoints that need to be localizable on the frontend
(starting with locale validation - see services/i18n/locales.py) raise
`api_error()` instead, which puts a stable machine-readable `code` plus
interpolation `params` in `detail` rather than a hardcoded English message.
main.py's global HTTPException handler already reshapes every raised
exception's `detail` into `{"error": detail}` on the wire - api_error()'s
`{code, params}` dict rides inside that existing envelope unchanged, so the
client sees `{"error": {"code": ..., "params": {...}}}`. The frontend's
error-code catalog (dashboard/src/lib/apiError.js) translates `code` with
`params` interpolated in; a client that doesn't recognize the code can still
fall back to showing it plus the raw params.

Never put `str(exc)` of a database (or any unexpected) exception in a
response: it is Postgres' own English text (constraint names, SQL detail),
unreadable to a user and untranslatable. Log it and send a code instead -
`unique_violation()` tells a duplicate-value conflict apart so the route can
name the field that clashed. An error saved for a page to show later (a run's
or a document's) goes through services/common/stored_messages.py instead.
"""

from __future__ import annotations

from fastapi import HTTPException


def api_error(status_code: int, code: str, params: dict | None = None) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "params": params or {}})


def error_body(code: str, params: dict | None = None) -> dict:
    """The same `{code, params}` shape for the routes that report a failure
    as a 200 `{"error": ...}` body instead of raising."""
    return {"code": code, "params": params or {}}


class CodedError(ValueError):
    """A ValueError a service raises for a rule the user broke, carrying the
    api_error() code (and params) the route should send. `str()` stays the
    English sentence, so logs and older callers that read it are unchanged."""

    def __init__(self, code: str, message: str, params: dict | None = None):
        super().__init__(message)
        self.code = code
        self.params = params or {}


def api_error_from(exc: Exception, status_code: int = 400) -> HTTPException:
    """api_error() for a CodedError; a plain ValueError (a message written
    for people, not a database's) keeps its text."""
    if isinstance(exc, CodedError):
        return api_error(status_code, exc.code, exc.params)
    return HTTPException(status_code=status_code, detail=str(exc))


_DATABASE_MODULES = {"psycopg", "psycopg_pool"}


def _exception_chain(exc: BaseException | None):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def is_database_error(exc: BaseException | None) -> bool:
    """True when `exc` is, or wraps (`raise ... from`), a psycopg/pool error."""
    return any(type(e).__module__.split(".")[0] in _DATABASE_MODULES for e in _exception_chain(exc))


def unique_violation(exc: BaseException | None) -> str | None:
    """The constraint name when `exc` (or what it wraps) is a Postgres
    unique violation (SQLSTATE 23505), else None. An empty string means a
    unique violation whose constraint Postgres didn't name."""
    for e in _exception_chain(exc):
        if getattr(e, "sqlstate", None) == "23505":
            diag = getattr(e, "diag", None)
            return str(getattr(diag, "constraint_name", None) or "")
    return None
