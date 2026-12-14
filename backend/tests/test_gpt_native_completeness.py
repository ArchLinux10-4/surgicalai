"""A GPT edit agent gets the turn a tool-using agent always gets: "is it all done?"

Seen live (session f8f0e6bf, gpt-6.2-sol): asked to rework the Models section
of LandingPage, the agent made ONE ``write_surgical_edit`` that renamed the data
array. Its own description said "leaving Ollama to the dedicated local panel",
so it meant to do the JSX next. The loop ended right after that first edit: a
turn with an edit and no pending tool counted as the whole answer. The JSX that
reads the array was never touched, QA blocked the card (ReferenceError), and the
heal loop cannot repair a two-site change.

The XML path (Claude) writes every edit in one reply. A native-tool model
usually writes one per turn. So after an edit, a GPT agent is shown the tool
result "Edit recorded ... is every part covered?" and may call the tool again.
It ends the loop itself by answering in prose.

Real ``run_natural_pipeline_stream``; only the agent and the reviewer are scripted.
"""
from __future__ import annotations

import json

import pytest

from loop_harness import _OAIChunk, _OAIDelta, _TCDelta, oai_text_round
from qa_heal_harness import qa_result, run_heal_scenario, ScriptedReviewer
from test_qa_heal_gpt_only import GptClient
from test_qa_heal_loop import AUTH_MW, FILES

REQUEST = (
    "In auth_middleware, stamp request.state.request_id AND make the 401 "
    "response carry a WWW-Authenticate header."
)

OLD_STATE = '    request.state.user_id = token\n'
OLD_401 = '        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})\n'


def _edit_round(call_id: str, **fields):
    return [
        _OAIChunk(_OAIDelta(tool_calls=[_TCDelta(
            0, id=call_id, name="write_surgical_edit", arguments=json.dumps(fields),
        )])),
        _OAIChunk(_OAIDelta(), finish_reason="tool_calls"),
    ]


def _state_edit(call_id="call_a"):
    return _edit_round(
        call_id, filename="backend/main.py", symbol="auth_middleware",
        description="Stamp the request id",
        old_code=OLD_STATE.rstrip("\n"),
        new_code=OLD_STATE.rstrip("\n") + "\n    request.state.request_id = token",
    )


def _header_edit(call_id="call_b"):
    return _edit_round(
        call_id, filename="backend/main.py", symbol="auth_middleware",
        description="Add WWW-Authenticate to the 401",
        old_code=OLD_401.rstrip("\n"),
        new_code=OLD_401.rstrip("\n").replace(
            'content={"detail": "Not authenticated"})',
            'content={"detail": "Not authenticated"},\n'
            '                            headers={"WWW-Authenticate": "Bearer"})'),
    )


def _extra_edit(n: int):
    return _edit_round(
        f"call_x{n}", filename="backend/main.py", symbol="auth_middleware",
        description=f"extra {n}",
        old_code=f"    path = request.url.path",
        new_code=f"    path = request.url.path  # {n}",
    )


def _safe_reviewer() -> ScriptedReviewer:
    return ScriptedReviewer(lambda shown: qa_result("safe", 10, "Fine."))


async def _run(monkeypatch, agent_rounds, *, settings=None, family="gpt"):
    client = GptClient(agent_rounds, [])
    trace = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=_safe_reviewer(),
        rounds=[], settings=settings or {}, family=family, client=client,
        has_anthropic_key=True,
    )
    agent_calls = [c for c in client.calls if c.get("stream")]
    return trace, agent_calls


def _tool_results(call) -> str:
    return json.dumps([m for m in call["messages"] if m.get("role") == "tool"])


@pytest.mark.asyncio
async def test_agent_can_make_a_second_edit_after_the_check(monkeypatch):
    trace, calls = await _run(monkeypatch, [_state_edit(), _header_edit()])

    # edit, check -> edit, check -> prose.
    assert len(calls) == 3
    (done,) = trace.log("agent_loop_done")
    assert done["edit_blocks"] == 2
    assert len(trace.log("agent_loop_native_check")) == 2
    assert len(trace.log("agent_loop_native_check_complete")) == 1


@pytest.mark.asyncio
async def test_both_edits_reach_the_card(monkeypatch):
    trace, _calls = await _run(monkeypatch, [_state_edit(), _header_edit()])

    shipped = trace.shipped_code()
    assert "request.state.request_id" in shipped
    assert "WWW-Authenticate" in shipped


@pytest.mark.asyncio
async def test_a_complete_single_edit_costs_one_cheap_extra_turn_and_no_nudge(monkeypatch):
    trace, calls = await _run(monkeypatch, [_state_edit()])

    assert len(calls) == 2
    (done,) = trace.log("agent_loop_done")
    assert done["edit_blocks"] == 1
    # The prose answer is the finish line. It is not told to "write the edit".
    assert not trace.log("agent_loop_text_only_nudge")
    assert not trace.log("agent_loop_empty_nudge")


@pytest.mark.asyncio
async def test_the_check_reaches_the_model_as_the_tool_result(monkeypatch):
    _trace, calls = await _run(monkeypatch, [_state_edit(), _header_edit()])

    second = _tool_results(calls[1])
    assert "Edit recorded" in second
    assert "re-read the user's request" in second
    assert "make no tool call" in second


@pytest.mark.asyncio
async def test_resending_an_edit_it_already_made_is_not_a_second_edit(monkeypatch):
    trace, calls = await _run(monkeypatch, [_state_edit("call_a"), _state_edit("call_b")])

    (done,) = trace.log("agent_loop_done")
    assert done["edit_blocks"] == 1
    assert len(calls) == 2  # the duplicate counted as "nothing more to do"


@pytest.mark.asyncio
async def test_checks_are_capped(monkeypatch):
    # Live run: GPT made four one-line edits for a two-part request (import,
    # constant, import, middleware). A cap of 3 ended the loop before it
    # reached the second part. 8 leaves room and still bounds a runaway.
    rounds = [_extra_edit(n) for n in range(1, 12)]
    trace, calls = await _run(monkeypatch, rounds)

    assert len(trace.log("agent_loop_native_check")) == 8
    assert len(calls) == 9  # 8 checks -> the 9th edit ends the loop with no more checks


@pytest.mark.asyncio
async def test_kill_switch_restores_the_old_single_turn_end(monkeypatch):
    trace, calls = await _run(
        monkeypatch, [_state_edit()],
        settings={"native_edit_completeness_check": "false"},
    )

    assert len(calls) == 1
    assert not trace.log("agent_loop_native_check")


@pytest.mark.asyncio
async def test_grok_is_unchanged(monkeypatch):
    from loop_harness import _FakeOAIClient

    client = _FakeOAIClient([_state_edit()])  # a second call would raise
    trace = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=_safe_reviewer(),
        rounds=[], settings={}, family="grok", client=client, has_anthropic_key=True,
    )
    assert len(client.calls) == 1
    assert not trace.log("agent_loop_native_check")
