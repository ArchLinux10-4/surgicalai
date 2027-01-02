"""Offline multi-turn history builder + Ask vs Edit routing."""
from __future__ import annotations

import pytest
import asyncio
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import offline_pipeline as op
from services.offline.offline_prompts import (
    OFFLINE_ASK_SYSTEM,
    OFFLINE_CHAT_SYSTEM,
    OFFLINE_EDIT_SYSTEM,
    offline_system,
)
from services.offline.offline_tools import local_tool_instructions


def test_offline_ask_system_is_general_not_coding():
    ask = offline_system("ask", "qwen2.5-coder:7b")
    plan = offline_system("plan", "qwen2.5-coder:7b")
    assert ask == OFFLINE_ASK_SYSTEM
    assert plan == OFFLINE_ASK_SYSTEM
    assert "coding assistant" not in ask.lower()
    assert "FILE_REWRITE" not in ask
    assert "###OFFLINE_FILE_REWRITE" not in ask
    assert offline_system("chat", "qwen2.5-coder:7b") == OFFLINE_CHAT_SYSTEM
    assert offline_system("edit", "qwen2.5-coder:7b") == OFFLINE_EDIT_SYSTEM
    assert "coding assistant" in OFFLINE_CHAT_SYSTEM.lower()


def test_build_offline_messages_includes_history_once():
    history = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "follow up"},
    ]
    msgs = op.build_offline_messages(
        mode="ask",
        user_request="follow up",
        conversation_history=history,
        cfg_model="qwen2.5-coder:7b",
    )
    roles = [m["role"] for m in msgs]
    assert roles[0] == "system"
    assert OFFLINE_ASK_SYSTEM in msgs[0]["content"]
    user_turns = [m for m in msgs if m["role"] == "user"]
    assert [m["content"] for m in user_turns] == ["first question", "follow up"]
    assert sum(1 for m in msgs if m.get("content") == "follow up") == 1
    assert any(m["role"] == "assistant" and m["content"] == "first answer" for m in msgs)


def test_build_offline_messages_strips_think_from_assistant_history():
    open_t, close_t = "<" + "think>", "</" + "think>"
    history = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": f"{open_t}secret reasoning{close_t}\nvisible reply",
        },
        {"role": "user", "content": "again"},
    ]
    msgs = op.build_offline_messages(
        mode="ask",
        user_request="again",
        conversation_history=history,
        cfg_model="qwen3.8:27b",
    )
    assistant = next(m for m in msgs if m["role"] == "assistant")
    assert "secret reasoning" not in assistant["content"]
    assert "visible reply" in assistant["content"]
    assert open_t not in assistant["content"]


@pytest.mark.ollama_down
def test_ask_with_edit_wording_skips_rewrite_path(monkeypatch):
    calls = {"edit": 0, "loop": 0, "chat": 0, "loop_mode": None}

    async def _edit(*a, **k):
        calls["edit"] += 1
        yield op._sse({"type": "chat", "content": "edit"})

    async def _loop(**k):
        calls["loop"] += 1
        calls["loop_mode"] = k.get("mode")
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
        user_request="fix the bug in this file",
        conversation_history=[],
        session_id="s",
        mode="ask",
    )))
    assert calls == {"edit": 0, "loop": 1, "chat": 0, "loop_mode": "ask"}


@pytest.mark.ollama_down
def test_edit_mode_still_rewrites_on_fix_cues(monkeypatch):
    calls = {"edit": 0, "loop": 0}

    async def _edit(*a, **k):
        calls["edit"] += 1
        yield op._sse({"type": "chat", "content": "edit"})

    async def _loop(**k):
        calls["loop"] += 1
        yield op._sse({"type": "token", "content": "loop"})

    monkeypatch.setattr(op, "_run_offline_edit", _edit)
    monkeypatch.setattr(op, "run_local_tool_loop", _loop)
    monkeypatch.setattr(op, "tools_supported", lambda _m: False)
    monkeypatch.setattr(
        op,
        "get_offline_config",
        lambda: {"model": "qwen2.5-coder:7b", "base_url": "http://127.0.0.1:1"},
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
    assert calls == {"edit": 1, "loop": 0}


def test_ask_tool_instructions_are_non_coding():
    ask = local_tool_instructions(
        "ask",
        repo_enabled=False,
        local_enabled=False,
        git_enabled=False,
        file_index="",
    )
    edit = local_tool_instructions(
        "edit",
        repo_enabled=False,
        local_enabled=False,
        git_enabled=False,
        file_index="",
    )
    assert "Ask mode" in ask
    assert "write_new_file" not in ask
    assert "write_file" not in ask
    assert "edit_file" not in ask
    assert "write_new_file" in edit
    assert "write_file" in edit
    assert "edit_file" in edit
    assert "offline local mode" in edit


def test_plain_chat_path_gets_history(monkeypatch):
    captured = {}

    async def _fake_stream(messages, **kwargs):
        captured["messages"] = messages
        yield "ok"

    monkeypatch.setattr(op, "ollama_chat_stream", _fake_stream)
    monkeypatch.setattr(
        op,
        "get_offline_config",
        lambda: {"model": "qwen2.5-coder:7b", "base_url": "http://127.0.0.1:1"},
    )

    history = [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
        {"role": "user", "content": "what did I say?"},
    ]

    async def _drain():
        async for _ in op._run_offline_chat(
            "what did I say?",
            history,
            "",
            "",
            "s",
            "u",
            session_files=None,
            mode="ask",
        ):
            pass

    asyncio.run(_drain())
    msgs = captured["messages"]
    assert any(m["role"] == "user" and m["content"] == "hello" for m in msgs)
    assert any(m["role"] == "assistant" and m["content"] == "hi there" for m in msgs)
    assert sum(1 for m in msgs if m.get("content") == "what did I say?") == 1
    assert msgs[0]["content"] == OFFLINE_ASK_SYSTEM
