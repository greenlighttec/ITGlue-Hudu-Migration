"""Threads, stages and progress.

Two pools work side by side: IT Glue threads read, Hudu threads write. Stages form a graph and every stage whose
prerequisites are finished runs at once, so loading starts while the rest is still being read.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..options import RunOptions
from . import meter
from .http import ApiError, Unconfirmed
from .hudu import Hudu
from .itglue import ITGlue
from .store import Store

log = logging.getLogger("hudutools.worker")


class Cancelled(Exception):
    pass


class StageFailed(Exception):
    """The whole stage cannot go on; the message is shown to the user."""


class ItemProblem(Exception):
    """One item cannot be migrated for a known reason."""

    def __init__(self, message: str, action: str = "", severity: str = "error", kind: str = "") -> None:
        super().__init__(message)
        self.action, self.severity, self.kind = action, severity, kind


class Pool:
    """Named threads with one meter each."""

    def __init__(self, prefix: str, size: int) -> None:
        self.tasks: queue.SimpleQueue[tuple[Future[Any], str, Callable[[], Any]] | None] = queue.SimpleQueue()
        self.meters = [meter.Meter(f"{prefix}-{n:02d}") for n in range(1, size + 1)]
        self.threads = [threading.Thread(target=self._loop, args=(m,), name=m.name, daemon=True) for m in self.meters]
        for thread in self.threads:
            thread.start()

    def submit(self, label: str, work: Callable[[], Any]) -> Future[Any]:
        future: Future[Any] = Future()
        self.tasks.put((future, label, work))
        return future

    def _loop(self, m: meter.Meter) -> None:
        meter.bind(m)
        while (task := self.tasks.get()) is not None:
            future, label, work = task
            m.current_task = label[:200]
            started, cpu, m.paused = time.monotonic(), time.thread_time(), 0.0
            try:
                result = work()
            except BaseException as exc:
                outcome: Callable[[], None] = lambda e=exc: future.set_exception(e)  # noqa: E731
            else:
                outcome = lambda r=result: future.set_result(r)  # noqa: E731
            m.busy_seconds += max(0.0, time.monotonic() - started - m.paused)
            m.cpu_seconds += time.thread_time() - cpu
            m.current_task = None
            outcome()

    def close(self) -> None:
        for _ in self.threads:
            self.tasks.put(None)


@dataclass
class Stage:
    name: str
    title: str
    work: Callable[[Context, Stage], None]
    needs: tuple[str, ...] = ()        # must have finished, whatever the result of single items
    after: tuple[str, ...] = ()        # must have ended, even if it failed
    enabled: bool = True
    position: int = 0
    status: str = "waiting"
    total: int = 0
    done: int = 0
    created: int = 0
    updated: int = 0
    matched: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def count(self, what: str, n: int = 1) -> None:
        with self.lock:
            setattr(self, what, getattr(self, what) + n)

    def snapshot(self) -> dict[str, Any]:
        keys = ("name", "position", "title", "status", "total", "done", "created", "updated", "matched", "skipped", "failed", "error", "started_at", "finished_at")
        return {k: getattr(self, k) for k in keys}


@dataclass
class Context:
    options: RunOptions
    itglue: ITGlue
    hudu: Hudu
    store: Store
    folder: Path   # scratch space on the container's own disk
    files: Any     # Cloud: files in Storage
    read_pool: Pool
    write_pool: Pool
    itglue_web: tuple[str, ...] = ()
    issues: list[dict[str, Any]] = field(default_factory=list)
    checks: dict[str, Any] | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    shared: dict[str, Any] = field(default_factory=dict)
    open_issues: set[str] = field(default_factory=set)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def check_stop(self) -> None:
        if self.stop.is_set():
            raise Cancelled

    def once(self, key: str, make: Callable[[], Any]) -> Any:
        """Value shared by all threads, built by the first one that needs it."""
        with self.lock:
            entry = self.shared.setdefault(key, {"lock": threading.Lock()})
        with entry["lock"]:
            if "value" not in entry:
                entry["value"] = make()
            return entry["value"]

    def issue(self, stage: str, kind: str, message: str, *, key: Any = None, item: str | None = None, company: str | None = None, action: str | None = None,
              severity: str = "error", itglue_url: str | None = None, hudu_url: str | None = None) -> None:
        def cut(value: str | None, size: int) -> str | None:
            return value[:size] if value else None
        with self.lock:
            dedupe = f"{stage}|{key if key is not None else item or message}|{kind}"[:300]
            if severity != "info":
                self.open_issues.add(dedupe)
            self.issues.append({"dedupe_key": dedupe, "severity": severity, "stage": stage, "kind": kind[:80],
                                "item": cut(item, 500), "company": cut(company, 300), "message": message[:4000], "action": cut(action, 4000),
                                "itglue_url": cut(itglue_url, 1000), "hudu_url": cut(hudu_url, 1000), "resolved": False})

    def resolve(self, stage: str, key: Any) -> None:
        """Closes issues of an item that an earlier attempt could not finish."""
        prefix = f"{stage}|{key}|"
        with self.lock:
            for dedupe in [d for d in self.open_issues if d.startswith(prefix)]:
                self.open_issues.discard(dedupe)
                self.issues.append({"dedupe_key": dedupe, "severity": "info", "stage": stage, "kind": "resolved", "message": "resolved", "resolved": True})

    def each(self, stage: Stage, pool: Pool, rows: Iterable[Any], work: Callable[[Any], str | None], *,
             name: Callable[[Any], str] = lambda r: str(r), company: Callable[[Any], str | None] = lambda r: None,
             key: Callable[[Any], Any] = lambda r: r["id"] if isinstance(r, dict) else r, url: Callable[[Any], str | None] = lambda r: None) -> None:
        """Runs `work` for every row on the pool. A failing row becomes an issue; the others go on.
        `work` returns what happened: created, updated, matched, skipped or None."""
        rows = list(rows)
        stage.count("total", len(rows))

        def one(row: Any) -> None:
            self.check_stop()
            label = name(row)
            problems_before = None
            try:
                result = work(row)
                if result:
                    stage.count(result)
                meter.current().items += 1
                problems_before = False
            except Cancelled:
                raise
            except ItemProblem as exc:
                stage.count("failed" if exc.severity == "error" else "skipped")
                self.issue(stage.name, exc.kind or stage.name, str(exc), key=key(row), item=label, company=company(row), action=exc.action, severity=exc.severity, itglue_url=url(row))
            except Unconfirmed as exc:
                stage.count("failed")
                self.issue(stage.name, "unconfirmed write", str(exc), key=key(row), item=label, company=company(row), itglue_url=url(row),
                           action="Start the migration again: it looks for the item in Hudu first and only creates it when it is missing")
            except ApiError as exc:
                stage.count("failed")
                self.issue(stage.name, "refused", str(exc), key=key(row), item=label, company=company(row), itglue_url=url(row), action="Fix the cause, then start the migration again: only failed items are repeated")
            except Exception as exc:
                log.error("%s: unexpected error\n%s", stage.name, _safe_trace())
                stage.count("failed")
                self.issue(stage.name, "unexpected error", f"{type(exc).__name__} in {_where(exc)}", key=key(row), item=label, company=company(row), itglue_url=url(row), action="Report this problem")
            finally:
                stage.count("done")
            if problems_before is False:
                self.resolve(stage.name, key(row))

        futures = [pool.submit(f"{stage.title}: {name(row)}", lambda row=row: one(row)) for row in rows]
        for future in futures:
            future.exception()
        self.check_stop()


def _where(exc: BaseException) -> str:
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{Path(frame.filename).name}:{frame.lineno}"


def _safe_trace() -> str:
    """Traceback without the exception text, which could hold migrated data."""
    import sys
    return "".join(traceback.format_tb(sys.exc_info()[2]))


def now() -> str:
    return datetime.now(UTC).isoformat()


def run_graph(ctx: Context, stages: list[Stage]) -> None:
    """Runs every stage as soon as its prerequisites allow. Raises Cancelled after running items ended."""
    by_name = {s.name: s for s in stages}
    for position, stage in enumerate(stages, 1):
        stage.position = position
        if not stage.enabled:
            stage.status = "skipped"
    changed = threading.Condition()
    running: set[str] = set()

    def ended(name: str) -> bool:
        return by_name[name].status in ("completed", "completed_with_issues", "failed", "skipped")

    def execute(stage: Stage) -> None:
        meter.bind(meter.Meter(f"stage-{stage.name}"))
        try:
            stage.work(ctx, stage)
            stage.status = "completed_with_issues" if stage.failed else "completed"
        except Cancelled:
            stage.status = "waiting"
        except (StageFailed, ApiError) as exc:
            stage.status, stage.error = "failed", str(exc)
            ctx.issue(stage.name, "stage failed", str(exc), key="stage", item=stage.title, action="Fix the cause, then start the migration again")
        except Exception as exc:
            log.error("stage %s failed\n%s", stage.name, _safe_trace())
            stage.status, stage.error = "failed", f"Unexpected {type(exc).__name__} in {_where(exc)}"
            ctx.issue(stage.name, "stage failed", stage.error, key="stage", item=stage.title, action="Report this problem")
        else:
            ctx.resolve(stage.name, "stage")
        stage.finished_at = now()
        with changed:
            running.discard(stage.name)
            changed.notify_all()

    with changed:
        while True:
            for stage in stages:
                if stage.status != "waiting" or stage.name in running or ctx.stop.is_set():
                    continue
                broken = [n for n in stage.needs if by_name[n].status == "failed" or (by_name[n].status == "skipped" and by_name[n].error)]
                if broken:
                    stage.status = "skipped"
                    stage.error = f"Not possible because this failed: {', '.join(by_name[n].title for n in broken)}"
                    ctx.issue(stage.name, "stage skipped", stage.error, key="stage", item=stage.title, action="Fix the failed stage, then start the migration again")
                elif all(ended(n) for n in (*stage.needs, *stage.after)):
                    stage.status, stage.started_at = "running", now()
                    running.add(stage.name)
                    threading.Thread(target=execute, args=(stage,), name=f"stage-{stage.name}", daemon=True).start()
            if not running and (ctx.stop.is_set() or all(ended(s.name) for s in stages)):
                break
            changed.wait(1)
    ctx.check_stop()
