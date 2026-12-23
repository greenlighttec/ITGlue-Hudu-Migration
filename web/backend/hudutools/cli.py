"""Operator commands: hudutools migrate | create-owner | set-tenant | launcher"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

import psycopg
from argon2 import PasswordHasher
from psycopg import sql

from .config import dsn, secret


def _owner() -> psycopg.Connection:
    return psycopg.connect(**dsn("postgres", "db_owner_password"))


def migrate(folder: Path) -> None:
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
    with _owner() as conn:
        row = conn.execute("select id from app.tenants where name = %s", (tenant,)).fetchone() or conn.execute(
            "insert into app.tenants (name) values (%s) returning id", (tenant,)).fetchone()
        user = conn.execute("insert into app.users (email, password_hash) values (%s, %s) on conflict (email) do nothing returning id",
                            (email.strip().lower(), PasswordHasher().hash(password))).fetchone()
        if not user:
            print("That email already has an account; its password was not changed")
            user = conn.execute("select id from app.users where email = %s", (email.strip().lower(),)).fetchone()
        conn.execute("insert into app.memberships (user_id, tenant_id, role) values (%s, %s, 'owner') on conflict (user_id, tenant_id) do update set role = 'owner'", (user[0], row[0]))
    print(f"owner of {tenant} is ready")


def reset_mfa(email: str) -> None:
    """For a lost authenticator: the next sign-in sets up a new one. Ends every session of that person."""
    with _owner() as conn:
        user = conn.execute("update app.users set totp_secret_enc = null, totp_confirmed_at = null, totp_last_step = 0 where email = %s returning id", (email.strip().lower(),)).fetchone()
        if not user:
            sys.exit("No account with that email")
        conn.execute("delete from app.sessions where user_id = %s", (user[0],))
        conn.execute("insert into app.audit_log (actor, action) values (%s, 'auth.mfa_reset')", (user[0],))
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
