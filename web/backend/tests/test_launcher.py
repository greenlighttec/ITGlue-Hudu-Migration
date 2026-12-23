"""The two places migrations can run, and what the launcher does when a container disappears. The database is replaced by a list."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from hudutools import launcher
from hudutools.launcher import Docker, Kubernetes, Launcher, Worker

RUN = "ad000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in {"WORKER_IMAGE": "example/backend:1", "WORKER_NETWORK": "net", "WORKER_NAMESPACE": "tools", "WORKER_API_URL": "http://worker-api:8000"}.items():
        monkeypatch.setenv(name, value)
    (tmp_path / "token").write_text("cluster-token")
    monkeypatch.setattr(Kubernetes, "account", tmp_path)


def connected(backend: Any, answer: Any) -> tuple[Any, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status, headers, content = answer(request)
        return httpx.Response(status, headers=headers, content=content)
    backend.http = httpx.Client(base_url="http://platform", transport=httpx.MockTransport(handle))
    return backend, seen


def test_kubernetes_job() -> None:
    backend, seen = connected(Kubernetes(), lambda r: (201, {"content-type": "application/json"}, b"{}"))
    backend.start(RUN, "first-token")
    request = seen[0]
    job = json.loads(request.content)
    pod = job["spec"]["template"]["spec"]
    box = pod["containers"][0]
    assert request.url.path == "/apis/batch/v1/namespaces/tools/jobs" and request.headers["authorization"] == "Bearer cluster-token"
    assert job["spec"]["backoffLimit"] == 0 and pod["restartPolicy"] == "Never" and pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] and pod["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
    assert box["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    assert box["resources"]["limits"] == {"cpu": "2", "memory": "2048Mi"} and len(job["metadata"]["generateName"]) <= 58
    assert {e["name"] for e in box["env"]} == {"API_URL", "RUN_TOKEN", "PRIVATE_HUDU_HOSTS", "ITGLUE_BASE_URL"}


def test_kubernetes_states() -> None:
    def job(run: str, **status: Any) -> dict[str, Any]:
        return {"metadata": {"name": f"run-{run}", "labels": {launcher.LABEL: run}}, "status": status}
    jobs = {"items": [job("a", active=1), job("b", active=1, ready=1), job("c", conditions=[{"type": "Failed", "status": "True"}]), job("d", conditions=[{"type": "Complete", "status": "True"}]), job("e")]}
    backend, _ = connected(Kubernetes(), lambda r: (200, {"content-type": "application/json"}, json.dumps(jobs).encode()))
    assert {k: w.state for k, w in backend.workers().items()} == {"a": "waiting", "b": "running", "c": "ended", "d": "ended", "e": "waiting"}


def test_docker_container() -> None:
    backend, seen = connected(Docker(), lambda r: (404, {}, b"") if r.method == "DELETE" else (201, {"content-type": "application/json"}, b'{"Id": "1"}'))
    backend.start(RUN, "first-token")
    created = json.loads(next(r for r in seen if r.url.path == "/containers/create").content)
    host = created["HostConfig"]
    assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"] and host["SecurityOpt"] == ["no-new-privileges"] and "Binds" not in host and "Privileged" not in host
    assert created["Volumes"] == {"/data": {}} and seen[0].url.params["v"] == "true"  # the disk goes away with the container
    assert seen[-1].url.path == "/containers/1/start"


@pytest.mark.parametrize(("state", "age", "attempts", "result"), [
    (None, 10, 1, None), (None, 40, 1, "queued"), ("ended", 0, 1, "queued"), ("ended", 0, 3, "failed"), ("running", 300, 1, None), ("running", 700, 1, "queued"),
    ("waiting", 1700, 1, None), ("waiting", 1900, 1, "queued")])
def test_recovery(state: Any, age: int, attempts: int, result: str | None) -> None:
    updates: list[Any] = []
    removed: list[str] = []

    def execute(sql: str, args: Any = ()) -> Any:
        if sql.startswith("update"):
            updates.append(args[0])
        return SimpleNamespace(fetchall=lambda: [{"id": RUN, "attempts": attempts, "age": age}])
    it = Launcher.__new__(Launcher)
    it.db = SimpleNamespace(execute=execute)  # type: ignore[assignment]
    found = {RUN: Worker("1", state)} if state else {}
    it.backend = SimpleNamespace(wait_seconds=1800, workers=lambda: {**found, "other": Worker("2", "ended")}, remove=removed.append)  # type: ignore[assignment]
    it.recover()
    assert updates == ([result] if result else []) and "2" in removed and ("1" in removed) == bool(result and state)
