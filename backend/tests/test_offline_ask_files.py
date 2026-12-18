"""Ask prompt assembly for offline vs cloud. No live model."""
from __future__ import annotations

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.context_usage.compose_ask_plan import build_ask_plan_system_and_messages


def _gates(**over):
    base = {
        "ask_plan_has_files": False,
        "ask_plan_tools_enabled": False,
        "local_tool_turn": False,
        "local_tools": False,
        "gh_nat_enabled": False,
        "aws_connected": False,
        "oa_search_enabled": False,
        "ask_plan_mcp": False,
        "repo_tools": False,
        "process_tools": False,
        "ask_plan_sheet_enabled": False,
        "browser_agent_tools": False,
        "screenshot_app_tools": False,
        "deploy_watch_tools": False,
        "ask_plan_is_ollama": False,
    }
    base.update(over)
    return base


def _build(**kwargs):
    defaults = dict(
        messages=[{"role": "user", "content": "hi"}],
        chat_model="gpt-4.1",
        session_files=None,
        project_memory=None,
        session_summary="",
        pinned_context=None,
        symbol_context=None,
        file_content=None,
        web_search_enabled=False,
        user_id="u",
        session_id="s",
        mode=None,
    )
    defaults.update(kwargs)
    return build_ask_plan_system_and_messages(**defaults)


def test_cloud_ask_keeps_persona_and_preview():
    built = _build(
        file_content="print('cloud-only-marker')\n",
        gates=_gates(),
    )
    prompt = built["system_prompt"]
    assert "You are SurgicalAI" in prompt
    assert "You cannot run commands in this mode." in prompt
    assert "Active file content" in prompt
    assert "cloud-only-marker" in prompt
    assert "Attached files:" not in prompt
    assert "You are a helpful local assistant" not in prompt


def test_ollama_ask_without_tools_includes_attached_files():
    built = _build(
        chat_model="ollama:qwen2.5-coder:7b",
        session_files=[{"filename": "a.py", "content": "MARKER_7B = 1\n"}],
        gates=_gates(ask_plan_is_ollama=True, ask_plan_has_files=True),
    )
    prompt = built["system_prompt"]
    assert "MARKER_7B" in prompt
    assert "Attached files:" in prompt
    assert "You cannot run commands in this mode." in prompt
    # Same persona as cloud Ask. Only the file text and the tool note differ.
    assert "You are SurgicalAI" in prompt
    assert "You are a helpful local assistant" not in prompt
    assert "Session Files (index only)" not in prompt


def test_ollama_tool_turn_does_not_forbid_commands():
    built = _build(
        chat_model="ollama:qwen3.8:27b",
        session_files=[{"filename": "a.py", "content": "secret = 1\n" * 50}],
        gates=_gates(
            ask_plan_is_ollama=True,
            ask_plan_has_files=True,
            local_tool_turn=True,
        ),
    )
    prompt = built["system_prompt"]
    assert "You cannot run commands in this mode." not in prompt
    assert "Session Files (index only)" in prompt
    assert "a.py" in prompt
    assert "secret = 1" not in prompt
