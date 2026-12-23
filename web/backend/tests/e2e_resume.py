"""Against the running demo stack: kill the migration container halfway, let the launcher recover, compare with a clean result, then
run the whole migration again. Neither may create anything twice.   python tests/e2e_resume.py
deploy/kubernetes/test/run.sh uses it too, with other addresses and another way to kill."""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from collections import Counter

import httpx
import pyotp

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8090") + "/api/v1"
HUDU = os.environ.get("HUDU_URL", "http://mock:9000")
KILL = os.environ.get("KILL", "docker kill hudutools-run-{run}")
COMPOSE = ["./demo.sh", "compose"]


def sh(*args: str, **env: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, env={**os.environ, **env}).stdout


def hudu() -> dict:
    return json.loads(sh(*COMPOSE, "exec", "-T", "mock", "python", "-c", "import urllib.request as u; print(u.urlopen('http://127.0.0.1:9000/_state').read().decode())"))["rows"]


def main() -> None:
    os.chdir(os.path.join(os.path.dirname(__file__), "..", ".."))
    email, password = f"{uuid.uuid4().hex}@example.com", "example-demo-password"
    sh(*COMPOSE, "run", "--rm", "--no-deps", "-T", "-e", "OWNER_PASSWORD", "migrate", "hudutools", "create-owner", "--tenant", f"Test {email[:6]}", "--email", email, OWNER_PASSWORD=password)
    http = httpx.Client(base_url=BASE, timeout=30, trust_env=False)

    def call(method: str, path: str, body: dict | None = None) -> dict:
        reply = http.request(method, BASE + path, json=body)
        assert reply.is_success, (path, reply.status_code, reply.text)
        return reply.json()
    http.headers["Authorization"] = "Bearer " + call("POST", "/auth/login", {"email": email, "password": password})["access_token"]
    secret = call("POST", "/auth/mfa/enroll")["secret"]
    http.headers["Authorization"] = "Bearer " + call("POST", "/auth/mfa/verify", {"code": pyotp.TOTP(secret).now()})["access_token"]
    tenant = call("GET", "/auth/me")["tenants"][0]["id"]
    connection = call("POST", "/connections", {"tenant_id": tenant, "name": "Demo", "hudu_url": HUDU, "hudu_key": "hudu-example-key-000", "itglue_region": "us", "itglue_key": "ITG.example-key-000"})
    options = {"backup_confirmed": True, "hudu_threads": 2, "itglue_threads": 2, "layout_decisions": {"flexible:11": {"action": "separate"}}}

    def wait(run: str, until: set[str], seconds: int = 100) -> dict:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            row = call("GET", f"/runs/{run}")
            if row["status"] in until:
                return row
            time.sleep(0.5)
        raise AssertionError(f"still {row['status']}")

    def start() -> str:
        return call("POST", "/runs", {"connection_id": connection["id"], "name": "Resume test", "options": options})["id"]

    ended = {"succeeded", "completed_with_issues", "failed", "needs_input"}
    first = start()
    end = time.monotonic() + 60
    while (row := call("GET", f"/runs/{first}"))["totals"].get("created", 0) < 20:
        assert row["status"] not in ended and time.monotonic() < end, row
        time.sleep(0.2)
    sh(*KILL.format(run=first).split())
    before = len(hudu()["assets"])
    row = wait(first, ended)
    print("killed with", before, "assets in Hudu; then:", row["status"], "after", row["attempts"], "containers")
    assert row["status"] == "completed_with_issues" and row["attempts"] == 2, row
    state = hudu()
    for kind, key in (("companies", ("name",)), ("assets", ("company_id", "asset_layout_id", "name")), ("articles", ("company_id", "name")), ("asset_passwords", ("company_id", "name")), ("uploads", ("uploadable_type", "uploadable_id", "name"))):
        twice = [k for k, n in Counter(tuple(r[c] for c in key) for r in state[kind]).items() if n > 1]
        assert not twice, (kind, twice[:5])
    assert before < len(state["assets"]), "it was killed too late to test anything"
    counts = {k: len(v) for k, v in state.items()}
    assert len({t["attempt"] for t in call("GET", f"/runs/{first}/threads?limit=200")["items"]}) == 2, "both containers are charged"
    row = wait(start(), ended)
    assert row["totals"]["created"] == 0 and {k: len(v) for k, v in hudu().items()} == counts, (row["totals"], counts)
    print("second run: nothing created;", counts)


if __name__ == "__main__":
    main()
