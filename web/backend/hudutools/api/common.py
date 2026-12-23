"""What the public API and the worker API have in common."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from psycopg import errors

MAX_BODY = 4 * 1024 * 1024
log = logging.getLogger("hudutools.api")


async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    length = request.headers.get("content-length")
    if request.method not in ("GET", "HEAD", "OPTIONS", "DELETE") and (length is None or not length.isdigit() or int(length) > MAX_BODY):
        return JSONResponse({"detail": "Request body is missing a length or is too large"}, 413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def denied(_: Request, exc: errors.InsufficientPrivilege) -> JSONResponse:
    log.warning("database refused: %s", exc.diag.message_primary)
    return JSONResponse({"detail": "You are not allowed to do this"}, 403)


def bad_value(_: Request, exc: errors.DataError) -> JSONResponse:
    return JSONResponse({"detail": "One of the values is not valid"}, 422)


def harden(app: FastAPI) -> None:
    app.middleware("http")(guard)
    app.add_exception_handler(errors.InsufficientPrivilege, denied)  # type: ignore[arg-type]
    app.add_exception_handler(errors.DataError, bad_value)  # type: ignore[arg-type]
