"""Endpoints for migration containers. The token is bound to one run; RLS limits it to that run while it is running."""
from __future__ import annotations

import base64
import json
from typing import Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .. import crypto
from . import db
from .security import bearer

router = APIRouter(prefix="/worker", tags=["worker"])
TOKEN_TTL = 15 * 60
Count = Annotated[int, Field(ge=0, le=10**12)]
Text = Annotated[str, Field(max_length=4000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stage(Strict):
    name: str = Field(max_length=60)
    position: int
    title: str = Field(max_length=120)
    status: Literal["waiting", "running", "completed", "completed_with_issues", "failed", "skipped"]
    total: Count = 0
    done: Count = 0
    created: Count = 0
    updated: Count = 0
    matched: Count = 0
    skipped: Count = 0
    failed: Count = 0
    error: Text | None = None
    started_at: str | None = None
    finished_at: str | None = None


class Thread(Strict):
    name: str = Field(max_length=60)
    busy_seconds: float = Field(ge=0)
    cpu_seconds: float = Field(ge=0)
    itglue_calls: Count = 0
    hudu_calls: Count = 0
    bytes_in: Count = 0
    bytes_out: Count = 0
    items: Count = 0
    current_task: str | None = Field(None, max_length=200)


class Issue(Strict):
    dedupe_key: str = Field(max_length=300)
    severity: Literal["info", "warning", "error"]
    stage: str = Field(max_length=60)
    kind: str = Field(max_length=80)
    item: str | None = Field(None, max_length=500)
    company: str | None = Field(None, max_length=300)
    message: Text
    action: Text | None = None
    itglue_url: str | None = Field(None, max_length=1000)
    hudu_url: str | None = Field(None, max_length=1000)
    resolved: bool = False


class Progress(Strict):
    stages: list[Stage] = Field(default_factory=list, max_length=60)
    threads: list[Thread] = Field(default_factory=list, max_length=80)
    issues: list[Issue] = Field(default_factory=list, max_length=500)
    totals: dict[str, Any] = Field(default_factory=dict)
    checks: dict[str, Any] | None = None


class Finish(Strict):
    status: Literal["needs_input", "succeeded", "completed_with_issues", "failed", "cancelled"]
    error: Text | None = None


def current_run(request: Request) -> dict[str, Any]:
    try:
        return crypto.verify(bearer(request), "worker")
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, "Run token is not valid") from exc


Run = Annotated[dict[str, Any], Depends(current_run)]


def issue_token(run_id: str, attempt: int, ttl: int = TOKEN_TTL) -> str:
    return crypto.sign("worker", {"sub": run_id, "run_id": run_id, "attempt": attempt, "role": "run_worker"}, ttl)


def _running(conn: Any, claims: dict[str, Any]) -> dict[str, Any]:
    run = conn.execute("select * from app.runs").fetchone()  # RLS: only this run
    if not run or run["status"] != "running" or run["attempts"] != claims["attempt"]:
        raise HTTPException(409, "This run is no longer assigned to this container")
    return run


@router.get("/job")
def job(claims: Run) -> dict[str, Any]:
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
        connection = conn.execute("select id, hudu_url, itglue_region, hudu_key_enc, itglue_key_enc from app.connections").fetchone()
        issues = conn.execute("select dedupe_key from app.run_issues where not resolved").fetchall()
    if not connection["hudu_key_enc"] or not connection["itglue_key_enc"]:
        raise HTTPException(410, "The stored keys have expired")
    cid = connection["id"]
    return {"run_id": str(run["id"]), "mode": run["mode"], "options": run["options"], "hudu_url": connection["hudu_url"], "itglue_region": connection["itglue_region"],
            "hudu_key": crypto.decrypt(connection["hudu_key_enc"], f"connection:{cid}:hudu"),
            "itglue_key": crypto.decrypt(connection["itglue_key_enc"], f"connection:{cid}:itglue"),
            "volume_key": base64.b64encode(crypto.volume_key(cid)).decode(), "open_issues": [i["dedupe_key"] for i in issues], "token": issue_token(str(run["id"]), claims["attempt"])}


UPSERT_STAGE = """insert into app.run_stages (run_id, tenant_id, name, position, title, status, total, done, created, updated, matched, skipped, failed, error, started_at, finished_at)
  values (%(run_id)s, %(tenant_id)s, %(name)s, %(position)s, %(title)s, %(status)s, %(total)s, %(done)s, %(created)s, %(updated)s, %(matched)s, %(skipped)s, %(failed)s, %(error)s, %(started_at)s, %(finished_at)s)
  on conflict (run_id, name) do update set position = excluded.position, title = excluded.title, status = excluded.status, total = excluded.total, done = excluded.done, created = excluded.created,
    updated = excluded.updated, matched = excluded.matched, skipped = excluded.skipped, failed = excluded.failed, error = excluded.error, started_at = excluded.started_at, finished_at = excluded.finished_at"""
UPSERT_THREAD = """insert into app.run_threads (run_id, tenant_id, attempt, name, busy_seconds, cpu_seconds, itglue_calls, hudu_calls, bytes_in, bytes_out, items, current_task)
  values (%(run_id)s, %(tenant_id)s, %(attempt)s, %(name)s, %(busy_seconds)s, %(cpu_seconds)s, %(itglue_calls)s, %(hudu_calls)s, %(bytes_in)s, %(bytes_out)s, %(items)s, %(current_task)s)
  on conflict (run_id, attempt, name) do update set busy_seconds = excluded.busy_seconds, cpu_seconds = excluded.cpu_seconds, itglue_calls = excluded.itglue_calls, hudu_calls = excluded.hudu_calls,
    bytes_in = excluded.bytes_in, bytes_out = excluded.bytes_out, items = excluded.items, current_task = excluded.current_task, updated_at = now()"""
UPSERT_ISSUE = """insert into app.run_issues (run_id, tenant_id, dedupe_key, severity, stage, kind, item, company, message, action, itglue_url, hudu_url, resolved)
  values (%(run_id)s, %(tenant_id)s, %(dedupe_key)s, %(severity)s, %(stage)s, %(kind)s, %(item)s, %(company)s, %(message)s, %(action)s, %(itglue_url)s, %(hudu_url)s, %(resolved)s)
  on conflict (run_id, dedupe_key) do update set severity = excluded.severity, message = excluded.message, action = excluded.action, hudu_url = excluded.hudu_url, resolved = excluded.resolved"""
RESOLVE_ISSUE = "update app.run_issues set resolved = true where dedupe_key = %(dedupe_key)s"


@router.post("/progress")
def progress(body: Progress, claims: Run) -> dict[str, Any]:
    """Batched progress. Returns a fresh token and whether the user asked to stop."""
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
        ids = {"run_id": run["id"], "tenant_id": run["tenant_id"]}
        for stage in body.stages:
            conn.execute(UPSERT_STAGE, {**stage.model_dump(), **ids})
        attempt = _thread_attempt(run)
        for thread in body.threads:
            conn.execute(UPSERT_THREAD, {**thread.model_dump(), **ids, "attempt": attempt})
        for issue in body.issues:
            conn.execute(RESOLVE_ISSUE if issue.resolved else UPSERT_ISSUE, {**issue.model_dump(), **ids})
        conn.execute("update app.runs set heartbeat_at = now(), totals = %s, checks = coalesce(%s, checks) where id = %s",
                     (json.dumps(body.totals), json.dumps(body.checks) if body.checks is not None else None, run["id"]))
    return {"cancel_requested": run["cancel_requested"], "token": issue_token(claims["run_id"], claims["attempt"])}


def _thread_attempt(run: dict[str, Any]) -> int:
    """`attempts` restarts at 1 when a user resumes, so the cost rows are keyed by the container start time instead."""
    return int(run["started_at"].timestamp())


@router.post("/finish", status_code=204)
def finish(body: Finish, claims: Run) -> None:
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
        conn.execute("update app.runs set status = %s, error = %s, heartbeat_at = now(), finished_at = now() where id = %s", (body.status, body.error, run["id"]))
