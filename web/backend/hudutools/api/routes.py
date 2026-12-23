"""The public REST API. The web page, integrations and MCP clients all use these same endpoints."""
from __future__ import annotations

import csv
import gzip
import io
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from psycopg import errors, sql
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .. import crypto, supabase
from ..config import env_int
from ..options import RunOptions
from . import db
from .crud import Resource, add_reads
from .probe import probe
from .security import API_KEY_PREFIX, Caller, User, check_hudu_url, limit, owner_tenant, require, require_step_up

router = APIRouter()
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=500, pattern=r"^[\x21-\x7e]+$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectionTest(Body):
    hudu_url: str = Field(max_length=300)
    hudu_key: Key
    itglue_region: Literal["us", "eu", "au"] = "us"
    itglue_key: Key


class ConnectionNew(ConnectionTest):
    tenant_id: uuid.UUID
    name: Name


class ConnectionKeys(Body):
    hudu_key: Key
    itglue_key: Key


class RunNew(Body):
    connection_id: uuid.UUID
    name: Name
    options: RunOptions = RunOptions()


class RunStart(Body):
    options: RunOptions | None = None


class IssuePatch(Body):
    resolved: bool


class ApiKeyNew(Body):
    tenant_id: uuid.UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    scopes: list[Literal["read", "connections:write", "runs:write"]] = Field(default=["read"], min_length=1, max_length=3)
    expires_in_days: int = Field(90, ge=1, le=365)


TENANTS = Resource("tenants", ("id", "name", "max_parallel_runs", "max_threads", "thread_hour_rate", "currency", "created_at"), ("name", "id"))
CONNECTIONS = Resource("connections", ("id", "tenant_id", "created_by", "name", "hudu_url", "itglue_region", "keys_expire_at", "created_at"),
                       ("-created_at", "id"), ("tenant_id",), ("name", "hudu_url"))
RUNS = Resource("runs", ("id", "tenant_id", "connection_id", "created_by", "name", "status", "mode", "options", "checks", "totals", "error", "attempts",
                         "cancel_requested", "thread_hour_rate", "currency", "heartbeat_at", "created_at", "started_at", "finished_at"),
                ("-created_at", "id"), ("tenant_id", "connection_id", "status"), ("name",))
STAGES = Resource("run_stages", ("run_id", "name", "position", "title", "status", "total", "done", "created", "updated", "matched", "skipped", "failed",
                                 "error", "started_at", "finished_at"), ("position", "name"), ("status",))
THREADS = Resource("run_thread_costs", ("run_id", "attempt", "name", "busy_seconds", "cpu_seconds", "itglue_calls", "hudu_calls", "bytes_in", "bytes_out",
                                        "items", "current_task", "updated_at", "cost", "currency"), ("attempt", "name"), ("attempt",))
ISSUES = Resource("run_issues", ("id", "run_id", "severity", "stage", "kind", "item", "company", "message", "action", "itglue_url", "hudu_url", "resolved", "created_at"),
                  ("resolved", "id"), ("severity", "stage", "kind", "company", "resolved"), ("item", "company", "message"))
API_KEYS = Resource("api_keys", ("id", "tenant_id", "created_by", "name", "prefix", "scopes", "expires_at", "last_used_at", "revoked_at", "created_at"),
                    ("-created_at", "id"), ("tenant_id",), ("name",))
ITEMS = Resource("items", ("kind", "itg_id", "hudu_type", "hudu_id", "company_id", "name", "url", "origin", "updated_at"), ("kind", "name", "itg_id"),
                 ("kind", "hudu_type", "origin", "company_id", "itg_id"), ("name",))
LOGS = Resource("run_logs", ("run_id", "attempt", "bytes", "updated_at"), ("-attempt",))
AUDIT = Resource("audit_log", ("id", "tenant_id", "actor", "action", "target", "detail", "ip", "created_at"), ("-id",), ("tenant_id", "action"), ("action", "target"))

add_reads(router, "/tenants", TENANTS, tag="tenants")
add_reads(router, "/connections", CONNECTIONS, tag="connections")
add_reads(router, "/runs", RUNS, tag="runs")
add_reads(router, "/runs/{id}/stages", STAGES, tag="runs", parent="run_id", get=False)
add_reads(router, "/runs/{id}/threads", THREADS, tag="runs", parent="run_id", get=False)
add_reads(router, "/runs/{id}/issues", ISSUES, tag="runs", parent="run_id", get=False)
add_reads(router, "/runs/{id}/logs", LOGS, tag="runs", parent="run_id", get=False)
add_reads(router, "/connections/{id}/items", ITEMS, tag="connections", parent="connection_id", get=False)
add_reads(router, "/api-keys", API_KEYS, tag="api keys", get=False)
add_reads(router, "/audit", AUDIT, tag="audit", get=False)

TOOLS = [
    {"id": "itglue-migration", "name": "Move IT Glue into Hudu", "available": True,
     "description": "Companies, configurations, contacts, flexible assets, documents, passwords, attachments and related items.",
     "needs": ["Hudu address and API key", "IT Glue API key"]},
]


@router.get("/tools", tags=["tools"])
def tools(caller: User) -> dict[str, Any]:
    return {"items": TOOLS, "total": len(TOOLS)}


@router.get("/options-schema", tags=["runs"])
def options_schema(caller: User) -> dict[str, Any]:
    """JSON schema of the migration options, with titles, help and defaults."""
    return RunOptions.model_json_schema()


# ---------- connections ----------
@router.post("/connections/test", tags=["connections"])
def test_connection(body: ConnectionTest, caller: User) -> dict[str, Any]:
    """Checks both keys live and lists the IT Glue organizations. Stores nothing."""
    require(caller, "connections:write")
    limit(f"probe:{caller.user_id}", 20, 300)
    return probe(check_hudu_url(body.hudu_url), body.hudu_key, body.itglue_region, body.itglue_key)


def _sealed(connection_id: Any, hudu_key: str, itglue_key: str) -> dict[str, Any]:
    return {"hudu_key_enc": crypto.encrypt(hudu_key, f"connection:{connection_id}:hudu"),
            "itglue_key_enc": crypto.encrypt(itglue_key, f"connection:{connection_id}:itglue"),
            "keys_expire_at": datetime.now(UTC) + timedelta(days=env_int("KEY_RETENTION_DAYS", 14)), "data_deleted_at": None}


@router.post("/connections", status_code=201, tags=["connections"])
def create_connection(body: ConnectionNew, caller: User) -> dict[str, Any]:
    require(caller, "connections:write")
    new_id = uuid.uuid4()
    with caller.tx() as conn:
        row = CONNECTIONS.insert(conn, {"id": new_id, "tenant_id": body.tenant_id, "created_by": caller.user_id, "name": body.name,
                                        "hudu_url": check_hudu_url(body.hudu_url), "itglue_region": body.itglue_region, **{k: v for k, v in _sealed(new_id, body.hudu_key, body.itglue_key).items() if v}})
        db.audit(conn, "connection.created", tenant_id=body.tenant_id, actor=caller.user_id, target=new_id, ip=caller.ip)
    return row


@router.put("/connections/{id}/keys", tags=["connections"])
def replace_keys(id: uuid.UUID, body: ConnectionKeys, caller: User) -> dict[str, Any]:
    """Stores new keys. Existing keys can be replaced but never read back."""
    require(caller, "connections:write")
    with caller.tx() as conn:
        row = CONNECTIONS.update(conn, id, _sealed(id, body.hudu_key, body.itglue_key))
        if not row:
            raise HTTPException(404, "Not found")
        db.audit(conn, "connection.keys_replaced", tenant_id=row["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip)
    return row


@router.delete("/connections/{id}/keys", tags=["connections"])
def forget_keys(id: uuid.UUID, caller: User) -> dict[str, Any]:
    """Deletes the stored keys now. The copy of the IT Glue data is removed within minutes. Which item became which stays."""
    require(caller, "connections:write")
    with caller.tx() as conn:
        active = conn.execute("select 1 from app.runs where connection_id = %s and status in ('queued', 'running')", (id,)).fetchone()
        if active:
            raise HTTPException(409, "A migration is using these keys. Stop it first")
        row = CONNECTIONS.update(conn, id, {"hudu_key_enc": None, "itglue_key_enc": None, "keys_expire_at": datetime.now(UTC)})
        if not row:
            raise HTTPException(404, "Not found")
        db.audit(conn, "connection.keys_deleted", tenant_id=row["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip)
    return row


# ---------- runs ----------
def _check_options(options: RunOptions, tenant: dict[str, Any]) -> str:
    if not options.backup_confirmed:
        raise HTTPException(422, "Confirm that you have a current Hudu backup")
    if options.itglue_threads + options.hudu_threads > tenant["max_threads"]:
        raise HTTPException(422, f"This tenant may use at most {tenant['max_threads']} threads in total")
    return options.model_dump_json()


@router.post("/runs", status_code=201, tags=["runs"])
def create_run(body: RunNew, caller: User) -> dict[str, Any]:
    """Queues the start checks. With autopilot on, the migration follows without another call when they pass."""
    require(caller, "runs:write")
    with caller.tx() as conn:
        connection = CONNECTIONS.get(conn, body.connection_id)
        tenant = TENANTS.get(conn, connection["tenant_id"])
        if connection["keys_expire_at"] <= datetime.now(UTC):
            raise HTTPException(409, "The stored keys have expired. Enter them again")
        try:
            row = RUNS.insert(conn, {"tenant_id": tenant["id"], "connection_id": body.connection_id, "created_by": caller.user_id, "name": body.name,
                                     "options": _check_options(body.options, tenant), "mode": "check",
                                     "thread_hour_rate": tenant["thread_hour_rate"], "currency": tenant["currency"]})
        except errors.UniqueViolation as exc:
            raise HTTPException(409, "This connection already has a migration in progress") from exc
        db.audit(conn, "run.created", tenant_id=tenant["id"], actor=caller.user_id, target=row["id"], ip=caller.ip)
    return row


def _change(caller: Caller, id: uuid.UUID, action: str, allowed: tuple[str, ...], values: dict[str, Any], problem: str) -> dict[str, Any]:
    require(caller, "runs:write")
    with caller.tx() as conn:
        current = RUNS.get(conn, id)
        try:
            row = RUNS.update(conn, id, values, only_if=sql.SQL("status = any({})").format(sql.Literal(list(allowed))))
        except errors.UniqueViolation as exc:
            raise HTTPException(409, "This connection already has a migration in progress") from exc
        if not row:
            raise HTTPException(409, problem)
        db.audit(conn, f"run.{action}", tenant_id=current["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip)
    return row


@router.post("/runs/{id}/start", tags=["runs"])
def start_run(id: uuid.UUID, body: RunStart, caller: User) -> dict[str, Any]:
    """Starts, resumes or repeats a migration. Finished items are kept; only missing and failed ones are done."""
    values: dict[str, Any] = {"status": "queued", "mode": "migrate", "attempts": 0, "error": None, "finished_at": None, "cancel_requested": False}
    with caller.tx() as conn:
        run = RUNS.get(conn, id)
        tenant = TENANTS.get(conn, run["tenant_id"])
        keys = CONNECTIONS.get(conn, run["connection_id"])["keys_expire_at"]
    if keys <= datetime.now(UTC):
        raise HTTPException(409, "The stored keys have expired. Enter them again")
    if body.options:
        values["options"] = _check_options(body.options, tenant)
    return _change(caller, id, "started", ("needs_input", "failed", "cancelled", "completed_with_issues", "succeeded"), values, "This migration is already in progress")


@router.post("/runs/{id}/cancel", tags=["runs"])
def cancel_run(id: uuid.UUID, caller: User) -> dict[str, Any]:
    """Stops after the items in progress. It can be resumed."""
    with caller.tx() as conn:
        running = RUNS.get(conn, id)["status"] == "running"
    if running:
        return _change(caller, id, "cancel_requested", ("running",), {"cancel_requested": True}, "This migration is not running")
    return _change(caller, id, "cancelled", ("queued", "needs_input"), {"status": "cancelled", "finished_at": datetime.now(UTC)}, "This migration has already ended")


@router.patch("/runs/{id}/issues/{issue_id}", tags=["runs"])
def patch_issue(id: uuid.UUID, issue_id: int, body: IssuePatch, caller: User) -> dict[str, Any]:
    require(caller, "runs:write")
    with caller.tx() as conn:
        row = ISSUES.update(conn, issue_id, {"resolved": body.resolved}, only_if=sql.SQL("run_id = {}").format(sql.Literal(id)))
    if not row:
        raise HTTPException(404, "Not found")
    return row


def _csv_safe(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/runs/{id}/issues.csv", tags=["runs"])
def issues_csv(id: uuid.UUID, caller: User) -> Response:
    if caller.claims.get("aal") != "aal2":
        raise HTTPException(403, {"code": "mfa_required", "message": "Verify your second factor first"})
    columns = ("severity", "stage", "kind", "item", "company", "message", "action", "itglue_url", "hudu_url", "resolved")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    with caller.tx() as conn:
        run = RUNS.get(conn, id)
        for row in conn.execute("select * from app.run_issues where run_id = %s order by id", (id,)):
            writer.writerow([_csv_safe(row[c]) for c in columns])
        db.audit(conn, "run.issues_exported", tenant_id=run["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip)
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="issues.csv"', "Cache-Control": "no-store"})


@router.get("/runs/{id}/logs/{attempt}", tags=["runs"])
def run_log(id: uuid.UUID, attempt: int, caller: User) -> Response:
    """Log of one container. Storage decides with the caller's own token whether they may have it; the text is encrypted there."""
    if not caller.token:
        raise HTTPException(403, "Not available to API keys")
    if caller.claims.get("aal") != "aal2":
        raise HTTPException(403, {"code": "mfa_required", "message": "Verify your second factor first"})
    with caller.tx() as conn:
        run = RUNS.get(conn, id)
        db.audit(conn, "run.log_read", tenant_id=run["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip, attempt=attempt)
    try:
        sealed = supabase.public().storage("GET", f"/object/authenticated/{supabase.LOGS}/{run['tenant_id']}/{id}/{attempt}", token=caller.token).content
    except supabase.SupabaseError as exc:
        raise HTTPException(503 if exc.status >= 500 else 404, "The log cannot be read now" if exc.status >= 500 else "Not found") from exc
    text = gzip.decompress(crypto.unseal(sealed, crypto.object_key("log", id), f"log:{attempt}"))
    return Response(text, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="migration-{attempt}.log"'})


# ---------- API keys ----------
@router.post("/api-keys", status_code=201, tags=["api keys"])
def create_api_key(body: ApiKeyNew, caller: User) -> dict[str, Any]:
    """The key is shown once; only its hash is kept."""
    require_step_up(caller)
    key = crypto.new_opaque(API_KEY_PREFIX)
    with caller.tx() as conn:
        owner_tenant(conn, caller, body.tenant_id)
        row = API_KEYS.insert(conn, {"tenant_id": body.tenant_id, "created_by": caller.user_id, "name": body.name, "prefix": key[:10], "key_hash": crypto.digest(key),
                                     "scopes": sorted(set(body.scopes)), "expires_at": datetime.now(UTC) + timedelta(days=body.expires_in_days)})
        db.audit(conn, "api_key.created", tenant_id=body.tenant_id, actor=caller.user_id, target=row["id"], ip=caller.ip, scopes=row["scopes"])
    return {**row, "key": key}


@router.delete("/api-keys/{id}", status_code=204, tags=["api keys"])
def revoke_api_key(id: uuid.UUID, caller: User) -> None:
    require_step_up(caller)
    with caller.tx() as conn:
        row = API_KEYS.update(conn, id, {"revoked_at": datetime.now(UTC)}, only_if=sql.SQL("revoked_at is null"))
        if not row:
            raise HTTPException(404, "Not found")
        db.audit(conn, "api_key.revoked", tenant_id=row["tenant_id"], actor=caller.user_id, target=id, ip=caller.ip)


