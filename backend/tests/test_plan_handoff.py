"""Edit-mode plan hand-off helpers and smart_stream wiring."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def handoff_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "handoff.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.commit()
    return {"sid": sid}


def _steps(n=7):
    return [
        {"filename": "a.py", "symbol": f"s{i}", "description": f"d{i}"}
        for i in range(n)
    ]


def test_handoff_threshold_default_and_off(monkeypatch):
    from services import plan_artifact as pa

    monkeypatch.setattr("database.get_setting", lambda k, d=None: "")
    monkeypatch.delenv("BUILD_HANDOFF_STEPS", raising=False)
    assert pa.handoff_threshold() == pa.HANDOFF_DEFAULT_STEPS

    monkeypatch.setenv("BUILD_HANDOFF_STEPS", "0")
    assert pa.handoff_threshold() == 0

    monkeypatch.setenv("BUILD_HANDOFF_STEPS", "9")
    assert pa.handoff_threshold() == 9


def test_persist_handoff_run_creates_and_guards(handoff_db, monkeypatch):
    from services.plan_artifact import persist_handoff_run, plan_run_phase
    from services.task_planner import create_tasks, list_tasks, update_task

    sid = handoff_db["sid"]
    rid = persist_handoff_run(sid, _steps(3))
    assert rid
    rows = [t for t in list_tasks(sid, rid) if (t.get("source") or "") == "plan"]
    assert len(rows) == 3
    assert plan_run_phase(rows) == "ready"

    # Live ready plan must not be replaced.
    assert persist_handoff_run(sid, _steps(2)) is None

    for t in rows:
        update_task(t["id"], status="done", verdict="covered")
    # Complete → new hand-off allowed.
    rid2 = persist_handoff_run(sid, _steps(2))
    assert rid2 and rid2 != rid


def test_persist_handoff_skips_blocked_and_implementing(handoff_db):
    from services.plan_artifact import persist_handoff_run
    from services.task_planner import create_tasks, update_task, list_tasks

    sid = handoff_db["sid"]
    rid = str(uuid.uuid4())
    create_tasks(sid, rid, [
        {"title": "t", "detail": "d", "filename": "a.py", "symbol": "A", "source": "plan"},
    ])
    rows = list_tasks(sid, rid)
    update_task(rows[0]["id"], status="blocked", verdict="plan_coverage")
    assert persist_handoff_run(sid, _steps(2)) is None

    update_task(rows[0]["id"], status="running")
    assert persist_handoff_run(sid, _steps(2)) is None


def test_smart_stream_handoff_swallows_and_tails(handoff_db, monkeypatch):
    from routers import chat as chat_router
    from services.plan_artifact import persist_handoff_run

    sid = handoff_db["sid"]
    rid = persist_handoff_run(sid, _steps(7))
    assert rid
    calls = {}

    async def _fake_pipeline(**kwargs):
        calls["kwargs"] = kwargs
        yield 'data: {"type": "token", "content": "Planning…"}\n\n'
        yield f'data: {json.dumps({"type": "plan_handoff", "run_id": rid, "steps": 7})}\n\n'
        yield 'data: {"type": "done", "content": "", "model": "claude-sonnet-5"}\n\n'

    async def _fake_start(session_id, run_id, user_id, *, user_request=""):
        calls["start"] = {
            "session_id": session_id, "run_id": run_id,
            "user_id": user_id, "user_request": user_request,
        }
        return {"ok": True, "mode": "supervisor", "steps": 7}

    async def _fake_tail(run_id, after=0):
        yield 'data: {"type": "plan_updated", "run_id": "%s", "phase": "implementing", "tasks": []}\n\n' % run_id
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda uid, provider: "k")
    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake_pipeline)
    monkeypatch.setattr("services.build_supervisor.start_build", _fake_start)
    monkeypatch.setattr("services.build_supervisor.tail", _fake_tail)
    monkeypatch.setattr("database.get_setting", lambda k, d=None: d if d is not None else "")

    class _Req:
        def __init__(self):
            self.state = type("S", (), {"user_id": "user-a"})()

    async def _drain(resp):
        parts = []
        async for p in resp.body_iterator:
            parts.append(p.decode() if isinstance(p, (bytes, bytearray)) else p)
        return "".join(parts)

    resp = asyncio.run(chat_router.smart_stream(
        {"session_id": sid, "message": "refactor everything", "mode": "edit"},
        _Req(),
    ))
    body = asyncio.run(_drain(resp))
    assert calls["kwargs"].get("allow_build_handoff") is True
    assert '"type": "plan_handoff"' not in body
    assert '"type": "plan_updated"' in body
    assert body.count('"type": "done"') == 1
    assert "Planning…" in body or "Planning" in body
    assert calls["start"]["run_id"] == rid


def test_ask_mode_no_allow_build_handoff(handoff_db, monkeypatch):
    from routers import chat as chat_router

    sid = handoff_db["sid"]
    calls = {}

    async def _fake_pipeline(**kwargs):
        calls["kwargs"] = kwargs
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda uid, provider: "k")
    # Ask mode uses chat stream, not natural — force natural by mode edit... use mode ask
    # and patch whichever pipeline is chosen.
    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake_pipeline)
    monkeypatch.setattr("services.pipeline.run_chat_stream", _fake_pipeline)
    monkeypatch.setattr("database.get_setting", lambda k, d=None: d if d is not None else "")

    class _Req:
        def __init__(self):
            self.state = type("S", (), {"user_id": "user-a"})()

    async def _drain(resp):
        parts = []
        async for p in resp.body_iterator:
            parts.append(p.decode() if isinstance(p, (bytes, bytearray)) else p)
        return "".join(parts)

    resp = asyncio.run(chat_router.smart_stream(
        {"session_id": sid, "message": "what is this?", "mode": "ask"},
        _Req(),
    ))
    asyncio.run(_drain(resp))
    # Ask uses run_chat_stream which may not receive allow_build_handoff.
    # If natural is used, flag must be False.
    if "allow_build_handoff" in calls.get("kwargs", {}):
        assert calls["kwargs"]["allow_build_handoff"] is False


def test_handoff_block_source_order():
    from tests.pipeline_source import pipeline_source
    src = pipeline_source()
    # Slice from plan_exec_phase_start to _plan_step_event
    i0 = src.index('_dlog("plan_exec_phase_start"')
    i1 = src.index("def _plan_step_event(", i0)
    block = src[i0:i1]
    assert "allow_build_handoff" in block
    assert "not _plan_build" in block
    assert "not _resume_seeded" in block
    assert "not edit_blocks_raw" in block
    assert "not new_file_blocks_raw" in block
    assert "plan_handoff" in block
