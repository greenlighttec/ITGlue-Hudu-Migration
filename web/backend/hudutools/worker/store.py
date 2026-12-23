"""Saved progress on the connection's volume. Everything done is written at once, so a stopped run resumes where it was."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists items (kind text, itg_id text, hudu_type text, hudu_id integer, company_id integer, name text, url text,
  origin text check (origin in ('created', 'matched', 'embedded')), extra text not null default '{}', primary key (kind, itg_id));
create index if not exists items_hudu on items (hudu_type, hudu_id);
create table if not exists raw (kind text, id text, org_id text, data text, primary key (kind, id));
create table if not exists done (task text, key text, primary key (task, key));
create table if not exists links (from_type text, from_id integer, to_kind text, to_id text, primary key (from_type, from_id, to_kind, to_id));
create table if not exists kv (key text primary key, value text);
"""


@dataclass(frozen=True)
class Item:
    kind: str
    itg_id: str
    hudu_type: str
    hudu_id: int
    company_id: int | None
    name: str
    url: str | None
    origin: str
    extra: dict[str, Any]


class Store:
    def __init__(self, path: Path) -> None:
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("pragma journal_mode = wal")
        self.db.execute("pragma synchronous = normal")
        self.db.executescript(SCHEMA)

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # ---------- IT Glue id -> Hudu object ----------
    def put(self, kind: str, itg_id: Any, hudu_type: str, hudu_id: int, name: str, *, company_id: int | None = None, url: str | None = None,
            origin: str = "created", **extra: Any) -> Item:
        if not hudu_id:
            raise ValueError("an item needs a Hudu id")
        self._run("insert or replace into items values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (kind, str(itg_id), hudu_type, int(hudu_id), company_id, name, url, origin, json.dumps(extra)))
        return Item(kind, str(itg_id), hudu_type, int(hudu_id), company_id, name, url, origin, extra)

    def item(self, kind: str, itg_id: Any) -> Item | None:
        rows = self._run("select * from items where kind = ? and itg_id = ?", (kind, str(itg_id)))
        return self._item(rows[0]) if rows else None

    def items(self, kind: str) -> list[Item]:
        return [self._item(r) for r in self._run("select * from items where kind = ? order by itg_id", (kind,))]

    def drop(self, kind: str, itg_id: Any) -> None:
        """Forgets an item that is gone from Hudu, with everything that was done to it."""
        self._run("delete from items where kind = ? and itg_id = ?", (kind, str(itg_id)))
        self._run("delete from done where key = ? and task in (?, ?, ?, ?, ?)", (str(itg_id), *(f"{t}:{kind}" for t in ("fields", "content", "notes", "archive", "related"))))

    @staticmethod
    def _item(row: tuple[Any, ...]) -> Item:
        return Item(*row[:8], json.loads(row[8]))

    # ---------- IT Glue data as read ----------
    def put_raw(self, kind: str, rows: Iterable[dict[str, Any]]) -> None:
        values = [(kind, str(r["id"]), str((r.get("attributes") or {}).get("organization-id") or ""), json.dumps(r)) for r in rows]
        with self.lock:
            self.db.execute("begin")
            self.db.executemany("insert or replace into raw values (?, ?, ?, ?)", values)
            self.db.execute("commit")

    def raw(self, kind: str) -> list[dict[str, Any]]:
        return [json.loads(r[0]) for r in self._run("select data from raw where kind = ? order by cast(id as integer), id", (kind,))]

    def raw_one(self, kind: str, id: Any) -> dict[str, Any] | None:
        rows = self._run("select data from raw where kind = ? and id = ?", (kind, str(id)))
        return json.loads(rows[0][0]) if rows else None

    def raw_count(self, kind: str) -> int:
        return self._run("select count(*) from raw where kind = ?", (kind,))[0][0]

    # ---------- tag links to become relations ----------
    def link(self, from_type: str, from_id: int, to_kind: str, to_ids: Iterable[Any]) -> None:
        for to_id in to_ids:
            self._run("insert or ignore into links values (?, ?, ?, ?)", (from_type, from_id, to_kind, str(to_id)))

    def links(self) -> Iterator[tuple[str, int, str, str]]:
        yield from self._run("select * from links")  # type: ignore[misc]

    # ---------- finished work ----------
    def is_done(self, task: str, key: Any) -> bool:
        return bool(self._run("select 1 from done where task = ? and key = ?", (task, str(key))))

    def mark_done(self, task: str, key: Any) -> None:
        self._run("insert or ignore into done values (?, ?)", (task, str(key)))

    def get(self, key: str, default: Any = None) -> Any:
        rows = self._run("select value from kv where key = ?", (key,))
        return json.loads(rows[0][0]) if rows else default

    def set(self, key: str, value: Any) -> None:
        self._run("insert or replace into kv values (?, ?)", (key, json.dumps(value)))

    def start_run(self, run_id: str) -> None:
        """A new run reads IT Glue again; resuming the same run does not. What exists in Hudu is remembered either way."""
        if self.get("run_id") != run_id:
            self.forget_source()
            self.set("run_id", run_id)

    def forget_source(self) -> None:
        with self.lock:
            self.db.execute("delete from raw")
            self.db.execute("delete from done where task like 'read:%' or task like 'related:%'")
            self.db.execute("delete from kv where key like 'export%'")
            self.db.execute("vacuum")
