"""Operator commands: hudutools migrate | create-owner | set-tenant | launcher"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from pathlib import Path

import psycopg
from psycopg import sql

from .config import dsn, secret
from .supabase import SupabaseError, admin


def _owner() -> psycopg.Connection:
    return psycopg.connect(**dsn("postgres", "db_owner_password"))


def _wait_for_supabase(seconds: int = 120) -> None:
    """Auth and Storage create their tables when they first start; ours refer to them."""
    end = time.monotonic() + seconds
    while True:
        with _owner() as conn:
            if conn.execute("select to_regclass('auth.users') is not null and to_regclass('auth.mfa_factors') is not null and to_regclass('storage.objects') is not null").fetchone()[0]:
                return
        if time.monotonic() > end:
            sys.exit("This database has no Supabase Auth and Storage tables")
        time.sleep(1)


def migrate(folder: Path) -> None:
    _wait_for_supabase()
    with _owner() as conn:
        conn.execute("select pg_advisory_xact_lock(727274)")
        conn.execute("create schema if not exists app_migrations")
        conn.execute("revoke all on schema app_migrations from public")
        conn.execute("create table if not exists app_migrations.applied (name text primary key, applied_at timestamptz not null default now())")
        conn.execute("alter table app_migrations.applied enable row level security")
        conn.execute("alter table app_migrations.applied force row level security")
        done = {r[0] for r in conn.execute("select name from app_migrations.applied")}
        for path in sorted(folder.glob("*.sql")):
            if path.name not in done:
                conn.execute(path.read_text())  # type: ignore[arg-type]
                conn.execute("insert into app_migrations.applied (name) values (%s)", (path.name,))
                print(f"applied {path.name}")
        for login, name in (("api_login", "db_api_password"), ("launcher_login", "db_launcher_password")):
            conn.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(login), sql.Literal(secret(name))))
    print("database is up to date")


def create_owner(tenant: str, email: str) -> None:
    password = os.environ.pop("OWNER_PASSWORD", "") or getpass.getpass("Password (12+ characters): ")
    if len(password) < 12:
        sys.exit("The password needs at least 12 characters")
    email = email.strip().lower()
    try:
        user_id = admin().auth("POST", "/admin/users", {"email": email, "password": password, "email_confirm": True})["id"]
    except SupabaseError as exc:
        if exc.code != "email_exists":
            sys.exit(f"Supabase Auth refused the account: {exc.message or exc.code}")
        print("That email already has an account; its password was not changed")
        user_id = None
    with _owner() as conn:
        user_id = user_id or conn.execute("select id from auth.users where email = %s", (email,)).fetchone()[0]
        row = conn.execute("select id from app.tenants where name = %s", (tenant,)).fetchone() or conn.execute(
            "insert into app.tenants (name) values (%s) returning id", (tenant,)).fetchone()
        conn.execute("insert into app.profiles (id, email) values (%s, %s) on conflict (id) do nothing", (user_id, email))
        conn.execute("insert into app.memberships (user_id, tenant_id, role) values (%s, %s, 'owner') on conflict (user_id, tenant_id) do update set role = 'owner'", (user_id, row[0]))
    print(f"owner of {tenant} is ready")


def reset_mfa(email: str) -> None:
    """For a lost authenticator: the next sign-in sets up a new one. Ends every session of that person."""
    with _owner() as conn:
        user = conn.execute("select id from app.profiles where email = %s", (email.strip().lower(),)).fetchone()
        if not user:
            sys.exit("No account with that email")
        for factor in admin().auth("GET", f"/admin/users/{user[0]}/factors") or []:
            admin().auth("DELETE", f"/admin/users/{user[0]}/factors/{factor['id']}")
        conn.execute("update app.profiles set mfa_enrolled = false, signed_out_before = now() where id = %s", (user[0],))
        conn.execute("delete from auth.sessions where user_id = %s", (user[0],))
        conn.execute("insert into app.audit_log (tenant_id, actor, action) select tenant_id, user_id, 'auth.mfa_reset' from app.memberships where user_id = %s", (user[0],))
    print("done: they set up a new authenticator at the next sign-in")


def set_tenant(tenant: str, rate: float | None, currency: str | None, threads: int | None, parallel: int | None) -> None:
    with _owner() as conn:
        row = conn.execute("""update app.tenants set thread_hour_rate = coalesce(%s, thread_hour_rate), currency = coalesce(%s, currency),
            max_threads = coalesce(%s, max_threads), max_parallel_runs = coalesce(%s, max_parallel_runs) where name = %s
            returning name, thread_hour_rate, currency, max_threads, max_parallel_runs""", (rate, currency, threads, parallel, tenant)).fetchone()
    if not row:
        sys.exit("No tenant with that name")
    print("{}: {} {} per thread hour, {} threads, {} parallel migrations".format(*row))


def main() -> None:
    parser = argparse.ArgumentParser(prog="hudutools")
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("migrate")
    m.add_argument("--folder", type=Path, default=Path("/app/db"))
    o = sub.add_parser("create-owner")
    o.add_argument("--tenant", required=True)
    o.add_argument("--email", required=True)
    r = sub.add_parser("reset-mfa")
    r.add_argument("--email", required=True)
    t = sub.add_parser("set-tenant")
    t.add_argument("--tenant", required=True)
    t.add_argument("--rate", type=float)
    t.add_argument("--currency")
    t.add_argument("--threads", type=int)
    t.add_argument("--parallel", type=int)
    sub.add_parser("launcher")
    args = parser.parse_args()
    if args.command == "migrate":
        migrate(args.folder)
    elif args.command == "create-owner":
        create_owner(args.tenant, args.email)
    elif args.command == "reset-mfa":
        reset_mfa(args.email)
    elif args.command == "set-tenant":
        set_tenant(args.tenant, args.rate, args.currency, args.threads, args.parallel)
    else:
        from .launcher import run
        run()


if __name__ == "__main__":
    main()
