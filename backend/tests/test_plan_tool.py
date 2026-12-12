"""request_plans stays scoped to the caller and does not invent a plan."""
from __future__ import annotations

import inspect
import os
import sys
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


def test_plans_text_function_form_has_no_tag():
    from services.agent_tool_spec import plans_text
    fn = plans_text("function")
    tag = plans_text("tag")
    assert "<" not in fn
    assert "request_plans" in fn
    assert "<plans_request>" in tag
    assert "Never invent a plan id" in fn
    assert "Never invent a plan id" in tag


def test_lookup_reply_is_a_link_without_a_fence():
    from services.plan_search import is_plan_lookup_reply
    link = "Here it is: [Billing](#plan/11111111-2222-4333-8444-555555555555)"
    assert is_plan_lookup_reply(link)
    assert not is_plan_lookup_reply(link + "\n```implementation_plan\n{}\n```")
    assert not is_plan_lookup_reply("no link here")


def test_preview_stays_on_when_only_plan_tools_would_have_enabled_the_loop():
    from services.pipeline.chat_stream import run_chat_stream
    src = inspect.getsource(run_chat_stream)
    assert "not _other_tools and file_content" in src
    assert "_plans_tools" in src


@pytest.fixture()
def db(monkeypatch, tmp_path):
    import database as database

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "tool.db"))
    database.init_db()
    return database


def test_execute_plans_request_is_owner_scoped(db):
    from services.plan_search import execute_plans_request
    sid = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "Billing", "user-a"),
        )
        conn.execute(
            "INSERT INTO session_plans (id, session_id, user_id, title, markdown, version) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (plan_id, sid, "user-a", "Retry webhooks", "# Retry webhooks\n\nbody"),
        )
        conn.commit()
    mine = execute_plans_request("user-a", {"action": "search", "query": "webhook"})
    assert f"#plan/{plan_id}" in mine
    assert execute_plans_request("user-b", {"action": "read", "plan_id": plan_id}) == "No such plan."
    assert "No plans matched." in execute_plans_request("user-b", {"action": "list"})
