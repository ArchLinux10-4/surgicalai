"""Offline mode opens no connection off this machine."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import database as db
from services.offline import local_only, offline_client
from services.offline.offline_pipeline import run_offline_stream


class _FakeOllama(BaseHTTPRequestHandler):
    chats: list = []
    show: dict = {}

    def log_message(self, *args):
        pass

    def _send(self, body: str):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(json.dumps({"models": [{"name": "qwen3.8:27b"}], "version": "0.40.26"}))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/show":
            return self._send(json.dumps(_FakeOllama.show))
        _FakeOllama.chats.append(body)
        self._send(json.dumps({"message": {"content": "hello"}, "done": True, "done_reason": "stop"}) + "\n")


@pytest.fixture()
def ollama():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _FakeOllama.chats, _FakeOllama.show = [], {}
    local_only._checked_local.clear()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture()
def offline_db(monkeypatch, tmp_path, ollama):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SURGICALAI_OLLAMA_APP", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "egress.db")
    db.init_db()
    db.set_setting("ollama_base_url", ollama)
    db.set_setting("architect_model", "ollama:qwen3.8:27b")
    db.set_setting("ollama_enabled", "true")
    return tmp_path


def _is_local(address) -> bool:
    if not isinstance(address, tuple):  # unix socket
        return True
    host = str(address[0])
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture()
def connections(monkeypatch):
    seen: list = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_resolve = socket.getaddrinfo

    def connect(self, address):
        seen.append(address)
        if not _is_local(address):
            raise OSError(f"blocked in test: {address}")
        return real_connect(self, address)

    def connect_ex(self, address):
        seen.append(address)
        if not _is_local(address):
            raise OSError(f"blocked in test: {address}")
        return real_connect_ex(self, address)

    def resolve(host, *args, **kwargs):
        if host not in (None, "localhost", "127.0.0.1", "::1", "0.0.0.0"):
            seen.append((host, "dns"))
        return real_resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return seen


async def _turn(mode="ask", request="what is a closure?"):
    return [
        line async for line in run_offline_stream(
            session_files=[], user_request=request, conversation_history=[],
            session_id="s1", user_id="u1", mode=mode,
        )
    ]


def test_startup_and_one_offline_turn_stay_on_this_machine(offline_db, connections):
    import main

    async def go():
        await main.startup()
        return await _turn()

    events = asyncio.run(go())
    assert any("hello" in e for e in events)
    assert connections, "the fake Ollama should have been called"
    assert [a for a in connections if not _is_local(a)] == []
    assert (offline_db / "offline-mode").exists()


def test_the_flag_goes_away_when_offline_is_turned_off(offline_db):
    db.set_setting("ollama_enabled", "false")
    assert (offline_db / "offline-mode").exists(), "an ollama: model is still offline"
    db.set_setting("architect_model", "gpt-4.1")
    assert not (offline_db / "offline-mode").exists()


@pytest.mark.parametrize("url", ["http://192.168.1.20:11434", "https://ollama.example.com"])
def test_a_remote_ollama_url_is_refused_before_anything_is_sent(offline_db, connections, url):
    db.set_setting("ollama_base_url", url)
    events = asyncio.run(_turn())
    assert any("only talks to Ollama on this Mac" in e for e in events)
    assert connections == []


@pytest.mark.parametrize("model", ["gpt-oss:120b-cloud", "qwen3-coder:cloud"])
def test_cloud_model_tags_are_refused(offline_db, model):
    db.set_setting("architect_model", f"ollama:{model}")
    events = asyncio.run(_turn())
    assert any("cloud model" in e for e in events)
    assert _FakeOllama.chats == []


def test_a_renamed_cloud_model_is_refused(offline_db):
    _FakeOllama.show = {"remote_host": "https://ollama.com:443", "remote_model": "gpt-oss:120b"}
    events = asyncio.run(_turn())
    assert any("cloud model" in e for e in events)
    assert _FakeOllama.chats == []


@pytest.mark.parametrize("url,local", [
    ("http://localhost:11434", True), ("127.0.0.1:11434", True), ("http://[::1]:11434", True),
    ("http://host.docker.internal:11434", True), ("http://127.0.0.1.evil.com", False),
    ("http://10.0.0.5:11434", False),
])
def test_local_url_rule(url, local):
    assert local_only.is_local_url(url) is local


def test_cloud_and_remote_rows_are_hidden():
    rows = [
        {"name": "qwen3.8:27b"}, {"name": "gpt-oss:120b-cloud"}, {"name": "kimi:cloud"},
        {"name": "mine:latest", "remote_host": "https://ollama.com:443"},
        {"name": "hf.co/x/y:Q5_K_M"},
    ]
    assert local_only.local_model_names(rows) == ["qwen3.8:27b", "hf.co/x/y:Q5_K_M"]


def test_semantic_search_does_not_embed_on_a_remote_server(offline_db, connections):
    from services import semantic_index

    db.set_setting("ollama_base_url", "http://10.0.0.5:11434")
    with pytest.raises(semantic_index.EmbedError):
        semantic_index._embed_call(["secret"], semantic_index.model_id())
    assert connections == []
