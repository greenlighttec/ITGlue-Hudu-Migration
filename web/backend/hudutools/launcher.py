"""Starts one container per queued run, recovers crashed ones, and cleans up. The only service that can reach Docker."""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
import psycopg
from psycopg.rows import dict_row

from .api.worker_routes import issue_token
from .config import dsn, env, env_int

log = logging.getLogger("hudutools.launcher")
LABEL = "hudutools.run"
MAX_ATTEMPTS = 3
STALE_SECONDS = 600


class Docker:
    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base, timeout=60, trust_env=False)

    def call(self, method: str, path: str, *, ok: tuple[int, ...] = (200, 201, 204), **kwargs: Any) -> Any:
        reply = self.http.request(method, path, **kwargs)
        if reply.status_code not in ok:
            raise RuntimeError(f"Docker {method} {path.split('?')[0]}: {reply.status_code} {reply.text[:300]}")
        return reply.json() if reply.content and "json" in reply.headers.get("content-type", "") else None

    def workers(self) -> dict[str, dict[str, Any]]:
        rows = self.call("GET", "/containers/json", params={"all": "true", "filters": json.dumps({"label": [LABEL]})})
        return {row["Labels"][LABEL]: row for row in rows}

    def remove(self, container: str) -> None:
        self.call("DELETE", f"/containers/{container}", params={"force": "true"}, ok=(200, 204, 404, 409))

    def start(self, run: dict[str, Any], token: str) -> None:
        name = f"hudutools-run-{run['id']}"
        self.remove(name)
        body = {
            "Image": env("WORKER_IMAGE"), "Cmd": ["python", "-m", "hudutools.worker"], "User": "10001:10001", "Labels": {LABEL: str(run["id"])},
            # A bootstrap token valid for minutes and only for this attempt. The keys are fetched over the API, never passed here.
            "Env": [f"API_URL={env('WORKER_API_URL', 'http://api:8000')}", f"RUN_TOKEN={token}", f"PRIVATE_HUDU_HOSTS={env('PRIVATE_HUDU_HOSTS', '')}",
                    f"ITGLUE_BASE_URL={env('ITGLUE_BASE_URL', '')}"],
            "HostConfig": {
                "NetworkMode": env("WORKER_NETWORK"), "ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"],
                "Tmpfs": {"/tmp": "size=512m,mode=1777"}, "PidsLimit": 256, "Memory": env_int("WORKER_MEMORY_MB", 2048) * 1024 * 1024,
                "NanoCpus": env_int("WORKER_CPUS", 2) * 10**9, "RestartPolicy": {"Name": "no"},
                "Mounts": [{"Type": "volume", "Source": volume_name(run["connection_id"]), "Target": "/data"}],
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}},
            },
        }
        created = self.call("POST", "/containers/create", params={"name": name}, json=body)
        self.call("POST", f"/containers/{created['Id']}/start")


def volume_name(connection_id: Any) -> str:
    return f"hudutools-data-{connection_id}"


CLAIM = """
update app.runs set status = 'running', attempts = attempts + 1, started_at = now(), heartbeat_at = now(), error = null
where id = (
  select r.id from app.runs r join app.tenants t on t.id = r.tenant_id
  where r.status = 'queued' and (select count(*) from app.runs a where a.tenant_id = r.tenant_id and a.status = 'running') < t.max_parallel_runs
  order by r.created_at limit 1 for update of r skip locked)
returning id, connection_id, attempts"""


class Launcher:
    def __init__(self) -> None:
        self.docker = Docker(env("DOCKER_URL", "http://docker-proxy:2375"))
        self.db = psycopg.connect(**dsn("launcher_login", "db_launcher_password"), row_factory=dict_row, autocommit=True)
        self.db.execute("set role launcher")
        self.next_cleanup = 0.0

    def tick(self) -> None:
        self.recover()
        while self.running() < env_int("MAX_WORKERS", 8):
            run = self.db.execute(CLAIM).fetchone()
            if not run:
                break
            try:
                self.docker.start(run, issue_token(str(run["id"]), run["attempts"], ttl=300))
                log.info("started run %s attempt %s", run["id"], run["attempts"])
            except Exception as exc:
                log.exception("could not start run %s", run["id"])
                self.retry_or_fail(run["id"], run["attempts"], f"The migration container could not start: {exc}")
        if time.monotonic() > self.next_cleanup:
            self.cleanup()
            self.next_cleanup = time.monotonic() + 600

    def running(self) -> int:
        return self.db.execute("select count(*) as n from app.runs where status = 'running'").fetchone()["n"]

    def recover(self) -> None:
        workers = self.docker.workers()
        rows = self.db.execute("select id, attempts, extract(epoch from now() - heartbeat_at) as age from app.runs where status = 'running'").fetchall()
        for run in rows:
            worker = workers.pop(str(run["id"]), None)
            gone = worker is None or worker["State"] in ("exited", "dead")
            if not gone and run["age"] < STALE_SECONDS or worker is None and run["age"] < 30:
                continue
            if worker:
                self.docker.remove(worker["Id"])
            self.retry_or_fail(run["id"], run["attempts"], "The migration container stopped unexpectedly" if gone else "The migration container stopped responding")
        for worker in workers.values():  # finished runs
            if worker["State"] in ("exited", "dead", "created"):
                self.docker.remove(worker["Id"])

    def retry_or_fail(self, run_id: Any, attempts: int, reason: str) -> None:
        again = attempts < MAX_ATTEMPTS
        log.warning("run %s: %s (attempt %s, %s)", run_id, reason, attempts, "retrying" if again else "giving up")
        self.db.execute("update app.runs set status = %s, error = %s, finished_at = case when %s then null else now() end where id = %s and status = 'running'",
                        ("queued" if again else "failed", reason[:2000], again, run_id))

    def cleanup(self) -> None:
        """Deletes expired keys, then the saved data of connections whose keys are gone."""
        self.db.execute("update app.connections set hudu_key_enc = null, itglue_key_enc = null where keys_expire_at < now()")
        rows = self.db.execute("""select distinct r.connection_id from app.runs r join app.connections c on c.id = r.connection_id
            where c.keys_expire_at < now() and r.volume_deleted_at is null
              and not exists (select 1 from app.runs a where a.connection_id = c.id and a.status in ('queued', 'running'))""").fetchall()
        for row in rows:
            self.docker.call("DELETE", f"/volumes/{volume_name(row['connection_id'])}", ok=(204, 404))
            self.db.execute("update app.runs set volume_deleted_at = now() where connection_id = %s", (row["connection_id"],))
            log.info("deleted saved data of connection %s", row["connection_id"])
        for table in ("sessions", "invites", "rate_buckets"):
            self.db.execute(f"delete from app.{table}")  # RLS limits this to expired rows


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    launcher: Launcher | None = None
    while True:
        try:
            launcher = launcher or Launcher()
            launcher.tick()
        except Exception:
            log.exception("launcher loop failed; reconnecting")
            launcher = None
        time.sleep(3)
