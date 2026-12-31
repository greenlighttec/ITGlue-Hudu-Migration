"""The API against a real local Supabase: database, Auth and Storage. Start it with supabase/test.sh up."""
from __future__ import annotations

import base64
import os
import shutil
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pyotp
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from mock_apis import HUDU_KEY, ITG_KEY

LOCAL = Path(__file__).parents[2] / "supabase" / "local"
SUPABASE = "http://127.0.0.1:55480"


def running() -> bool:
    try:
        return httpx.get(SUPABASE + "/health", trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


if os.environ.get("CI") and not running():
    raise RuntimeError("the local Supabase is not running")
pytestmark = pytest.mark.skipif(not running(), reason="no local Supabase, see supabase/test.sh")
PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    folder = tmp_path_factory.mktemp("secrets")
    shutil.copytree(LOCAL / "secrets", folder, dirs_exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    (folder / "jwt_private.pem").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    (folder / "jwt_public.pem").write_bytes(key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    (folder / "data_key").write_text(base64.b64encode(os.urandom(32)).decode())
    os.environ |= {"SECRETS_DIR": str(folder), "DB_HOST": "127.0.0.1", "DB_PORT": "55432", "DB_SSLMODE": "disable", "APP_ENV": "development", "PUBLIC_URL": "https://tools.example.com",
                   "CORS_ORIGINS": "https://good.example.com", "SUPABASE_URL": SUPABASE, "SUPABASE_PUBLISHABLE_KEY": (LOCAL / "publishable.env").read_text().strip().split("=", 1)[1]}
    from hudutools.api.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def own_address(client: TestClient) -> None:
    """Every test comes from another address, so limits per address do not add up over tests or processes."""
    client.headers["X-Real-IP"] = str(uuid.UUID(int=uuid.uuid4().int)).replace("-", "")[:4] + "::" + uuid.uuid4().hex[:4]
    client.cookies.clear()


@pytest.fixture
def person(client: TestClient) -> Any:
    from hudutools import cli

    def make(tenant: str | None = None, mfa: bool = True) -> SimpleNamespace:
        client.cookies.clear()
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


def owner() -> psycopg.Connection:
    return psycopg.connect(host="127.0.0.1", port=55432, user="postgres", password=(LOCAL / "secrets" / "db_owner_password").read_text(), dbname="postgres")


@pytest.fixture
def launcher(client: TestClient) -> Any:
    from hudutools.launcher import Launcher
    os.environ |= {"WORKER_IMAGE": "x", "WORKER_NETWORK": "x"}
    return Launcher()


@pytest.fixture(autouse=True)
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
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
                url = path.replace("{issue_id}", "1").replace("{id}", str(uuid.uuid4())).replace("{tenant_id}", str(uuid.uuid4())).replace("{user_id}", str(uuid.uuid4())).replace("{attempt}", "1")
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
    used = pyotp.TOTP(p.secret).now()
    for step in (0, -30):  # the code used when signing in is one of these two
        codes = [client.post("/api/v1/auth/mfa/verify", headers=p.head, json={"code": pyotp.TOTP(p.secret).at(time.time() + step)}).status_code for _ in range(2)]
        assert codes[1] == 400
    assert client.post("/api/v1/auth/mfa/verify", headers=p.head, json={"code": used}).status_code == 400
    assert client.post("/api/v1/auth/mfa/enroll", headers=p.head).status_code == 409


def test_only_tokens_of_this_supabase(client: TestClient, person: Any) -> None:
    """Foreign keys, shared-secret signatures, unsigned tokens, other roles and claims a user can edit get nowhere."""
    import jwt
    from hudutools import supabase
    p = person()
    good = p.head["Authorization"][7:]
    claims, header = jwt.decode(good, options={"verify_signature": False}), jwt.get_unverified_header(good)
    assert header["alg"] == "ES256"
    foreign = ec.generate_private_key(ec.SECP256R1())
    bad = [jwt.encode(claims, foreign, "ES256", {"kid": header["kid"]}), jwt.encode(claims, foreign, "ES256", {"kid": "other"}), jwt.encode(claims, "x" * 64, "HS256", {"kid": header["kid"]}),
           jwt.encode(claims, None, "none"), good[:-4] + "AAAA"]
    for token in bad:
        assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    for change in ({"role": "service_role"}, {"is_anonymous": True}, {"aud": "other"}, {"iss": "https://other.example.com/auth/v1"}, {"exp": 1}):
        old, supabase.keys.keys = supabase.keys.keys, {"test": foreign.public_key()}
        try:
            with pytest.raises(jwt.InvalidTokenError):
                supabase.verify(jwt.encode({**claims, **change}, foreign, "ES256", {"kid": "test"}))
            assert supabase.verify(jwt.encode(claims, foreign, "ES256", {"kid": "test"}))["sub"] == p.id
        finally:
            supabase.keys.keys = old
    supabase.public().auth("PUT", "/user", {"data": {"scopes": ["runs:write"], "aal": "aal2", "role": "service_role"}}, token=good)
    q = client.post("/api/v1/auth/login", json={"email": p.email, "password": PASSWORD}).json()
    assert q["aal"] == "aal1" and connection(client, p, {"Authorization": f"Bearer {q['access_token']}"}).status_code == 403


def test_uninvited_accounts_have_no_access(client: TestClient) -> None:
    from hudutools import supabase
    email = f"{uuid.uuid4().hex}@example.com"
    supabase.admin().auth("POST", "/admin/users", {"email": email, "password": PASSWORD, "email_confirm": True})
    assert client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).status_code == 403
    with pytest.raises(supabase.SupabaseError) as refused:
        supabase.public().auth("POST", "/signup", {"email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD})
    assert refused.value.code == "signup_disabled"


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


def test_api_keys_stay_in_their_tenant(client: TestClient, person: Any) -> None:
    from hudutools import cli
    p, other = person(), person()
    theirs = new_run(client, other).json()
    os.environ["OWNER_PASSWORD"] = PASSWORD
    cli.create_owner(other.tenant_name, p.email)  # the owner of the key now belongs to both
    assert client.get(f"/api/v1/runs/{theirs['id']}", headers=p.head).status_code == 200
    key = client.post("/api/v1/api-keys", headers=p.head, json={"tenant_id": p.tenant, "name": "k", "scopes": ["read", "runs:write", "connections:write"]}).json()["key"]
    head = {"Authorization": f"Bearer {key}"}
    assert [t["id"] for t in client.get("/api/v1/tenants", headers=head).json()["items"]] == [p.tenant]
    assert [t["id"] for t in client.get("/api/v1/auth/me", headers=head).json()["tenants"]] == [p.tenant]
    assert client.get("/api/v1/runs", headers=head).json()["total"] == 0 and client.get(f"/api/v1/runs/{theirs['id']}", headers=head).status_code == 404
    assert client.post(f"/api/v1/runs/{theirs['id']}/cancel", headers=head).status_code == 404
    assert connection(client, other, head=head).status_code == 403 and connection(client, p, head=head).status_code == 201
    assert client.get(f"/api/v1/auth/tenants/{other.tenant}/members", headers=head).status_code == 404
    assert client.get(f"/api/v1/auth/tenants/{p.tenant}/members", headers=head).status_code == 200


def test_refresh_rotates_and_reuse_ends_the_session(client: TestClient, person: Any) -> None:
    person(mfa=False)
    first = client.cookies["hdt_refresh"]
    for _ in range(2):  # Supabase forgives the token before the current one: its answer may have been lost on the way
        assert client.post("/api/v1/auth/refresh").status_code == 200
    second = client.cookies["hdt_refresh"]
    assert first != second
    client.cookies.clear()
    time.sleep(1.5)  # a repeat within a second counts as a network hiccup
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={first}"}).status_code == 401
    time.sleep(1.5)
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={second}"}).status_code == 401


def test_password_change_ends_sessions(client: TestClient, person: Any) -> None:
    p = person()
    cookie = client.cookies["hdt_refresh"]
    change = lambda current, new: client.post("/api/v1/auth/password", headers=p.head, json={"current": current, "new": new}).status_code  # noqa: E731
    assert change("wrong password", "another long password") == 400
    time.sleep(1.1)
    assert change(PASSWORD, "another long password") == 204
    assert client.get("/api/v1/auth/me", headers=p.head).status_code == 401  # the access token too, not only the refresh token
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={cookie}"}).status_code == 401


def test_reset_mfa(client: TestClient, person: Any) -> None:
    from hudutools import cli
    p = person()
    cookie = client.cookies["hdt_refresh"]
    cli.reset_mfa(p.email)
    assert client.post("/api/v1/auth/refresh", headers={"Cookie": f"hdt_refresh={cookie}"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=p.head).status_code == 401
    time.sleep(1.1)
    head = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"email": p.email, "password": PASSWORD}).json()["access_token"]}
    assert client.get("/api/v1/auth/me", headers=head).json()["mfa_enrolled"] is False
    assert client.post("/api/v1/auth/mfa/enroll", headers=head).status_code == 200


def test_login_is_limited(client: TestClient, person: Any) -> None:
    p = person(mfa=False)
    codes = [client.post("/api/v1/auth/login", json={"email": p.email, "password": "wrong"}).status_code for _ in range(12)]
    assert codes[0] == 401 and codes[-1] == 429


def test_invites(client: TestClient, person: Any, launcher: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException
    from hudutools.api import auth
    p = person()

    def invite(email: str) -> str:
        return client.post("/api/v1/auth/invites", headers=p.head, json={"tenant_id": p.tenant, "email": email}).json()["link"].rsplit("/", 1)[1]

    def accept(token: str, password: str) -> Any:
        return client.post("/api/v1/auth/accept-invite", json={"token": token, "password": password})
    email = f"{uuid.uuid4().hex}@example.com"
    token = invite(email)
    assert accept(token, PASSWORD).status_code == 409  # not prepared yet
    launcher.prepare_invites()
    assert accept(token, "a" * 73).status_code == 422  # more than Supabase stores
    with monkeypatch.context() as m:  # Supabase finds the password too weak: the link stays usable
        m.setattr(auth, "_set_password", lambda *a: (_ for _ in ()).throw(HTTPException(422, "weak")))
        assert accept(token, PASSWORD).status_code == 422
    assert accept(token, PASSWORD).status_code == 409
    launcher.prepare_invites()
    joined = accept(token, PASSWORD)
    assert joined.status_code == 200, joined.text
    assert accept(token, PASSWORD).status_code == 400
    head = {"Authorization": f"Bearer {joined.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=head).json()["tenants"][0]["role"] == "member"
    assert client.get(f"/api/v1/auth/tenants/{p.tenant}/members", headers=head).status_code == 403
    # An existing account joins another tenant only with its own password
    q = person()
    token = invite(q.email)
    launcher.prepare_invites()
    assert accept(token, "some other password").status_code == 400
    joined = accept(token, PASSWORD)
    assert joined.status_code == 200 and joined.json()["aal"] == "aal1"
    head = {"Authorization": f"Bearer {joined.json()['access_token']}"}
    assert {t["id"] for t in client.get("/api/v1/auth/me", headers=head).json()["tenants"]} == {p.tenant, q.tenant}


def test_captcha_must_be_on_in_production(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from hudutools import supabase
    from hudutools.api import main
    from hudutools.config import ConfigError
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ConfigError, match="turnstile_secret"):
        main.check_captcha_is_on()
    monkeypatch.setattr(main, "secret", lambda *a, **k: "x")
    with pytest.raises(ConfigError, match="Attack Protection"):
        main.check_captcha_is_on()  # this Supabase answers without a captcha

    def refuse(*a: Any, **k: Any) -> None:
        raise supabase.SupabaseError(400, "captcha_failed", "")
    monkeypatch.setattr(supabase, "public", lambda: SimpleNamespace(auth=refuse))
    main.check_captcha_is_on()


@pytest.fixture(scope="session")
def worker_api(client: TestClient) -> Iterator[str]:
    from hudutools.api.internal import app
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(5)


def running_run(client: TestClient, p: SimpleNamespace) -> tuple[dict[str, Any], str]:
    from hudutools.api.worker_routes import issue_token
    run = new_run(client, p).json()
    with owner() as conn:
        conn.execute("update app.runs set status = 'running', attempts = 1, started_at = now() where id = %s", (run["id"],))
    return run, issue_token(run["id"], 1)


def test_what_a_container_keeps(client: TestClient, person: Any, worker_api: str, launcher: Any, tmp_path: Path) -> None:
    """The real client of the containers against the real worker API, database and Storage; then the log, the items and the cleanup."""
    from hudutools import supabase
    from hudutools.worker import export
    from hudutools.worker.cloud import Cloud
    from hudutools.worker.reporter import Reporter
    from hudutools.worker.store import Store
    p = person()
    run, token = running_run(client, p)
    reporter = Reporter(worker_api, token)
    job = reporter.call("GET", "/job")
    cloud = Cloud(reporter, base64.b64decode(job["data_key"]))
    store = Store(tmp_path / "a.sqlite", cloud)
    store.start_run(run["id"])
    store.put("organizations", 1, "Company", 10, "Example Dental", url="/c/1")
    store.put("documents", 2, "Article", 20, "Old", locator="DOC-1-2")
    store.put("documents", 3, "Article", 30, "Gone")
    store.mark_done("content:documents", 3)
    store.mark_done("read:documents", "all")
    store.link("Article", 20, "organizations", [1])
    store.drop("documents", 3)
    store.put_raw("documents", [{"id": "2", "attributes": {"name": "Secret plan"}}], "page")
    data = os.urandom(3 * 1024 * 1024 + 5)
    size = export.store_archive(cloud, cloud.key, iter([data]))
    store.set("export_size", size)
    assert export.Archive(cloud, cloud.key, size).read(1024 * 1024 - 3, 2 * 1024 * 1024 + 3) == data[1024 * 1024 - 3:2 * 1024 * 1024 + 3]
    again = Store(tmp_path / "b.sqlite", cloud)
    again.start_run(run["id"])
    assert again.items("documents") == store.items("documents") and again.raw("documents") == store.raw("documents") and list(again.links()) == list(store.links())
    assert again.is_done("read:documents", "all") and not again.is_done("content:documents", 3) and again.get("export_size") == size

    # In Storage it is below the tenant and the connection, unreadable, and out of reach for user tokens and the public
    folder = f"{p.tenant}/{run['connection_id']}"
    names = supabase.admin().names(supabase.DATA, folder)
    assert f"{folder}/export/000000" in names and len(names) == 2
    stored = supabase.admin().storage("GET", f"/object/authenticated/{supabase.DATA}/{names[0]}").content
    assert data[:50] not in stored
    for name in names:
        with pytest.raises(supabase.SupabaseError):
            supabase.public().storage("GET", f"/object/authenticated/{supabase.DATA}/{name}", token=p.head["Authorization"][7:])
        with pytest.raises(supabase.SupabaseError):
            supabase.public().storage("GET", f"/object/public/{supabase.DATA}/{name}")
    for name in ("../x", "export/../../x", "other/x", "export", "export/A b"):
        assert httpx.post(worker_api + "/worker/objects/upload", headers={"Authorization": f"Bearer {token}"}, json={"name": name}, trust_env=False).status_code == 422

    # The log: for people of the tenant with a second factor
    cloud.put_log(b"migrated Example Dental", base64.b64decode(job["log_key"]), job["attempt"])
    log = client.get(f"/api/v1/runs/{run['id']}/logs", headers=p.head).json()["items"][0]
    assert client.get(f"/api/v1/runs/{run['id']}/logs/{log['attempt']}", headers=p.head).text == "migrated Example Dental"
    assert client.get(f"/api/v1/runs/{run['id']}/logs/1", headers=p.head).status_code == 404
    items = client.get(f"/api/v1/connections/{run['connection_id']}/items?kind=organizations", headers=p.head).json()["items"]
    assert [i["name"] for i in items] == ["Example Dental"]
    other = person()
    assert client.get(f"/api/v1/runs/{run['id']}/logs/{log['attempt']}", headers=other.head).status_code == 404
    assert client.get(f"/api/v1/connections/{run['connection_id']}/items", headers=other.head).json()["total"] == 0
    with pytest.raises(supabase.SupabaseError):
        supabase.public().storage("GET", f"/object/authenticated/{supabase.LOGS}/{p.tenant}/{run['id']}/{log['attempt']}", token=other.head["Authorization"][7:])

    # When the keys are deleted, the copy of the IT Glue data goes too; what became what stays
    reporter.finish("succeeded")
    assert client.delete(f"/api/v1/connections/{run['connection_id']}/keys", headers=p.head).status_code == 200
    launcher.cleanup()
    assert supabase.admin().names(supabase.DATA, folder) == []
    with owner() as conn:
        left = [conn.execute(f"select count(*) from app.{t} where connection_id = %s", (run["connection_id"],)).fetchone()[0] for t in ("items", "item_tasks", "item_links", "connection_state")]
    assert left == [2, 0, 1, 0]
    assert supabase.admin().names(supabase.LOGS, f"{p.tenant}/{run['id']}")


def test_worker_protocol(client: TestClient, person: Any, worker_api: str) -> None:
    from hudutools.api.worker_routes import issue_token
    p = person()
    worker = httpx.Client(base_url=worker_api, trust_env=False)
    assert client.get("/api/v1/worker/job").status_code == 404  # not part of the public API
    run, other = new_run(client, p).json(), new_run(client, p).json()
    token = {"Authorization": f"Bearer {issue_token(run['id'], 1)}"}
    assert worker.get("/worker/job", headers=token).status_code == 409  # not running yet
    assert worker.get("/worker/job", headers=p.head).status_code == 401  # a user token is not a worker token
    assert client.get("/api/v1/runs", headers=token).status_code == 401
    with owner() as conn:
        conn.execute("update app.tenants set thread_hour_rate = 6 where id = %s", (p.tenant,))
        conn.execute("update app.runs set status = 'running', attempts = 1, started_at = now(), thread_hour_rate = 6 where id = %s", (run["id"],))
    job = worker.get("/worker/job", headers=token).json()
    assert job["hudu_key"] == HUDU_KEY and job["itglue_key"] == ITG_KEY
    issue = {"dedupe_key": "a|1|x", "severity": "error", "stage": "a", "kind": "x", "message": "=1+1"}
    body = {"stages": [{"name": "companies", "position": 1, "title": "Companies", "status": "running"}], "threads": [{"name": "hudu-01", "busy_seconds": 1800, "cpu_seconds": 1}], "issues": [issue], "totals": {"done": 1}}
    client.post(f"/api/v1/runs/{run['id']}/cancel", headers=p.head)
    assert worker.post("/worker/progress", headers=token, json=body).json()["cancel_requested"] is True
    thread = client.get(f"/api/v1/runs/{run['id']}/threads", headers=p.head).json()["items"][0]
    assert float(thread["cost"]) == 3.0
    found = client.get(f"/api/v1/runs/{run['id']}/issues?resolved=false&severity=error", headers=p.head).json()
    assert found["total"] == 1 and "'=1+1" in client.get(f"/api/v1/runs/{run['id']}/issues.csv", headers=p.head).text
    assert client.get(f"/api/v1/runs/{other['id']}/issues", headers=p.head).json()["total"] == 0
    assert worker.post("/worker/finish", headers=token, json={"status": "completed_with_issues"}).status_code == 204
    assert worker.get("/worker/job", headers=token).status_code == 409


def test_cors(client: TestClient) -> None:
    ask = lambda origin: client.options("/api/v1/runs", headers={"Origin": origin, "Access-Control-Request-Method": "GET"}).headers  # noqa: E731
    assert ask("https://good.example.com")["access-control-allow-origin"] == "https://good.example.com"
    assert "access-control-allow-origin" not in ask("https://evil.example.com")
