"""RFC 9457 problem+json errors, and mapping of Postgres errors raised by the
database's own rules (RLS, triggers, constraints) to HTTP statuses."""

from __future__ import annotations

import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status: int, title: str, detail: str | None = None, *, type_: str = "about:blank",
                 headers: dict[str, str] | None = None, **extra: object) -> None:
        super().__init__(detail or title)
        self.status, self.title, self.detail, self.type, self.headers, self.extra = (
            status, title, detail, type_, headers or {}, extra)


def not_found(what: str) -> ApiError:
    return ApiError(404, "Not found", f"{what} not found or not visible to you")


def forbidden(detail: str) -> ApiError:
    return ApiError(403, "Forbidden", detail)


def conflict(detail: str, **extra: object) -> ApiError:
    return ApiError(409, "Conflict", detail, **extra)


def unprocessable(detail: str, **extra: object) -> ApiError:
    return ApiError(422, "Unprocessable", detail, **extra)


def _problem(status: int, title: str, detail: str | None, request: Request, type_: str = "about:blank",
             headers: dict[str, str] | None = None, **extra: object) -> JSONResponse:
    body = {"type": type_, "title": title, "status": status, "detail": detail,
            "instance": str(request.url.path), **extra}
    rid = getattr(request.state, "request_id", None)
    if rid:
        body["request_id"] = str(rid)
    from fastapi.encoders import jsonable_encoder

    return JSONResponse(jsonable_encoder(body), status_code=status, media_type="application/problem+json",
                        headers=headers)


# SQLSTATE class/code -> HTTP
_PG_STATUS = {
    "42501": (403, "Forbidden"),           # insufficient_privilege, RLS violation, immutable rows
    "23514": (409, "Rule violation"),      # check_violation (state machine, lock checks, ...)
    "23505": (409, "Already exists"),      # unique_violation
    "23503": (422, "Invalid reference"),   # foreign_key_violation
    "23502": (422, "Missing value"),       # not_null_violation
    "22P02": (422, "Invalid input"),       # invalid_text_representation
    "02000": (404, "Not found"),           # no_data_found
    "55P03": (409, "Locked"),              # lock_not_available
    "40001": (409, "Retry"),               # serialization_failure
}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):  # noqa: ANN202
        return _problem(exc.status, exc.title, exc.detail, request, exc.type, exc.headers, **exc.extra)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):  # noqa: ANN202
        return _problem(422, "Invalid request", "request body or parameters failed validation", request,
                        errors=[{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()])

    @app.exception_handler(psycopg.Error)
    async def _pg(request: Request, exc: psycopg.Error):  # noqa: ANN202
        code = exc.sqlstate or ""
        status, title = _PG_STATUS.get(code, (None, None))
        if status is None:
            log.exception("database error %s", code)
            return _problem(500, "Database error", None, request)
        msg = exc.diag.message_primary if exc.diag else str(exc)
        if code == "42501" and "row-level security" in (msg or ""):
            msg = "you do not have access to this record"
        return _problem(status, title, msg, request, sqlstate=code)
