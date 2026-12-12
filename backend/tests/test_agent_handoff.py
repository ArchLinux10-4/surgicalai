"""Agent-task hand-off finalizer and execute_task wiring."""
from __future__ import annotations

import asyncio
import inspect
import os
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture()
def agent_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "agent_handoff.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "u"),
        )
        conn.commit()
    return {"sid": sid}


def _seed(sid, agent_run_id, build_run_id, plan_statuses, agent_extra=0):
    from services.task_planner import create_tasks, update_task, list_tasks
    agent_tasks = create_tasks(sid, agent_run_id, [
        {"title": "agent-main", "detail": "do it", "kind": "code", "source": "agent"},
        *[
            {"title": f"extra-{i}", "detail": "later", "kind": "code", "source": "agent"}
            for i in range(agent_extra)
        ],
    ])
    plan = create_tasks(sid, build_run_id, [
        {
            "title": f"p{i}", "detail": "d", "filename": f"f{i}.py",
            "symbol": f"S{i}", "source": "plan", "kind": "code",
        }
        for i in range(len(plan_statuses))
    ])
    for t, st in zip(plan, plan_statuses):
        if st == "done":
            update_task(t["id"], status="done", verdict="covered")
        elif st == "blocked":
            update_task(t["id"], status="blocked", verdict="plan_coverage")
        elif st == "pending":
            pass
    update_task(agent_tasks[0]["id"], status="running")
    return agent_tasks[0]["id"], [t["id"] for t in agent_tasks[1:]]


def test_finalize_complete(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.task_planner import list_tasks

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = str(uuid.uuid4())
    task_id, _ = _seed(sid, agent_run, build_run, ["done", "done", "done"])

    flips = {"n": 0}

    def _active(_rid):
        flips["n"] += 1
        return flips["n"] < 3

    monkeypatch.setattr(ah, "POLL_S", 0.01)
    monkeypatch.setattr(ah.bs, "is_active", _active)

    status = asyncio.run(ah._finalize(sid, agent_run, task_id, build_run))
    assert status == "done"
    row = next(t for t in list_tasks(sid, agent_run) if t["id"] == task_id)
    assert row["status"] == "done"
    assert row["verdict"] == "build_complete"
    assert row["qa_score"] is None
    assert "f0.py" in (row.get("result_summary") or "")


def test_finalize_incomplete_halts_siblings(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.task_planner import list_tasks

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = str(uuid.uuid4())
    task_id, extras = _seed(
        sid, agent_run, build_run, ["done", "blocked"], agent_extra=1,
    )

    monkeypatch.setattr(ah, "POLL_S", 0.01)
    monkeypatch.setattr(ah.bs, "is_active", lambda _r: False)

    status = asyncio.run(ah._finalize(sid, agent_run, task_id, build_run))
    assert status == "blocked"
    row = next(t for t in list_tasks(sid, agent_run) if t["id"] == task_id)
    assert row["status"] == "blocked"
    assert row["verdict"] == "build_incomplete"
    extra = next(t for t in list_tasks(sid, agent_run) if t["id"] == extras[0])
    assert extra["status"] == "cancelled"


def test_finalize_ready_phase_blocks(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.task_planner import list_tasks

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = str(uuid.uuid4())
    task_id, _ = _seed(sid, agent_run, build_run, ["done", "pending", "pending"])

    monkeypatch.setattr(ah, "POLL_S", 0.01)
    monkeypatch.setattr(ah.bs, "is_active", lambda _r: False)

    status = asyncio.run(ah._finalize(sid, agent_run, task_id, build_run))
    assert status == "blocked"
    row = next(t for t in list_tasks(sid, agent_run) if t["id"] == task_id)
    assert row["verdict"] == "build_incomplete"


def test_finalize_cancel_requests_stop(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.task_planner import list_tasks, request_cancel_all

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = str(uuid.uuid4())
    task_id, _ = _seed(sid, agent_run, build_run, ["pending", "pending"])
    request_cancel_all(sid, agent_run)

    stops = []
    flips = {"n": 0}

    def _active(_rid):
        flips["n"] += 1
        return flips["n"] < 2

    monkeypatch.setattr(ah, "POLL_S", 0.01)
    monkeypatch.setattr(ah.bs, "is_active", _active)
    monkeypatch.setattr(ah.bs, "request_stop", lambda rid: stops.append(rid) or True)

    status = asyncio.run(ah._finalize(sid, agent_run, task_id, build_run))
    assert status == "cancelled"
    assert build_run in stops
    row = next(t for t in list_tasks(sid, agent_run) if t["id"] == task_id)
    assert row["status"] == "cancelled"


def test_start_agent_handoff_supersedes_on_fail(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.plan_artifact import persist_handoff_run
    from services.task_planner import create_tasks, list_tasks, update_task

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = persist_handoff_run(sid, [
        {"filename": "a.py", "symbol": "A", "description": "x"},
    ])
    assert build_run
    agent_tasks = create_tasks(sid, agent_run, [
        {"title": "main", "detail": "d", "kind": "code", "source": "agent"},
    ])
    task_id = agent_tasks[0]["id"]
    update_task(task_id, status="running")

    async def _fail_start(*a, **k):
        return {"ok": False, "mode": "no_steps"}

    monkeypatch.setattr(ah.bs, "start_build", _fail_start)
    result = asyncio.run(ah.start_agent_handoff(
        session_id=sid, agent_run_id=agent_run, task_id=task_id,
        build_run_id=build_run, user_id="u", task_request="do it",
    ))
    assert result is None
    rows = [t for t in list_tasks(sid, build_run) if (t.get("source") or "") == "plan"]
    assert rows
    assert all(t.get("status") == "cancelled" for t in rows)
    assert all((t.get("result_summary") or "") == "superseded" for t in rows)


def test_finalizer_survives_cancelled_creator(agent_db, monkeypatch):
    from services import agent_handoff as ah
    from services.task_planner import list_tasks

    sid = agent_db["sid"]
    agent_run = str(uuid.uuid4())
    build_run = str(uuid.uuid4())
    task_id, _ = _seed(sid, agent_run, build_run, ["done", "done"])

    flips = {"n": 0}

    def _active(_rid):
        flips["n"] += 1
        return flips["n"] < 5

    monkeypatch.setattr(ah, "POLL_S", 0.02)
    monkeypatch.setattr(ah.bs, "is_active", _active)

    async def _outer():
        fin = asyncio.create_task(ah._finalize(sid, agent_run, task_id, build_run))
        # Simulate stream disconnect: cancel the waiter, not the finalizer.
        waiter = asyncio.create_task(asyncio.sleep(60))
        await asyncio.sleep(0.01)
        waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
        return await asyncio.wait_for(fin, timeout=2)

    status = asyncio.run(_outer())
    assert status == "done"
    row = next(t for t in list_tasks(sid, agent_run) if t["id"] == task_id)
    assert row["status"] == "done"


def test_execute_task_source_wires_handoff():
    from routers import chat as chat_mod
    src = inspect.getsource(chat_mod.execute_task)
    assert "allow_build_handoff=" in src
    assert "plan_handoff" in src
    assert 'natural_text = "".join(collected).strip()' in src
    assert "start_agent_handoff" in src
    assert src.index('natural_text = "".join(collected).strip()') < src.index("start_agent_handoff")
    assert src.index("start_agent_handoff") < src.index("parsed = None")
    assert '_guard_state.get("handoff")' in src or "_guard_state.get('handoff')" in src


def test_client_forwards_build_message():
    client_path = os.path.join(
        os.path.dirname(_BACKEND), "frontend", "src", "api", "client.ts"
    )
    attach_path = os.path.join(
        os.path.dirname(_BACKEND), "frontend", "src", "lib", "planBuildAttach.ts"
    )
    with open(client_path, encoding="utf-8") as f:
        client = f.read()
    idx = client.index("executeTask:")
    block = client[idx: idx + 4500]
    assert "build_message" in block
    assert "sai-build-message" in block
    with open(attach_path, encoding="utf-8") as f:
        attach = f.read()
    assert "sai-build-message" in attach
    assert "handleBuildEvent" in attach


def test_run_summary_note_build_reason(agent_db):
    from routers.chat import _run_summary_note
    from services.task_planner import create_tasks, update_task

    sid = agent_db["sid"]
    run_id = str(uuid.uuid4())
    tasks = create_tasks(sid, run_id, [
        {"title": "main", "detail": "d", "kind": "code", "source": "agent"},
    ])
    update_task(tasks[0]["id"], status="blocked", verdict="build_incomplete")
    note = _run_summary_note(sid, run_id, status="blocked", blocked_title="main", reason="build")
    assert "plan build" in note.lower()
    assert "QA" not in note
