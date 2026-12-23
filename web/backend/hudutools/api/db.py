"""Database access. Each request transaction runs as a database role with the caller's claims; RLS does the authorization."""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection, sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ..config import dsn

_pool: ConnectionPool | None = None
ROLES = ("authenticated", "run_worker", "auth_service")


def open_pool() -> None:
    global _pool
    _pool = ConnectionPool(kwargs={**dsn("api_login", "db_api_password"), "row_factory": dict_row}, min_size=1, max_size=20, open=True)


def close_pool() -> None:
    if _pool:
        _pool.close()


@contextmanager
def tx(role: str, claims: dict[str, Any] | None = None) -> Iterator[Connection]:
    if role not in ROLES:
        raise ValueError(role)
    assert _pool, "pool is not open"
    with _pool.connection() as conn, conn.transaction():
        conn.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        conn.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims or {}),))
        yield conn


def service() -> Any:
    """Sign-in, sessions and membership management only."""
    return tx("auth_service")


def audit(conn: Connection, action: str, *, tenant_id: Any = None, actor: Any = None, target: Any = None, ip: str | None = None, **detail: Any) -> None:
    conn.execute(
        "insert into app.audit_log (tenant_id, actor, action, target, detail, ip) values (%s, %s, %s, %s, %s, %s)",
        (tenant_id, actor, action, None if target is None else str(target), json.dumps(detail, default=str), ip),
    )
