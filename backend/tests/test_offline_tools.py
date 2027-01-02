import asyncio
import itertools
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as ns

import httpx
import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import offline_tools as ot
from services.offline.offline_tools import (
    QWEN_LOCAL_SAMPLING,
    _answer_if_content_empty,
    _offline_git_refusal,
    build_local_tools,
    merge_system_messages,
    ollama_stream_chunks,
    run_local_tool_loop,
    to_ollama_messages,
)
from services.grok_agent_tools import TOOL_LOCAL, TOOL_REQUEST_FILE, TOOL_WRITE_NEW_FILE
from test_change_set import PAGE, chat, edit  # noqa: F401  (chat is a fixture)

_OFFLINE_ALLOWED = {
    "request_file", "request_search", "request_repo", TOOL_LOCAL,
    "git_cli", TOOL_WRITE_NEW_FILE, ot.TOOL_WRITE_FILE, ot.TOOL_EDIT_FILE,
}
_GATED_OFFLINE = {"request_plans", "show_diagram", "resolve_change", "changes_request"}
_FORBIDDEN_OFFLINE = {
    "write_surgical_edit", "write_edit_plan", "aws_cli", "request_github",
    "request_web_search", "request_mcp", "read_browser", "run_process", "use_browser",
    "screenshot_app", "report_blocked",
}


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
        ot.TOOL_WRITE_FILE,
        ot.TOOL_EDIT_FILE,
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
        self.server.__dict__.setdefault("payloads", []).append(body)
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
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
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


def test_qwen_local_sampling_is_instruct_preset():
    assert QWEN_LOCAL_SAMPLING == {
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0,
        "presence_penalty": 1.5,
        "repeat_penalty": 1.0,
    }
    from services.offline.ollama_models import sampling_options
    assert sampling_options("qwen3.8:27b") == QWEN_LOCAL_SAMPLING
    assert sampling_options("ollama:qwen3.8:27b") == QWEN_LOCAL_SAMPLING
    assert sampling_options("qwen2.5-coder:7b") == {}


def test_answer_if_content_empty():
    assert _answer_if_content_empty("hi", "reason") == ""
    assert _answer_if_content_empty("", "The sky is blue.") == "The sky is blue."
    assert _answer_if_content_empty("  ", "") == ""


def test_tool_loop_payload_think_false_and_instruct_sampling(monkeypatch):
    srv, base = _start_fake_ollama([
        [{"message": {"content": "ok"}, "done": True, "done_reason": "stop"}],
    ])
    _settings(
        monkeypatch,
        architect_model="ollama:qwen3.8:27b",
        ollama_model="qwen3.8:27b",
        ollama_base_url=base,
        ollama_num_ctx="16384",
        offline_thinking="off",
    )
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "hi"}],
        session_files=[],
        session_id="s1",
        user_id="u1",
    )))
    payload = srv.last_payload
    srv.shutdown()
    assert payload.get("think") is False
    assert "think" not in payload.get("options", {})
    opts = payload["options"]
    for key, val in QWEN_LOCAL_SAMPLING.items():
        assert opts[key] == (0 if key == "presence_penalty" else val)


def test_tool_loop_payload_with_thinking_on(monkeypatch):
    srv, base = _start_fake_ollama([
        [{"message": {"content": "ok"}, "done": True, "done_reason": "stop"}],
    ])
    _settings(monkeypatch, architect_model="ollama:qwen3.8:27b", ollama_base_url=base)
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    asyncio.run(_collect(run_local_tool_loop(
        mode="ask", messages=[{"role": "user", "content": "hi"}],
        session_files=[], session_id="s1", user_id="u1",
    )))
    payload = srv.last_payload
    srv.shutdown()
    assert payload["think"] == "medium"
    opts = payload["options"]
    assert (opts["temperature"], opts["top_p"], opts["top_k"]) == (1.0, 0.95, 20)
    assert opts["num_predict"] == 16384


def test_tool_loop_does_not_show_thinking_as_the_answer(monkeypatch):
    srv, base = _start_fake_ollama([
        [{
            "message": {"content": "", "thinking": "The sky is blue."},
            "done": True,
            "done_reason": "stop",
        }],
    ])
    _settings(
        monkeypatch,
        architect_model="ollama:qwen3.8:27b",
        ollama_model="qwen3.8:27b",
        ollama_base_url=base,
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    lines = asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "why is the sky blue?"}],
        session_files=[],
        session_id="s1",
        user_id="u1",
    )))
    srv.shutdown()
    token_lines = [ln for ln in lines if '"type": "token"' in ln]
    assert not any("The sky is blue." in ln for ln in token_lines)
    assert any("returned no answer text" in ln for ln in token_lines)


def test_models_without_levels_may_answer_from_thinking(monkeypatch):
    srv, base = _start_fake_ollama([
        [{"message": {"content": "", "thinking": "Routed answer."}, "done": True, "done_reason": "stop"}],
    ])
    model = "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M"
    _settings(monkeypatch, architect_model=f"ollama:{model}", ollama_model=model,
              ollama_base_url=base)
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    events = _events("ask")
    srv.shutdown()
    assert "Routed answer." in _text(events)


def test_first_round_error_retries_with_tools(monkeypatch):
    from services.offline.offline_client import OfflineModelError

    sent = _script_rounds(
        monkeypatch, OfflineModelError("simulated round-1 failure"), _tool_chunk(content="x"))
    events = _events("ask")
    assert "x" in _text(events)
    assert len(sent) == 2 and sent[1]["tools"]
    assert sent[1]["messages"][-1]["content"].startswith("[The last reply failed: simulated")


def test_second_first_round_error_is_raised(monkeypatch):
    from services.offline.offline_client import OfflineModelError

    sent = _script_rounds(monkeypatch, OfflineModelError("one"), OfflineModelError("two"))
    with pytest.raises(OfflineModelError, match="two"):
        _events("edit")
    assert len(sent) == 2


def test_api_pull_only_in_settings_router():
    import os

    # Prune non-source dirs while walking: rglob would descend into backend/.venv
    # (thousands of files, ~27s) and could hit the suite timeout.
    skip = {".venv", ".venv-test", "venv", "node_modules", "__pycache__", ".git",
            "site-packages", "tests"}
    hits = []
    for dirpath, dirnames, filenames in os.walk(_BACKEND):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = Path(dirpath) / name
            rel = path.relative_to(_BACKEND).as_posix()
            if rel == "routers/settings.py":
                continue
            if "/api/pull" in path.read_text(encoding="utf-8", errors="ignore"):
                hits.append(rel)
    assert hits == []


@pytest.mark.ollama_down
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
    monkeypatch.setattr(op, "tools_supported", lambda _m: False)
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
        mode="edit",
    )))
    assert calls == {"edit": 1, "loop": 0, "chat": 0}

    # A model with write tools proposes the change instead of saving a rewrite.
    monkeypatch.setattr(op, "tools_supported", lambda _m: True)
    for request in ("fix the bug", "add a new file for tests"):
        asyncio.run(_drain(op.run_offline_stream(
            session_files=files, user_request=request, conversation_history=[],
            session_id="s", mode="edit",
        )))
    assert calls == {"edit": 1, "loop": 2, "chat": 0}


def test_asks_for_new_file():
    assert ot.asks_for_new_file("please create a utils module")
    assert not ot.asks_for_new_file("fix the bug")


def test_offline_tool_names_by_flags():
    for mode in ("ask", "edit"):
        for repo_enabled, local_enabled, git_enabled in itertools.product(
            (False, True), repeat=3,
        ):
            tools = build_local_tools(
                mode,
                repo_enabled=repo_enabled,
                local_enabled=local_enabled,
                git_enabled=git_enabled,
            )
            names = {t["function"]["name"] for t in tools}
            assert names <= _OFFLINE_ALLOWED
            assert "request_file" in names and "request_search" in names
            assert ("request_repo" in names) == repo_enabled
            assert (TOOL_LOCAL in names) == local_enabled
            assert ("git_cli" in names) == git_enabled
            assert (TOOL_WRITE_NEW_FILE in names) == (mode == "edit")
            assert (ot.TOOL_WRITE_FILE in names) == (mode == "edit")
            assert (ot.TOOL_EDIT_FILE in names) == (mode == "edit")
            assert not names & _FORBIDDEN_OFFLINE
            assert not names & _GATED_OFFLINE  # off unless their gate is on
            if TOOL_LOCAL in names:
                local = next(t for t in tools if t["function"]["name"] == TOOL_LOCAL)
                enum = local["function"]["parameters"]["properties"]["action"]["enum"]
                assert "write" not in enum


def test_offline_git_refusal():
    assert _offline_git_refusal("git status") is None
    assert _offline_git_refusal("git diff HEAD~1") is None
    assert _offline_git_refusal("git log -n 3") is None
    assert _offline_git_refusal("git fetch origin") is not None
    assert _offline_git_refusal("git add .") is not None
    assert _offline_git_refusal("git commit -m x") is not None
    assert _offline_git_refusal("git push") is not None
    assert _offline_git_refusal("git -C x status") is not None
    assert _offline_git_refusal("gh pr create") is not None
    assert _offline_git_refusal("git status; rm -rf x") is not None
    assert _offline_git_refusal("") is not None


def test_loop_rejects_unoffered_tool(monkeypatch):
    srv, base = _start_fake_ollama([
        [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "request_github",
                                "arguments": {"tool": "list_prs", "args": {}},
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
            {"message": {"content": "ok"}, "done": True, "done_reason": "stop"},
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
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)

    def _boom(*a, **k):
        raise AssertionError("_dispatch_context_request must not run")

    monkeypatch.setattr(
        "services.grok_ask_plan_native._dispatch_context_request", _boom,
    )

    asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "list prs"}],
        session_files=[],
        session_id="s1",
        user_id="u1",
    )))
    msgs = srv.last_payload.get("messages") or []
    tool_text = json.dumps(msgs)
    assert "request_github" in tool_text and "Unknown tool" in tool_text
    srv.shutdown()


def test_runlocal_default_on_for_offline(monkeypatch):
    script = [[
        {"message": {"content": "hi"}, "done": True,
         "done_reason": "stop", "prompt_eval_count": 10},
    ]]

    def _run(repo_on, helper_on):
        srv, base = _start_fake_ollama(list(script))
        _settings(
            monkeypatch,
            architect_model="ollama:qwen3.8:27b",
            ollama_model="qwen3.8:27b",
            ollama_base_url=base,
            ollama_num_ctx="16384",
            local_agent_tools="false",
        )
        monkeypatch.setattr(
            "services.repo_tools.session_repo",
            lambda _sid: {"root_path": "/tmp/x"} if repo_on else None,
        )
        monkeypatch.setattr(
            "services.local_exec.local_helper_ready", lambda: helper_on,
        )
        monkeypatch.setattr(
            "services.git_cli.git_agent_tools_enabled", lambda: False,
        )
        asyncio.run(_collect(run_local_tool_loop(
            mode="ask",
            messages=[{"role": "user", "content": "hi"}],
            session_files=[],
            session_id="s1",
            user_id="u1",
        )))
        tools = srv.last_payload.get("tools") or []
        names = {t["function"]["name"] for t in tools}
        srv.shutdown()
        return names

    from services import outside_access
    monkeypatch.setattr(outside_access, "_on_mac", lambda: False)
    assert TOOL_LOCAL in _run(True, True)
    assert TOOL_LOCAL not in _run(False, True)
    assert TOOL_LOCAL not in _run(True, False)


def test_loop_runs_git_and_local_read_only(monkeypatch):
    recorded = {"git": [], "local": []}

    async def _fake_git(command, mode, calls_so_far, client_inbox, **kwargs):
        recorded["git"].append(mode)
        yield {"type": "git_done", "note": "g", "counted": False}

    async def _fake_local(body, mode, calls_so_far, client_inbox, **kwargs):
        recorded["local"].append(mode)
        yield {"type": "local_done", "note": "l", "counted": False}

    srv, base = _start_fake_ollama([
        [{
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "git_cli",
                        "arguments": {"command": "git status"},
                    },
                }],
            },
            "done": True,
            "done_reason": "tool_calls",
            "prompt_eval_count": 40,
        }],
        [{
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": TOOL_LOCAL,
                        "arguments": {"action": "exec", "command": "pwd"},
                    },
                }],
            },
            "done": True,
            "done_reason": "tool_calls",
            "prompt_eval_count": 50,
        }],
        [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}],
    ])
    _settings(
        monkeypatch,
        architect_model="ollama:qwen3.8:27b",
        ollama_model="qwen3.8:27b",
        ollama_base_url=base,
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr(
        "services.repo_tools.session_repo",
        lambda _sid: {"root_path": "/tmp/repo"},
    )
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: True)
    monkeypatch.setattr("services.git_cli.git_agent_tools_enabled", lambda: True)
    monkeypatch.setattr("services.git_cli.resolve_git_call", _fake_git)
    monkeypatch.setattr("services.local_exec.resolve_local_call", _fake_local)
    monkeypatch.setattr(  # as in Docker: no sandbox in the backend
        "services.offline.offline_sandbox.backend_problem", lambda: "not macOS")
    monkeypatch.setattr(
        "services.grok_ask_plan_native._dispatch_context_request",
        lambda *a, **k: "skip",
    )

    asyncio.run(_collect(run_local_tool_loop(
        mode="edit",
        messages=[{"role": "user", "content": "inspect"}],
        session_files=[],
        session_id="s1",
        user_id="u1",
    )))
    srv.shutdown()
    assert recorded["git"] == ["ask"]
    assert recorded["local"] == ["ask"]


async def _drain_local(gen):
    out = []
    async for item in gen:
        out.append(item)
    return out


def test_history_tool_supported_is_one_tag():
    from services.offline.ollama_models import history_tool_supported
    assert history_tool_supported("qwen3.8:27b")
    assert history_tool_supported("ollama:qwen3.8:27b")
    assert not history_tool_supported("qwen2.5-coder:7b")
    assert not history_tool_supported("")


def test_build_local_tools_adds_history_only_when_asked():
    from services.grok_agent_tools import TOOL_REQUEST_HISTORY
    base = dict(repo_enabled=False, local_enabled=False, git_enabled=False)
    off = build_local_tools("ask", **base)
    assert TOOL_REQUEST_HISTORY not in {t["function"]["name"] for t in off}
    for mode in ("ask", "edit"):
        on = build_local_tools(mode, history_enabled=True, **base)
        assert TOOL_REQUEST_HISTORY in {t["function"]["name"] for t in on}


def test_history_instructions_only_when_enabled():
    from services.offline.offline_tools import local_tool_instructions
    kw = dict(repo_enabled=False, local_enabled=False, git_enabled=False, file_index="")
    assert "request_history" not in local_tool_instructions("ask", **kw)
    assert "request_history" in local_tool_instructions("ask", history_enabled=True, **kw)


def test_history_helpers():
    from services.offline.offline_tools import _cap_history, _history_denial
    capped = _cap_history("x" * 30000)
    assert len(capped) <= 20000
    assert capped.endswith("[History truncated. Use query or a narrower comparison.]")

    def _raise(*a, **k):
        raise RuntimeError("no")
    import services.session_auth as sa
    # patched below via the caller; this unit checks the deny and allow paths
    # through a local monkey by calling after swapping the function the helper imports.
    import services.offline.offline_tools as tools
    real = sa.require_session_access
    try:
        sa.require_session_access = _raise
        assert _history_denial("s", "u") == "File history is not available for this session."
        sa.require_session_access = lambda *a, **k: {"id": "s"}
        assert _history_denial("s", "u") is None
    finally:
        sa.require_session_access = real
    assert tools  # imported so the helper's module stays loaded


def _history_round(monkeypatch, model, session_files, tool_name, arguments, dispatch):
    srv, base = _start_fake_ollama([
        [{
            "message": {"tool_calls": [{"function": {"name": tool_name, "arguments": arguments}}]},
            "done": True, "done_reason": "tool_calls",
        }],
        [{"message": {"content": "done"}, "done": True, "done_reason": "stop"}],
    ])
    _settings(
        monkeypatch,
        architect_model=f"ollama:{model}",
        ollama_model=model,
        ollama_base_url=base,
        ollama_num_ctx="16384",
    )
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    monkeypatch.setattr("services.grok_ask_plan_native._dispatch_context_request", dispatch)
    lines = asyncio.run(_collect(run_local_tool_loop(
        mode="ask",
        messages=[{"role": "user", "content": "history?"}],
        session_files=session_files,
        session_id="s1",
        user_id="u1",
    )))
    payloads = list(getattr(srv, "payloads", []))
    srv.shutdown()
    return lines, payloads


def test_supported_model_offers_request_history(monkeypatch):
    seen = {}

    def _dispatch(*a, **k):
        seen["session_id"] = k.get("session_id")
        seen["user_id"] = k.get("user_id")
        return "HISTORICAL before"
    monkeypatch.setattr(
        "services.session_auth.require_session_access", lambda *a, **k: {"id": "s1"},
    )
    lines, payloads = _history_round(
        monkeypatch, "qwen3.8:27b",
        [{"filename": "a.py", "content": "x = 1"}],
        "request_history", {"filename": "a.py", "session_id": "other"},
        _dispatch,
    )
    names = [t["function"]["name"] for t in payloads[0].get("tools") or []]
    assert "request_history" in names
    assert seen["session_id"] == "s1"
    assert seen["user_id"] == "u1"
    assert any("HISTORICAL before" in x or "done" in x for x in lines)


def test_unsupported_model_hides_request_history(monkeypatch):
    lines, payloads = _history_round(
        monkeypatch, "llama3:8b",
        [{"filename": "a.py", "content": "x = 1"}],
        "request_file", {"filename": "a.py"},
        lambda *a, **k: "file",
    )
    names = [t["function"]["name"] for t in (payloads[0].get("tools") or [])]
    assert "request_history" not in names
    assert lines


def test_denied_history_does_not_read(monkeypatch):
    called = {"n": 0}

    def _dispatch(*a, **k):
        called["n"] += 1
        return "should not run"

    def _deny(*a, **k):
        raise PermissionError("no")

    monkeypatch.setattr("services.session_auth.require_session_access", _deny)
    lines, _payloads = _history_round(
        monkeypatch, "qwen3.8:27b",
        [{"filename": "a.py", "content": "x = 1"}],
        "request_history", {"filename": "a.py"},
        _dispatch,
    )
    assert called["n"] == 0
    assert any("not available" in x for x in lines)


def test_local_exec_default_unchanged(monkeypatch):
    import services.local_exec as le

    monkeypatch.setattr(le, "local_agent_enabled", lambda: False)
    events = asyncio.run(_drain_local(le.resolve_local_call(
        "action: exec\ncommand: ls",
        "edit",
        0,
        None,
    )))
    assert events and events[0].get("note") == "The local tool is off."

    monkeypatch.setattr(le, "local_helper_ready", lambda: True)
    events2 = asyncio.run(_drain_local(le.resolve_local_call(
        "action: exec\ncommand: ls",
        "edit",
        0,
        None,
        force_enabled=True,
    )))
    assert all(e.get("note") != "The local tool is off." for e in events2)


# ── Saved plans, diagrams, proposal tools, errors ─────────────────────────

def _tool_chunk(*calls, content=None):
    tool_calls = [
        ns(index=n, id=f"call_{n}", function=ns(name=name, arguments=json.dumps(args)))
        for n, (name, args) in enumerate(calls)
    ] or None
    return ns(choices=[ns(finish_reason="stop", delta=ns(
        content=content, tool_calls=tool_calls, reasoning_content=None))])


def _script_rounds(monkeypatch, *rounds):
    """Each round is a chunk or an exception. Returns the payloads sent."""
    _settings(monkeypatch, architect_model="ollama:qwen3.8:27b", ollama_model="qwen3.8:27b",
              ollama_base_url="http://127.0.0.1:9", ollama_num_ctx="16384")
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _sid: None)
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: False)
    sent = []

    def _chunks(payload, base_url, timeout=180):
        sent.append(payload)
        step = rounds[len(sent) - 1]
        if isinstance(step, Exception):
            raise step
        yield step

    monkeypatch.setattr(ot, "ollama_stream_chunks", _chunks)
    return sent


def _events(mode, *, session_id="s1", session_files=None, inbox=None, answer=None):
    async def _run():
        out = []
        async for line in run_local_tool_loop(
            mode=mode, messages=[{"role": "user", "content": "go"}],
            session_files=session_files or [], session_id=session_id, user_id="u",
            client_inbox=inbox,
        ):
            event = json.loads(line[6:])
            out.append(event)
            if event["type"] == "change_approval_needed":
                inbox.put_nowait({"type": "change_cli_response", "action": answer,
                                  "ids": [i["id"] for i in event["card"]["items"]]})
        return out

    return asyncio.run(_run())


def _text(events):
    return "".join(e.get("content", "") for e in events if e["type"] == "token")


_DIAGRAM = ("show_diagram", {"title": "Flow", "mermaid": "flowchart TD\n  A-->B"})


def test_diagram_is_shown_and_kept_in_the_edit_result(monkeypatch):
    new_file = ("write_new_file", {"filename": "n.py", "content": "x = 1"})
    _script_rounds(monkeypatch, _tool_chunk(_DIAGRAM, new_file), _tool_chunk())
    events = _events("edit")
    assert "```mermaid" in _text(events)
    assert "returned no text" not in _text(events)
    result = next(json.loads(e["content"]) for e in events if e["type"] == "smart_result")
    assert "```mermaid" in result["natural_text"]
    assert [f["filename"] for f in result["new_files"]] == ["n.py"]


def test_failed_round_is_retried_once_and_keeps_proposals(monkeypatch):
    from services.offline.offline_client import OfflineModelError

    sent = _script_rounds(
        monkeypatch,
        _tool_chunk(("write_new_file", {"filename": "n.py", "content": "x = 1"})),
        OfflineModelError("Ollama error: bad tool xml"),
        OfflineModelError("Ollama error: bad tool xml"),
    )
    events = _events("edit")
    assert len(sent) == 3
    # The retry is not the same request, which can hang Ollama.
    assert sent[2]["messages"][-1]["content"].startswith("[The last reply failed: Ollama error")
    assert [m["role"] for m in sent[2]["messages"]] == [m["role"] for m in sent[1]["messages"]]
    result = next(json.loads(e["content"]) for e in events if e["type"] == "smart_result")
    assert [f["filename"] for f in result["new_files"]] == ["n.py"]
    assert "stopped with an error" in result["natural_text"]


def test_same_call_three_times_turns_tools_off(monkeypatch):
    call = ("request_search", {"terms": ["zzz"]})
    sent = _script_rounds(monkeypatch, _tool_chunk(call), _tool_chunk(call), _tool_chunk(call),
                          _tool_chunk(content="answer"))
    monkeypatch.setattr("services.grok_ask_plan_native._dispatch_context_request",
                        lambda *a, **k: "nothing")
    assert "answer" in _text(_events("ask"))
    assert "tools" in sent[2] and "tools" not in sent[3]


@pytest.mark.parametrize("status,body", [
    (200, b'{"error":"XML syntax error"}\n'),
    (500, b'{"error":"XML syntax error"}'),
])
def test_ollama_errors_are_reported(monkeypatch, status, body):
    from contextlib import contextmanager
    from services.offline.offline_client import OfflineModelError

    class _Body(httpx.SyncByteStream):
        def __iter__(self):
            yield body

    @contextmanager
    def _fake(method, url, **kw):
        yield httpx.Response(status, stream=_Body(), request=httpx.Request(method, url))

    monkeypatch.setattr(ot.httpx, "stream", _fake)
    with pytest.raises(OfflineModelError, match="XML syntax error"):
        list(ot.ollama_stream_chunks({}, "http://ollama"))


def test_plan_output_is_capped_and_schemas_reserve_context():
    from services.limits import OFFLINE_OUTPUT_MAX_CHARS
    from services.offline.offline_client import protect_system_prompt

    capped = ot._cap_plan("p" * (OFFLINE_OUTPUT_MAX_CHARS + 5))
    assert len(capped) == OFFLINE_OUTPUT_MAX_CHARS and "Plan truncated" in capped
    msgs = [{"role": "system", "content": "s" * 46000}, {"role": "user", "content": "q"}]
    assert protect_system_prompt(msgs, 16384) == msgs
    assert len(protect_system_prompt(msgs, 16384, reserve_chars=4000)[0]["content"]) < 46000


@pytest.mark.ollama_down
def test_models_with_write_tools_never_take_the_rewrite_path(monkeypatch):
    from services.offline import offline_pipeline as op

    seen = []

    async def _edit(*a, **k):
        seen.append("edit")
        yield op._sse({"type": "chat", "content": "edit"})

    async def _loop(**k):
        seen.append(("loop", k["client_inbox"]))
        yield op._sse({"type": "token", "content": "loop"})

    monkeypatch.setattr(op, "_run_offline_edit", _edit)
    monkeypatch.setattr(op, "run_local_tool_loop", _loop)
    monkeypatch.setattr(op, "tools_supported", lambda _m: True)
    monkeypatch.setattr(op, "get_offline_config",
                        lambda: {"model": "qwen3.8:27b", "base_url": "http://127.0.0.1:1"})
    monkeypatch.setattr("services.change_ledger.session_has_cards", lambda _s: True)
    for request in ("save the changes", "draw a diagram of the update flow", "fix the bug"):
        asyncio.run(_collect(op.run_offline_stream(
            session_files=[{"filename": "a.py", "content": "x", "id": 1}],
            user_request=request, conversation_history=[], session_id="s",
            mode="edit", client_inbox="inbox",
        )))
    assert seen == [("loop", "inbox")] * 3


# ── Proposal tools: offered only when usable, no write without approval ──

_OLD = "  const title = 'Old'\n"
_NEW = "  const title = 'New'\n"


def _files(chat):
    return [{"id": "page", "filename": "Page.jsx", "content": chat.text()}]


def test_tools_follow_what_the_chat_has(chat):
    off = ot._proposal_tool_flags("edit", chat.sid, "u")
    assert off == {"plans_enabled": False, "diagram_enabled": True,
                   "resolve_enabled": False, "changes_enabled": False}
    chat.card(edit("change-one-0001", _OLD, _NEW))
    assert ot._proposal_tool_flags("edit", chat.sid, "u")["changes_enabled"] is True
    assert ot._proposal_tool_flags("ask", chat.sid, "u")["changes_enabled"] is False
    names = {t["function"]["name"] for t in ot.build_local_tools(
        "ask", repo_enabled=False, local_enabled=False, git_enabled=False,
        plans_enabled=True, diagram_enabled=True, resolve_enabled=True, changes_enabled=True)}
    assert {"request_plans", "show_diagram"} <= names
    assert not names & {"changes_request", "resolve_change"}


def test_apply_writes_only_after_approval(chat, monkeypatch):
    chat.card(edit("change-one-0001", _OLD, _NEW))
    apply = ("changes_request", {"action": "apply"})
    for answer, expected in (("reject", PAGE), ("approve", PAGE.replace(_OLD, _NEW))):
        sent = _script_rounds(monkeypatch, _tool_chunk(apply),
                              _tool_chunk(("request_file", {"filenames": ["Page.jsx"]})),
                              _tool_chunk(content="done"))
        events = _events("edit", session_id=chat.sid, session_files=_files(chat),
                         inbox=asyncio.Queue(), answer=answer)
        assert any(e["type"] == "change_approval_needed" for e in events)
        assert chat.text() == expected
        # A later read in the same turn sees what is now on disk.
        assert ("title = 'New'" in sent[2]["messages"][-1]["content"]) == (answer == "approve")


def test_apply_without_a_live_connection_writes_nothing(chat, monkeypatch):
    chat.card(edit("change-one-0001", _OLD, _NEW))
    _script_rounds(monkeypatch, _tool_chunk(("changes_request", {"action": "apply"})),
                   _tool_chunk(content="done"))
    events = _events("edit", session_id=chat.sid, session_files=_files(chat))
    assert not any(e["type"] == "change_approval_needed" for e in events)
    assert chat.text() == PAGE


def test_captured_length_cut_tool_call_is_retried(monkeypatch):
    """Raw /api/chat lines from qwen2.5-coder:7b with num_predict=80, mid write_file."""
    from contextlib import contextmanager

    captured = (Path(__file__).parent / "data" / "ollama_length_cut_tool_call.jsonl").read_bytes()
    replies = [captured, b'{"message":{"content":"ok"},"done":true,"done_reason":"stop"}\n']
    sent = []

    class _Body(httpx.SyncByteStream):
        def __init__(self, data):
            self.data = data

        def __iter__(self):
            yield self.data

    @contextmanager
    def _fake(method, url, **kw):
        sent.append(kw["json"])
        yield httpx.Response(200, stream=_Body(replies[len(sent) - 1]),
                             request=httpx.Request(method, url))

    _script_rounds(monkeypatch)
    monkeypatch.setattr(ot, "ollama_stream_chunks", ollama_stream_chunks)
    monkeypatch.setattr(ot.httpx, "stream", _fake)
    events = _events("edit")
    assert not any(e["type"] == "smart_result" for e in events)
    assert len(sent) == 2
    assert sent[1]["messages"][-1]["content"] == ot._CUT_REPLY_NOTE


@pytest.mark.parametrize("name,args", [
    ("write_file", {"path": "n.py", "content": "def a():"}),
    ("write_new_file", {"filename": "n.py", "content": "def a():"}),
])
def test_write_call_in_a_length_cut_reply_is_not_recorded(monkeypatch, name, args):
    # Synthetic: a parser that still returns the call, with shortened content.
    cut = _tool_chunk((name, args))
    cut.done_reason = "length"
    sent = _script_rounds(monkeypatch, cut, _tool_chunk(content="ok"))
    events = _events("edit")
    assert not any(e["type"] == "smart_result" for e in events)
    assert sent[1]["messages"][-1]["content"] == ot._CUT_WRITE_NOTE


def test_context_guard_trims_by_the_measured_count_before_dropping_tools(monkeypatch):
    def _call(term, prompt_eval):
        chunk = _tool_chunk(("request_search", {"terms": [term]}))
        chunk.prompt_eval_count = prompt_eval
        return chunk

    # 32768 context: the guard is 24576 tokens; 60k characters is under the estimate.
    sent = _script_rounds(
        monkeypatch, _call("a", 100), _call("b", 30000), _call("c", 30000),
        _tool_chunk(content="answer"))
    results = iter(["r" * 60000, "small", "small"])
    monkeypatch.setattr("services.grok_ask_plan_native._dispatch_context_request",
                        lambda *a, **k: next(results))
    assert "answer" in _text(_events("ask"))

    def _size(payload):
        return sum(len(m.get("content") or "") for m in payload["messages"])

    assert _size(sent[1]) > 60000
    assert _size(sent[2]) < _size(sent[1]) and sent[2]["tools"]
    assert "tools" not in sent[3]
    assert "almost out of room" in sent[3]["messages"][-1]["content"]
