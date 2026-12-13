"""GPT Edit/Agent must call screenshot_app as a function tool, not an XML tag.

gpt-6.2-sol narrates tags instead of emitting them (same class of bug as
Ask/Plan session dff697c8). Native tools are required for the call to work.
"""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.grok_agent_tools import build_grok_agent_tools  # noqa: E402
from services.pipeline.model_caps import _is_gpt_model  # noqa: E402
from services.grok_provider import _is_grok_model  # noqa: E402


def _native_edit_tools(model: str) -> bool:
    return _is_grok_model(model) or _is_gpt_model(model)


def test_gpt62_sol_uses_native_edit_tools():
    assert _is_gpt_model("gpt-6.2-sol")
    assert _native_edit_tools("gpt-6.2-sol")
    assert _native_edit_tools("grok-4.7")
    assert not _native_edit_tools("claude-sonnet-5")
    assert not _native_edit_tools("gemini-2.5-pro")


def test_screenshot_app_in_edit_tool_list_for_gpt():
    names = [
        t["function"]["name"]
        for t in build_grok_agent_tools("edit", screenshot_app_enabled=True)
    ]
    assert "screenshot_app" in names
    schema = next(
        t for t in build_grok_agent_tools("edit", screenshot_app_enabled=True)
        if t["function"]["name"] == "screenshot_app"
    )
    assert "<" not in schema["function"]["description"]
    assert "Call screenshot_app" in schema["function"]["description"]
