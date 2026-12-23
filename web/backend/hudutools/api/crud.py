"""Generic list/get engine over RLS-protected tables. Resources are declared in routes.py, not re-implemented."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg import Connection, sql

from .security import Caller, User

MAX_PAGE = 200


@dataclass(frozen=True)
class Resource:
    table: str
    columns: tuple[str, ...]
    order: tuple[str, ...]            # "-column" = descending; the last one must be unique
    filters: tuple[str, ...] = ()     # exact-match query parameters
    search: tuple[str, ...] = ()      # columns covered by ?q=
    key: str = "id"
    descending: bool = field(default=False)

    @property
    def _from(self) -> sql.Composable:
        return sql.Identifier("app", self.table)

    @property
    def _cols(self) -> sql.Composable:
        return sql.SQL(", ").join(map(sql.Identifier, self.columns))

    def select(self, conn: Connection, where: dict[str, Any], *, q: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
        clauses: list[sql.Composable] = [sql.SQL("true")]
        params: list[Any] = []
        for column, value in where.items():
            clauses.append(sql.SQL("{}::text = %s").format(sql.Identifier(column)))
            params.append(str(value).lower() if isinstance(value, bool) else str(value))
        if q and self.search:
            clauses.append(sql.SQL("({})").format(sql.SQL(" or ").join(sql.SQL("{} ilike %s").format(sql.Identifier(c)) for c in self.search)))
            pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params += [pattern] * len(self.search)
        condition = sql.SQL(" and ").join(clauses)
        order = sql.SQL(", ").join(
            sql.SQL("{} desc").format(sql.Identifier(c[1:])) if c.startswith("-") else sql.Identifier(c) for c in self.order)
        total = conn.execute(sql.SQL("select count(*) as n from {} where {}").format(self._from, condition), params).fetchone()["n"]
        rows = conn.execute(
            sql.SQL("select {} from {} where {} order by {} limit %s offset %s").format(self._cols, self._from, condition, order),
            [*params, limit, offset]).fetchall()
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    def get(self, conn: Connection, key: Any) -> dict[str, Any]:
        row = conn.execute(sql.SQL("select {} from {} where {} = %s").format(self._cols, self._from, sql.Identifier(self.key)), (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
        return row

    def insert(self, conn: Connection, values: dict[str, Any]) -> dict[str, Any]:
        return conn.execute(sql.SQL("insert into {} ({}) values ({}) returning {}").format(
            self._from, sql.SQL(", ").join(map(sql.Identifier, values)), sql.SQL(", ").join([sql.Placeholder()] * len(values)), self._cols),
            list(values.values())).fetchone()

    def update(self, conn: Connection, key: Any, values: dict[str, Any], *, only_if: sql.Composable | None = None) -> dict[str, Any] | None:
        assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in values)
        return conn.execute(sql.SQL("update {} set {} where {} = %s and {} returning {}").format(
            self._from, assignments, sql.Identifier(self.key), only_if or sql.SQL("true"), self._cols), [*values.values(), key]).fetchone()


def add_reads(router: APIRouter, path: str, res: Resource, *, tag: str, parent: str | None = None, get: bool = True) -> None:
    """GET {path} (paged, filtered) and GET {path}/{id}. With `parent`, rows are limited to the {parent} path id."""

    def list_rows(request: Request, caller: User, parent_id: uuid.UUID | None, q: str, limit: int, offset: int) -> dict[str, Any]:
        where = {f: request.query_params[f] for f in res.filters if f in request.query_params}
        if parent:
            where[parent] = parent_id
        with caller.tx() as conn:
            return res.select(conn, where, q=q, limit=limit, offset=offset)

    if parent:
        def endpoint(request: Request, caller: User, id: uuid.UUID, q: str = Query("", max_length=100),
                     limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0, le=1_000_000)) -> dict[str, Any]:
            return list_rows(request, caller, id, q, limit, offset)
    else:
        def endpoint(request: Request, caller: User, q: str = Query("", max_length=100),
                     limit: int = Query(50, ge=1, le=MAX_PAGE), offset: int = Query(0, ge=0, le=1_000_000)) -> dict[str, Any]:
            return list_rows(request, caller, None, q, limit, offset)
    about = f"Filters: {', '.join(res.filters)}. " if res.filters else ""
    router.add_api_route(path, endpoint, methods=["GET"], tags=[tag], name=f"List {res.table}", description=f"{about}Paged with limit (max {MAX_PAGE}) and offset.")

    if get:
        def one(caller: User, id: uuid.UUID) -> dict[str, Any]:
            with caller.tx() as conn:
                return res.get(conn, id)
        router.add_api_route(path + "/{id}", one, methods=["GET"], tags=[tag], name=f"Get {res.table}")


__all__ = ["MAX_PAGE", "Caller", "Resource", "add_reads"]
