"""The API against a real PostgreSQL. Needs TEST_DB_PORT (a fresh server with user postgres / password test); CI starts one."""
from __future__ import annotations

import base64
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pyotp
import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from mock_apis import HUDU_KEY, ITG_KEY

pytestmark = pytest.mark.skipif("TEST_DB_PORT" not in os.environ, reason="no test database")
PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def client(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> Iterator[TestClient]:
    folder = tmp_path_factory.mktemp("secrets")
    key = ec.generate_private_key(ec.SECP256R1())
    (folder / "jwt_private.pem").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    (folder / "jwt_public.pem").write_bytes(key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    (folder / "data_key").write_text(base64.b64encode(os.urandom(32)).decode())
    for name, value in (("db_owner_password", "test"), ("db_api_password", "api"), ("db_launcher_password", "launcher")):
        (folder / name).write_text(value)
    os.environ |= {"SECRETS_DIR": str(folder), "DB_HOST": "127.0.0.1", "DB_PORT": os.environ["TEST_DB_PORT"], "DB_NAME": f"test_{worker_id}", "APP_ENV": "development", "PUBLIC_URL": "https://tools.example.com",
                   "CORS_ORIGINS": "https://good.example.com"}
    from hudutools import cli
    # A database per test process. Roles belong to the whole server, so only one process at a time creates them.
    with owner("postgres") as server:
        server.autocommit = True
        server.execute("select pg_advisory_lock(1)")
        server.execute(f"drop database if exists test_{worker_id} with (force)")
        server.execute(f"create database test_{worker_id}")
        cli.migrate(Path(__file__).parents[2] / "db")
    from hudutools.api.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def person(client: TestClient) -> Any:
    from hudutools import cli

    def make(tenant: str | None = None, mfa: bool = True) -> SimpleNamespace:
        client.cookies.clear()
        with owner() as conn:
            conn.execute("delete from app.rate_buckets")
        email, tenant = f"{uuid.uuid4().hex}@example.com", tenant or uuid.uuid4().hex
        os.environ["OWNER_PASSWORD"] = PASSWORD
        cli.create_owner(tenant, email)
        reply = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).json()
        head = {"Authorization": f"Bearer {reply['access_token']}"}
        secret = None
        if mfa:
            secret = client.post("/api/v1/auth/mfa/enroll", headers=head).json()["secret"]
            reply = client.post("/api/v1/auth/mfa/verify", headers=head, json={"code": pyotp.TOTP(secret).now()}).json()
            head = {"Authorization": f"Bearer {reply['access_token']}"}
        me = client.get("/api/v1/auth/me", headers=head).json()
        return SimpleNamespace(email=email, head=head, secret=secret, id=me["id"], tenant=me["tenants"][0]["id"], tenant_name=tenant)
    return make


def owner(database: str | None = None) -> psycopg.Connection:
    return psycopg.connect(host="127.0.0.1", port=os.environ["TEST_DB_PORT"], user="postgres", password="test", dbname=database or os.environ["DB_NAME"])


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    from hudutools.api import security
    names = {"docs.example.com": "93.184.215.14", "inside.example.com": "10.0.0.5", "meta.example.com": "169.254.169.254", "six.example.com": "::ffff:127.0.0.1"}
    real = socket.getaddrinfo
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda h, *a, **k: [(0, 0, 0, "", (names[h], 443))] if h in names else real(h, *a, **k))


def connection(client: TestClient, p: SimpleNamespace, head: dict[str, str] | None = None, url: str = "https://docs.example.com") -> Any:
    return client.post("/api/v1/connections", headers=head or p.head, json={"tenant_id": p.tenant, "name": "Main", "hudu_url": url, "hudu_key": HUDU_KEY, "itglue_region": "us", "itglue_key": ITG_KEY})


def new_run(client: TestClient, p: SimpleNamespace, head: dict[str, str] | None = None, **options: Any) -> Any:
    c = connection(client, p).json()
    return client.post("/api/v1/runs", headers=head or p.head, json={"connection_id": c["id"], "name": "Move", "options": {"backup_confirmed": True, **options}})


def test_everything_needs_a_token(client: TestClient) -> None:
    client.cookies.clear()
    from hudutools.api.main import app
    public = {("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/refresh"), ("POST", "/api/v1/auth/logout"), ("GET", "/api/v1/auth/config"), ("POST", "/api/v1/auth/accept-invite"), ("GET", "/api/v1/health")}
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            if (method.upper(), path) not in public:
                url = path.replace("{issue_id}", "1").replace("{id}", str(uuid.uuid4())).replace("{tenant_id}", str(uuid.uuid4())).replace("{user_id}", str(uuid.uuid4()))
                assert client.request(method, url, json={}).status_code == 401, (method, path)
                checked += 1
    assert checked > 25 and client.get("/api/v1/openapi.json").status_code == 401


def test_aal1_can_look_but_not_touch(client: TestClient, person: Any) -> None:
    p = person(mfa=False)
    assert client.get("/api/v1/runs", headers=p.head).status_code == 200
    reply = connection(client, p)
    assert reply.status_code == 403 and reply.json()["detail"]["code"] == "mfa_required"


def test_codes_work_once(client: TestClient, person: Any) -> None:
    p = person()
    now = time.time()
    used = pyotp.TOTP(p.secret).at(now)
    if used == pyotp.TOTP(p.secret).now():
        assert client.post("/api/v1/auth/mfa/verify", headers=p.head, json={"code": used}).status_code == 400
    assert client.post("/api/v1/auth/mfa/enroll", headers=p.head).status_code == 409


def test_tenants_are_separate(client: TestClient, person: Any) -> None:
    a = person()
    run = new_run(client, a).json()
    b = person()
    assert client.get("/api/v1/runs", headers=b.head).json()["total"] == 0
    assert client.get(f"/api/v1/runs/{run['id']}", headers=b.head).status_code == 404
    assert client.get(f"/api/v1/runs/{run['id']}/issues", headers=b.head).json()["total"] == 0
    assert client.post(f"/api/v1/runs/{run['id']}/cancel", headers=b.head).status_code == 404
    assert client.get(f"/api/v1/runs/{run['id']}/issues.csv", headers=b.head).status_code == 404
    assert client.post("/api/v1/runs", headers=b.head, json={"connection_id": run["connection_id"], "name": "x", "options": {"backup_confirmed": True}}).status_code == 404
    assert client.put(f"/api/v1/connections/{run['connection_id']}/keys", headers=b.head, json={"hudu_key": HUDU_KEY, "itglue_key": ITG_KEY}).status_code == 404
    assert connection(client, SimpleNamespace(tenant=a.tenant, head=b.head)).status_code == 403
    assert client.get(f"/api/v1/auth/tenants/{a.tenant}/members", headers=b.head).status_code == 404


def test_keys_are_sealed(client: TestClient, person: Any) -> None:
    p = person()
    c = connection(client, p).json()
    assert HUDU_KEY not in str(c) and "enc" not in str(list(c))
    with owner() as conn:
        blob = conn.execute("select hudu_key_enc, itglue_key_enc from app.connections where id = %s", (c["id"],)).fetchone()
    from cryptography.exceptions import InvalidTag
    from hudutools import crypto
    assert HUDU_KEY.encode() not in blob[0]
    assert crypto.decrypt(blob[0], f"connection:{c['id']}:hudu") == HUDU_KEY
    with pytest.raises(InvalidTag):
        crypto.decrypt(blob[0], f"connection:{uuid.uuid4()}:hudu")


@pytest.mark.parametrize("url", ["https://inside.example.com", "https://meta.example.com", "https://six.example.com", "http://docs.example.com", "https://user:pw@docs.example.com", "https://127.0.0.1", "https://[::1]"])
def test_private_addresses_are_refused(client: TestClient, person: Any, url: str) -> None:
    assert connection(client, person(), url=url).status_code == 422


def test_run_rules(client: TestClient, person: Any) -> None:
    p = person()
    assert new_run(client, p, backup_confirmed=False).status_code == 422
    assert new_run(client, p, itglue_threads=32, hudu_threads=32).status_code == 422
    assert new_run(client, p, unknown=1).status_code == 422
    run = new_run(client, p).json()
    again = client.post("/api/v1/runs", headers=p.head, json={"connection_id": run["connection_id"], "name": "x", "options": {"backup_confirmed": True}})
    assert again.status_code == 409
    assert client.delete(f"/api/v1/connections/{run['connection_id']}/keys", headers=p.head).status_code == 409
    assert client.post(f"/api/v1/runs/{run['id']}/cancel", headers=p.head).json()["status"] == "cancelled"
    assert client.post(f"/api/v1/runs/{run['id']}/start", headers=p.head, json={}).json()["mode"] == "migrate"
    assert client.get("/api/v1/runs?limit=1000", headers=p.head).status_code == 422


def test_api_keys(client: TestClient, person: Any) -> None:
    p = person()
    make = lambda scopes: client.post("/api/v1/api-keys", headers=p.head, json={"tenant_id": p.tenant, "name": "k", "scopes": scopes}).json()  # noqa: E731
    reader, writer = make(["read"]), make(["read", "runs:write"])
    read_head, write_head = ({"Authorization": f"Bearer {k['key']}"} for k in (reader, writer))
    assert client.get("/api/v1/runs", headers=read_head).status_code == 200
    assert new_run(client, p, head=read_head).status_code == 403
    assert new_run(client, p, head=write_head).status_code == 201
    assert connection(client, p, head=write_head).status_code == 403
    assert client.post("/api/v1/api-keys", headers=write_head, json={"tenant_id": p.tenant, "name": "k", "scopes": ["read"]}).status_code == 403
    assert client.get("/api/v1/runs/" + new_run(client, p).json()["id"] + "/issues.csv", headers=write_head).status_code == 403
    listed = client.get("/api/v1/api-keys", headers=p.head).json()["items"]
    assert reader["key"] not in str(listed) and any(k["last_used_at"] for k in listed)
    assert client.delete(f"/api/v1/api-keys/{reader['id']}", headers=p.head).status_code == 204
    assert client.get("/api/v1/runs", headers=read_head).status_code == 401


def test_refresh_rotates_and_reuse_ends_the_session(client: TestClient, person: Any) -> None:
    person(mfa=False)
    first = client.cookies["hdt_refresh"]
    assert client.post("/api/v1/auth/refresh").status_code == 200
    second = client.cookies["hdt_refresh"]
    assert first != second
    client.cookies.clear()
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={first}"}).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={second}"}).status_code == 401


def test_password_change_ends_sessions(client: TestClient, person: Any) -> None:
    p = person()
    cookie = client.cookies["hdt_refresh"]
    assert client.post("/api/v1/auth/password", headers=p.head, json={"current": PASSWORD, "new": "another long password"}).status_code == 204
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={cookie}"}).status_code == 401


def test_reset_mfa(client: TestClient, person: Any) -> None:
    from hudutools import cli
    p = person()
    cookie = client.cookies["hdt_refresh"]
    cli.reset_mfa(p.email)
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={cookie}"}).status_code == 401
    head = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"email": p.email, "password": PASSWORD}).json()["access_token"]}
    assert client.get("/api/v1/auth/me", headers=head).json()["mfa_enrolled"] is False


def test_login_is_limited(client: TestClient, person: Any) -> None:
    p = person(mfa=False)
    codes = [client.post("/api/v1/auth/login", json={"email": p.email, "password": "wrong"}).status_code for _ in range(12)]
    assert codes[0] == 401 and codes[-1] == 429


def test_invites(client: TestClient, person: Any) -> None:
    p = person()
    email = f"{uuid.uuid4().hex}@example.com"
    link = client.post("/api/v1/auth/invites", headers=p.head, json={"tenant_id": p.tenant, "email": email}).json()["link"]
    token = link.rsplit("/", 1)[1]
    joined = client.post("/api/v1/auth/accept-invite", json={"token": token, "password": PASSWORD})
    assert joined.status_code == 200
    assert client.post("/api/v1/auth/accept-invite", json={"token": token, "password": PASSWORD}).status_code == 400
    head = {"Authorization": f"Bearer {joined.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=head).json()["tenants"][0]["role"] == "member"
    assert client.get(f"/api/v1/auth/tenants/{p.tenant}/members", headers=head).status_code == 403


def test_worker_protocol(client: TestClient, person: Any) -> None:
    from hudutools.api.worker_routes import issue_token
    p = person()
    run, other = new_run(client, p).json(), new_run(client, p).json()
    token = {"Authorization": f"Bearer {issue_token(run['id'], 1)}"}
    assert client.get("/api/v1/worker/job", headers=token).status_code == 409  # not running yet
    assert client.get("/api/v1/worker/job", headers=p.head).status_code == 401  # a user token is not a worker token
    assert client.get("/api/v1/runs", headers=token).status_code == 401
    with owner() as conn:
        conn.execute("update app.tenants set thread_hour_rate = 6 where id = %s", (p.tenant,))
        conn.execute("update app.runs set status = 'running', attempts = 1, started_at = now(), thread_hour_rate = 6 where id = %s", (run["id"],))
    job = client.get("/api/v1/worker/job", headers=token).json()
    assert job["hudu_key"] == HUDU_KEY and job["itglue_key"] == ITG_KEY
    issue = {"dedupe_key": "a|1|x", "severity": "error", "stage": "a", "kind": "x", "message": "=1+1"}
    body = {"stages": [{"name": "companies", "position": 1, "title": "Companies", "status": "running"}], "threads": [{"name": "hudu-01", "busy_seconds": 1800, "cpu_seconds": 1}], "issues": [issue], "totals": {"done": 1}}
    client.post(f"/api/v1/runs/{run['id']}/cancel", headers=p.head)
    assert client.post("/api/v1/worker/progress", headers=token, json=body).json()["cancel_requested"] is True
    thread = client.get(f"/api/v1/runs/{run['id']}/threads", headers=p.head).json()["items"][0]
    assert float(thread["cost"]) == 3.0
    found = client.get(f"/api/v1/runs/{run['id']}/issues?resolved=false&severity=error", headers=p.head).json()
    assert found["total"] == 1 and "'=1+1" in client.get(f"/api/v1/runs/{run['id']}/issues.csv", headers=p.head).text
    assert client.get(f"/api/v1/runs/{other['id']}/issues", headers=p.head).json()["total"] == 0
    assert client.post("/api/v1/worker/finish", headers=token, json={"status": "completed_with_issues"}).status_code == 204
    assert client.get("/api/v1/worker/job", headers=token).status_code == 409


def test_cors(client: TestClient) -> None:
    ask = lambda origin: client.options("/api/v1/runs", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}).headers  # noqa: E731
    assert ask("https://good.example.com")["access-control-allow-origin"] == "https://good.example.com"
    assert "access-control-allow-origin" not in ask("https://evil.example.com")
