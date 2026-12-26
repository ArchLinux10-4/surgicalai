"""The reviewer must be able to check the change against what the USER asked for.

Found in a live run (sandbox heal A/B, scenario S5): the user asked for
``request<...>('/diagnostics/ping')``; the build agent wrote ``'/diagnostic/ping'``.
The reviewer scored it 9/10 "safe" three times out of three, and the typo reached
the final file. ``run_qa_agent`` was only given the build agent's OWN description
of the change, so a literal the build agent dropped or mangled was invisible to
the reviewer. The user's request was already in scope at every call site
(``run_natural_pipeline_stream(user_request=...)``) but was never passed on.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from qa_heal_harness import ScriptedReviewer, qa_result, run_heal_scenario, surgical_edit
from test_qa_heal_loop import (
    AUTH_MW, FILES, FIRST_EDIT, REQUEST, fix_returns_whole_symbol_corrected, the_reviewer,
)

USER_REQUEST = (
    "In frontend/src/api/client.ts add a diagnostics group with a single method ping "
    "that calls request<{ request_id: string }>('/diagnostics/ping'). Only edit client.ts."
)


def _review_prompt(monkeypatch, **kw):
    """Run the real run_qa_agent; capture exactly what the reviewer model is sent."""
    from services import pipeline

    seen = {}

    async def fake_call(client, **call_kw):
        seen["system"] = call_kw["system"]
        seen["user"] = call_kw["messages"][0]["content"]
        text = json.dumps(qa_result("safe", 9, "ok"))
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason="end_turn",
            usage=SimpleNamespace(output_tokens=10, input_tokens=10),
        )

    monkeypatch.setattr(pipeline, "_safe_claude_call_refusal_fallback", fake_call)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda *_a, **_k: "test-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda **_k: object())
    args = dict(
        original_code="export const api = {\n  settings: {},\n}\n",
        new_code="export const api = {\n  settings: {},\n  diagnostics: { ping: () => request('/diagnostic/ping') },\n}\n",
        change_description="Adds a diagnostics group with a ping method",
        new_logic="Adds a diagnostics group with a ping method",
        symbol_path="api", filename="frontend/src/api/client.ts",
        other_files_context="", session_id="s1", user_id="u1",
        architect_risks=[], targeted_context="", qa_feedback=None, same_run_context="",
    )
    args.update(kw)
    asyncio.run(pipeline.run_qa_agent(**args))
    return seen


def test_reviewer_prompt_contains_the_users_request_verbatim(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request=USER_REQUEST)
    assert "USER REQUEST" in seen["user"]
    assert "'/diagnostics/ping'" in seen["user"], "the literal the user asked for"


def test_reviewer_is_told_to_check_literals_the_user_stated(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request=USER_REQUEST)
    sys_prompt = seen["system"]
    assert "USER REQUEST" in sys_prompt
    assert "exactly" in sys_prompt.lower()
    assert "plan_deviation" in sys_prompt


def test_request_block_is_omitted_when_there_is_no_request(monkeypatch):
    seen = _review_prompt(monkeypatch)  # callers that have no request (plan build segments)
    assert "USER REQUEST" not in seen["user"]


def test_a_long_request_reaches_the_reviewer_whole(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request="x" * 50_000)
    assert "x" * 50_000 in seen["user"]


def test_a_request_too_big_for_the_model_says_what_is_missing(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request="x" * 2_000_000)
    assert "INCOMPLETE VIEW of the user request" in seen["user"]


@pytest.mark.asyncio
async def test_every_review_call_in_the_edit_pipeline_gets_the_request(monkeypatch):
    """First review AND the re-review after the fix both receive the user's words."""
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=the_reviewer(),
        rounds=[FIRST_EDIT, fix_returns_whole_symbol_corrected()],
    )
    assert len(t.reviews) >= 2, "expected a review and a re-review"
    for i, call in enumerate(t.reviews):
        assert call.user_request == REQUEST, f"review call {i} was not given the user's request"
