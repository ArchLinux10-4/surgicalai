import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as ns

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import offline_tools as ot
from services.offline.offline_tools import (
    build_local_tools,
    merge_system_messages,
    ollama_stream_chunks,
    run_local_tool_loop,
    to_ollama_messages,
)
from services.grok_agent_tools import TOOL_LOCAL, TOOL_REQUEST_FILE, TOOL_WRITE_NEW_FILE


def test_to_ollama_messages_tool_shape():
    msgs = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "function": {"name": "request_file", "arguments": '{"filename":"a.py"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "file body"},
    ]
    out = to_ollama_messages(msgs)
    assert out[0]["tool_calls"][0]["function"]["arguments"] == {"filename": "a.py"}
    assert out[1]["role"] == "tool"
    assert out[1]["tool_name"] == "request_file"


def test_ollama_stream_chunks_adapts_ndjson():
    lines = [
        json.dumps({
            "message": {"content": "hi", "thinking": "reason"},
            "done": False,
        }),
        json.dumps({
            "message": {
                "tool_calls": [
                    {"function": {"name": "request_file", "arguments": {"filename": "x"}}}
                ]
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 100,
            "eval_count": 5,
        }),
    ]

    class _Resp:
        def raise_for_status(self):
            return None

        def iter_lines(self):
            return iter(lines)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

    class _Client:
        def stream(self, *a, **k):
            return _Resp()

    import services.offline.offline_tools as mod
    orig = __import__("httpx").stream
    try:
        __import__("httpx").stream = lambda *a, **k: _Client().stream()
        chunks = list(ollama_stream_chunks({"model": "m"}, "http://127.0.0.1:9"))
    finally:
        __import__("httpx").stream = orig
    assert chunks[0].choices[0].delta.content == "hi"
    assert chunks[1].choices[0].finish_reason == "tool_calls"


def test_build_local_tools_order_and_sanitized():
    tools = build_local_tools(
        "edit", repo_enabled=True, local_enabled=True, git_enabled=True,
    )
    names = [t["function"]["name"] for t in tools]
    assert names == [
        "git_cli",
        TOOL_LOCAL,
        "request_repo",
        TOOL_WRITE_NEW_FILE,
        "request_search",
        TOOL_REQUEST_FILE,
    ]
    local = next(t for t in tools if t["function"]["name"] == TOOL_LOCAL)
    enum = local["function"]["parameters"]["properties"]["action"]["enum"]
    assert "write" not in enum
    assert "e.g." not in local["function"]["description"].lower()


def test_merge_system_messages_single_block():
    merged = merge_system_messages([
        {"role": "system", "content": "a"},
        {"role": "system", "content": "b"},
        {"role": "user", "content": "hi"},
    ])
    assert len([m for m in merged if m["role"] == "system"]) == 1
    assert "a" in merged[0]["content"] and "b" in merged[0]["content"]


class _FakeOllamaHandler(BaseHTTPRequestHandler):
    script: list = []

    def log_message(self, *_):
        return None

    def do_POST(self):
        if self.path != "/api/chat":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.last_payload = body
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        step = _FakeOllamaHandler.script.pop(0)
        for chunk in step:
            self.wfile.write((json.dumps(chunk) + "\n").encode("utf-8"))
            self.wfile.flush()


def _start_fake_ollama(script):
    _FakeOllamaHandler.script = list(script)
    srv = HTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _settings(monkeypatch, **vals):
    def _get(k, d=None):
        return vals.get(k, d if d is not None else "")
    monkeypatch.setattr("services.offline.offline_client.get_setting", _get)
    monkeypatch.setattr("database.get_setting", _get)


async def _collect(gen):
    out = []
    async for x in gen:
        out.append(x)
    return out


def test_run_local_tool_loop_file_then_answer(monkeypatch):
    srv, base = _start_fake_ollama([
        [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "request_file",
                                "arguments": {"filename": "a.py"},
                            }
                        }
                    ]
                },
                "done": True,
                "done_reason": "tool_calls",
                "prompt_eval_count": 50,
            },
        ],
        [
            {"message": {"content": "done"}, "done": True, "done_reason": "stop"},
        ],
    ])
    _settings(
        monkeypatch,
        architect_model="ollama:qwen3.8:27b",
        ollama_model="qwen3.8:27b",
        ollama_base_url=base,
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_available", lambda _u: False)
    monkeypatch.setattr(
        "services.grok_ask_plan_native._dispatch_context_request",
        lambda *a, **k: "file contents here",
    )

    lines = asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "read a.py"}],
        session_files=[{"filename": "a.py", "content": "x = 1"}],
        session_id="s1",
        user_id="u1",
    )))
    srv.shutdown()
    text = "".join(lines)
    assert '"type": "token"' in text
    assert "done" in text or "file" in text.lower()


def test_run_local_tool_loop_fail_soft_round_one(monkeypatch):
    from services.offline.offline_client import OfflineModelError

    _settings(
        monkeypatch,
        architect_model="ollama:qwen3.8:27b",
        ollama_model="qwen3.8:27b",
        ollama_base_url="http://127.0.0.1:9",
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_available", lambda _u: False)

    state = {"n": 0}

    def _booming_chunks(payload, base_url, timeout=180):
        state["n"] += 1
        if state["n"] == 1:
            raise OfflineModelError("simulated round-1 failure")
        yield ns(
            choices=[ns(
                finish_reason="stop",
                delta=ns(content="x", tool_calls=None, reasoning_content=None),
            )]
        )

    monkeypatch.setattr(ot, "ollama_stream_chunks", _booming_chunks)

    async def _fake_plain(messages, model, base_url):
        yield 'data: {"type": "token", "content": "fallback"}\n\n'

    monkeypatch.setattr(ot, "_plain_ollama_answer", _fake_plain)

    lines = asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "hi"}],
        session_files=[],
        session_id="s1",
        user_id="u1",
    )))
    assert any("fallback" in ln for ln in lines)
    assert any("Tools were not available" in ln for ln in lines)


def test_api_pull_only_in_settings_router():
    hits = []
    for path in _BACKEND.rglob("*.py"):
        rel = path.relative_to(_BACKEND)
        if "tests" in rel.parts or str(rel) == "routers/settings.py":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "/api/pull" in text:
            hits.append(str(rel))
    assert hits == []


def test_offline_routing_new_file_vs_rewrite(monkeypatch):
    from services.offline import offline_pipeline as op

    calls = {"edit": 0, "loop": 0, "chat": 0}

    async def _edit(*a, **k):
        calls["edit"] += 1
        yield op._sse({"type": "chat", "content": "edit"})

    async def _loop(**k):
        calls["loop"] += 1
        yield op._sse({"type": "token", "content": "loop"})

    async def _chat(*a, **k):
        calls["chat"] += 1
        yield op._sse({"type": "chat", "content": "chat"})

    monkeypatch.setattr(op, "_run_offline_edit", _edit)
    monkeypatch.setattr(op, "run_local_tool_loop", _loop)
    monkeypatch.setattr(op, "_run_offline_chat", _chat)
    monkeypatch.setattr(op, "tools_supported", lambda _m: True)
    monkeypatch.setattr(
        op,
        "get_offline_config",
        lambda: {"model": "qwen3.8:27b", "base_url": "http://127.0.0.1:1"},
    )

    async def _drain(gen):
        async for _ in gen:
            pass

    files = [{"filename": "a.py", "content": "x", "id": 1}]
    asyncio.run(_drain(op.run_offline_stream(
        session_files=files,
        user_request="fix the bug",
        conversation_history=[],
        session_id="s",
    )))
    assert calls == {"edit": 1, "loop": 0, "chat": 0}

    asyncio.run(_drain(op.run_offline_stream(
        session_files=files,
        user_request="add a new file for tests",
        conversation_history=[],
        session_id="s",
    )))
    assert calls["loop"] == 1


def test_asks_for_new_file():
    assert ot.asks_for_new_file("please create a utils module")
    assert not ot.asks_for_new_file("fix the bug")