"""Caller identity, rate limits, URL safety."""
from __future__ import annotations

import ipaddress
import socket
import time
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, HTTPException, Request
from psycopg import Connection

from .. import crypto, supabase
from ..config import env
from . import db

STEP_UP_TTL = 15 * 60
API_KEY_PREFIX = "hdt"


@dataclass(frozen=True)
class Caller:
    user_id: str
    claims: dict[str, Any]
    ip: str
    token: str = field(default="", repr=False)  # the caller's own Supabase token; empty for API keys

    def tx(self) -> Any:
        return db.tx("authenticated", self.claims)

    @property
    def session_id(self) -> str | None:
        return self.claims.get("session_id")


def client_ip(request: Request) -> str:
    # nginx is the only way in and overwrites X-Real-IP.
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "0.0.0.0")
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return "0.0.0.0"


def limit(key: str, hits: int, seconds: int) -> None:
    with db.service() as conn:
        row = conn.execute(
            """insert into app.rate_buckets as b (key, window_start, hits) values (%(k)s, now(), 1)
               on conflict (key) do update set
                 hits = case when b.window_start < now() - make_interval(secs => %(s)s) then 1 else b.hits + 1 end,
                 window_start = case when b.window_start < now() - make_interval(secs => %(s)s) then now() else b.window_start end
               returning hits""",
            {"k": key, "s": seconds},
        ).fetchone()
    if row["hits"] > hits:
        raise HTTPException(429, "Too many requests, try again later", headers={"Retry-After": str(seconds)})


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
    return token


def _from_api_key(key: str) -> dict[str, Any]:
    with db.service() as conn:
        row = conn.execute(
            """update app.api_keys k set last_used_at = now() where key_hash = %s and revoked_at is null and expires_at > now()
               and exists (select 1 from app.memberships m where m.user_id = k.created_by and m.tenant_id = k.tenant_id and m.role = 'owner')
               returning id, tenant_id, created_by, scopes""",
            (crypto.digest(key),),
        ).fetchone()
    if not row:
        raise HTTPException(401, "API key is unknown, expired or revoked")
    # Exchanged per request for a short-lived token of the owner, limited to the key's tenant and scopes; never aal2.
    token = crypto.sign("user", {"sub": str(row["created_by"]), "role": "authenticated", "aal": "aal1", "scopes": row["scopes"], "api_key_id": str(row["id"]), "tenant_id": str(row["tenant_id"])}, 60)
    return crypto.verify(token, "user")


def user_claims(token: str) -> dict[str, Any]:
    """Verifies a Supabase token and reduces it to what authorization uses. Nothing a user can edit (user_metadata) gets through."""
    verified = supabase.verify(token)
    methods = [m for m in verified.get("amr") or [] if isinstance(m, dict) and m.get("timestamp")]
    began = min((m["timestamp"] for m in methods), default=verified["iat"])
    with db.service() as conn:
        profile = conn.execute("select extract(epoch from date_trunc('second', signed_out_before)) as cutoff from app.profiles where id = %s", (verified["sub"],)).fetchone()
    if not profile:
        raise HTTPException(403, "This account has no access. Ask an owner for an invitation")
    if profile["cutoff"] and began <= profile["cutoff"]:  # tokens know full seconds only, so the whole second of the cutoff is out
        raise HTTPException(401, "Session ended, sign in again")
    claims = {"sub": verified["sub"], "role": "authenticated", "aal": verified.get("aal", "aal1"), "session_id": verified["session_id"]}
    if claims["aal"] == "aal2":
        claims["aal2_at"] = max((m["timestamp"] for m in methods if m.get("method") == "totp"), default=0)
    return claims


def current_caller(request: Request) -> Caller:
    ip = client_ip(request)
    token = bearer(request)
    is_key = token.startswith(API_KEY_PREFIX + "_")
    try:
        claims = _from_api_key(token) if is_key else user_claims(token)
    except jwt.InvalidTokenError as exc:
        limit(f"badtoken:{ip}", 60, 300)
        raise HTTPException(401, "Session expired, sign in again") from exc
    except HTTPException:
        limit(f"badtoken:{ip}", 60, 300)
        raise
    limit(f"user:{claims['sub']}", 600, 60)
    return Caller(claims["sub"], claims, ip, "" if is_key else token)


User = Annotated[Caller, Depends(current_caller)]


def require(caller: Caller, scope: str) -> None:
    """Same rule as app_private.may(); RLS enforces it again."""
    if caller.claims.get("aal") != "aal2" and scope not in caller.claims.get("scopes", []):
        raise HTTPException(403, {"code": "mfa_required", "message": "Verify your second factor first"} if caller.session_id else f"This API key lacks the {scope} scope")


def require_step_up(caller: Caller) -> None:
    if caller.claims.get("aal") != "aal2" or time.time() - caller.claims.get("aal2_at", 0) > STEP_UP_TTL:
        raise HTTPException(403, {"code": "step_up_required", "message": "Enter a fresh code from your authenticator app"})


def owner_tenant(conn: Connection, caller: Caller, tenant_id: Any) -> None:
    if "api_key_id" in caller.claims and caller.claims.get("tenant_id") != str(tenant_id).lower():  # callers of this use a role that RLS does not limit to the key's tenant
        raise HTTPException(404, "Tenant not found")
    row = conn.execute("select role from app.memberships where user_id = %s and tenant_id = %s", (caller.user_id, tenant_id)).fetchone()
    if not row:
        raise HTTPException(404, "Tenant not found")
    if row["role"] != "owner":
        raise HTTPException(403, "Only an owner can do this")


def is_public_address(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_global and not addr.is_multicast


def check_hudu_url(url: str) -> str:
    """Normalizes to scheme://host[:port]. Private targets are refused unless the operator allowlisted the host."""
    parts = urlsplit(url.strip() if "://" in url else f"https://{url.strip()}")
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password:
        raise HTTPException(422, "Enter the Hudu address, for example https://docs.example.com")
    allowed = {h.strip().lower() for h in env("PRIVATE_HUDU_HOSTS", "").split(",") if h.strip()}
    if host not in allowed:
        if parts.scheme != "https":
            raise HTTPException(422, "The Hudu address must use https")
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)}
        except OSError as exc:
            raise HTTPException(422, f"{host} does not resolve") from exc
        if not all(is_public_address(a) for a in addresses):
            raise HTTPException(422, f"{host} points to a private address")
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"
