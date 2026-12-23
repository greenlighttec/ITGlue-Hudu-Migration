"""Sign-in through Supabase Auth (password + TOTP), sessions, invitations and people. The page only talks to these endpoints."""
from __future__ import annotations

import logging
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .. import crypto, supabase
from ..config import env, is_production, secret
from ..supabase import SupabaseError
from . import db
from .security import Caller, User, client_ip, limit, owner_tenant, require_step_up, user_claims

router = APIRouter(prefix="/auth", tags=["auth"])
REFRESH_TTL_DAYS = 7
INVITE_MINUTES = 30
COOKIE = "hdt_refresh"
log = logging.getLogger("hudutools.api")

Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
Password = Annotated[str, StringConstraints(min_length=12, max_length=72)]  # Supabase accepts no more than 72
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
    captcha: str = Field("", max_length=4000)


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


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=REFRESH_TTL_DAYS * 86400, httponly=True, secure=is_production(), samesite="strict", path="/api/v1/auth")


def _call(method: str, path: str, body: Any = None, *, token: str | None = None, on_error: dict[str, tuple[int, str]] | None = None, default: tuple[int, str] | None = None) -> Any:
    """Supabase Auth with our messages. Its own ones can tell strangers which accounts exist."""
    try:
        return supabase.public().auth(method, path, body, token=token)
    except SupabaseError as exc:
        if exc.status == 429:
            raise HTTPException(429, "Too many requests, try again later", headers={"Retry-After": "60"}) from exc
        if exc.code == "captcha_failed":
            raise HTTPException(400, "Captcha failed, reload and try again") from exc
        known = (on_error or {}).get(exc.code) or (default if exc.status < 500 else None)
        if known:
            raise HTTPException(*known) from exc
        log.error("Supabase Auth %s %s: %s %s", method, path.split("?")[0], exc.status, exc.code)
        raise HTTPException(503, "The sign-in service has a problem, try again") from exc


def _password(email: str, password: str, captcha: str, wrong: tuple[int, str]) -> dict[str, Any]:
    """Supabase checks the captcha itself; each captcha answer works once, so it is not checked here too."""
    return _call("POST", "/token?grant_type=password", {"email": email, "password": password, "gotrue_meta_security": {"captcha_token": captcha}}, default=wrong)


def _session(reply: dict[str, Any], response: Response) -> tuple[dict[str, Any], dict[str, Any]]:
    """Hands the session to the browser: refresh token as a cookie scripts cannot read, access token in the answer."""
    claims = user_claims(reply["access_token"])
    with db.service() as conn:
        profile = conn.execute("select mfa_enrolled from app.profiles where id = %s", (claims["sub"],)).fetchone()
    _set_cookie(response, reply["refresh_token"])
    return {"access_token": reply["access_token"], "expires_in": reply["expires_in"], "aal": claims["aal"], "mfa_enrolled": profile["mfa_enrolled"]}, claims


def _log_everywhere(conn: Any, action: str, user_id: Any, ip: str) -> None:
    """One line per tenant of the person, so its owners see it."""
    tenants = conn.execute("select tenant_id from app.memberships where user_id = %s", (user_id,)).fetchall()
    for tenant in tenants or [{"tenant_id": None}]:
        db.audit(conn, action, tenant_id=tenant["tenant_id"], actor=user_id, ip=ip)


@router.get("/config")
def auth_config() -> dict[str, Any]:
    """Public values the sign-in page needs."""
    return {"turnstile_site_key": env("TURNSTILE_SITE_KEY", "")}


@router.post("/login")
def login(body: Login, request: Request, response: Response) -> dict[str, Any]:
    ip = client_ip(request)
    limit(f"login:{ip}", 20, 300)
    limit(f"login:{body.email}", 10, 300)
    try:
        reply = _password(body.email, body.password, body.captcha, (401, "Wrong email or password"))
    except HTTPException as exc:
        if exc.status_code == 401:
            with db.service() as conn:
                known = conn.execute("select id from app.profiles where email = %s", (body.email,)).fetchone()
                _log_everywhere(conn, "auth.login_failed", known["id"] if known else None, ip)
        raise
    result, claims = _session(reply, response)
    with db.service() as conn:
        conn.execute("update app.profiles set last_sign_in_at = now() where id = %s", (claims["sub"],))
        _log_everywhere(conn, "auth.login", claims["sub"], ip)
    return result


@router.post("/refresh")
def refresh(request: Request, response: Response) -> dict[str, Any]:
    """Supabase replaces the refresh token on each use and ends the session when an old one comes back."""
    ip = client_ip(request)
    limit(f"refresh:{ip}", 120, 300)
    token = request.cookies.get(COOKIE, "")
    if not token:
        raise HTTPException(401, "Sign in first")
    reply = _call("POST", "/token?grant_type=refresh_token", {"refresh_token": token}, default=(401, "Sign in first"),
                  on_error={"refresh_token_already_used": (401, "Session ended for safety, sign in again")})
    return _session(reply, response)[0]


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    ip = client_ip(request)
    limit(f"logout:{ip}", 60, 300)
    if token := request.cookies.get(COOKIE, ""):
        try:
            fresh = supabase.public().auth("POST", "/token?grant_type=refresh_token", {"refresh_token": token})
            supabase.public().auth("POST", "/logout?scope=local", token=fresh["access_token"])
        except SupabaseError as exc:
            if exc.status >= 500:
                log.error("logout: %s", exc.code)
    response.delete_cookie(COOKIE, path="/api/v1/auth")


def _interactive(caller: Caller) -> str:
    if not caller.token:
        raise HTTPException(403, "Not available to API keys")
    return caller.token


@router.get("/me")
def me(caller: User) -> dict[str, Any]:
    with db.service() as conn:
        user = conn.execute("select id, email, mfa_enrolled from app.profiles where id = %s", (caller.user_id,)).fetchone()
    with caller.tx() as conn:
        tenants = conn.execute("""select t.id, t.name, t.max_threads, t.thread_hour_rate, t.currency, m.role
                                  from app.tenants t join app.memberships m on m.tenant_id = t.id order by t.name""").fetchall()
    return {**user, "aal": caller.claims["aal"], "tenants": tenants}


def _factors(token: str) -> list[dict[str, Any]]:
    return [f for f in _call("GET", "/user", token=token).get("factors") or [] if f["factor_type"] == "totp"]


@router.post("/mfa/enroll")
def mfa_enroll(caller: User) -> dict[str, str]:
    """Starts TOTP setup. Refused once a factor is confirmed."""
    token = _interactive(caller)
    limit(f"enroll:{caller.user_id}", 10, 300)
    factors = _factors(token)
    if any(f["status"] == "verified" for f in factors):
        raise HTTPException(409, "An authenticator is already set up")
    for unfinished in factors:
        _call("DELETE", f"/factors/{unfinished['id']}", token=token)
    totp = _call("POST", "/factors", {"factor_type": "totp", "friendly_name": "Authenticator", "issuer": "Hudu Tools"}, token=token)["totp"]
    return {"secret": totp["secret"], "qr_svg": totp["qr_code"]}


@router.post("/mfa/verify")
def mfa_verify(body: CodeIn, caller: User, response: Response) -> dict[str, Any]:
    """Confirms a new authenticator, or raises this session to aal2. Each code works once."""
    token = _interactive(caller)
    limit(f"mfa:{caller.user_id}", 10, 300)
    wrong = (400, "That code is not valid. Wait for the next one and try again")
    try:
        limit(f"code:{crypto.digest(caller.user_id + body.code).hex()}", 1, 120)  # Supabase accepts a code again while it is valid
    except HTTPException as exc:
        raise HTTPException(*wrong) from exc
    factors = _factors(token)
    factor = next((f for f in factors if f["status"] == "verified"), None) or next(iter(factors), None)
    if not factor:
        raise HTTPException(409, "Set up an authenticator first")
    try:
        challenge = _call("POST", f"/factors/{factor['id']}/challenge", {}, token=token)
        reply = _call("POST", f"/factors/{factor['id']}/verify", {"challenge_id": challenge["id"], "code": body.code}, token=token, default=wrong)
    except HTTPException as exc:
        if exc.status_code == 400:
            with db.service() as conn:
                _log_everywhere(conn, "auth.mfa_failed", caller.user_id, caller.ip)
        raise
    with db.service() as conn:
        conn.execute("update app.profiles set mfa_enrolled = true where id = %s", (caller.user_id,))
        _log_everywhere(conn, "auth.mfa_verified", caller.user_id, caller.ip)
    return _session(reply, response)[0]


@router.post("/password", status_code=204)
def change_password(body: PasswordChange, caller: User, response: Response) -> None:
    """Ends every session of the user."""
    token = _interactive(caller)
    require_step_up(caller)
    limit(f"password:{caller.user_id}", 5, 300)
    with db.service() as conn:
        email = conn.execute("select email from app.profiles where id = %s", (caller.user_id,)).fetchone()["email"]
    _password(email, body.current, body.captcha, (400, "Current password is wrong"))  # Supabase does not compare it when changing
    _set_password(token, body.new)
    _call("POST", "/logout?scope=global", token=token)
    with db.service() as conn:
        conn.execute("update app.profiles set signed_out_before = now() where id = %s", (caller.user_id,))
        _log_everywhere(conn, "auth.password_changed", caller.user_id, caller.ip)
    response.delete_cookie(COOKIE, path="/api/v1/auth")


def _set_password(token: str, password: str) -> None:
    _call("PUT", "/user", {"password": password}, token=token, on_error={
        "weak_password": (422, "This password is too weak or known from a leak. Choose another one"), "same_password": (422, "The new password must be different")})


# ---------- people ----------
@router.get("/tenants/{tenant_id}/members", tags=["team"])
def members(tenant_id: str, caller: User) -> dict[str, Any]:
    with db.service() as conn:
        owner_tenant(conn, caller, tenant_id)
        rows = conn.execute("""select u.id, u.email, m.role, m.created_at, u.mfa_enrolled, u.last_sign_in_at
                               from app.memberships m join app.profiles u on u.id = m.user_id where m.tenant_id = %s order by u.email limit 500""", (tenant_id,)).fetchall()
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
        conn.execute("update app.profiles set signed_out_before = now() where id = %s", (user_id,))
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
    """A new account chooses its password here. An existing one has to prove itself with its current password."""
    ip = client_ip(request)
    limit(f"invite:{ip}", 20, 300)
    with db.service() as conn:
        inv = conn.execute("select * from app.invites where token_hash = %s and used_at is null and expires_at > now()", (crypto.digest(body.token),)).fetchone()
    if not inv:
        raise HTTPException(400, "This invitation has expired or was already used")
    limit(f"accept:{inv['id']}", 10, 300)
    if not inv["prepared_at"]:
        raise HTTPException(409, "The invitation is being prepared. Try again in a few seconds")
    if inv["method"] == "login":
        reply = _password(inv["email"], body.password, body.captcha, (400, "This email already has an account: enter its current password"))
    else:
        check_captcha(body.captcha, ip)
        reply = _new_account(inv, body.password)
    user_id = reply["user"]["id"]
    with db.service() as conn:
        if not conn.execute("update app.invites set used_at = now(), otp_hash = null where id = %s and used_at is null returning id", (inv["id"],)).fetchone():
            raise HTTPException(400, "This invitation has expired or was already used")
        conn.execute("insert into app.profiles (id, email, last_sign_in_at) values (%s, %s, now()) on conflict (id) do update set last_sign_in_at = now()", (user_id, inv["email"]))
        conn.execute("insert into app.memberships (user_id, tenant_id, role) values (%s, %s, %s) on conflict (user_id, tenant_id) do nothing", (user_id, inv["tenant_id"], inv["role"]))
        db.audit(conn, "team.invite_accepted", tenant_id=inv["tenant_id"], actor=user_id, ip=ip)
    return _session(reply, response)[0]


def _new_account(inv: dict[str, Any], password: str) -> dict[str, Any]:
    """Uses the one-time code the launcher prepared. It works once, so the launcher is asked for the next one before this one is tried:
    a refused password or a crash in between then only costs the person a few seconds."""
    with db.service() as conn:
        conn.execute("update app.invites set method = 'recovery', prepared_at = null, otp_hash = null where id = %s", (inv["id"],))
    reply = _call("POST", "/verify", {"type": inv["method"], "token_hash": inv["otp_hash"]}, default=(409, "The invitation is being prepared again. Try again in a few seconds"))
    _set_password(reply["access_token"], password)
    return reply
