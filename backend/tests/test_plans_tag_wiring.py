"""plans_request tag: a closed or truncated tag must become a tool call for Claude and GPT.

Proven with a real gpt-6.2-sol run in Agent mode: the model closed
<plans_request> (log event tag_closed_gpt, tag_type plans) but 'plans' was not
in CONTEXT_TAG_KINDS, so nothing ran, no tool_activity was sent and the model
never got a result.
"""
import asyncio

import pytest

from services.pipeline.file_requests import (
    CLAUDE_CONTEXT_TAG_KINDS,
    CONTEXT_TAG_KINDS,
    recover_stopped_context_tag,
)
from tests.loop_harness import (
    _run,
    _text_events,
    _tokens,
    _user_text,
    oai_text_round,
    tool_turn,
)

PLAN_ID = "11111111-2222-3333-4444-555555555555"
PLAN_LINE = f"- [Billing retries](#plan/{PLAN_ID}) · chat \"Billing\" · updated today · 1/3 steps done"
BODY = '{"action":"search","query":"billing"}'


def test_plans_is_a_context_kind_for_every_model():
    assert "plans" in CONTEXT_TAG_KINDS
    assert "plans" in CLAUDE_CONTEXT_TAG_KINDS


def test_truncated_plans_tag_is_recovered():
    tag_defs = {"plans": {"open": "<plans_request>", "close": "</plans_request>"}}
    captured = []

    def capture(kind, body):
        captured.append((kind, body))
        return (kind, {"action": "search", "query": "billing"})

    full = "Looking. <plans_request>" + BODY
    got = recover_stopped_context_tag("in_plans", full, BODY, tag_defs, capture)
    assert got == ("plans", {"action": "search", "query": "billing"})
    assert captured and captured[0][0] == "plans"
    assert BODY in captured[0][1]


@pytest.fixture
def plans_tool(monkeypatch):
    """The user has a plan, and the lookup returns one known line."""
    seen = []
    monkeypatch.setattr("services.plan_search.user_has_plans", lambda user_id: True)

    def _exec(user_id, request):
        seen.append((user_id, dict(request)))
        return PLAN_LINE

    monkeypatch.setattr("services.plan_search.execute_plans_request", _exec)
    return seen


def _plans_events(events):
    return [e for e in events if e.get("type") == "tool_activity" and e.get("kind") == "plans"]


@pytest.mark.parametrize("is_agent_task", [False, True], ids=["edit", "agent"])
def test_claude_plans_request_runs_and_result_reaches_model(monkeypatch, plans_tool, is_agent_task):
    client, events = asyncio.run(_run(
        monkeypatch,
        "find my billing plan and link it",
        [
            tool_turn("Let me look. ", "<plans_request>", BODY, "</plans_request>"),
            _text_events("It is the Billing retries plan."),
        ],
        is_agent_task=is_agent_task,
        user_id="u1",
    ))
    assert plans_tool == [("u1", {"action": "search", "query": "billing"})]
    assert len(client.messages.calls) == 2
    assert f"#plan/{PLAN_ID}" in _user_text(client.messages.calls[1])
    assert _plans_events(events), "no tool_activity row for the plans lookup"
    assert "Billing retries plan" in _tokens(events)
    assert "no changes" not in _tokens(events).lower(), "a plan lookup is not a failed edit"


@pytest.mark.parametrize("is_agent_task", [False, True], ids=["edit", "agent"])
def test_gpt_plans_request_runs_and_result_reaches_model(monkeypatch, plans_tool, is_agent_task):
    client, events = asyncio.run(_run(
        monkeypatch,
        "find my billing plan and link it",
        [
            oai_text_round("Let me look. <plans_request>" + BODY + "</plans_request>"),
            oai_text_round("It is the Billing retries plan."),
        ],
        family="gpt",
        is_agent_task=is_agent_task,
        user_id="u1",
    ))
    assert plans_tool == [("u1", {"action": "search", "query": "billing"})]
    assert len(client.calls) == 2
    assert f"#plan/{PLAN_ID}" in _user_text(client.calls[1])
    assert _plans_events(events), "no tool_activity row for the plans lookup"
    assert "Billing retries plan" in _tokens(events)
    assert "no changes" not in _tokens(events).lower(), "a plan lookup is not a failed edit"


def test_plans_read_keeps_the_edit_loop(monkeypatch, plans_tool):
    """Only search and list answer a turn. read feeds a task that goes on to edit."""
    client, events = asyncio.run(_run(
        monkeypatch,
        "implement the billing plan",
        [
            tool_turn("", "<plans_request>", '{"action":"read","plan_id":"%s"}' % PLAN_ID, "</plans_request>"),
            _text_events("I will start on step one."),
            _text_events("Still no edit."),
        ],
        is_agent_task=True,
        user_id="u1",
    ))
    assert plans_tool == [("u1", {"action": "read", "plan_id": PLAN_ID})]
    assert len(client.messages.calls) == 3
