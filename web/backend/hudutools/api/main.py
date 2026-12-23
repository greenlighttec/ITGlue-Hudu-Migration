from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .. import supabase
from ..config import ConfigError, env, is_production, secret
from . import auth, db, routes
from .common import harden
from .security import User, client_ip, limit


def check_captcha_is_on() -> None:
    """Supabase Auth checks the captcha at sign-in. This asks it without one: only when it refuses, captcha protection is really on."""
    if not is_production() or env("ALLOW_NO_CAPTCHA", "") == "yes":
        return
    problem = "or ALLOW_NO_CAPTCHA=yes when the sign-in page is not reachable from the internet"
    if not secret("turnstile_secret", required=False):
        raise ConfigError(f"Set the turnstile_secret secret, {problem}")
    try:
        supabase.public().auth("POST", "/token?grant_type=password", {"email": "captcha-check@example.com", "password": "x"})
    except supabase.SupabaseError as exc:
        if exc.code == "captcha_failed":
            return
        if exc.status >= 500 or exc.status == 429:
            raise ConfigError(f"Supabase Auth cannot be asked: {exc}") from exc
    raise ConfigError(f"Turn on captcha protection (Turnstile) in Supabase under Authentication, Attack Protection, {problem}")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    check_captcha_is_on()
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Hudu Tools API", version="1", lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in env("CORS_ORIGINS", "").split(",") if o.strip()], allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])


harden(app)

v1 = APIRouter(prefix="/api/v1")
v1.include_router(auth.router)
v1.include_router(routes.router)


@v1.get("/health", tags=["health"])
def health(request: Request) -> dict[str, str]:
    limit(f"health:{client_ip(request)}", 120, 60)
    return {"status": "ok"}


@v1.get("/openapi.json", include_in_schema=False)
def openapi(caller: User) -> dict[str, Any]:
    return app.openapi()


app.include_router(v1)
