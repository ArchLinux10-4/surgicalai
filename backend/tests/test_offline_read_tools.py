"""The 7B and the uncensored 14B may read, and nothing else."""
from __future__ import annotations

import asyncio

import pytest

from services.offline import offline_pipeline as op
from services.offline import offline_tools as ot

from tests.test_offline_tools import _collect, _settings, _start_fake_ollama

_SMALL = ["qwen2.5-coder:7b", "hf.co/RootMonsteR/Qwen3-14B-Abliterated-GGUF:Q5_K_M"]
_READ = {"request_file", "request_search", "request_repo", "request_history", "request_plans",
         "request_sheet"}


@pytest.mark.parametrize("model", _SMALL)
def test_only_reading_tools_are_offered_and_files_stay_in_the_prompt(monkeypatch, model):
    srv, base = _start_fake_ollama([[{"message": {"content": "hi"}, "done": True}]])
    _settings(monkeypatch, architect_model=f"ollama:{model}", ollama_base_url=base)
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _s: {"root_path": "/tmp"})
    monkeypatch.setattr("services.local_exec.local_helper_ready", lambda: True)
    monkeypatch.setattr("services.git_cli.git_agent_tools_enabled", lambda: True)
    monkeypatch.setattr("services.plan_search.user_has_plans", lambda _u: True)
    seen = []
    real = ot.ollama_stream_chunks

    def _record(payload, url, **kwargs):
        seen.append(payload)
        return real(payload, url, **kwargs)

    monkeypatch.setattr(ot, "ollama_stream_chunks", _record)
    msgs = op.build_offline_messages(
        mode="edit", user_request="what is this", conversation_history=[],
        session_files=[{"filename": "a.py", "content": "SECRET_MARKER = 1"}], cfg_model=model)
    asyncio.run(_collect(ot.run_local_tool_loop(
        mode="edit", messages=msgs, session_id="s", user_id="u",
        session_files=[{"filename": "a.py", "content": "SECRET_MARKER = 1"}])))
    srv.shutdown()
    names = {t["function"]["name"] for t in seen[0]["tools"]}
    assert names <= _READ and {"request_file", "request_repo", "request_plans"} <= names
    system = seen[0]["messages"][0]["content"]
    assert "SECRET_MARKER" in system
    for word in ("write_file", "edit_file", "run_local", "git_cli", "show_diagram"):
        assert word not in system


@pytest.mark.ollama_down
@pytest.mark.parametrize("model", _SMALL)
def test_edit_requests_keep_the_rewrite_path_and_questions_use_the_loop(monkeypatch, model):
    seen = []

    async def _edit(*a, **k):
        seen.append("edit")
        yield op._sse({"type": "chat", "content": "edit"})

    async def _loop(**k):
        seen.append(k["mode"])
        yield op._sse({"type": "token", "content": "loop"})

    async def _chat(*a, **k):
        seen.append("chat")
        yield op._sse({"type": "chat", "content": "chat"})

    monkeypatch.setattr(op, "_run_offline_edit", _edit)
    monkeypatch.setattr(op, "run_local_tool_loop", _loop)
    monkeypatch.setattr(op, "_run_offline_chat", _chat)
    monkeypatch.setattr(op, "get_offline_config",
                        lambda: {"model": model, "base_url": "http://127.0.0.1:1"})
    monkeypatch.setattr("services.repo_tools.session_repo", lambda _s: None)
    monkeypatch.setattr("services.plan_search.user_has_plans", lambda _u: False)
    files = [{"filename": "a.py", "content": "x", "id": 1}]
    for request, attached, mode in (
        ("fix the bug", files, "edit"), ("what does it do", files, "edit"),
        ("fix the bug", files, "ask"), ("hello", [], "edit"),
    ):
        asyncio.run(_collect(op.run_offline_stream(
            session_files=attached, user_request=request, conversation_history=[],
            session_id="s", mode=mode)))
    assert seen == ["edit", "ask", "ask", "chat"]
