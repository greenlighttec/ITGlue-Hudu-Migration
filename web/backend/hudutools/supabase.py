"""The two Supabase services used over HTTP: Auth and Storage. The public API works with the publishable key and the caller's own token.
Only the worker API, the launcher and the operator commands hold the secret key."""
from __future__ import annotations

import threading
import time
from functools import lru_cache
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from .config import env, secret

ALGORITHMS = ["ES256", "RS256"]
DATA, LOGS = "migration-data", "run-logs"


class SupabaseError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


class Supabase:
    def __init__(self, key: str, default_token: str | None = None) -> None:
        self.token = default_token
        self.http = httpx.Client(base_url=env("SUPABASE_URL").rstrip("/"), headers={"apikey": key}, timeout=30, trust_env=False)

    def call(self, method: str, path: str, body: Any = None, *, token: str | None = None) -> httpx.Response:
        token = token or self.token
        try:
            reply = self.http.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"} if token else {})
        except httpx.HTTPError as exc:
            raise SupabaseError(503, "unreachable", type(exc).__name__) from exc
        if reply.status_code >= 300:
            try:
                problem = reply.json()
            except ValueError:
                problem = {}
            raise SupabaseError(reply.status_code, str(problem.get("error_code") or problem.get("code") or problem.get("error") or ""),
                                str(problem.get("msg") or problem.get("message") or "")[:300])
        return reply

    def auth(self, method: str, path: str, body: Any = None, *, token: str | None = None) -> Any:
        reply = self.call(method, "/auth/v1" + path, body, token=token)
        return reply.json() if reply.content else None

    # ---------- Storage ----------
    def storage(self, method: str, path: str, body: Any = None, *, token: str | None = None) -> httpx.Response:
        return self.call(method, "/storage/v1" + path, body, token=token)

    def upload_url(self, bucket: str, path: str) -> str:
        reply = self.http.post(f"/storage/v1/object/upload/sign/{bucket}/{quote(path)}", json={}, headers={"Authorization": f"Bearer {self.token}", "x-upsert": "true"})
        if reply.status_code >= 300:
            raise SupabaseError(reply.status_code, "sign", reply.text[:200])
        return f"{str(self.http.base_url).rstrip('/')}/storage/v1{reply.json()['url']}"

    def download_url(self, bucket: str, path: str, seconds: int) -> str:
        return f"{str(self.http.base_url).rstrip('/')}/storage/v1" + self.storage("POST", f"/object/sign/{bucket}/{quote(path)}", {"expiresIn": seconds}).json()["signedURL"]

    def names(self, bucket: str, folder: str) -> list[str]:
        """Everything below `folder`, as full paths."""
        found: list[str] = []
        folders = [folder.rstrip("/")]
        while folders:
            top, offset = folders.pop(), 0
            while True:
                rows = self.storage("POST", f"/object/list/{bucket}", {"prefix": top, "limit": 1000, "offset": offset, "sortBy": {"column": "name", "order": "asc"}}).json()
                for row in rows:
                    (found if row["id"] else folders).append(f"{top}/{row['name']}")
                if len(rows) < 1000:
                    break
                offset += 1000
        return found

    def delete(self, bucket: str, folder: str) -> int:
        names = self.names(bucket, folder)
        self.remove(bucket, names)
        return len(names)

    def remove(self, bucket: str, names: list[str]) -> None:
        for start in range(0, len(names), 500):
            self.storage("DELETE", f"/object/{bucket}", {"prefixes": names[start:start + 500]})


@lru_cache
def public() -> Supabase:
    return Supabase(env("SUPABASE_PUBLISHABLE_KEY"))


@lru_cache
def admin() -> Supabase:
    """Private services and operator commands only."""
    key = secret("supabase_secret_key")
    return Supabase(key, key)


class Keys:
    """Public signing keys of the project. An unknown key id fetches them again, at most every 30 seconds."""

    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}
        self.fetched = 0.0
        self.lock = threading.Lock()

    def get(self, kid: str) -> Any:
        with self.lock:
            age = time.monotonic() - self.fetched
            if not self.fetched or age > 600 or (kid not in self.keys and age > 30):
                found = public().auth("GET", "/.well-known/jwks.json")["keys"]
                self.keys = {k["kid"]: jwt.PyJWK(k).key for k in found if k.get("alg") in ALGORITHMS and k.get("kid")}
                self.fetched = time.monotonic()
            return self.keys.get(kid)


keys = Keys()


def verify(token: str) -> dict[str, Any]:
    """Claims of an access token made by Supabase Auth. Shared-secret signatures (HS256) are refused."""
    header = jwt.get_unverified_header(token)
    if header.get("alg") not in ALGORITHMS:
        raise jwt.InvalidAlgorithmError("only ES256 and RS256 are accepted")
    key = keys.get(str(header.get("kid")))
    if key is None:
        raise jwt.InvalidTokenError("unknown signing key")
    claims = jwt.decode(token, key, algorithms=[header["alg"]], audience="authenticated", issuer=env("SUPABASE_JWT_ISSUER", "") or f"{env('SUPABASE_URL').rstrip('/')}/auth/v1",
                        options={"require": ["exp", "iat", "sub", "aud", "iss", "session_id"]})
    if claims.get("role") != "authenticated" or claims.get("is_anonymous"):
        raise jwt.InvalidTokenError("not a user token")
    return claims
