from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from psycopg import errors

from ..config import ConfigError, env, is_production, secret
from . import auth, db, routes, worker_routes
from .security import User, client_ip, limit

MAX_BODY = 4 * 1024 * 1024
log = logging.getLogger("hudutools.api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if is_production() and not secret("turnstile_secret", required=False) and env("ALLOW_NO_CAPTCHA", "") != "yes":
        raise ConfigError("Set the turnstile_secret secret, or ALLOW_NO_CAPTCHA=yes when the sign-in page is not reachable from the internet")
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Hudu Tools API", version="1", lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in env("CORS_ORIGINS", "").split(",") if o.strip()], allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])


@app.middleware("http")
async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    length = request.headers.get("content-length")
    if request.method not in ("GET", "HEAD", "OPTIONS", "DELETE") and (length is None or not length.isdigit() or int(length) > MAX_BODY):
        return JSONResponse({"detail": "Request body is missing a length or is too large"}, 413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(errors.InsufficientPrivilege)
def denied(_: Request, exc: errors.InsufficientPrivilege) -> JSONResponse:
    log.warning("database refused: %s", exc.diag.message_primary)
    return JSONResponse({"detail": "You are not allowed to do this"}, 403)


@app.exception_handler(errors.DataError)
def bad_value(_: Request, exc: errors.DataError) -> JSONResponse:
    return JSONResponse({"detail": "One of the values is not valid"}, 422)


v1 = APIRouter(prefix="/api/v1")
v1.include_router(auth.router)
v1.include_router(routes.router)
v1.include_router(worker_routes.router)


@v1.get("/health", tags=["health"])
def health(request: Request) -> dict[str, str]:
    limit(f"health:{client_ip(request)}", 120, 60)
    return {"status": "ok"}


@v1.get("/openapi.json", include_in_schema=False)
def openapi(caller: User) -> dict[str, Any]:
    return app.openapi()


app.include_router(v1)
