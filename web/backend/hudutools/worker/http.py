"""HTTP base for both APIs: shared rate limit across threads, safe retries, errors that are never swallowed."""
from __future__ import annotations

import random
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from email.utils import parsedate_to_datetime
from typing import Any, Self

import httpx

from . import meter


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Unconfirmed(ApiError):
    """A write whose outcome is unknown (timeout or gateway error). It is not repeated, so it cannot create a duplicate."""


class Gate:
    """At most `limit` calls per `window` seconds over all threads, plus a shared pause after a 429."""

    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self.calls: deque[float] = deque()
        self.blocked_until = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                while self.calls and self.calls[0] <= now - self.window:
                    self.calls.popleft()
                delay = self.blocked_until - now
                if delay <= 0:
                    if len(self.calls) < self.limit:
                        self.calls.append(now)
                        return
                    delay = self.calls[0] + self.window - now
            meter.pause(min(delay, 5) + random.uniform(0, 0.05))

    def block(self, seconds: float) -> None:
        with self.lock:
            self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)


def _reason(reply: httpx.Response) -> str:
    text = reply.text[:2000]
    try:
        body = reply.json()
        if isinstance(body, dict):
            found = body.get("errors") or body.get("error") or body.get("message")
            if isinstance(found, list):
                found = "; ".join(str(e.get("detail") or e.get("title")) if isinstance(e, dict) else str(e) for e in found)
            text = str(found or text)
    except ValueError:
        text = re.sub(r"<[^>]+>|\s+", " ", text)
    return f"{reply.status_code} {text.strip()[:500]}"


class Client:
    calls_field = ""

    def __init__(self, base: str, headers: dict[str, str], gate: Gate, *, timeout: float = 120, attempts: int = 5) -> None:
        self.gate, self.attempts = gate, attempts
        self.http = httpx.Client(base_url=base, headers={**headers, "User-Agent": "hudu-tools"}, timeout=timeout, follow_redirects=False,
                                 limits=httpx.Limits(max_connections=70, max_keepalive_connections=70))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        safe = method in ("GET", "PUT", "DELETE")
        for attempt in range(1, self.attempts + 1):
            last = attempt == self.attempts
            self.gate.wait()
            m = meter.current()
            setattr(m, self.calls_field, getattr(m, self.calls_field) + 1)
            try:
                reply = self.http.request(method, path, **kwargs)
            except httpx.ConnectError as exc:  # never reached the server
                if last:
                    raise ApiError(0, f"could not connect: {exc}") from exc
                meter.pause(self._backoff(attempt))
                continue
            except httpx.HTTPError as exc:
                if not safe:
                    raise Unconfirmed(0, f"no reply to this write ({type(exc).__name__}); it may or may not have been saved") from exc
                if last:
                    raise ApiError(0, f"no reply: {type(exc).__name__}") from exc
                meter.pause(self._backoff(attempt))
                continue
            m.bytes_in += len(reply.content)
            m.bytes_out += int(reply.request.headers.get("content-length") or 0)
            if reply.status_code == 429 or (reply.status_code == 503 and "retry later" in reply.text[:200].lower()):
                if last:
                    raise ApiError(429, "still rate limited after several waits")
                self.gate.block(self._retry_after(reply))
                continue
            if reply.status_code >= 500 and safe and not last:
                meter.pause(self._backoff(attempt))
                continue
            if reply.status_code in (502, 503, 504) and not safe:
                raise Unconfirmed(reply.status_code, f"{_reason(reply)} (this write may or may not have been saved)")
            if reply.status_code >= 300:
                raise ApiError(reply.status_code, _reason(reply))
            if not reply.content:
                return None
            try:
                return reply.json()
            except ValueError as exc:
                raise ApiError(reply.status_code, "the reply is not JSON; check the address") from exc
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(2 ** attempt, 30) * random.uniform(0.5, 1)

    @staticmethod
    def _retry_after(reply: httpx.Response) -> float:
        value = reply.headers.get("retry-after", "")
        if value.isdigit():
            return min(int(value), 600) + random.uniform(0.1, 1)
        if value:
            try:
                return max(1.0, min(parsedate_to_datetime(value).timestamp() - time.time(), 600))
            except (TypeError, ValueError):
                pass
        return 300 - time.time() % 300 + random.uniform(0.5, 2)  # both APIs count in 5-minute windows


def unique(rows: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    seen: set[Any] = set()
    for row in rows:
        if row["id"] not in seen:
            seen.add(row["id"])
            yield row
