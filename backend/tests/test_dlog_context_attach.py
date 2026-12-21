"""L1 + L2: events inherit the request context, and noisy events stay out of exports.

Measured on real data: 424 of 1,547 _dlog calls pass no session_id, and none of
the 323 such event names appeared in a per-session export. debug_events.emit now
falls back to services.usage_context. The ten measured noisy names are hidden from
both endpoints unless include_debug is set.
"""
import asyncio
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP_HOME = tempfile.mkdtemp(prefix="sai_test_ctx_")
os.environ["HOME"] = _TMP_HOME
os.environ.pop("DATABASE_URL", None)

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import database  # noqa: E402
importlib.reload(database)
database.init_db()

import debug_events  # noqa: E402
from services import log_policy  # noqa: E402
from services.usage_context import usage_scope, usage_probe  # noqa: E402


def _rows(event):
    debug_events.flush()
    with database.get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT session_id, user_id, data FROM debug_events WHERE event = ?", (event,)
        ).fetchall()
    return [(r["session_id"], r["user_id"], json.loads(r["data"])) for r in rows]


def _name(prefix):
    return prefix + "_" + os.urandom(3).hex()


# ───────────────────────────── L1 ─────────────────────────────

def test_context_fills_missing_ids_and_adds_turn_id():
    ev = _name("ctx_fill")
    with usage_scope("s1", "u1", turn_id="t-1"):
        debug_events.emit(ev, x=1)
    (sid, uid, data), = _rows(ev)
    assert (sid, uid) == ("s1", "u1")
    assert data["session_id"] == "s1" and data["turn_id"] == "t-1"


def test_explicit_ids_win_and_empty_never_blanks_context():
    ev = _name("ctx_explicit")
    with usage_scope("s1", "u1"):
        debug_events.emit(ev, session_id="other", user_id="uX")
        debug_events.emit(ev, session_id="", user_id=None)
    rows = _rows(ev)
    assert ("other", "uX") in [(r[0], r[1]) for r in rows]
    assert ("s1", "u1") in [(r[0], r[1]) for r in rows]


def test_outside_a_scope_and_in_a_probe_nothing_is_attached():
    ev = _name("ctx_none")
    debug_events.emit(ev)
    with usage_probe():
        debug_events.emit(ev)
    assert [(r[0], r[1]) for r in _rows(ev)] == [("", ""), ("", "")]


def test_threads_and_tasks_inherit_the_context():
    ev = _name("ctx_async")

    async def run():
        with usage_scope("s-async", "u-async"):
            await asyncio.to_thread(debug_events.emit, ev, where="thread")
            await asyncio.create_task(asyncio.sleep(0))
            task = asyncio.create_task(_emit_later(ev))
            await task

    async def _emit_later(name):
        debug_events.emit(name, where="task")

    asyncio.run(run())
    rows = _rows(ev)
    assert {r[2]["where"] for r in rows} == {"thread", "task"}
    assert {r[0] for r in rows} == {"s-async"}


# ───────────────────────────── L2 ─────────────────────────────

def test_noise_policy_pins_the_ten_measured_names():
    assert set(log_policy.NOISY_EXACT) == {
        "db_open", "db_close", "db_close_after_exception", "repo_tool_read_lints", "max_output_lookup",
    }
    assert set(log_policy.NOISY_PREFIXES) == {"chat_create_", "gpt_billing_guard_", "gpt_hardening_"}
    for name in ("chat_create_reasoning_model", "gpt_billing_guard_success", "gpt_hardening_effort", "db_open"):
        assert log_policy.is_noisy(name)
    for name in ("safe_claude_call_ok", "chat_creative", "apply_all_change_failed"):
        assert not log_policy.is_noisy(name)


@pytest.fixture()
def admin_client():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from routers import debug as debug_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = "admin"
        request.state.is_admin = True
        return await call_next(request)

    app.include_router(debug_router.router)
    return TestClient(app)


def test_exports_hide_noise_by_default_and_include_it_on_request(admin_client):
    sid = "sess-" + os.urandom(3).hex()
    for name in ("repo_tool_read_lints", "chat_create_reasoning_model", "safe_claude_call_ok"):
        debug_events.emit(name, session_id=sid)
    debug_events.flush()

    r = admin_client.get("/api/debug/pipeline-log", params={"session_id": sid})
    names = {e["event"] for e in r.json()["events"]}
    assert names == {"safe_claude_call_ok"}
    assert "writer" in r.json()

    r = admin_client.get("/api/debug/pipeline-log", params={"session_id": sid, "include_debug": "true"})
    assert {e["event"] for e in r.json()["events"]} == {"repo_tool_read_lints", "chat_create_reasoning_model", "safe_claude_call_ok"}

    d = admin_client.get("/api/debug/pipeline-log/download", params={"session_id": sid})
    lines = [json.loads(l) for l in d.text.splitlines() if l.strip()]
    meta, events = lines[0], lines[1:]
    assert meta["event"] == "export_meta"
    assert meta["event_count"] == 1 and meta["debug_excluded"] == 2
    assert meta["filters"]["session_id"] == sid
    assert [e["event"] for e in events] == ["safe_claude_call_ok"]

    d = admin_client.get("/api/debug/pipeline-log/download", params={"session_id": sid, "include_debug": "1"})
    meta = json.loads(d.text.splitlines()[0])
    assert meta["event_count"] == 3 and meta["debug_excluded"] == 0


def test_context_attached_event_is_returned_for_its_session(admin_client):
    sid = "sess-" + os.urandom(3).hex()
    with usage_scope(sid, "u9"):
        debug_events.emit("safe_claude_call_ok", model="m", stop_reason="end_turn")
    debug_events.flush()
    events = admin_client.get("/api/debug/pipeline-log", params={"session_id": sid}).json()["events"]
    assert [e["event"] for e in events] == ["safe_claude_call_ok"]
    assert events[0]["stop_reason"] == "end_turn"
