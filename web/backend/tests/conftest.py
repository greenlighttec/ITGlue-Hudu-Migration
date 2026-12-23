from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from hudutools.worker.cloud import Cloud
from mock_apis import HUDU_KEY, ITG_KEY, create_app


@pytest.fixture
def apis(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    app = create_app()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    monkeypatch.setenv("ITGLUE_BASE_URL", f"http://127.0.0.1:{port}/itglue")
    monkeypatch.setenv("PRIVATE_HUDU_HOSTS", "127.0.0.1")
    yield SimpleNamespace(app=app, itg=app.state.itg, hudu=app.state.hudu, url=f"http://127.0.0.1:{port}", hudu_key=HUDU_KEY, itg_key=ITG_KEY)
    server.should_exit = True
    thread.join(5)


class FakeCloud(Cloud):
    """Database and Storage in memory, for migrations without a server. Keeps its content between runs like the real ones."""

    def __init__(self) -> None:
        self.key = b"k" * 32
        self.files: dict[str, bytes] = {}
        self.tables: dict[str, dict[Any, list[Any]]] = {"items": {}, "item_tasks": {}, "item_links": {}, "connection_state": {}}

    def saved(self, table: str) -> list[list[Any]]:
        return list(self.tables[table].values())

    def save(self, changes: dict[str, Any]) -> None:
        items, tasks, links, state = self.tables.values()
        if changes.get("forget"):
            for key in [k for k in tasks if k[0].startswith(("read:", "related:"))]:
                del tasks[key]
            for key in [k for k in state if k.startswith("export")]:
                del state[key]
        for kind, id in changes.get("dropped", []):
            items.pop((kind, id), None)
            for task in ("fields", "content", "notes", "archive", "related"):
                tasks.pop((f"{task}:{kind}", id), None)
        for i in changes.get("items", []):
            items[i["kind"], i["itg_id"]] = [i[c] for c in ("kind", "itg_id", "hudu_type", "hudu_id", "company_id", "name", "url", "origin", "extra")]
        links |= {tuple(x): list(x) for x in changes.get("links", [])}
        tasks |= {tuple(x): list(x) for x in changes.get("done", [])}
        state |= {k: [k, v] for k, v in changes.get("values", {}).items()}

    def put(self, name: str, data: bytes) -> None:
        self.files[name] = data

    def get(self, name: str, start: int = 0, end: int | None = None) -> bytes:
        return self.files[name][start:end]

    def names(self, folder: str) -> list[str]:
        return [n for n in self.files if n.startswith(folder + "/")]

    def delete(self, folder: str) -> None:
        for name in self.names(folder):
            del self.files[name]


@pytest.fixture
def cloud() -> FakeCloud:
    return FakeCloud()
