"""screenshot_app: always asks, hosted-safe, returns JPEG on approve."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db  # noqa: E402
from services import grok_agent_tools as gat  # noqa: E402
from services.app_capture.constants import RESPONSE_TYPE, TOOL_NAME  # noqa: E402
from services.app_capture.gate import screenshot_app_available  # noqa: E402
from services.app_capture.runner import run_app_capture_call  # noqa: E402
from services.app_capture.spec import function_schema, screenshot_app_text  # noqa: E402
from services.pipeline.file_requests import CONTEXT_TAG_KINDS  # noqa: E402
from services.steering import route_ws_message  # noqa: E402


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


def test_tool_registered():
    assert "app_capture" in CONTEXT_TAG_KINDS
    assert gat.TOOL_SCREENSHOT_APP in gat.CONTEXT_TOOLS
    assert gat.TOOL_PROGRESS_LABELS[gat.TOOL_SCREENSHOT_APP]
    assert TOOL_NAME == "screenshot_app"


def test_available_on_hosted_without_browser(monkeypatch, db):
    import database as _db
    monkeypatch.setattr(_db, "USE_POSTGRES", True)
    assert screenshot_app_available("u", "claude-sonnet-4") is True
    assert screenshot_app_available("u", "ollama:llama3") is False


def test_schema_name_and_summary():
    schema = function_schema("edit")
    assert schema["function"]["name"] == "screenshot_app"
    desc = schema["function"]["description"]
    assert desc.startswith("screenshot_app:")
    assert "permission every time" in desc or "approve every call" in desc
    assert "<" not in desc
    short = screenshot_app_text("function")
    assert "SurgicalAI" in short
    assert "use_browser" in short


def test_offered_when_enabled():
    for mode in ("edit", "agent", "ask", "plan"):
        tools = gat.build_grok_agent_tools(mode, screenshot_app_enabled=True)
        names = [t["function"]["name"] for t in tools]
        assert "screenshot_app" in names
        assert "screenshot_app" in gat.build_grok_system_suffix(
            mode, screenshot_app_enabled=True)
        assert "screenshot_app" in gat.build_grok_agent_instruction(
            mode, screenshot_app_enabled=True)


def test_not_offered_by_default():
    names = [t["function"]["name"] for t in gat.build_grok_agent_tools("edit")]
    assert "screenshot_app" not in names


def test_context_body():
    kind, body = gat._context_body(gat.TOOL_SCREENSHOT_APP, {})
    assert kind == "app_capture"
    assert json.loads(body) == {}


def _done(events):
    return next(e for e in events if e.get("type") == "app_capture_done")


def _ask_flow(reply, *, timeout=2.0):
    async def run():
        inbox = asyncio.Queue()

        async def feed():
            await asyncio.sleep(0.01)
            await inbox.put(reply)

        asyncio.create_task(feed())
        out = []
        async for ev in run_app_capture_call(
            {}, "edit", 0, inbox, user_id="u", session_id="s1",
            model="claude-sonnet-4", timeout=timeout,
        ):
            out.append(ev)
        return out

    return asyncio.run(run())


def test_always_asks_then_returns_image():
    events = _ask_flow({
        "type": RESPONSE_TYPE,
        "action": "approve",
        "image_jpeg_b64": "abc123",
    })
    assert events[0]["type"] == "app_capture_approval_needed"
    assert events[0]["summary"]
    done = _done(events)
    assert done["run"] is True
    assert done["image_jpeg_b64"] == "abc123"


def test_reject():
    done = _done(_ask_flow({"type": RESPONSE_TYPE, "action": "reject"}))
    assert done["run"] is False
    assert "rejected" in done["note"].lower()
    assert not done.get("image_jpeg_b64")


def test_approve_without_image():
    done = _done(_ask_flow({"type": RESPONSE_TYPE, "action": "approve"}))
    assert done["run"] is False
    assert "no screenshot" in done["note"].lower()


def test_timeout():
    async def run():
        out = []
        async for ev in run_app_capture_call(
            {}, "ask", 0, asyncio.Queue(), user_id="u", session_id="s1",
            model="gpt-4o", timeout=0.05,
        ):
            out.append(ev)
        return out

    done = _done(asyncio.run(run()))
    assert done["run"] is False
    assert "did not answer" in done["note"].lower()


def test_no_inbox():
    async def run():
        out = []
        async for ev in run_app_capture_call(
            {}, "edit", 0, None, user_id="u", session_id="s1", model="gpt-4o",
        ):
            out.append(ev)
        return out

    done = _done(asyncio.run(run()))
    assert done["run"] is False
    assert "not available" in done["note"].lower()


def test_steering_routes_response():
    assert route_ws_message({"type": RESPONSE_TYPE, "action": "approve"}) == "client"
