"""Edit-mode QA heal for a user who has an OpenAI key but NO Anthropic key.

Found on the real API (sandbox run gpt_c1): gpt-5.6-terra reviewed the edit and
blocked it correctly, but the heal loop never ran. The pipeline logged
``natural_gpt_no_anthropic_key ... corrections will be skipped`` and the buggy
code stayed on the card. The fix call has to use a GPT model when there is no
Claude client, the way the symbol-correction step already does.

Real ``run_natural_pipeline_stream``; only the agent, the reviewer and the fix
call are scripted.
"""
from __future__ import annotations

import json
import types

import pytest

from loop_harness import _OAIChunk, _OAIDelta, _TCDelta
from qa_heal_harness import MISSING_AWAIT, run_heal_scenario
from test_qa_heal_loop import (
    AUTH_MW, BUGGY_MW, BUG_REPORT, FILES, FIXED_MW, REQUEST, the_reviewer,
)


def _tool_edit_round(**fields):
    """One GPT agent turn: a single native write_surgical_edit tool call."""
    return [
        _OAIChunk(_OAIDelta(tool_calls=[_TCDelta(
            0, id="call_1", name="write_surgical_edit", arguments=json.dumps(fields),
        )])),
        _OAIChunk(_OAIDelta(), finish_reason="tool_calls"),
    ]


class GptClient:
    """OpenAI-shaped fake. Streaming calls are the agent; the rest are fix calls."""

    def __init__(self, agent_rounds, fixes):
        self._agent = list(agent_rounds)
        self._fixes = list(fixes)
        self.calls: list = []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if kw.get("stream"):
            if not self._agent:
                # The completeness check after the last scripted edit: a real
                # model says the request is covered and calls no tool.
                return iter([
                    _OAIChunk(_OAIDelta(content="Every part of the request is covered.")),
                    _OAIChunk(_OAIDelta(), finish_reason="stop"),
                ])
            return iter(self._agent.pop(0))
        if not self._fixes:
            raise AssertionError("fix model was called more often than scripted")
        text = self._fixes.pop(0)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(
                message=types.SimpleNamespace(content=text), finish_reason="stop")],
            usage=types.SimpleNamespace(completion_tokens=10),
        )

    @property
    def fix_calls(self) -> list:
        return [c for c in self.calls if not c.get("stream")]


def _fix_text(new_code):
    return "<surgical_edit>" + json.dumps({
        "filename": "backend/main.py",
        "symbol": "auth_middleware",
        "description": "Await call_next in request_id_middleware",
        "new_code": new_code,
    }) + "</surgical_edit>"


def _buggy_agent_round():
    return _tool_edit_round(
        filename="backend/main.py", symbol="auth_middleware",
        description="Add request_id_middleware after auth_middleware",
        new_code=AUTH_MW.rstrip("\n") + "\n" + BUGGY_MW.rstrip("\n"),
    )


async def _run(monkeypatch, fixes, *, has_anthropic_key=False, rounds="2"):
    client = GptClient([_buggy_agent_round()], fixes)
    trace = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[], settings={"qa_auto_fix_rounds": rounds},
        family="gpt", client=client, has_anthropic_key=has_anthropic_key,
    )
    return trace, client


@pytest.mark.asyncio
async def test_gpt_only_user_gets_a_heal_round_and_ships_the_fix(monkeypatch):
    fixed = AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n")
    trace, client = await _run(monkeypatch, [_fix_text(fixed)])

    (outcome,) = trace.log("qa_heal_outcome")
    assert outcome["outcome"] == "healed", outcome
    assert outcome["rounds_used"] == 1
    assert not MISSING_AWAIT.search(trace.shipped_code()), trace.shipped_code()
    assert "await call_next(request)" in trace.shipped_code()


@pytest.mark.asyncio
async def test_the_fix_call_goes_to_the_gpt_correction_model(monkeypatch):
    fixed = AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n")
    _trace, client = await _run(monkeypatch, [_fix_text(fixed)])

    assert len(client.fix_calls) == 1
    assert client.fix_calls[0]["model"] == "gpt-5.6-terra"


@pytest.mark.asyncio
async def test_the_fix_call_is_told_what_the_reviewer_found(monkeypatch):
    fixed = AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n")
    _trace, client = await _run(monkeypatch, [_fix_text(fixed)])

    sent = json.dumps(client.fix_calls[0]["messages"])
    assert "await" in sent and "call_next" in sent
    assert BUG_REPORT.split(".")[0] in sent  # the reviewer's own words reach the fixer


@pytest.mark.asyncio
async def test_the_log_no_longer_says_corrections_are_skipped(monkeypatch):
    fixed = AUTH_MW.rstrip("\n") + "\n" + FIXED_MW.rstrip("\n")
    trace, _client = await _run(monkeypatch, [_fix_text(fixed)])

    (rec,) = trace.log("natural_gpt_no_anthropic_key")
    assert "skipped" not in json.dumps(rec).lower()


# ── The dispatcher itself ───────────────────────────────────────────────────

def test_correction_model_by_user_setup():
    from services import pipeline

    claude_client = object()
    assert pipeline._qa_heal_correction_model(claude_client, "gpt-6.2-sol") == "claude-sonnet-5-5"
    assert pipeline._qa_heal_correction_model(claude_client, "grok-4.5") == "claude-sonnet-5-5"
    assert pipeline._qa_heal_correction_model(None, "gpt-6.2-sol") == "gpt-5.6-terra"
    assert pipeline._qa_heal_correction_model(None, "grok-4.5") == "grok-4.5"


@pytest.mark.asyncio
async def test_with_a_claude_client_the_call_is_exactly_the_old_one(monkeypatch):
    from services import pipeline

    seen = {}

    async def fake_stream(aclient, **kw):
        seen["aclient"], seen["kw"] = aclient, kw
        return "claude-reply"

    monkeypatch.setattr(pipeline, "_stream_and_collect", fake_stream)
    client = object()
    out = await pipeline._qa_heal_correction_call(
        client, arch_model="gpt-6.2-sol", user_id="u", session_id="s",
        model="claude-sonnet-5-5", max_tokens=100, system="sys", messages=[{"role": "user", "content": "x"}],
        thinking={"type": "adaptive"},
    )
    assert out == "claude-reply"
    assert seen["aclient"] is client
    assert seen["kw"]["thinking"] == {"type": "adaptive"}  # Claude-only kwargs still reach Claude


@pytest.mark.asyncio
async def test_without_a_claude_client_a_grok_architect_uses_grok(monkeypatch):
    from services import pipeline
    import services.grok_correction as gc

    seen = {}

    async def fake_grok(client, **kw):
        seen["kw"] = kw
        return "grok-reply"

    monkeypatch.setattr(gc, "safe_grok_correction_call", fake_grok)
    monkeypatch.setattr(pipeline, "_get_client_for_model", lambda *a, **k: object())
    out = await pipeline._qa_heal_correction_call(
        None, arch_model="grok-4.5", user_id="u", session_id="s",
        model="grok-4.5", max_tokens=100, system="sys", messages=[],
        thinking={"type": "adaptive"},
    )
    assert out == "grok-reply"
    assert seen["kw"]["model"] == "grok-4.5"
    assert "thinking" not in seen["kw"]  # Claude-only kwargs are not forwarded


@pytest.mark.asyncio
async def test_without_a_claude_client_anyone_else_uses_gpt(monkeypatch):
    from services import pipeline
    import services.gpt_correction as gc

    seen = {}

    async def fake_gpt(client, **kw):
        seen["kw"] = kw
        return "gpt-reply"

    monkeypatch.setattr(gc, "safe_gpt_correction_call", fake_gpt)
    monkeypatch.setattr(pipeline, "_get_client", lambda user_id="": object())
    out = await pipeline._qa_heal_correction_call(
        None, arch_model="gpt-6.2-sol", user_id="u", session_id="s",
        model="gpt-5.6-terra", max_tokens=100, system="sys", messages=[],
        effort="high",
    )
    assert out == "gpt-reply"
    assert seen["kw"]["model"] == "gpt-5.6-terra"
    assert "effort" not in seen["kw"]
