"""A pending approval ends when the browser socket closes, and answers still arrive."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from types import SimpleNamespace

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402
from fastapi import FastAPI, WebSocket  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from auth_utils import create_access_token  # noqa: E402
from routers import chat  # noqa: E402
from services import cli_approval, local_exec  # noqa: E402


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    monkeypatch.setattr(cli_approval, "POLL_S", 0.05)


@pytest.fixture(autouse=True)
def temp_db(monkeypatch, tmp_path):
    import database as _db
    from database import init_db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(_db, "USE_POSTGRES", False)
    monkeypatch.setattr(_db, "DB_DIR", tmp_path)
    monkeypatch.setattr(_db, "DB_PATH", tmp_path / "surgicalai.db")
    init_db()


def _app(results: list, finished: threading.Event) -> FastAPI:
    async def handler(req, shim):
        async def body():
            yield "data: " + json.dumps({"type": "local_approval_needed", "command": "ls"}) + "\n\n"
            try:
                results.append(await local_exec.wait_local_decision("ls", shim.state.client_inbox))
            finally:
                finished.set()
            yield "data: " + json.dumps({"type": "done"}) + "\n\n"
        return SimpleNamespace(body_iterator=body())

    app = FastAPI()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await chat._ws_pump(websocket, handler, "test")

    return app


def _connect(client):
    token = create_access_token("u1", "user", False)
    return client.websocket_connect(f"/ws?token={token}")


def test_answer_reaches_the_waiting_run():
    results, finished = [], threading.Event()
    with TestClient(_app(results, finished)) as client, _connect(client) as ws:
        ws.send_text(json.dumps({"hello": 1}))
        assert "local_approval_needed" in ws.receive_text()
        time.sleep(0.3)  # the run keeps waiting; nothing expires
        assert not finished.is_set()
        ws.send_text(json.dumps({"type": "local_cli_response", "action": "approve"}))
        assert finished.wait(3)
    assert results[0]["action"] == "approve"


def test_closing_the_socket_stops_the_wait():
    results, finished = [], threading.Event()
    with TestClient(_app(results, finished)) as client:
        with _connect(client) as ws:
            ws.send_text(json.dumps({"hello": 1}))
            assert "local_approval_needed" in ws.receive_text()
            time.sleep(0.2)
            assert not finished.is_set()
        assert finished.wait(3), "the approval wait kept running after the socket closed"
    assert results[0]["action"] == "no_inbox"
