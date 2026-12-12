"""Owner-scoped plan search, detail, export, and re-homing an orphan."""
from __future__ import annotations

import os
import sys
import uuid
from contextlib import contextmanager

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
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "search.db"))
    db.init_db()

    from routers import chat as chat_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        raw = request.headers.get("X-Test-User", "user-a")
        request.state.user_id = "" if raw == "-" else raw
        request.state.username = request.state.user_id
        request.state.is_admin = False
        return await call_next(request)

    app.include_router(chat_router.router, prefix="/api/chat")
    return {"client": TestClient(app), "db": db}


def _session(db, user_id, title) -> str:
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, title, user_id),
        )
        conn.commit()
    return sid


def _plan(db, session_id, user_id, title, markdown, filename="a.py", status="pending", kind="code"):
    plan_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO session_plans (id, session_id, user_id, title, markdown, version, chat_title) "
            "VALUES (?, ?, ?, ?, ?, 1, '')",
            (plan_id, session_id, user_id, title, markdown),
        )
        conn.execute(
            "INSERT INTO session_plan_revisions (id, plan_id, session_id, version, markdown) "
            "VALUES (?, ?, ?, 1, ?)",
            (str(uuid.uuid4()), plan_id, session_id, "rev"),
        )
        conn.execute(
            "INSERT INTO agent_tasks (id, session_id, run_id, seq, title, source, status, filename, kind) "
            "VALUES (?, ?, ?, 0, ?, 'plan', ?, ?, ?)",
            (str(uuid.uuid4()), session_id, run_id, "step", status, filename, kind),
        )
        conn.commit()
    return plan_id


def test_title_from_markdown_fallback_chain():
    from services.plan_artifact import display_title, title_from_markdown

    assert title_from_markdown("# Billing export\n\n## Overview\nStuff.") == "Billing export"
    body = "## Overview\nAdd a retry around the webhook.\n\n## Steps\n1. Do it."
    assert title_from_markdown(body) == "Add a retry around the webhook."
    assert title_from_markdown("## Steps\n1. only steps") == "1. only steps"
    assert display_title({"title": "Plan", "markdown": "# Real name\n"}) == "Real name"
    assert display_title({"title": "Kept", "markdown": "# Other\n"}) == "Kept"


def test_list_sql_has_no_literal_wildcards():
    from services.plan_search import build_list_query

    sql, params = build_list_query("user-a", "100%_done", limit=999, offset=-3)
    assert "%" not in sql
    assert sql.count("?") == len(params)
    assert params[-2] == 50
    assert params[-1] == 0
    assert any("100\\%\\_done" in str(p) for p in params)


def test_search_is_owner_scoped_and_literal(env):
    db, client = env["db"], env["client"]
    mine = _session(db, "user-a", "Mine")
    other = _session(db, "user-a", "Other")
    theirs = _session(db, "user-b", "Theirs")
    exact = _plan(db, mine, "user-a", "100%_done", "keep the percent sign")
    _plan(db, other, "user-a", "100XYdone", "should not match the escaped query")
    secret = _plan(db, theirs, "user-b", "100%_done", "secret plan body")

    r = client.get("/api/chat/plans", params={"q": "100%_done"}, headers={"X-Test-User": "user-a"})
    assert r.status_code == 200
    ids = [row["id"] for row in r.json()]
    assert ids == [exact]
    assert secret not in ids

    denied = client.get(f"/api/chat/plans/{secret}", headers={"X-Test-User": "user-a"})
    assert denied.status_code == 404
    export = client.get(
        "/api/chat/plans/export",
        params={"plan_id": secret},
        headers={"X-Test-User": "user-a"},
    )
    assert export.status_code == 404


def test_search_terms_are_anded_and_title_ranks_first(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Chat")
    body_only = _plan(db, sid, "user-a", "Notes", "the widget is blue in the body only")
    # second session: one plan per session
    sid2 = _session(db, "user-a", "Other")
    titled = _plan(db, sid2, "user-a", "Widget plan", "unrelated body")
    _plan(db, _session(db, "user-a", "Third"), "user-a", "Widget", "no color here")

    both = client.get("/api/chat/plans", params={"q": "widget blue"}, headers={"X-Test-User": "user-a"})
    assert [row["id"] for row in both.json()] == [body_only]

    ranked = client.get("/api/chat/plans", params={"q": "widget"}, headers={"X-Test-User": "user-a"})
    titles = [row["title"] for row in ranked.json()]
    assert titles[0] == "Widget plan" or titles[0].startswith("Widget")
    assert titled in [row["id"] for row in ranked.json()]
    assert titles.index("Notes") > 0


def test_orphan_stays_searchable_with_snapshotted_chat_title(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Billing chat")
    plan_id = _plan(db, sid, None, "Plan", "# Retry webhooks\n\n## Overview\nTry again.")
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, lines, symbol_count) "
            "VALUES (?, ?, 'a.py', 'x', 1, 0)",
            (str(uuid.uuid4()), sid),
        )
        conn.commit()

    gone = client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})
    assert gone.status_code == 200

    listed = client.get("/api/chat/plans", headers={"X-Test-User": "user-a"})
    assert listed.status_code == 200
    row = listed.json()[0]
    assert row["id"] == plan_id
    assert row["orphaned"] is True
    assert row["chat_title"] == "Billing chat"
    assert row["title"] == "Retry webhooks"

    detail = client.get(f"/api/chat/plans/{plan_id}", headers={"X-Test-User": "user-a"})
    assert detail.status_code == 200
    body = detail.json()
    assert body["orphaned"] is True
    assert body["title"] == "Retry webhooks"
    assert body["missing_files"] == []
    assert "Try again." in body["markdown"]


def test_missing_files_are_advisory_on_a_live_chat(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Live")
    plan_id = _plan(
        db, sid, "user-a", "Touch files",
        "# Touch files\n",
        filename="src/missing.py",
    )
    detail = client.get(f"/api/chat/plans/{plan_id}", headers={"X-Test-User": "user-a"})
    assert detail.json()["missing_files"] == ["src/missing.py"]
    assert detail.json()["orphaned"] is False


def test_plans_require_a_user(env):
    client = env["client"]
    assert client.get("/api/chat/plans", headers={"X-Test-User": "-"}).status_code == 401
    assert client.get("/api/chat/plans/" + str(uuid.uuid4()), headers={"X-Test-User": "-"}).status_code == 401


def test_active_plan_includes_plan_id(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Live")
    plan_id = _plan(db, sid, "user-a", "Named", "# Named\n")
    r = client.get("/api/chat/plans/active", params={"session_id": sid}, headers={"X-Test-User": "user-a"})
    assert r.status_code == 200
    assert r.json()["plan_id"] == plan_id


def test_continue_moves_orphan_then_refuses(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Old")
    plan_id = _plan(db, sid, "user-a", "Move me", "# Move me\n")
    client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})

    first = client.post(f"/api/chat/plans/{plan_id}/continue", headers={"X-Test-User": "user-a"})
    assert first.status_code == 200
    new_id = first.json()["session_id"]
    assert new_id != sid
    with db.get_db_ctx() as conn:
        moved = conn.execute(
            "SELECT session_id FROM session_plans WHERE id = ?", (plan_id,)
        ).fetchone()["session_id"]
        rev = conn.execute(
            "SELECT session_id FROM session_plan_revisions WHERE plan_id = ?", (plan_id,)
        ).fetchone()["session_id"]
        task = conn.execute(
            "SELECT session_id FROM agent_tasks WHERE source = 'plan' AND title = 'step'"
        ).fetchone()["session_id"]
        chat = conn.execute(
            "SELECT title, user_id FROM chat_sessions WHERE id = ?", (new_id,)
        ).fetchone()
    assert moved == rev == task == new_id
    assert chat["user_id"] == "user-a"
    assert chat["title"].startswith("Plan: Move me")

    again = client.post(f"/api/chat/plans/{plan_id}/continue", headers={"X-Test-User": "user-a"})
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "chat_exists"

    other = client.post(f"/api/chat/plans/{plan_id}/continue", headers={"X-Test-User": "user-b"})
    assert other.status_code == 404


def test_continue_refuses_while_implementing(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Old")
    plan_id = _plan(db, sid, "user-a", "Busy", "# Busy\n", status="running")
    client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})
    r = client.post(f"/api/chat/plans/{plan_id}/continue", headers={"X-Test-User": "user-a"})
    assert r.status_code == 409


def test_continue_rolls_back_when_a_write_fails(env, monkeypatch):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Old")
    plan_id = _plan(db, sid, "user-a", "Atomic", "# Atomic\n")
    client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})

    from routers import chat as chat_router

    @contextmanager
    def _boom():
        with db.get_db_ctx() as conn:
            class Proxy:
                def execute(self, sql, params=()):
                    if "UPDATE agent_tasks" in sql:
                        raise RuntimeError("boom")
                    return conn.execute(sql, params)
                def commit(self):
                    return conn.commit()
                def rollback(self):
                    return conn.rollback()
            yield Proxy()

    monkeypatch.setattr(chat_router, "get_db_ctx", _boom)
    with pytest.raises(RuntimeError):
        client.post(f"/api/chat/plans/{plan_id}/continue", headers={"X-Test-User": "user-a"})
    with db.get_db_ctx() as conn:
        still = conn.execute(
            "SELECT session_id FROM session_plans WHERE id = ?", (plan_id,)
        ).fetchone()["session_id"]
        chats = conn.execute("SELECT COUNT(*) AS c FROM chat_sessions").fetchone()["c"]
    assert still == sid
    assert chats == 0


def test_implement_orphan_is_chat_deleted(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a", "Old")
    _plan(db, sid, "user-a", "Build", "# Build\n")
    client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"})
    r = client.post(
        "/api/chat/plans/implement",
        json={"session_id": sid},
        headers={"X-Test-User": "user-a"},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "chat_deleted"
