"""run_process start ... until: exit. Default start behavior must not change."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import uuid

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db  # noqa: E402
from services import process_cli  # noqa: E402
from services import process_manager as pm  # noqa: E402


@pytest.fixture
def db(monkeypatch):
    import database as _db
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setattr(_db, "USE_POSTGRES", False)
        monkeypatch.setattr(_db, "DB_DIR", Path(tmp))
        monkeypatch.setattr(_db, "DB_PATH", Path(tmp) / "surgicalai.db")
        pm._path_cache = None
        init_db()
        monkeypatch.setattr(process_cli, "process_agent_tools_enabled", lambda: True)
        yield tmp
        # Waiter threads write the finished row after done is set.
        time.sleep(0.5)


async def _drain(gen):
    return [event async for event in gen]


def _stop_and_settle(sid):
    pm.stop_session(sid)
    time.sleep(0.5)  # the waiter thread writes the row after done is set


def _run(body, root, mode="edit", rules=None, session_id=None, inbox=None):
    sid = session_id or str(uuid.uuid4())

    async def go():
        q = inbox or asyncio.Queue()
        return await _drain(process_cli.resolve_process_call(
            body, mode, 0, q, user_id="u1", session_id=sid, root=root, timeout=5,
        ))

    return asyncio.run(go())


# ── grammar ──────────────────────────────────────────────────────────────

def test_default_start_has_no_until_exit():
    p = process_cli.parse_process_body("start npm run dev\nname: web\nwait: 8")
    assert "until_exit" not in p
    assert p["wait_s"] == 8.0


def test_until_exit_parses_with_default_and_clamped_timeout():
    p = process_cli.parse_process_body("start npm test\nuntil: exit")
    assert p["until_exit"] is True
    assert p["timeout_s"] == process_cli.UNTIL_EXIT_DEFAULT_S
    p = process_cli.parse_process_body("start npm test\nuntil: exit\ntimeout: 9999")
    assert p["timeout_s"] == process_cli.UNTIL_EXIT_MAX_S
    p = process_cli.parse_process_body("start npm test\nuntil: exit\ntimeout: 1")
    assert p["timeout_s"] == 5.0
    assert process_cli.parse_process_body("start npm test\nuntil: exit\nwait: 3")["wait_s"] == 3.0


def test_until_exit_rejects_bad_values():
    assert "error" in process_cli.parse_process_body("start npm test\nuntil: forever")
    assert "error" in process_cli.parse_process_body("start npm test\nuntil: exit\ntimeout: soon")


def test_until_is_ignored_for_other_actions():
    assert process_cli.parse_process_body("read 1\nuntil: exit") == {
        "action": "read", "seq": 1, "since": 0, "wait_s": 0.0,
    }


def test_state_carries_until_exit(db):
    state = process_cli.begin_process_call("start npm test\nuntil: exit\ntimeout: 30", "edit", 0, db)
    assert state["until_exit"] is True
    assert state["timeout_s"] == 30.0
    assert state["needs_approval"] is True
    plain = process_cli.begin_process_call("start npm test", "edit", 0, db)
    assert plain["until_exit"] is False


def test_ask_and_plan_still_refuse_start_with_until(db):
    for mode in ("ask", "plan"):
        state = process_cli.begin_process_call("start npm test\nuntil: exit", mode, 0, db)
        assert state["run"] is False
        assert process_cli.ASK_PLAN_MUTATION_NOTE in state["note"]


def test_allowlist_still_skips_the_card(db):
    state = process_cli.begin_process_call(
        "start npm test\nuntil: exit", "edit", 0, db, [["npm", "test"]],
    )
    assert state["run"] is True and state["needs_approval"] is False


def test_edited_start_keeps_until_exit(db):
    state = process_cli.begin_process_call("start npm test\nuntil: exit\ntimeout: 30", "edit", 0, db)
    body = process_cli._rebuild_start_body(state, "npm run test")
    parsed = process_cli.parse_process_body(body)
    assert parsed["until_exit"] is True and parsed["timeout_s"] == 30.0
    plain = process_cli.begin_process_call("start npm test", "edit", 0, db)
    assert "until" not in process_cli._rebuild_start_body(plain, "npm test")


# ── real processes ───────────────────────────────────────────────────────

def _py(code):
    return f"start {sys.executable} -c \"{code}\"\nuntil: exit\ntimeout: 20"


def test_failing_command_reports_exit_code_and_failures(db):
    code = "print('FAILED tests/test_x.py::test_y - boom'); import sys; sys.exit(3)"
    events = _run(_py(code), db, rules=[[sys.executable]])
    assert events[0]["type"] == "process_approval_needed"
    # Approve the card.
    sid = str(uuid.uuid4())
    inbox = asyncio.Queue()

    async def go():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            _py(code), "edit", 0, inbox, user_id="u1", session_id=sid, root=db, timeout=10,
        )))
        await asyncio.sleep(0.2)
        await inbox.put({"type": "process_cli_response", "action": "approve"})
        return await task

    events = asyncio.run(go())
    done = events[-1]
    assert done["type"] == "process_done" and done["run"] and done["counted"]
    assert "FAILED with exit code 3" in done["note"]
    assert "FAILED tests/test_x.py::test_y - boom" in done["note"]
    assert done["waited_s"] > 0
    updates = [e for e in events if e["type"] == "process_update"]
    assert updates[-1]["status"] == "exited" and updates[-1]["exit_code"] == 3


def test_passing_command_reports_exit_zero(db):
    sid = str(uuid.uuid4())
    inbox = asyncio.Queue()

    async def go():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            _py("print('all good')"), "edit", 0, inbox, user_id="u1", session_id=sid, root=db, timeout=10,
        )))
        await asyncio.sleep(0.2)
        await inbox.put({"type": "process_cli_response", "action": "approve"})
        return await task

    events = asyncio.run(go())
    done = events[-1]
    assert "finished with exit code 0" in done["note"]
    assert "all good" in done["note"]
    assert [e for e in events if e["type"] == "process_update"][-1]["exit_code"] == 0


def test_timeout_leaves_the_process_running_and_listed(db, monkeypatch):
    monkeypatch.setattr(process_cli, "_UNTIL_EXIT_SLICE_S", 0.2)
    sid = str(uuid.uuid4())
    inbox = asyncio.Queue()
    body = f"start {sys.executable} -c \"import time; print('tick'); time.sleep(30)\"\nuntil: exit\ntimeout: 5"

    async def go():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            body, "edit", 0, inbox, user_id="u1", session_id=sid, root=db, timeout=10,
        )))
        await asyncio.sleep(0.2)
        await inbox.put({"type": "process_cli_response", "action": "approve"})
        return await task

    try:
        events = asyncio.run(go())
        done = events[-1]
        assert "still running after 5.0s" in done["note"]
        assert "tick" in done["note"]
        assert any(e.get("status") == "running" for e in events if e["type"] == "process_update")
        rows = pm.list_processes(sid)
        assert rows and rows[0]["status"] == "running"
    finally:
        _stop_and_settle(sid)


def test_default_start_path_is_unchanged(db, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        pm, "start",
        lambda *a, **k: {"id": "p1", "seq_no": 1, "name": "dev", "command": "npm run dev"},
    )

    def _activity(*a, **k):
        seen["activity"] = True
        return {"urls": [], "reason": "quiet"}

    monkeypatch.setattr(pm, "wait_for_activity", _activity)
    monkeypatch.setattr(pm, "read_output", lambda *a, **k: {"text": "out", "plain": "out"})
    monkeypatch.setattr(pm, "wait_for_exit", lambda *a, **k: pytest.fail("must not wait for exit"))
    sid = str(uuid.uuid4())
    inbox = asyncio.Queue()

    async def go():
        task = asyncio.create_task(_drain(process_cli.resolve_process_call(
            "start npm run dev", "edit", 0, inbox, user_id="u1", session_id=sid, root=db, timeout=10,
        )))
        await asyncio.sleep(0.2)
        await inbox.put({"type": "process_cli_response", "action": "approve"})
        return await task

    events = asyncio.run(go())
    done = events[-1]
    assert seen.get("activity") is True
    assert done["note"].startswith("Started process #1")


# ── manager helpers ──────────────────────────────────────────────────────

def test_wait_for_exit_and_tail(db):
    sid = str(uuid.uuid4())
    row = pm.start(sid, "u1", [sys.executable, "-c", "print('x' * 20000); print('LAST-LINE')"], db, root=db)
    res = pm.wait_for_exit(row["id"], 10)
    assert res == {"exited": True, "exit_code": 0}
    tail = pm.tail_output(row["id"], 2000)
    assert "LAST-LINE" in tail["plain"]
    assert tail["truncated"] is True


def test_wait_for_exit_times_out_without_killing(db):
    sid = str(uuid.uuid4())
    row = pm.start(sid, "u1", [sys.executable, "-c", "import time; time.sleep(30)"], db, root=db)
    try:
        res = pm.wait_for_exit(row["id"], 0.3)
        assert res == {"exited": False, "exit_code": None}
        assert pm.get_process(row["id"])["status"] == "running"
    finally:
        _stop_and_settle(sid)


def test_tail_of_unknown_process_is_empty(db):
    assert pm.tail_output("nope") == {"plain": "", "truncated": False}
    assert pm.wait_for_exit("nope", 0.1)["exited"] is False
