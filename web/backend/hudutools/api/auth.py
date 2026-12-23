"""Sign-in: password + TOTP, short access tokens, rotating refresh tokens with reuse detection, invitations."""
from __future__ import annotations

import time
from typing import Annotated, Any
from urllib.parse import quote

import httpx
import pyotp
import segno
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .. import crypto
from ..config import env, is_production, secret
from . import db
from .security import ACCESS_TTL, Caller, User, client_ip, limit, owner_tenant, require_step_up

router = APIRouter(prefix="/auth", tags=["auth"])
REFRESH_TTL_DAYS = 7
INVITE_MINUTES = 30
COOKIE = "hdt_refresh"
_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("not-a-password")

Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
Password = Annotated[str, StringConstraints(min_length=12, max_length=200)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{6}$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Body):
    email: Email
    password: str = Field(max_length=200)
    captcha: str = Field("", max_length=4000)


class CodeIn(Body):
    code: Code


class Accept(Body):
    token: str = Field(max_length=200)
    password: Password
    captcha: str = Field("", max_length=4000)


class PasswordChange(Body):
    current: str = Field(max_length=200)
    new: Password


class Invite(Body):
    tenant_id: str
    email: Email
    role: Annotated[str, StringConstraints(pattern="^(owner|member)$")] = "member"


def check_captcha(token: str, ip: str) -> None:
    key = secret("turnstile_secret", required=False)
    if not key:
        return  # main.py refuses to start in production without it
    try:
        reply = httpx.post("https://challenges.cloudflare.com/turnstile/v0/siteverify", data={"secret": key, "response": token, "remoteip": ip}, timeout=10).json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Could not check the captcha, try again") from exc
    if not reply.get("success"):
        raise HTTPException(400, "Captcha failed, reload and try again")


def verify_password(stored: str, given: str) -> bool:
    try:
        return _hasher.verify(stored, given)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=REFRESH_TTL_DAYS * 86400, httponly=True, secure=is_production(), samesite="strict", path="/api/v1/auth")


def _access(user: dict[str, Any], session: dict[str, Any]) -> dict[str, Any]:
    claims: dict[str, Any] = {"sub": str(user["id"]), "role": "authenticated", "aal": session["aal"], "session_id": str(session["id"])}
    if session["aal2_at"]:
        claims["aal2_at"] = int(session["aal2_at"].timestamp())
    return {"access_token": crypto.sign("user", claims, ACCESS_TTL), "expires_in": ACCESS_TTL, "aal": session["aal"], "mfa_enrolled": user["totp_confirmed_at"] is not None}


def _new_session(conn: Any, user: dict[str, Any], response: Response) -> dict[str, Any]:
    token = crypto.new_opaque("rt")
    session = conn.execute("insert into app.sessions (user_id, refresh_hash, expires_at) values (%s, %s, now() + make_interval(days => %s)) returning *",
                           (user["id"], crypto.digest(token), REFRESH_TTL_DAYS)).fetchone()
    _set_cookie(response, token)
    return _access(user, session)


@router.get("/config")
def auth_config() -> dict[str, Any]:
    """Public values the sign-in page needs."""
    return {"turnstile_site_key": env("TURNSTILE_SITE_KEY", "")}


@router.post("/login")
def login(body: Login, request: Request, response: Response) -> dict[str, Any]:
    ip = client_ip(request)
    limit(f"login:{ip}", 20, 300)
    limit(f"login:{body.email}", 10, 300)
    check_captcha(body.captcha, ip)
    with db.service() as conn:
        user = conn.execute("select *, coalesce(locked_until > now(), false) as locked from app.users where email = %s", (body.email,)).fetchone()
        ok = verify_password(user["password_hash"] if user else _DUMMY_HASH, body.password)
        if user and ok and not user["locked"]:
            conn.execute("update app.users set failed_logins = 0, locked_until = null where id = %s", (user["id"],))
            db.audit(conn, "auth.login", actor=user["id"], ip=ip)
            return _new_session(conn, user, response)
        if user and not user["locked"]:
            conn.execute("""update app.users set failed_logins = failed_logins + 1,
                locked_until = case when failed_logins + 1 >= 10 then now() + interval '15 minutes' end where id = %s""", (user["id"],))
        db.audit(conn, "auth.login_failed", actor=user["id"] if user else None, ip=ip)
    raise HTTPException(401, "Wrong email or password")


@router.post("/refresh")
def refresh(request: Request, response: Response) -> dict[str, Any]:
    ip = client_ip(request)
    limit(f"refresh:{ip}", 120, 300)
    token = request.cookies.get(COOKIE, "")
    if not token:
        raise HTTPException(401, "Sign in first")
    hashed = crypto.digest(token)
    reused = False
    with db.service() as conn:
        session = conn.execute("select * from app.sessions where refresh_hash = %s and revoked_at is null and expires_at > now() for update", (hashed,)).fetchone()
        if session:
            new = crypto.new_opaque("rt")
            conn.execute("update app.sessions set refresh_hash = %s, previous_hash = %s where id = %s", (crypto.digest(new), hashed, session["id"]))
            user = conn.execute("select * from app.users where id = %s", (session["user_id"],)).fetchone()
            _set_cookie(response, new)
            return _access(user, session)
        # A rotated token coming back means it was copied: end the session.
        stolen = conn.execute("update app.sessions set revoked_at = now() where previous_hash = %s and revoked_at is null returning user_id", (hashed,)).fetchone()
        if stolen:
            reused = True
            db.audit(conn, "auth.refresh_reused", actor=stolen["user_id"], ip=ip)
    raise HTTPException(401, "Session ended for safety, sign in again" if reused else "Sign in first")


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE, "")
    if token:
        with db.service() as conn:
            conn.execute("update app.sessions set revoked_at = now() where refresh_hash = %s", (crypto.digest(token),))
    response.delete_cookie(COOKIE, path="/api/v1/auth")


def _interactive(caller: Caller) -> str:
    if not caller.session_id:
        raise HTTPException(403, "Not available to API keys")
    return caller.session_id


@router.get("/me")
def me(caller: User) -> dict[str, Any]:
    with db.service() as conn:
        user = conn.execute("select id, email, totp_confirmed_at is not null as mfa_enrolled from app.users where id = %s", (caller.user_id,)).fetchone()
    with caller.tx() as conn:
        tenants = conn.execute("""select t.id, t.name, t.max_threads, t.thread_hour_rate, t.currency, m.role
                                  from app.tenants t join app.memberships m on m.tenant_id = t.id order by t.name""").fetchall()
    return {**user, "aal": caller.claims["aal"], "tenants": tenants}


@router.post("/mfa/enroll")
def mfa_enroll(caller: User) -> dict[str, str]:
    """Starts TOTP setup. Refused once a factor is confirmed."""
    _interactive(caller)
    key = pyotp.random_base32()
    with db.service() as conn:
        user = conn.execute("update app.users set totp_secret_enc = %s where id = %s and totp_confirmed_at is null returning email",
                            (crypto.encrypt(key, f"totp:{caller.user_id}"), caller.user_id)).fetchone()
    if not user:
        raise HTTPException(409, "An authenticator is already set up")
    uri = pyotp.TOTP(key).provisioning_uri(user["email"], issuer_name="Hudu Tools")
    return {"secret": key, "qr_svg": segno.make(uri).svg_inline(scale=4, dark="#111", light="#fff")}


@router.post("/mfa/verify")
def mfa_verify(body: CodeIn, caller: User) -> dict[str, Any]:
    """Confirms a new authenticator, or raises this session to aal2. Each code works once."""
    session_id = _interactive(caller)
    limit(f"mfa:{caller.user_id}", 10, 300)
    with db.service() as conn:
        user = conn.execute("select * from app.users where id = %s for update", (caller.user_id,)).fetchone()
        step = int(time.time()) // 30
        matched = None
        if user["totp_secret_enc"]:
            totp = pyotp.TOTP(crypto.decrypt(user["totp_secret_enc"], f"totp:{caller.user_id}"))
            matched = next((s for s in (step, step - 1) if s > user["totp_last_step"] and pyotp.utils.strings_equal(totp.at(s * 30), body.code)), None)
        if matched is not None:
            user = conn.execute("update app.users set totp_last_step = %s, totp_confirmed_at = coalesce(totp_confirmed_at, now()) where id = %s returning *",
                                (matched, caller.user_id)).fetchone()
            session = conn.execute("update app.sessions set aal = 'aal2', aal2_at = now() where id = %s and revoked_at is null returning *", (session_id,)).fetchone()
            if not session:
                raise HTTPException(401, "Sign in again")
            db.audit(conn, "auth.mfa_verified", actor=caller.user_id, ip=caller.ip)
            return _access(user, session)
        db.audit(conn, "auth.mfa_failed", actor=caller.user_id, ip=caller.ip)
    raise HTTPException(400, "That code is not valid. Wait for the next one and try again")


@router.post("/password", status_code=204)
def change_password(body: PasswordChange, caller: User, response: Response) -> None:
    """Ends every session of the user."""
    _interactive(caller)
    require_step_up(caller)
    with db.service() as conn:
        user = conn.execute("select * from app.users where id = %s", (caller.user_id,)).fetchone()
        if not verify_password(user["password_hash"], body.current):
            raise HTTPException(400, "Current password is wrong")
        conn.execute("update app.users set password_hash = %s where id = %s", (_hasher.hash(body.new), caller.user_id))
        conn.execute("update app.sessions set revoked_at = now() where user_id = %s and revoked_at is null", (caller.user_id,))
        db.audit(conn, "auth.password_changed", actor=caller.user_id, ip=caller.ip)
    response.delete_cookie(COOKIE, path="/api/v1/auth")


# ---------- people ----------
@router.get("/tenants/{tenant_id}/members", tags=["team"])
def members(tenant_id: str, caller: User) -> dict[str, Any]:
    with db.service() as conn:
        owner_tenant(conn, caller, tenant_id)
        rows = conn.execute("""select u.id, u.email, m.role, m.created_at, u.totp_confirmed_at is not null as mfa_enrolled
                               from app.memberships m join app.users u on u.id = m.user_id where m.tenant_id = %s order by u.email limit 500""", (tenant_id,)).fetchall()
    return {"items": rows, "total": len(rows)}


@router.delete("/tenants/{tenant_id}/members/{user_id}", status_code=204, tags=["team"])
def remove_member(tenant_id: str, user_id: str, caller: User) -> None:
    require_step_up(caller)
    if user_id == caller.user_id:
        raise HTTPException(409, "You cannot remove yourself")
    with db.service() as conn:
        owner_tenant(conn, caller, tenant_id)
        gone = conn.execute("delete from app.memberships where tenant_id = %s and user_id = %s returning user_id", (tenant_id, user_id)).fetchone()
        if not gone:
            raise HTTPException(404, "Not found")
        conn.execute("update app.sessions set revoked_at = now() where user_id = %s and revoked_at is null", (user_id,))
        conn.execute("update app.api_keys set revoked_at = now() where created_by = %s and tenant_id = %s and revoked_at is null", (user_id, tenant_id))
        db.audit(conn, "team.member_removed", tenant_id=tenant_id, actor=caller.user_id, target=user_id, ip=caller.ip)


@router.post("/invites", status_code=201, tags=["team"])
def invite(body: Invite, caller: User) -> dict[str, Any]:
    """Returns a single-use link valid for 30 minutes. It is shown once and never logged."""
    require_step_up(caller)
    token = crypto.new_opaque("inv")
    with db.service() as conn:
        owner_tenant(conn, caller, body.tenant_id)
        conn.execute("""insert into app.invites (tenant_id, email, role, token_hash, created_by, expires_at)
                        values (%s, %s, %s, %s, %s, now() + make_interval(mins => %s))""",
                     (body.tenant_id, body.email, body.role, crypto.digest(token), caller.user_id, INVITE_MINUTES))
        db.audit(conn, "team.invited", tenant_id=body.tenant_id, actor=caller.user_id, target=body.email, ip=caller.ip, role=body.role)
    return {"link": f"{env('PUBLIC_URL')}/#/invite/{quote(token)}", "expires_in": INVITE_MINUTES * 60}


@router.post("/accept-invite")
def accept_invite(body: Accept, request: Request, response: Response) -> dict[str, Any]:
    ip = client_ip(request)
    limit(f"invite:{ip}", 20, 300)
    check_captcha(body.captcha, ip)
    with db.service() as conn:
        inv = conn.execute("update app.invites set used_at = now() where token_hash = %s and used_at is null and expires_at > now() returning *",
                           (crypto.digest(body.token),)).fetchone()
        if not inv:
            raise HTTPException(400, "This invitation has expired or was already used")
        user = conn.execute("select * from app.users where email = %s", (inv["email"],)).fetchone()
        if user and not verify_password(user["password_hash"], body.password):
            raise HTTPException(400, "This email already has an account: enter its current password")
        if not user:
            user = conn.execute("insert into app.users (email, password_hash) values (%s, %s) returning *", (inv["email"], _hasher.hash(body.password))).fetchone()
        conn.execute("insert into app.memberships (user_id, tenant_id, role) values (%s, %s, %s) on conflict (user_id, tenant_id) do nothing",
                     (user["id"], inv["tenant_id"], inv["role"]))
        db.audit(conn, "team.invite_accepted", tenant_id=inv["tenant_id"], actor=user["id"], ip=ip)
        return _new_session(conn, user, response)
