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


def _ask_plan_gates(**overrides):
    gates = {
        "ask_plan_has_files": False, "ask_plan_is_ollama": False, "local_tool_turn": False,
        "gh_nat_enabled": False, "gh_known_repos": [], "gh_session_target": None,
        "aws_connected": False, "oa_search_enabled": False, "ask_plan_websearch": False,
        "ask_plan_mcp": False, "ask_plan_mcp_guidance": "", "repo_tools": False,
        "git_tools": False, "local_tools": False, "browser_agent_tools": False,
        "screenshot_app_tools": False, "deploy_watch_tools": False, "process_tools": False,
        "ask_plan_sheet_enabled": False, "plans_tools": False, "ask_plan_tools_enabled": False,
        "claude_web_search": False, "is_claude": True, "is_gpt": False, "is_grok": False,
        "max_rounds": 60,
    }
    gates.update(overrides)
    return gates


def _ask_plan_system(gates):
    from services.context_usage.compose_ask_plan import build_ask_plan_system_and_messages
    return build_ask_plan_system_and_messages(
        messages=[{"role": "user", "content": "what does this do?"}],
        chat_model="claude-sonnet-5-5", session_files=[], project_memory=None,
        session_summary="", pinned_context=None, symbol_context=None,
        file_content="def only_in_the_active_file():\n    return 1\n",
        web_search_enabled=False, user_id="", session_id="s-plan-preview", gates=gates,
    )["system_prompt"]


def test_preview_stays_on_when_only_plan_tools_would_have_enabled_the_loop():
    # Plan tools alone turn the tool loop on, but must not suppress the legacy
    # single-file preview (only "real" tools such as GitHub/files do).
    only_plans = _ask_plan_system(_ask_plan_gates(plans_tools=True, ask_plan_tools_enabled=True))
    assert "only_in_the_active_file" in only_plans
    other_tools = _ask_plan_system(_ask_plan_gates(
        gh_nat_enabled=True, plans_tools=True, ask_plan_tools_enabled=True))
    assert "only_in_the_active_file" not in other_tools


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
