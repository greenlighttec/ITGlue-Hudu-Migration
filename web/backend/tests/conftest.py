from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
import uvicorn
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
