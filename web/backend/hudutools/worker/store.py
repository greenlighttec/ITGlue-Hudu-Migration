"""Saved progress. A local copy answers all questions; every change is also written to the database before the thread goes on, so a
container that takes over continues where this one stopped."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from ..crypto import seal, unseal

SCHEMA = """
create table items (kind text, itg_id text, hudu_type text, hudu_id integer, company_id integer, name text, url text, origin text, extra text, primary key (kind, itg_id));
create table raw (kind text, id text, data blob, primary key (kind, id));
create table done (task text, key text, primary key (task, key));
create table links (from_type text, from_id integer, to_kind text, to_id text, primary key (from_type, from_id, to_kind, to_id));
create table kv (key text primary key, value text);
"""


class Remote(Protocol):
    def saved(self, table: str) -> list[list[Any]]: ...
    def save(self, changes: dict[str, Any]) -> None: ...
    def names(self, folder: str) -> list[str]: ...
    def delete(self, folder: str) -> None: ...
    def put_sealed(self, name: str, data: bytes) -> None: ...
    def get_sealed(self, name: str) -> bytes: ...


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


class Saver:
    """Collects the changes of all threads while a request is on its way and sends them together in the next one. Each thread waits
    until its own change is stored, so waiting costs one round trip however many threads write."""
    MOST = 1000

    def __init__(self, send: Callable[[dict[str, Any]], None]) -> None:
        self.send = send
        self.waiting: queue.SimpleQueue[tuple[dict[str, Any], Future[None]]] = queue.SimpleQueue()
        threading.Thread(target=self._loop, name="saver", daemon=True).start()

    def write(self, change: dict[str, Any]) -> None:
        future: Future[None] = Future()
        self.waiting.put((change, future))
        future.result()

    def _loop(self) -> None:
        while True:
            batch = [self.waiting.get()]
            while len(batch) < self.MOST and not self.waiting.empty():
                batch.append(self.waiting.get())
            merged: dict[str, Any] = {}
            for change, _ in batch:
                for name, value in change.items():
                    if isinstance(value, list):
                        merged.setdefault(name, []).extend(value)
                    elif isinstance(value, dict):
                        merged.setdefault(name, {}).update(value)
                    else:
                        merged[name] = value
            try:
                self.send(merged)
            except BaseException as exc:
                for _, future in batch:
                    future.set_exception(exc)
            else:
                for _, future in batch:
                    future.set_result(None)


class Store:
    def __init__(self, path: Path, remote: Remote | None = None) -> None:
        self.lock = threading.RLock()
        self.remote = remote
        self.key = os.urandom(32)  # for the IT Glue data on this disk; gone with the process
        path.unlink(missing_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("pragma journal_mode = off")
        self.db.execute("pragma synchronous = off")
        self.db.executescript(SCHEMA)
        self.saver = Saver(remote.save) if remote else None
        if remote:
            self._many("insert into items values (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(*r[:8], json.dumps(r[8])) for r in remote.saved("items")])
            self._many("insert into done values (?, ?)", remote.saved("item_tasks"))
            self._many("insert into links values (?, ?, ?, ?)", remote.saved("item_links"))
            self._many("insert into kv values (?, ?)", [(k, json.dumps(v)) for k, v in remote.saved("connection_state")])

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _many(self, sql: str, rows: Iterable[Any]) -> None:
        with self.lock:
            self.db.execute("begin")
            self.db.executemany(sql, rows)
            self.db.execute("commit")

    def _save(self, **change: Any) -> None:
        if self.saver:
            self.saver.write(change)

    # ---------- IT Glue id -> Hudu object ----------
    def put(self, kind: str, itg_id: Any, hudu_type: str, hudu_id: int, name: str, *, company_id: int | None = None, url: str | None = None,
            origin: str = "created", **extra: Any) -> Item:
        if not hudu_id:
            raise ValueError("an item needs a Hudu id")
        item = Item(kind, str(itg_id), hudu_type, int(hudu_id), company_id, name, url, origin, extra)
        self._run("insert or replace into items values (?, ?, ?, ?, ?, ?, ?, ?, ?)", (kind, item.itg_id, hudu_type, item.hudu_id, company_id, name, url, origin, json.dumps(extra)))
        self._save(items=[asdict(item)])
        return item

    def item(self, kind: str, itg_id: Any) -> Item | None:
        rows = self._run("select * from items where kind = ? and itg_id = ?", (kind, str(itg_id)))
        return self._item(rows[0]) if rows else None

    def items(self, kind: str) -> list[Item]:
        return [self._item(r) for r in self._run("select * from items where kind = ? order by itg_id", (kind,))]

    def drop(self, kind: str, itg_id: Any) -> None:
        """Forgets an item that is gone from Hudu, with everything that was done to it."""
        self._run("delete from items where kind = ? and itg_id = ?", (kind, str(itg_id)))
        self._run("delete from done where key = ? and task in (?, ?, ?, ?, ?)", (str(itg_id), *(f"{t}:{kind}" for t in ("fields", "content", "notes", "archive", "related"))))
        self._save(dropped=[(kind, str(itg_id))])

    @staticmethod
    def _item(row: tuple[Any, ...]) -> Item:
        return Item(*row[:8], json.loads(row[8]))

    # ---------- IT Glue data as read: encrypted on this disk and in Storage, never in the database ----------
    def put_raw(self, kind: str, rows: list[dict[str, Any]], page: str) -> None:
        """`page` names where the rows came from; the same page read again replaces itself."""
        if self.remote and rows:
            self.remote.put_sealed(f"raw/{kind}/{hashlib.sha256(page.encode()).hexdigest()[:32]}", json.dumps(rows).encode())
        self._keep_raw(kind, rows)

    def _keep_raw(self, kind: str, rows: list[dict[str, Any]]) -> None:
        self._many("insert or replace into raw values (?, ?, ?)", [(kind, str(r["id"]), seal(zlib.compress(json.dumps(r).encode(), 1), self.key, "raw")) for r in rows])

    def _open_raw(self, data: bytes) -> dict[str, Any]:
        return json.loads(zlib.decompress(unseal(data, self.key, "raw")))

    def raw(self, kind: str) -> list[dict[str, Any]]:
        return [self._open_raw(r[0]) for r in self._run("select data from raw where kind = ? order by cast(id as integer), id", (kind,))]

    def raw_one(self, kind: str, id: Any) -> dict[str, Any] | None:
        rows = self._run("select data from raw where kind = ? and id = ?", (kind, str(id)))
        return self._open_raw(rows[0][0]) if rows else None

    def raw_count(self, kind: str) -> int:
        return self._run("select count(*) from raw where kind = ?", (kind,))[0][0]

    # ---------- tag links to become relations ----------
    def link(self, from_type: str, from_id: int, to_kind: str, to_ids: Iterable[Any]) -> None:
        rows = [(from_type, int(from_id), to_kind, str(to_id)) for to_id in to_ids]
        if rows:
            self._many("insert or ignore into links values (?, ?, ?, ?)", rows)
            self._save(links=rows)

    def links(self) -> Iterator[tuple[str, int, str, str]]:
        yield from self._run("select * from links")  # type: ignore[misc]

    # ---------- finished work ----------
    def is_done(self, task: str, key: Any) -> bool:
        return bool(self._run("select 1 from done where task = ? and key = ?", (task, str(key))))

    def mark_done(self, task: str, key: Any) -> None:
        self._run("insert or ignore into done values (?, ?)", (task, str(key)))
        self._save(done=[(task, str(key))])

    def get(self, key: str, default: Any = None) -> Any:
        rows = self._run("select value from kv where key = ?", (key,))
        return json.loads(rows[0][0]) if rows else default

    def set(self, key: str, value: Any) -> None:
        self._run("insert or replace into kv values (?, ?)", (key, json.dumps(value)))
        self._save(values={key: value})

    def start_run(self, run_id: str) -> None:
        """A new run reads IT Glue again; resuming the same run does not. What exists in Hudu is remembered either way."""
        if self.get("run_id") != run_id:
            self.forget_source()
            self.set("run_id", run_id)
        elif self.remote:
            for name in self.remote.names("raw"):
                self._keep_raw(name.split("/")[1], json.loads(self.remote.get_sealed(name)))

    def forget_source(self) -> None:
        with self.lock:
            self.db.execute("delete from raw")
            self.db.execute("delete from done where task like 'read:%' or task like 'related:%'")
            self.db.execute("delete from kv where key like 'export%'")
        self._save(forget=True)
        if self.remote:
            self.remote.delete("raw")
            self.remote.delete("export")
