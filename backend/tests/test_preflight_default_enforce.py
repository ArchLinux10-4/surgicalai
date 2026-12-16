"""Every online model gets the preflight gate, with no setting changed.

An agent edit that would add an error is held, and the model is asked for a corrected edit,
for Claude (tag edits), GPT and Grok (native tool calls). A stored ``preflight_gate`` of
``shadow`` or ``off`` still turns that off.

Real ``run_natural_pipeline_stream``; only the agent and the reviewer are scripted.
"""
from __future__ import annotations

import json

import pytest

from loop_harness import _OAIChunk, _OAIDelta, _TCDelta, _user_text, oai_text_round
from qa_heal_harness import qa_result, run_heal_scenario, ScriptedReviewer, surgical_edit
from test_qa_heal_gpt_only import GptClient
from test_qa_heal_loop import FILES

REQUEST = "In auth_middleware, stamp request.state.request_id from the token."

OLD = '    request.state.user_id = token'
BAD = OLD + '\n    request.state.request_id = zz_missing_name(token)'
GOOD = OLD + '\n    request.state.request_id = token'

FAMILIES = ["claude", "gpt", "grok"]


def _fields(new_code):
    return dict(
        filename="backend/main.py", symbol="auth_middleware",
        description="Stamp the request id", old_code=OLD, new_code=new_code,
    )


def _native_edit(new_code, call_id):
    return [
        _OAIChunk(_OAIDelta(tool_calls=[_TCDelta(
            0, id=call_id, name="write_surgical_edit", arguments=json.dumps(_fields(new_code)),
        )])),
        _OAIChunk(_OAIDelta(), finish_reason="tool_calls"),
    ]


def _reviewer():
    return ScriptedReviewer(lambda shown: qa_result("safe", 10, "Fine."))


async def _run(monkeypatch, family, *proposals, settings=None):
    """The agent proposes each edit in turn: the next one only after the previous was held.

    Claude writes its edits in one reply and the turn ends. A GPT or Grok agent is asked "is
    every part covered?" after each edit and answers in prose; the gate runs on that answer.
    """
    if family == "claude":
        client, rounds = None, [surgical_edit(**_fields(code)) for code in proposals]
    else:
        agent = []
        for n, code in enumerate(proposals):
            agent += [_native_edit(code, f"call_{n}"), oai_text_round("Every part is covered.")]
        client, rounds = GptClient(agent, []), []
    return await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=_reviewer(),
        rounds=rounds, settings=settings or {}, family=family, client=client,
        preflight=True,
    )


def _agent_texts(trace, family):
    """What the model was sent on each agent call, as one string per call."""
    if family == "claude":
        return [_user_text(c) for c in trace.client.messages.calls]
    calls = [c for c in trace.client.calls if c.get("stream")]
    return [json.dumps(c["messages"]) for c in calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("family", FAMILIES)
async def test_a_bad_edit_is_held_and_the_corrected_one_ships_with_no_setting(monkeypatch, family):
    trace = await _run(monkeypatch, family, BAD, GOOD)

    gates = trace.log("preflight_gate")
    assert gates, trace.log_names()
    assert gates[0]["mode"] == "enforce"
    assert gates[0]["action"] == "reject"
    assert gates[0]["problems"] >= 1

    # The model is told what was wrong, in the shape its family reads.
    assert any("[PREFLIGHT]" in t or "NOT applied" in t for t in _agent_texts(trace, family)[1:])
    assert any("zz_missing_name" in t for t in _agent_texts(trace, family)[1:])

    shipped = trace.shipped_code()
    assert "zz_missing_name" not in shipped
    assert "request.state.request_id = token" in shipped


@pytest.mark.asyncio
@pytest.mark.parametrize("family", FAMILIES)
async def test_a_clean_edit_goes_straight_through(monkeypatch, family):
    trace = await _run(monkeypatch, family, GOOD)

    gates = trace.log("preflight_gate")
    assert gates and all(g["action"] != "reject" for g in gates)
    assert "request.state.request_id = token" in trace.shipped_code()


@pytest.mark.asyncio
@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("stored", ["shadow", "off"])
async def test_a_stored_shadow_or_off_is_the_kill_switch(monkeypatch, family, stored):
    trace = await _run(monkeypatch, family, BAD, settings={"preflight_gate": stored})

    assert not [g for g in trace.log("preflight_gate") if g["action"] == "reject"]
    # Nothing was held, so the first edit is the one that shipped.
    assert "zz_missing_name" in trace.shipped_code()


@pytest.mark.asyncio
@pytest.mark.parametrize("family", FAMILIES)
async def test_a_model_that_cannot_fix_it_is_not_held_forever(monkeypatch, family):
    """After MAX_ROUNDS the edit goes through, so a stubborn model cannot loop the turn."""
    from services.preflight import MAX_ROUNDS

    trace = await _run(monkeypatch, family, *([BAD] * (MAX_ROUNDS + 1)))

    assert len([g for g in trace.log("preflight_gate") if g["action"] == "reject"]) == MAX_ROUNDS
    assert trace.events[-1]["type"] == "done"
