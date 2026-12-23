"""The worker API: a separate service without a public address. It is the only one next to the launcher that holds the Supabase secret key,
and it uses it for nothing but links to files of the run that asks."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import supabase
from . import db, worker_routes
from .common import harden


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its messages would contain the signed links
    supabase.admin()
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Hudu Tools worker API", version="1", lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
harden(app)


@app.exception_handler(supabase.SupabaseError)
def storage_problem(_: Request, exc: supabase.SupabaseError) -> JSONResponse:
    logging.getLogger("hudutools.worker_api").error("Storage: %s", exc)
    return JSONResponse({"detail": "Storage did not accept this"}, 404 if exc.status in (400, 404) else 502)


app.include_router(worker_routes.router)


@app.get("/health")
def health() -> dict[str, str]:
    with db.tx("run_worker") as conn:
        if not conn.execute("select 1 as ok").fetchone():
            raise HTTPException(503)
    return {"status": "ok"}
