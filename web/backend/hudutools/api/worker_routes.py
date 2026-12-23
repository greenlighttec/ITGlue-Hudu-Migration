"""Endpoints for migration containers, in a service of its own that only they can reach. The token is bound to one run; RLS limits it to
that run and its connection while it is running."""
from __future__ import annotations

import base64
import json
import logging
from typing import Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from psycopg import sql
from pydantic import BaseModel, ConfigDict, Field

from .. import crypto, supabase
from . import db
from .security import bearer

router = APIRouter(prefix="/worker", tags=["worker"])
TOKEN_TTL = 15 * 60
DOWNLOAD_TTL = 3600
log = logging.getLogger("hudutools.worker_api")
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
            "data_key": base64.b64encode(crypto.object_key("data", cid)).decode(), "log_key": base64.b64encode(crypto.object_key("log", run["id"])).decode(),
            "attempt": _thread_attempt(run), "open_issues": [i["dedupe_key"] for i in issues], "token": issue_token(str(run["id"]), claims["attempt"])}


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


# ---------- saved progress ----------
class SavedItem(Strict):
    kind: str = Field(max_length=60)
    itg_id: str = Field(max_length=200)
    hudu_type: str = Field(max_length=60)
    hudu_id: int = Field(gt=0)
    company_id: int | None = None
    name: Text
    url: str | None = Field(None, max_length=2000)
    origin: Literal["created", "matched", "embedded"]
    extra: dict[str, Any] = Field(default_factory=dict)


Key = Annotated[str, Field(max_length=2000)]


class State(Strict):
    """Changes from many threads at once. They are applied in the order of the fields, all or none."""
    forget: bool = False
    dropped: list[tuple[Key, Key]] = Field(default_factory=list, max_length=5000)
    items: list[SavedItem] = Field(default_factory=list, max_length=5000)
    links: list[tuple[Key, int, Key, Key]] = Field(default_factory=list, max_length=20000)
    done: list[tuple[Key, Key]] = Field(default_factory=list, max_length=5000)
    values: dict[Key, Any] = Field(default_factory=dict, max_length=5000)


STATE_TABLES = {"items": ("kind", "itg_id", "hudu_type", "hudu_id", "company_id", "name", "url", "origin", "extra"), "item_tasks": ("task", "key"),
                "item_links": ("from_type", "from_id", "to_kind", "to_id"), "connection_state": ("key", "value")}
UPSERT_ITEM = """insert into app.items (connection_id, tenant_id, kind, itg_id, hudu_type, hudu_id, company_id, name, url, origin, extra)
  values (%(connection_id)s, %(tenant_id)s, %(kind)s, %(itg_id)s, %(hudu_type)s, %(hudu_id)s, %(company_id)s, %(name)s, %(url)s, %(origin)s, %(extra)s)
  on conflict (connection_id, kind, itg_id) do update set hudu_type = excluded.hudu_type, hudu_id = excluded.hudu_id, company_id = excluded.company_id, name = excluded.name,
    url = excluded.url, origin = excluded.origin, extra = excluded.extra, updated_at = now()"""


@router.get("/state/{table}")
def read_state(table: str, claims: Run, limit: int = Query(5000, ge=1, le=5000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    if table not in STATE_TABLES:
        raise HTTPException(404, "Not found")
    columns = STATE_TABLES[table]
    with db.tx("run_worker", claims) as conn:
        _running(conn, claims)
        rows = conn.execute(sql.SQL("select {} from {} order by {} limit %s offset %s").format(sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier("app", table),
                                                                                               sql.SQL(", ").join(map(sql.Identifier, columns[:4]))), (limit, offset)).fetchall()
    return {"rows": [[r[c] for c in columns] for r in rows]}


@router.post("/state", status_code=204)
def write_state(body: State, claims: Run) -> None:
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
        ids = (run["connection_id"], run["tenant_id"])
        with conn.cursor() as cur:
            if body.forget:
                cur.execute("delete from app.item_tasks where task like 'read:%%' or task like 'related:%%'")
                cur.execute("delete from app.connection_state where key like 'export%%'")
            if body.dropped:
                cur.executemany("delete from app.items where kind = %s and itg_id = %s", body.dropped)
                cur.executemany("delete from app.item_tasks where key = %s and task = any(%s)", [(id, item_tasks(kind)) for kind, id in body.dropped])
            if body.items:
                cur.executemany(UPSERT_ITEM, [{**i.model_dump(), "extra": json.dumps(i.extra), "connection_id": ids[0], "tenant_id": ids[1]} for i in body.items])
            if body.links:
                cur.executemany("insert into app.item_links (connection_id, tenant_id, from_type, from_id, to_kind, to_id) values (%s, %s, %s, %s, %s, %s) on conflict do nothing", [(*ids, *x) for x in body.links])
            if body.done:
                cur.executemany("insert into app.item_tasks (connection_id, tenant_id, task, key) values (%s, %s, %s, %s) on conflict do nothing", [(*ids, *x) for x in body.done])
            if body.values:
                cur.executemany("insert into app.connection_state (connection_id, tenant_id, key, value) values (%s, %s, %s, %s) on conflict (connection_id, key) do update set value = excluded.value",
                                [(*ids, k, json.dumps(v)) for k, v in body.values.items()])


def item_tasks(kind: str) -> list[str]:
    return [f"{task}:{kind}" for task in ("fields", "content", "notes", "archive", "related")]


# ---------- files in Storage: the service hands out signed links, limited to the connection of the run ----------
ObjectName = Annotated[str, Field(max_length=200, pattern=r"^(export|raw|check)(/[a-z0-9_-]+){1,3}$")]


class ObjectIn(Strict):
    name: ObjectName


class FolderIn(Strict):
    folder: Literal["export", "raw", "check"]


class LogIn(Strict):
    bytes: Count


def _folder(claims: dict[str, Any]) -> tuple[dict[str, Any], str]:
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
    return run, f"{run['tenant_id']}/{run['connection_id']}"


@router.post("/objects/upload")
def object_upload(body: ObjectIn, claims: Run) -> dict[str, str]:
    run, folder = _folder(claims)
    log.info("upload link: run %s, %s/%s/%s", run["id"], supabase.DATA, folder, body.name)
    return {"url": supabase.admin().upload_url(supabase.DATA, f"{folder}/{body.name}")}


@router.post("/objects/download")
def object_download(body: ObjectIn, claims: Run) -> dict[str, Any]:
    run, folder = _folder(claims)
    log.info("download link: run %s, %s/%s/%s", run["id"], supabase.DATA, folder, body.name)
    return {"url": supabase.admin().download_url(supabase.DATA, f"{folder}/{body.name}", DOWNLOAD_TTL), "expires_in": DOWNLOAD_TTL}


@router.post("/objects/list")
def object_list(body: FolderIn, claims: Run) -> dict[str, list[str]]:
    _, folder = _folder(claims)
    return {"names": [n.removeprefix(folder + "/") for n in supabase.admin().names(supabase.DATA, f"{folder}/{body.folder}")]}


@router.post("/objects/delete")
def object_delete(body: FolderIn, claims: Run) -> dict[str, int]:
    run, folder = _folder(claims)
    count = supabase.admin().delete(supabase.DATA, f"{folder}/{body.folder}")
    log.info("deleted %s objects: run %s, %s", count, run["id"], body.folder)
    return {"deleted": count}


@router.post("/log")
def log_upload(body: LogIn, claims: Run) -> dict[str, str]:
    """Link for this container's own log, and the note that it exists."""
    with db.tx("run_worker", claims) as conn:
        run = _running(conn, claims)
        conn.execute("""insert into app.run_logs (run_id, tenant_id, attempt, bytes) values (%s, %s, %s, %s)
                        on conflict (run_id, attempt) do update set bytes = excluded.bytes, updated_at = now()""", (run["id"], run["tenant_id"], _thread_attempt(run), body.bytes))
    return {"url": supabase.admin().upload_url(supabase.LOGS, f"{run['tenant_id']}/{run['id']}/{_thread_attempt(run)}")}
