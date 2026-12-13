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


@pytest.mark.parametrize("form", ["tag", "function"])
def test_plans_text_tells_every_agent_how_to_use_it(form):
    from services.agent_tool_spec import plans_text
    text = plans_text(form)
    assert "call it first" in text
    assert "Do not answer from memory" in text
    assert "Open plan button" in text
    assert "Never invent a plan id" in text
    assert "Use search or list to find a plan" in text


def test_every_agent_prompt_carries_the_same_plans_text():
    """Edit/Agent (tag), Ask/Plan (tag) and Grok in every mode (function) read one text."""
    from services.agent_tool_spec import plans_text
    from services.edit_intent import build_xml_agent_instruction
    from services import grok_agent_tools as gat
    from services.pipeline.chat_stream import _ask_plan_build_tool_instructions

    tag, fn = plans_text("tag"), plans_text("function")

    for wants_edit in (True, False):
        assert tag in build_xml_agent_instruction(wants_edit=wants_edit, plans_enabled=True)
        assert "plans_request" not in build_xml_agent_instruction(wants_edit=wants_edit, plans_enabled=False)

    ask_kwargs = dict(has_files=False, gh_enabled=False, gh_known_repos=[], max_rounds=3)
    assert tag in _ask_plan_build_tool_instructions(plans_enabled=True, **ask_kwargs)
    assert "plans_request" not in _ask_plan_build_tool_instructions(plans_enabled=False, **ask_kwargs)

    for mode in ("ask", "plan", "edit", "agent"):
        assert fn in gat.build_grok_system_suffix(mode=mode, plans_enabled=True), mode
        assert "request_plans" not in gat.build_grok_system_suffix(mode=mode, plans_enabled=False), mode

    assert gat._schema_request_plans()["function"]["description"] == fn
    assert gat.TOOL_REQUEST_PLANS in gat.CONTEXT_TOOLS


def test_grok_is_offered_request_plans_in_every_mode_only_when_enabled():
    from services import grok_agent_tools as gat
    names = lambda tools: {t["function"]["name"] for t in tools}
    for mode in ("ask", "plan", "edit", "agent"):
        assert gat.TOOL_REQUEST_PLANS in names(gat.build_grok_agent_tools(mode=mode, plans_enabled=True)), mode
        assert gat.TOOL_REQUEST_PLANS not in names(gat.build_grok_agent_tools(mode=mode, plans_enabled=False)), mode
