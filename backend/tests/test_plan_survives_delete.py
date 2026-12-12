"""Deleting a chat keeps its plan, revisions, and plan tasks.

The chat row, messages, files, and non-plan agent tasks still go.
Owner and chat title are copied onto the plan before the chat row is deleted.
"""
from __future__ import annotations

import os
import sys
import uuid

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "plans.db"))
    db.init_db()

    from routers import chat as chat_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = request.headers.get("X-Test-User", "user-a")
        request.state.username = request.state.user_id
        request.state.is_admin = False
        return await call_next(request)

    app.include_router(chat_router.router, prefix="/api/chat")
    return {"client": TestClient(app), "db": db}


def _session(db, user_id: str, title: str) -> str:
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, title, user_id),
        )
        conn.commit()
    return sid


def _seed_plan(db, session_id: str, user_id, title: str = "Plan"):
    plan_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO session_plans (id, session_id, user_id, title, markdown, version) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (plan_id, session_id, user_id, title, "# Keep me\n\nbody"),
        )
        conn.execute(
            "INSERT INTO session_plan_revisions "
            "(id, plan_id, session_id, version, markdown) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), plan_id, session_id, 1, "old"),
        )
        conn.execute(
            "INSERT INTO agent_tasks "
            "(id, session_id, run_id, seq, title, source, status, filename) "
            "VALUES (?, ?, ?, 0, ?, 'plan', 'pending', 'a.py')",
            (str(uuid.uuid4()), session_id, run_id, "plan step"),
        )
        conn.execute(
            "INSERT INTO agent_tasks "
            "(id, session_id, run_id, seq, title, source, status) "
            "VALUES (?, ?, ?, 1, ?, 'agent', 'pending')",
            (str(uuid.uuid4()), session_id, str(uuid.uuid4()), "agent step"),
        )
        conn.execute(
            "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
            (str(uuid.uuid4()), session_id, "user", "hi"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, lines, symbol_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), session_id, "a.py", "x=1", 1, 0),
        )
        conn.commit()
    return plan_id, run_id


def _counts(db, session_id: str) -> dict:
    with db.get_db_ctx() as conn:
        def n(sql):
            return conn.execute(sql, (session_id,)).fetchone()["c"]
        plan = conn.execute(
            "SELECT user_id, chat_title, title FROM session_plans WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return {
            "plans": n("SELECT COUNT(*) AS c FROM session_plans WHERE session_id = ?"),
            "revisions": n("SELECT COUNT(*) AS c FROM session_plan_revisions WHERE session_id = ?"),
            "plan_tasks": n(
                "SELECT COUNT(*) AS c FROM agent_tasks WHERE session_id = ? AND source = 'plan'"
            ),
            "agent_tasks": n(
                "SELECT COUNT(*) AS c FROM agent_tasks WHERE session_id = ? AND source = 'agent'"
            ),
            "messages": n("SELECT COUNT(*) AS c FROM chat_messages WHERE session_id = ?"),
            "files": n("SELECT COUNT(*) AS c FROM session_files WHERE session_id = ?"),
            "sessions": n("SELECT COUNT(*) AS c FROM chat_sessions WHERE id = ?"),
            "plan": dict(plan) if plan else None,
        }


def test_single_delete_keeps_plan_and_backfills_owner(env, monkeypatch):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Billing chat")
    plan_id, run_id = _seed_plan(db, sid, None)
    stopped = []
    import services.build_supervisor as bs
    monkeypatch.setattr(bs, "is_active", lambda rid: rid == run_id)
    monkeypatch.setattr(bs, "request_stop", lambda rid: stopped.append(rid) or True)

    r = client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})
    assert r.status_code == 200
    got = _counts(db, sid)
    assert got["plans"] == 1
    assert got["revisions"] == 1
    assert got["plan_tasks"] == 1
    assert got["agent_tasks"] == 0
    assert got["messages"] == 0
    assert got["files"] == 0
    assert got["sessions"] == 0
    assert got["plan"]["user_id"] == "user-a"
    assert got["plan"]["chat_title"] == "Billing chat"
    assert stopped == [run_id]
    assert plan_id


def test_bulk_delete_keeps_each_owned_plan(env):
    db, client = env["db"], env["client"]
    a = _session(db, "user-a", "A")
    b = _session(db, "user-a", "B")
    _seed_plan(db, a, "user-a", "Alpha")
    _seed_plan(db, b, "user-a", "Beta")

    r = client.post(
        "/api/chat/sessions/bulk-delete",
        json={"ids": [a, b]},
        headers={"X-Test-User": "user-a"},
    )
    assert r.status_code == 200
    assert set(r.json()["deleted"]) == {a, b}
    for sid, title in ((a, "A"), (b, "B")):
        got = _counts(db, sid)
        assert got["plans"] == 1
        assert got["plan_tasks"] == 1
        assert got["agent_tasks"] == 0
        assert got["sessions"] == 0
        assert got["plan"]["chat_title"] == title
        assert got["plan"]["user_id"] == "user-a"


def test_delete_does_not_overwrite_an_existing_plan_owner(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Mine")
    _seed_plan(db, sid, "user-a", "Named")
    r = client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})
    assert r.status_code == 200
    assert _counts(db, sid)["plan"]["user_id"] == "user-a"
