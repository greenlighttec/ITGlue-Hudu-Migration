"""Sends progress to the API every two seconds and learns whether the user asked to stop."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

import httpx

from .engine import Context, Stage

log = logging.getLogger("hudutools.worker")


class RunLost(Exception):
    """The API no longer accepts this container for the run."""


class KeysExpired(Exception):
    pass


class Reporter:
    def __init__(self, base: str, token: str) -> None:
        self.http = httpx.Client(base_url=f"{base}/worker", timeout=30, trust_env=False)
        self.token = token
        self.lost = False
        self.stages: list[Stage] = []
        self.ctx: Context | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._send_lock = threading.Lock()

    def call(self, method: str, path: str, body: Any = None, tries: int = 5) -> Any:
        for attempt in range(1, tries + 1):
            try:
                reply = self.http.request(method, path, json=body, headers={"Authorization": f"Bearer {self.token}"})
                if reply.status_code < 300:
                    return reply.json() if reply.content else None
                if reply.status_code == 410:
                    raise KeysExpired
                if reply.status_code in (401, 409):
                    self.lost = True
                    if self.ctx:
                        self.ctx.stop.set()
                    raise RunLost(f"{reply.status_code}: {reply.json().get('detail')}")
                problem = f"status {reply.status_code}"
            except httpx.HTTPError as exc:
                problem = type(exc).__name__
            log.warning("API %s: %s (try %s)", path, problem, attempt)
            time.sleep(min(2 ** attempt, 20))
        raise ConnectionError(f"the API did not accept {path}")

    def start(self, ctx: Context, stages: list[Stage]) -> None:
        self.ctx, self.stages = ctx, stages
        self._thread = threading.Thread(target=self._loop, name="reporter", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(2):
            try:
                self.send()
            except RunLost:
                assert self.ctx
                log.error("this run was given to another container; stopping")
                self.ctx.stop.set()
                return
            except ConnectionError as exc:
                log.warning("%s; keeping the progress for the next report", exc)

    def send(self) -> None:
        ctx = self.ctx
        assert ctx
        with self._send_lock:
            while True:
                with ctx.lock:
                    batch = ctx.issues[:500]
                threads = [m.snapshot() for m in (*ctx.read_pool.meters, *ctx.write_pool.meters)]
                totals = {k: sum(getattr(s, k) for s in self.stages) for k in ("total", "done", "created", "updated", "matched", "skipped", "failed")}
                reply = self.call("POST", "/progress", {"stages": [s.snapshot() for s in self.stages], "threads": threads, "issues": batch, "totals": totals, "checks": ctx.checks})
                self.token = reply["token"]
                if reply["cancel_requested"]:
                    ctx.stop.set()
                with ctx.lock:
                    del ctx.issues[:len(batch)]
                    if not ctx.issues:
                        return

    def close(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(60)
        if self.ctx and not self.lost:
            self.send()

    def finish(self, status: str, error: str | None = None) -> None:
        if not self.lost:
            self.call("POST", "/finish", {"status": status, "error": error})
