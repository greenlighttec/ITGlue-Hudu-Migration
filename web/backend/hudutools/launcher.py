"""Starts one container per queued run, recovers crashed ones, prepares invitations and cleans up. It takes no input from people."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
import psycopg
from psycopg.rows import dict_row

from .api.worker_routes import issue_token
from .config import ConfigError, dsn, env, env_int
from .supabase import DATA, LOGS, SupabaseError, admin

log = logging.getLogger("hudutools.launcher")
LABEL = "hudutools.run"
MAX_ATTEMPTS = 3
STALE_SECONDS = 600


@dataclass(frozen=True)
class Worker:
    id: str
    state: Literal["waiting", "running", "ended"]  # waiting: the platform has not found a machine for it yet


class Backend(Protocol):
    """Where migration containers run. Everything else is the same on Docker and Kubernetes."""
    wait_seconds: int  # how long a container may wait for a machine; its first token lasts that long

    def workers(self) -> dict[str, Worker]: ...
    def start(self, run_id: str, token: str) -> None: ...
    def remove(self, id: str) -> None: ...


def worker_env(token: str) -> dict[str, str]:
    """The first token is valid for minutes and only for this attempt. The keys are fetched over the worker API, never passed here."""
    return {"API_URL": env("WORKER_API_URL", "http://worker-api:8000"), "RUN_TOKEN": token, "PRIVATE_HUDU_HOSTS": env("PRIVATE_HUDU_HOSTS", ""), "ITGLUE_BASE_URL": env("ITGLUE_BASE_URL", "")}


COMMAND = ["python", "-m", "hudutools.worker"]


class Docker:
    wait_seconds = 300

    def __init__(self) -> None:
        self.http = httpx.Client(base_url=env("DOCKER_URL", "http://docker-proxy:2375"), timeout=60, trust_env=False)

    def call(self, method: str, path: str, *, ok: tuple[int, ...] = (200, 201, 204), **kwargs: Any) -> Any:
        reply = self.http.request(method, path, **kwargs)
        if reply.status_code not in ok:
            raise RuntimeError(f"Docker {method} {path.split('?')[0]}: {reply.status_code} {reply.text[:300]}")
        return reply.json() if reply.content and "json" in reply.headers.get("content-type", "") else None

    def workers(self) -> dict[str, Worker]:
        rows = self.call("GET", "/containers/json", params={"all": "true", "filters": json.dumps({"label": [LABEL]})})
        return {row["Labels"][LABEL]: Worker(row["Id"], "ended" if row["State"] in ("exited", "dead") else "running") for row in rows}

    def remove(self, id: str) -> None:
        self.call("DELETE", f"/containers/{id}", params={"force": "true", "v": "true"}, ok=(200, 204, 404, 409))  # v: with its /data

    def start(self, run_id: str, token: str) -> None:
        name = f"hudutools-run-{run_id}"
        self.remove(name)
        created = self.call("POST", "/containers/create", params={"name": name}, json={
            "Image": env("WORKER_IMAGE"), "Cmd": COMMAND, "User": "10001:10001", "Labels": {LABEL: run_id}, "Env": [f"{k}={v}" for k, v in worker_env(token).items()],
            "Volumes": {"/data": {}},  # without a name: it goes away with the container
            "HostConfig": {
                "NetworkMode": env("WORKER_NETWORK"), "ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"],
                "Tmpfs": {"/tmp": "size=256m,mode=1777"}, "PidsLimit": 256, "Memory": env_int("WORKER_MEMORY_MB", 2048) * 1024 * 1024,
                "NanoCpus": env_int("WORKER_CPUS", 2) * 10**9, "RestartPolicy": {"Name": "no"},
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}},
            }})
        self.call("POST", f"/containers/{created['Id']}/start")


class Kubernetes:
    """One Job per run. When no node has room its pod waits, which is the signal for a cluster autoscaler to add one."""
    wait_seconds = 1800
    account = Path("/var/run/secrets/kubernetes.io/serviceaccount")

    def __init__(self) -> None:
        self.namespace = env("WORKER_NAMESPACE", "") or (self.account / "namespace").read_text().strip()
        self.http = httpx.Client(base_url=env("KUBERNETES_URL", "https://kubernetes.default.svc"), timeout=60, trust_env=False,
                                 verify=str(self.account / "ca.crt") if (self.account / "ca.crt").is_file() else True)

    def call(self, method: str, path: str = "", *, ok: tuple[int, ...] = (200, 201, 202), **kwargs: Any) -> Any:
        token = (self.account / "token").read_text().strip()  # Kubernetes replaces the file every hour
        reply = self.http.request(method, f"/apis/batch/v1/namespaces/{self.namespace}/jobs{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs)
        if reply.status_code not in ok:
            raise RuntimeError(f"Kubernetes {method} jobs{path}: {reply.status_code} {reply.text[:300]}")
        return reply.json()

    def workers(self) -> dict[str, Worker]:
        found = {}
        for job in self.call("GET", params={"labelSelector": LABEL})["items"]:
            status = job.get("status", {})
            if job["metadata"].get("deletionTimestamp"):
                continue
            ended = any(c["type"] in ("Complete", "Failed") and c["status"] == "True" for c in status.get("conditions") or [])
            found[job["metadata"]["labels"][LABEL]] = Worker(job["metadata"]["name"], "ended" if ended else "running" if status.get("ready") else "waiting")
        return found

    def remove(self, id: str) -> None:
        self.call("DELETE", f"/{id}", ok=(200, 202, 404), params={"propagationPolicy": "Foreground"})

    def start(self, run_id: str, token: str) -> None:
        memory, cpus = env_int("WORKER_MEMORY_MB", 2048), env_int("WORKER_CPUS", 2)
        self.call("POST", json={
            "apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"generateName": f"run-{run_id}-", "labels": {LABEL: run_id, "app": "hudutools-worker"}},
            "spec": {
                "backoffLimit": 0, "ttlSecondsAfterFinished": 3600,  # a new attempt is the launcher's decision, not that of Kubernetes
                "template": {
                    "metadata": {"labels": {LABEL: run_id, "app": "hudutools-worker"}, "annotations": {"cluster-autoscaler.kubernetes.io/safe-to-evict": "false"}},
                    "spec": {
                        "restartPolicy": "Never", "automountServiceAccountToken": False, "enableServiceLinks": False, "terminationGracePeriodSeconds": 30,
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001, "fsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
                        "containers": [{
                            "name": "worker", "image": env("WORKER_IMAGE"), "imagePullPolicy": env("WORKER_PULL_POLICY", "IfNotPresent"), "command": COMMAND,
                            "env": [{"name": k, "value": v} for k, v in worker_env(token).items()],
                            "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                            "resources": {"requests": {"cpu": f"{cpus * 250}m", "memory": f"{memory // 2}Mi"}, "limits": {"cpu": str(cpus), "memory": f"{memory}Mi"}},
                            "volumeMounts": [{"name": "data", "mountPath": "/data"}, {"name": "tmp", "mountPath": "/tmp"}]}],
                        "volumes": [{"name": "data", "emptyDir": {"sizeLimit": f"{env_int('WORKER_DISK_GB', 10)}Gi"}}, {"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}}]}}}})


BACKENDS: dict[str, type[Docker] | type[Kubernetes]] = {"docker": Docker, "kubernetes": Kubernetes}

CLAIM = """
update app.runs set status = 'running', attempts = attempts + 1, started_at = now(), heartbeat_at = now(), error = null
where id = (
  select r.id from app.runs r join app.tenants t on t.id = r.tenant_id
  where r.status = 'queued' and (select count(*) from app.runs a where a.tenant_id = r.tenant_id and a.status = 'running') < t.max_parallel_runs
  order by r.created_at limit 1 for update of r skip locked)
returning id, attempts"""


class Launcher:
    def __init__(self) -> None:
        name = env("LAUNCHER_BACKEND", "docker")
        if name not in BACKENDS:
            raise ConfigError(f"LAUNCHER_BACKEND must be one of {', '.join(BACKENDS)}")
        env("WORKER_IMAGE")  # a missing setting stops the launcher, not the migrations
        self.backend: Backend = BACKENDS[name]()
        self.db = psycopg.connect(**dsn("launcher_login", "db_launcher_password"), row_factory=dict_row, autocommit=True)
        self.db.execute("set role launcher")
        self.next_cleanup = 0.0

    def tick(self) -> None:
        self.prepare_invites()
        self.recover()
        while self.running() < env_int("MAX_WORKERS", 8):
            run = self.db.execute(CLAIM).fetchone()
            if not run:
                break
            try:
                self.backend.start(str(run["id"]), issue_token(str(run["id"]), run["attempts"], ttl=self.backend.wait_seconds))
                log.info("started run %s attempt %s", run["id"], run["attempts"])
            except Exception as exc:
                log.exception("could not start run %s", run["id"])
                self.retry_or_fail(run["id"], run["attempts"], f"The migration container could not start: {exc}")
        if time.monotonic() > self.next_cleanup:
            self.cleanup()
            self.next_cleanup = time.monotonic() + env_int("CLEANUP_SECONDS", 600)

    def running(self) -> int:
        return self.db.execute("select count(*) as n from app.runs where status = 'running'").fetchone()["n"]

    def recover(self) -> None:
        workers = self.backend.workers()
        rows = self.db.execute("select id, attempts, extract(epoch from now() - heartbeat_at) as age from app.runs where status = 'running'").fetchall()
        for run in rows:
            worker = workers.pop(str(run["id"]), None)
            gone = worker is None or worker.state == "ended"
            patience = 30 if worker is None else self.backend.wait_seconds if worker.state == "waiting" else 0 if gone else STALE_SECONDS
            if run["age"] < patience:
                continue
            if worker:
                self.backend.remove(worker.id)
            reason = "stopped unexpectedly" if gone else "did not get a machine in time" if worker and worker.state == "waiting" else "stopped responding"
            self.retry_or_fail(run["id"], run["attempts"], f"The migration container {reason}")
        for worker in workers.values():  # of runs that are over
            if worker.state == "ended":
                self.backend.remove(worker.id)

    def retry_or_fail(self, run_id: Any, attempts: int, reason: str) -> None:
        again = attempts < MAX_ATTEMPTS
        log.warning("run %s: %s (attempt %s, %s)", run_id, reason, attempts, "retrying" if again else "giving up")
        self.db.execute("update app.runs set status = %s, error = %s, finished_at = case when %s then null else now() end where id = %s and status = 'running'",
                        ("queued" if again else "failed", reason[:2000], again, run_id))

    def prepare_invites(self) -> None:
        """New accounts get a one-time code from Supabase Auth. An account that somebody already uses only opens with its own password:
        otherwise whoever makes an invitation could take it over."""
        for inv in self.db.execute("select id, email, method from app.invites where prepared_at is null and used_at is null and expires_at > now() limit 20").fetchall():
            method, code = inv["method"], None
            if self.db.execute("select 1 from app.profiles where email = %s", (inv["email"],)).fetchone():
                method = "login"
            if method != "login":
                try:
                    code = admin().auth("POST", "/admin/generate_link", {"type": method, "email": inv["email"]})["hashed_token"]
                except SupabaseError as exc:
                    if exc.code not in ("email_exists", "user_already_exists"):
                        log.error("invitation %s: %s", inv["id"], exc)
                        continue
                    method = "login"
            self.db.execute("update app.invites set method = %s, otp_hash = %s, prepared_at = now() where id = %s and used_at is null", (method, code, inv["id"]))

    def cleanup(self) -> None:
        """Deletes expired keys, then the copy of the IT Glue data that belonged to them, then old logs."""
        self.db.execute("update app.connections set hudu_key_enc = null, itglue_key_enc = null where keys_expire_at < now()")
        for row in self.db.execute("""select c.id, c.tenant_id from app.connections c where c.keys_expire_at < now() and c.data_deleted_at is null
                and not exists (select 1 from app.runs r where r.connection_id = c.id and r.status in ('queued', 'running')) limit 200""").fetchall():
            count = admin().delete(DATA, f"{row['tenant_id']}/{row['id']}")
            with self.db.transaction():
                self.db.execute("delete from app.item_tasks where connection_id = %s", (row["id"],))  # RLS limits both to notes about that data
                self.db.execute("delete from app.connection_state where connection_id = %s", (row["id"],))
                self.db.execute("update app.connections set data_deleted_at = now() where id = %s", (row["id"],))
            log.info("deleted %s objects of connection %s", count, row["id"])
        old = self.db.execute("select run_id, tenant_id, attempt from app.run_logs where updated_at < now() - make_interval(days => %s) limit 500", (max(1, env_int("LOG_RETENTION_DAYS", 90)),)).fetchall()
        if old:
            admin().remove(LOGS, [f"{r['tenant_id']}/{r['run_id']}/{r['attempt']}" for r in old])
            for r in old:
                self.db.execute("delete from app.run_logs where run_id = %s and attempt = %s", (r["run_id"], r["attempt"]))
        for table in ("invites", "rate_buckets"):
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
