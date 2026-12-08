"""process_cli grammar and approval."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db, set_setting  # noqa: E402
from services import process_cli  # noqa: E402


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


async def _drain(gen):
    events = []
    async for event in gen:
        events.append(event)
    return events


def test_parse_and_ask_plan_read_only(db):
    assert "error" not in process_cli.parse_process_body("list")
    read = process_cli.begin_process_call("read 1", "ask", 0, db)
    assert read["run"] is True
    start = process_cli.begin_process_call("start npm run dev", "plan", 0, db)
    assert start["run"] is False
    assert process_cli.ASK_PLAN_MUTATION_NOTE in start["note"]


def test_enabled_default_on(db, monkeypatch):
    import database
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    set_setting("process_agent_tools", "")
    assert process_cli.process_agent_tools_enabled() is True
    set_setting("process_agent_tools", "false")
    assert process_cli.process_agent_tools_enabled() is False


def test_allowlist_skips_start_card(db):
    root = db
    rules = [["npm", "run"]]
    state = process_cli.begin_process_call(
        "start npm run dev",
        "edit",
        0,
        root,
        rules,
    )
    assert state["run"] is True
    assert state["needs_approval"] is False


def test_approve_start(monkeypatch, db):
    monkeypatch.setattr(process_cli, "process_agent_tools_enabled", lambda: True)
    monkeypatch.setattr(
        process_cli.pm,
        "start",
        lambda *a, **k: {"id": "p1", "seq_no": 1, "name": "dev", "command": "npm run dev"},
    )
    monkeypatch.setattr(process_cli.pm, "wait_for_activity", lambda *a, **k: {"urls": [], "reason": "quiet"})
    monkeypatch.setattr(process_cli.pm, "read_output", lambda *a, **k: {"text": "out", "plain": "out"})
    monkeypatch.setattr(process_cli.pm, "get_process_by_seq", lambda *a, **k: None)
    inbox = asyncio.Queue()

    async def go():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            "start npm run dev",
            "edit",
            0,
            inbox,
            user_id="u1",
            session_id="s1",
            root=db,
            timeout=2,
        )))
        await asyncio.sleep(0.05)
        await inbox.put({
            "type": "process_cli_response",
            "action": "approve",
            "command": "npm run dev",
        })
        return await task

    events = asyncio.run(go())
    assert any(e["type"] == "process_done" and e.get("run") for e in events)


def test_reject_and_timeout(db, monkeypatch):
    monkeypatch.setattr(process_cli, "process_agent_tools_enabled", lambda: True)
    inbox = asyncio.Queue()

    async def reject():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            "start npm run dev",
            "edit",
            0,
            inbox,
            session_id="s1",
            root=db,
            timeout=2,
        )))
        await asyncio.sleep(0.05)
        await inbox.put({"type": "process_cli_response", "action": "reject"})
        return await task

    events = asyncio.run(reject())
    assert events[-1]["note"] == process_cli.REJECT_NOTE

    inbox2 = asyncio.Queue()

    async def timeout():
        return await _drain(process_cli.resolve_process_call(
            "start npm run dev",
            "edit",
            0,
            inbox2,
            session_id="s1",
            root=db,
            timeout=0.2,
        ))

    events2 = asyncio.run(timeout())
    assert events2[-1]["note"] == process_cli.TIMEOUT_NOTE