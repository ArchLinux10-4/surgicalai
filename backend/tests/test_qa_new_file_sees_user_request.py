"""New-file review must also be able to check the file against the user's request.

``_run_qa_for_new_file`` was given only the file and some codebase context: no
description and no request. A constant the user specified (a limit, a name, a
header) that the build agent wrote differently could not be noticed.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from loop_harness import _text_events, _user_text
from qa_heal_harness import qa_result
from test_qa_heal_loop import FILES

USER_REQUEST = (
    "Create backend/middleware/request_id.py with MAX_REQUEST_ID_LEN = 64 and a "
    "resolve_request_id(inbound) helper that rejects ids longer than that."
)
FILE = {
    "filename": "backend/middleware/request_id.py",
    "language": "python",
    "summary": "request id helper",
    "content": "MAX_REQUEST_ID_LEN = 640\n\ndef resolve_request_id(inbound):\n    return inbound\n",
}


def _review_prompt(monkeypatch, **kw):
    from services import pipeline

    seen = {}

    async def fake_call(client, **call_kw):
        seen["system"] = call_kw["system"]
        seen["user"] = call_kw["messages"][0]["content"]
        text = json.dumps(qa_result("safe", 9, "ok"))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)],
                               stop_reason="end_turn",
                               usage=SimpleNamespace(output_tokens=10, input_tokens=10))

    monkeypatch.setattr(pipeline, "_safe_claude_call_refusal_fallback", fake_call)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda *_a, **_k: "test-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda **_k: object())
    asyncio.run(pipeline._run_qa_for_new_file(
        file_result=FILE, codebase_context="(ctx)", user_id="u1", **kw))
    return seen


def test_new_file_reviewer_prompt_contains_the_users_request(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request=USER_REQUEST)
    assert "USER REQUEST" in seen["user"]
    assert "MAX_REQUEST_ID_LEN = 64" in seen["user"]


def test_new_file_reviewer_is_told_to_check_stated_literals(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request=USER_REQUEST)
    assert "USER REQUEST" in seen["system"]
    assert "exactly" in seen["system"].lower()


def test_new_file_request_block_omitted_without_a_request(monkeypatch):
    assert "USER REQUEST" not in _review_prompt(monkeypatch)["user"]


def test_new_file_request_is_capped(monkeypatch):
    seen = _review_prompt(monkeypatch, user_request="x" * 50_000)
    assert "truncated" in seen["user"]
    assert len(seen["user"]) < 20_000


@pytest.mark.asyncio
async def test_pipeline_passes_the_request_to_new_file_review(monkeypatch):
    from loop_harness import _run
    from services import pipeline

    got = {}

    async def fake_new_file_qa(file_result, codebase_context, user_id="", user_request=""):
        got["user_request"] = user_request
        return qa_result("safe", 9, "ok")

    monkeypatch.setattr(pipeline, "_run_qa_for_new_file", fake_new_file_qa)
    block = "<new_file>" + json.dumps(FILE) + "</new_file>"
    await _run(monkeypatch, USER_REQUEST, rounds=[_text_events(block)],
               session_files=FILES, settings={"qa_enabled": "1"})
    assert got.get("user_request") == USER_REQUEST
