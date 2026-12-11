"""use_browser wiring: off by default, tag and function plumbing."""
from __future__ import annotations

import json
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db, set_setting  # noqa: E402
from services import grok_agent_tools as gat  # noqa: E402
from services.browser_agent.grammar import parse_body  # noqa: E402
from services.pipeline import _ask_plan_build_tool_instructions  # noqa: E402
from services.pipeline.chat_stream import _ask_plan_strip_tool_tags  # noqa: E402
from services.pipeline.file_requests import CONTEXT_TAG_KINDS, recover_stopped_context_tag  # noqa: E402


@pytest.fixture
def db(monkeypatch):
    import database as _db
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setattr(_db, "USE_POSTGRES", False)
        monkeypatch.setattr(_db, "DB_DIR", Path(tmp))
        monkeypatch.setattr(_db, "DB_PATH", Path(tmp) / "surgicalai.db")
        init_db()
        yield tmp


def test_kind_and_tool_registered():
    assert "browser_agent" in CONTEXT_TAG_KINDS
    assert gat.TOOL_USE_BROWSER in gat.CONTEXT_TOOLS
    assert gat.TOOL_PROGRESS_LABELS[gat.TOOL_USE_BROWSER]


def test_context_body_matches_tag_parser():
    kind, body = gat._context_body(gat.TOOL_USE_BROWSER, {"action": "click", "ref": "e3"})
    assert kind == "browser_agent"
    call = parse_body(body)
    assert call["action"] == "click" and call["ref"] == "e3"


def test_translate_keeps_one_browser_call_per_turn():
    calls = [
        {"id": "c1", "name": "use_browser", "arguments": json.dumps({"action": "snapshot"})},
        {"id": "c2", "name": "use_browser", "arguments": json.dumps({"action": "tabs"})},
    ]
    res = gat.translate_tool_calls(calls)
    assert res.context_request[0] == "browser_agent"
    assert json.loads(res.context_request[1])["action"] == "snapshot"
    assert "c2" in res.results_by_id          # the second call gets a refusal, not a silent drop


def test_truncated_tag_is_recovered():
    body = '{"action":"snapshot"}'
    full = "Looking.\n\n<browser_cli>" + body
    tag_defs = {"browser_agent": {"open": "<browser_cli>", "close": "</browser_cli>"}}

    def capture(kind, block):
        return (kind, parse_body(block))

    result = recover_stopped_context_tag("in_browser_agent", full, body, tag_defs, capture)
    assert result is not None
    assert result[0] == "browser_agent" and result[1]["action"] == "snapshot"


def test_off_by_default_nothing_is_offered(db):
    from services.browser_agent.gate import browser_agent_available
    assert browser_agent_available("u", "claude-sonnet-4") is False
    names = [t["function"]["name"] for t in gat.build_grok_agent_tools("edit")]
    assert "use_browser" not in names
    assert "use_browser" not in gat.build_grok_system_suffix("edit")
    assert "use_browser" not in gat.build_grok_agent_instruction("edit")
    assert "browser_cli" not in _ask_plan_build_tool_instructions(
        has_files=True, gh_enabled=False, gh_known_repos=[], max_rounds=4)


def test_on_offers_the_function_in_every_mode():
    for mode in ("edit", "agent", "ask", "plan"):
        tools = gat.build_grok_agent_tools(mode, browser_agent_enabled=True)
        schema = next(t for t in tools if t["function"]["name"] == "use_browser")
        enum = schema["function"]["parameters"]["properties"]["action"]["enum"]
        assert ("click" in enum) == (mode in ("edit", "agent"))
        assert "use_browser" in gat.build_grok_system_suffix(mode, browser_agent_enabled=True)


def test_ask_plan_instructions_and_strip():
    text = _ask_plan_build_tool_instructions(
        has_files=True, gh_enabled=False, gh_known_repos=[], max_rounds=4, browser_agent_enabled=True)
    assert "<browser_cli>" in text and "Ask and Plan can only read" in text
    assert "HOW TO USE" not in text
    stripped = _ask_plan_strip_tool_tags('hi <browser_cli>{"action":"snapshot"}</browser_cli> there')
    assert "browser_cli" not in stripped
