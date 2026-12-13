"""A plans lookup that found a plan is a finished answer in Plan mode, link or not.

The app draws the Open plan card from the tool row, so the model may name the
plan without repeating the link. Before this, a reply with no #plan/ link and no
implementation_plan fence made the router re-prompt the model for a fence.
"""
import json

import pytest

from tests.test_plan_questions import (  # noqa: F401  (stream_env is a fixture)
    QUESTION,
    _fence,
    stream_env,
    _assistant_rows,
    _events,
    _run_turn,
)

PLAN_ID = "11111111-2222-4333-8444-555555555555"
HITS = [{"id": PLAN_ID, "title": "Billing retries", "meta": 'chat "Billing"'}]


def _row(phase, **extra):
    return {"type": "tool_activity", "id": "t1", "phase": phase, **extra}


def _install(env, monkeypatch, reply, *, hits=True, final_ok=True):
    env["calls"]["chat_stream"] = 0

    async def _fake(messages, **kwargs):
        env["calls"]["chat_stream"] += 1
        if env["calls"]["chat_stream"] == 1:
            yield "data: " + json.dumps(_row("start", kind="plans", label="Searching your plans",
                                              done_label="Searched your plans", target="billing")) + "\n\n"
            end = _row("end", ok=final_ok, ms=5, summary="Found 1 plan", preview="")
            if hits:
                end["plans"] = HITS
            yield "data: " + json.dumps(end) + "\n\n"
        yield "data: " + json.dumps({"type": "token", "content": reply}) + "\n\n"
        yield 'data: {"type": "done", "content": "", "model": "grok-4.6"}\n\n'

    monkeypatch.setattr(env["chat"], "run_chat_stream", _fake)


def test_plan_mode_named_plan_without_link_is_not_retried(stream_env, monkeypatch):
    _install(stream_env, monkeypatch, "Your billing plan is called Billing retries.")
    events = _events(_run_turn(stream_env, "find my billing plan", mode="plan"))
    types = [e["type"] for e in events]
    assert stream_env["calls"]["chat_stream"] == 1, "the router re-prompted for a fence"
    assert "plan_missing" not in types
    assert not any("implementation_plan fence" in str(e.get("content", "")) for e in events)
    assert types[-1] == "done"


def test_plan_mode_without_a_found_plan_still_retries(stream_env, monkeypatch):
    _install(stream_env, monkeypatch, "Your billing plan is called Billing retries.", hits=False)
    _run_turn(stream_env, "find my billing plan", mode="plan")
    assert stream_env["calls"]["chat_stream"] == 2


def test_plan_mode_questions_still_win_over_the_lookup_skip(stream_env, monkeypatch):
    _install(stream_env, monkeypatch, "I found a plan. " + _fence(QUESTION))
    events = _events(_run_turn(stream_env, "find my billing plan", mode="plan"))
    assert stream_env["calls"]["chat_stream"] == 1
    assert any(e["type"] == "plan_questions" for e in events)
    assert all(e["type"] != "plan_missing" for e in events)


@pytest.mark.parametrize("mode", ["ask", "plan"])
def test_hits_are_saved_with_the_message(stream_env, monkeypatch, mode):
    _install(stream_env, monkeypatch, "It is the Billing retries plan.")
    _run_turn(stream_env, "find my billing plan", mode=mode)
    rows = _assistant_rows(stream_env)
    assert rows, "no assistant message saved"
    meta = json.loads(rows[-1]["metadata"] or "{}")
    plans_rows = [r for r in meta.get("tool_trail", []) if r.get("kind") == "plans"]
    assert plans_rows and plans_rows[0]["plans"][0]["id"] == PLAN_ID
