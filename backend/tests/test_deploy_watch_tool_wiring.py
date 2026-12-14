"""watch_deploy wiring: always offered online, setup note when unset, streaming watch."""
from __future__ import annotations

import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import grok_agent_tools as gat  # noqa: E402
from services.deploy_watch.gate import deploy_watch_available  # noqa: E402
from services.deploy_watch.notes import NOT_CONNECTED_NOTE  # noqa: E402
from services.deploy_watch.runner import parse_body, resolve_deploy_watch_call  # noqa: E402
from services.deploy_watch.spec import deploy_watch_text  # noqa: E402
from services.pipeline import _ask_plan_build_tool_instructions  # noqa: E402
from services.pipeline.chat_stream import _ask_plan_strip_tool_tags  # noqa: E402
from services.pipeline.file_requests import CONTEXT_TAG_KINDS, recover_stopped_context_tag  # noqa: E402


def test_kind_and_tool_registered():
    assert "deploy_watch" in CONTEXT_TAG_KINDS
    assert gat.TOOL_WATCH_DEPLOY in gat.CONTEXT_TOOLS
    assert gat.TOOL_PROGRESS_LABELS[gat.TOOL_WATCH_DEPLOY]


def test_context_body_matches_tag_parser():
    kind, body = gat._context_body(
        gat.TOOL_WATCH_DEPLOY, {"action": "status", "provider": "vercel"},
    )
    assert kind == "deploy_watch"
    call = parse_body(body)
    assert call["action"] == "status" and call["provider"] == "vercel"


def test_translate_keeps_one_deploy_watch_per_turn():
    calls = [
        {"id": "c1", "name": "watch_deploy", "arguments": json.dumps({"action": "status"})},
        {"id": "c2", "name": "watch_deploy", "arguments": json.dumps({"action": "watch"})},
    ]
    res = gat.translate_tool_calls(calls)
    assert res.context_request[0] == "deploy_watch"
    assert json.loads(res.context_request[1])["action"] == "status"
    assert "c2" in res.results_by_id


def test_truncated_tag_is_recovered():
    body = '{"action":"status","provider":"both"}'
    full = "Looking.\n\n<deploy_watch>" + body
    tag_defs = {"deploy_watch": {"open": "<deploy_watch>", "close": "</deploy_watch>"}}

    def capture(kind, block):
        return (kind, parse_body(block))

    result = recover_stopped_context_tag("in_deploy_watch", full, body, tag_defs, capture)
    assert result is not None
    assert result[0] == "deploy_watch" and result[1]["action"] == "status"


def test_offered_without_tokens_and_hidden_for_ollama():
    assert deploy_watch_available("u", "claude-sonnet-5-5") is True
    assert deploy_watch_available("u", "gpt-6.2-sol") is True
    assert deploy_watch_available("u", "ollama:qwen") is False
    assert deploy_watch_available("u", "") is False
    for mode in ("edit", "ask", "plan", "agent"):
        names = [t["function"]["name"] for t in gat.build_grok_agent_tools(mode, deploy_watch_enabled=True)]
        assert "watch_deploy" in names
        assert "watch_deploy" in gat.build_grok_system_suffix(mode, deploy_watch_enabled=True)
    hidden = [t["function"]["name"] for t in gat.build_grok_agent_tools("edit")]
    assert "watch_deploy" not in hidden
    instructions = _ask_plan_build_tool_instructions(
        has_files=False, gh_enabled=False, gh_known_repos=[], max_rounds=4,
        deploy_watch_enabled=True,
    )
    assert "<deploy_watch>" in instructions
    assert "Settings" in instructions
    assert _ask_plan_strip_tool_tags('<deploy_watch>{"action":"status"}</deploy_watch>') == ""


def test_function_form_has_no_tag():
    assert "<" not in deploy_watch_text("function")
    assert "<deploy_watch>" in deploy_watch_text("tag")


@pytest.mark.asyncio
async def test_no_tokens_returns_setup_note(monkeypatch):
    monkeypatch.setattr(
        "services.deploy_watch.runner.connected_providers", lambda user_id: [],
    )
    events = [ev async for ev in resolve_deploy_watch_call('{"action":"status"}', "plan", 0, user_id="u")]
    assert events[-1]["type"] == "deploy_watch_done"
    assert NOT_CONNECTED_NOTE in events[-1]["note"]
    assert events[-1]["counted"] is True


@pytest.mark.asyncio
async def test_status_reports_ready(monkeypatch):
    monkeypatch.setattr(
        "services.deploy_watch.runner.connected_providers", lambda user_id: ["vercel"],
    )
    monkeypatch.setattr(
        "services.deploy_watch.runner.snapshot_vercel",
        lambda user_id, project_id=None: {
            "found": True, "state": "READY", "url": "app.vercel.app",
            "dashboard_url": "https://vercel.com/deployments/d1", "error_lines": [],
            "name": "web",
        },
    )
    events = [ev async for ev in resolve_deploy_watch_call(
        '{"action":"status","provider":"vercel"}', "ask", 0, user_id="u",
    )]
    assert [ev["type"] for ev in events] == ["deploy_watch_done"]
    assert "READY" in events[0]["note"]
    assert "app.vercel.app" in events[0]["note"]


@pytest.mark.asyncio
async def test_watch_streams_then_finishes(monkeypatch):
    states = iter(["BUILDING", "READY"])

    def snap(user_id, project_id=None):
        return {"found": True, "state": next(states), "url": "app.vercel.app", "error_lines": [], "name": "web"}

    monkeypatch.setattr("services.deploy_watch.runner.connected_providers", lambda user_id: ["vercel"])
    monkeypatch.setattr("services.deploy_watch.runner.snapshot_vercel", snap)

    async def no_wait(_seconds):
        return None

    events = [ev async for ev in resolve_deploy_watch_call(
        '{"action":"watch","provider":"vercel"}', "edit", 0, user_id="u", sleeper=no_wait,
    )]
    updates = [ev for ev in events if ev["type"] == "deploy_watch_update"]
    assert len(updates) >= 1
    assert updates[0]["phase"] == "building"
    assert events[-1]["type"] == "deploy_watch_done"
    assert "READY" in events[-1]["note"]


@pytest.mark.asyncio
async def test_watch_marks_stuck_after_three_identical_errors(monkeypatch):
    def snap(user_id, project_id=None):
        return {"found": True, "state": "ERROR", "url": "", "error_lines": ["Module not found: foo"], "name": "web"}

    monkeypatch.setattr("services.deploy_watch.runner.connected_providers", lambda user_id: ["vercel"])
    monkeypatch.setattr("services.deploy_watch.runner.snapshot_vercel", snap)

    async def no_wait(_seconds):
        return None

    events = [ev async for ev in resolve_deploy_watch_call(
        '{"action":"watch","provider":"vercel"}', "plan", 0, user_id="u", sleeper=no_wait,
    )]
    phases = [ev.get("phase") for ev in events if ev["type"] == "deploy_watch_update"]
    assert phases.count("error") == 2
    assert phases[-1] == "stuck"
    assert "stuck" in events[-1]["note"]


def test_snapshot_and_router_say_not_connected(monkeypatch):
    from routers import deploy_watch as router
    from services.deploy_watch.snapshot import snapshot_railway, snapshot_vercel

    monkeypatch.setattr("services.deploy_watch.snapshot.user_token", lambda user_id, provider: None)
    assert snapshot_vercel("u")["state"] == "no_token"
    assert snapshot_railway("u")["state"] == "no_token"

    class _Req:
        class state:
            user_id = "u"

    monkeypatch.setattr(router, "snapshot_vercel", lambda uid, project_id=None: {"found": False, "state": "no_token"})
    assert router.watch_vercel(_Req())["state"] == "no_token"

    from services.deploy_status import check_deploy_status
    text = check_deploy_status("u", {"provider": "both"})
    assert "No deploy platform is connected" in text
