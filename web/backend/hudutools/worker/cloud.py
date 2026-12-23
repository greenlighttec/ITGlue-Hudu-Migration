"""What a container keeps outside itself: saved progress in the database, files in Supabase Storage. The container's own disk is thrown away.

Everything in Storage is encrypted here before it leaves. The worker API hands out a signed link per file; there are no Storage keys here."""
from __future__ import annotations

import gzip
import logging
import threading
import time
import zlib
from typing import Any

import httpx

from ..crypto import seal, unseal
from .http import ApiError
from .reporter import Reporter

log = logging.getLogger("hudutools.worker")
TRIES = 6


class CloudError(ApiError):
    """Storage does not work. The message is shown to the user."""

    def __init__(self, message: str) -> None:
        super().__init__(0, message)


class Cloud:
    def __init__(self, reporter: Reporter, key: bytes) -> None:
        self.reporter, self.key = reporter, key
        self.http = httpx.Client(timeout=300, trust_env=False, limits=httpx.Limits(max_connections=70, max_keepalive_connections=70))
        self.links: dict[str, tuple[str, float]] = {}
        self.lock = threading.Lock()

    # ---------- database ----------
    def saved(self, table: str) -> list[list[Any]]:
        rows: list[list[Any]] = []
        while True:
            page = self.reporter.call("GET", f"/state/{table}?limit=5000&offset={len(rows)}")["rows"]
            rows += page
            if len(page) < 5000:
                return rows

    def save(self, changes: dict[str, Any]) -> None:
        self.reporter.call("POST", "/state", changes)

    # ---------- files ----------
    def put(self, name: str, data: bytes) -> None:
        self._upload(name, lambda: self.reporter.call("POST", "/objects/upload", {"name": name})["url"], data)

    def _upload(self, name: str, link: Any, data: bytes) -> None:
        problem = ""
        for attempt in range(1, TRIES + 1):
            try:
                reply = self.http.put(link(), content=data, headers={"content-type": "application/octet-stream", "cache-control": "no-store", "x-upsert": "true"})
                if reply.status_code < 300:
                    return
                problem = f"status {reply.status_code}"
            except httpx.HTTPError as exc:
                problem = type(exc).__name__
            log.warning("upload of %s: %s (try %s)", name, problem, attempt)
            if attempt < TRIES:
                time.sleep(min(2 ** attempt, 30))
        raise CloudError(f"Storage did not accept {name}: {problem}")

    def _link(self, name: str) -> str:
        with self.lock:
            url, until = self.links.get(name, ("", 0.0))
        if time.monotonic() > until:
            reply = self.reporter.call("POST", "/objects/download", {"name": name})
            url = reply["url"]
            with self.lock:
                self.links[name] = (url, time.monotonic() + reply["expires_in"] - 120)
        return url

    def get(self, name: str, start: int = 0, end: int | None = None) -> bytes:
        """The bytes from `start` up to `end` (not included), or the whole file."""
        problem = ""
        for attempt in range(1, TRIES + 1):
            try:
                reply = self.http.get(self._link(name), headers={"Range": f"bytes={start}-{end - 1}"} if end is not None else {})
                if reply.status_code == (206 if end is not None else 200) and (end is None or len(reply.content) == end - start):
                    return reply.content
                if end is not None and reply.status_code == 200 and len(reply.content) >= end:
                    return reply.content[start:end]  # something in between ignored the range
                problem = f"status {reply.status_code}, {len(reply.content)} bytes"
                with self.lock:
                    self.links.pop(name, None)
            except httpx.HTTPError as exc:
                problem = type(exc).__name__
            log.warning("download of %s: %s (try %s)", name, problem, attempt)
            if attempt < TRIES:
                time.sleep(min(2 ** attempt, 30))
        raise CloudError(f"Storage did not return {name}: {problem}")

    def names(self, folder: str) -> list[str]:
        return self.reporter.call("POST", "/objects/list", {"folder": folder})["names"]

    def delete(self, folder: str) -> None:
        self.reporter.call("POST", "/objects/delete", {"folder": folder})

    def put_sealed(self, name: str, data: bytes) -> None:
        self.put(name, seal(zlib.compress(data, 6), self.key, name))

    def get_sealed(self, name: str) -> bytes:
        return zlib.decompress(unseal(self.get(name), self.key, name))

    def put_log(self, text: bytes, key: bytes, attempt: int) -> None:
        sealed = seal(gzip.compress(text), key, f"log:{attempt}")
        self._upload("log", lambda: self.reporter.call("POST", "/log", {"bytes": len(text)}, tries=2)["url"], sealed)


class LogKeeper(logging.Handler):
    """Keeps the log of this container and saves it every minute, so it is there after a crash."""
    LIMIT = 20 * 1024 * 1024

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
        self.text = bytearray()
        self.sent = 0
        self.done = threading.Event()
        self.thread: threading.Thread | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if len(self.text) < self.LIMIT:
            self.text += (self.format(record) + "\n").encode()

    def start(self, cloud: Cloud, key: bytes, attempt: int) -> None:
        self.cloud, self.key, self.attempt = cloud, key, attempt
        self.thread = threading.Thread(target=self._loop, name="log", daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        wait = 5
        while not self.done.wait(wait):
            self.save()
            wait = 60

    def save(self) -> None:
        text = bytes(self.text)
        if len(text) != self.sent:
            try:
                self.cloud.put_log(text, self.key, self.attempt)
                self.sent = len(text)
            except Exception as exc:  # a missing log must not stop a migration
                logging.getLogger("hudutools.worker").warning("the log was not saved: %s", type(exc).__name__)

    def finish(self) -> None:
        self.done.set()
        if self.thread:
            self.thread.join(120)
            self.save()
