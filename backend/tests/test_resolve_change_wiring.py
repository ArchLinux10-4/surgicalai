"""resolve_change is wired like the other tag tools, and only exists while a flagged change is open."""
import asyncio
import json

import pytest

from services import change_resolutions as cr
from services import grok_agent_tools as gat
from services.pipeline.chat_stream import _ask_plan_strip_tool_tags
from services.pipeline.file_requests import (
    CLAUDE_CONTEXT_TAG_KINDS, CONTEXT_TAG_KINDS, recover_stopped_context_tag,
)
from services.tool_markup import TOOL_TAG_NAMES
from tests.loop_harness import _run, _text_events, _tokens, _user_text, oai_text_round, tool_turn
from tests.test_change_ledger import _applied, _card, _change
from tests.test_change_resolve import PATH, REGION_NEW, _flagged, _span
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401

BODY = '{"change_id":"dupdupdup"}'


def test_kind_is_known_to_every_model_and_the_markup_helpers():
    assert "resolve_change" in CONTEXT_TAG_KINDS and "resolve_change" in CLAUDE_CONTEXT_TAG_KINDS
    assert "resolve_change" in TOOL_TAG_NAMES
    assert _ask_plan_strip_tool_tags("a <resolve_change>{}</resolve_change> b") == "a  b"


def test_truncated_tag_is_recovered():
    tag_defs = {"resolve_change": {"open": "<resolve_change>", "close": "</resolve_change>"}}
    got = recover_stopped_context_tag(
        "in_resolve_change", "Closing. <resolve_change>" + BODY, BODY, tag_defs,
        lambda kind, block: (kind, block.strip()))
    assert got == ("resolve_change", BODY)


def test_grok_function_form_translates_to_the_same_kind():
    assert gat.TOOL_RESOLVE_CHANGE in gat.CONTEXT_TOOLS and gat.TOOL_PROGRESS_LABELS[gat.TOOL_RESOLVE_CHANGE]
    kind, body = gat._context_body(gat.TOOL_RESOLVE_CHANGE, {"change_id": "dupdupdup"})
    assert kind == "resolve_change" and json.loads(body) == {"change_id": "dupdupdup"}
    names = [t["function"]["name"] for t in gat.build_grok_agent_tools("edit", resolve_enabled=True)]
    assert "resolve_change" in names
    assert "resolve_change" not in [t["function"]["name"] for t in gat.build_grok_agent_tools("edit")]
    assert "resolve_change" not in [t["function"]["name"] for t in gat.build_grok_agent_tools("plan", resolve_enabled=True)]


@pytest.fixture
def flagged_session(plan_db):
    sid = plan_db["sid"]
    _card(sid, [_span(_change("regionaaaa", "_text_region_L88_148"), 88, 148, REGION_NEW), _flagged()], PATH)
    _applied(sid, "regionaaaa")
    return sid


def _resolve_events(events):
    return [e for e in events if e.get("type") == "change_resolved"]


def test_claude_resolves_a_flagged_change_and_the_card_is_told(monkeypatch, flagged_session):
    sid = flagged_session
    client, events = asyncio.run(_run(
        monkeypatch, "that flagged change is a duplicate",
        [tool_turn("Checking. ", "<resolve_change>", BODY, "</resolve_change>"), _text_events("Closed it."), _text_events("Closed it.")],
        session_id=sid, user_id="user-a"))
    assert cr.list_resolved(sid)[0]["state"] == "superseded" and cr.list_resolved(sid)[0]["by"] == "agent"
    ev, = _resolve_events(events)
    assert (ev["change_id"], ev["state"]) == ("dupdupdup", "superseded")
    assert "Closed change dupdupdu" in _user_text(client.messages.calls[1])
    assert "resolve_change" in json.dumps(client.messages.calls[0]["system"])


def test_gpt_resolves_through_the_stream_parser(monkeypatch, flagged_session):
    sid = flagged_session
    client, events = asyncio.run(_run(
        monkeypatch, "that flagged change is a duplicate",
        [oai_text_round("Checking. <resolve_change>" + BODY + "</resolve_change>"), oai_text_round("Closed it."), oai_text_round("Closed it.")],
        family="gpt", session_id=sid, user_id="user-a"))
    assert [r["id"] for r in cr.list_resolved(sid)] == ["dupdupdup"]
    assert "Closed it." in _tokens(events)


def test_a_refusal_reaches_the_model_and_writes_nothing(monkeypatch, plan_db):
    sid = plan_db["sid"]
    _card(sid, [_flagged()], PATH)  # nothing applied, code not in any file
    client, events = asyncio.run(_run(
        monkeypatch, "close it",
        [tool_turn("", "<resolve_change>", BODY, "</resolve_change>"), _text_events("It stays open."), _text_events("It stays open.")],
        session_id=sid, user_id="user-a"))
    assert cr.list_resolved(sid) == [] and not _resolve_events(events)
    assert "Not closed:" in _user_text(client.messages.calls[1])


def test_the_tool_does_not_exist_without_a_flagged_change(monkeypatch, plan_db):
    sid = plan_db["sid"]
    _card(sid, [_change("c1", "fine")], PATH)
    client, _ = asyncio.run(_run(
        monkeypatch, "hello", [_text_events("hi"), _text_events("hi")], session_id=sid, user_id="user-a"))
    assert "resolve_change" not in json.dumps(client.messages.calls[0]["system"])
