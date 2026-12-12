"""A repo call closed with native XML is run, not shown. No network."""
import json
import types

import pytest

from services import pipeline
from services.pipeline.chat_stream import _ASK_PLAN_MALFORMED_NUDGE
from tests.loop_harness import _collect
from tests.test_tool_markup import BROKEN_FIRST_REPLY

TRUNCATED = 'Still looking.\n\n<repo_request>{"tool":"search_repo","reg'
REPO_RESULT = "REPO-RESULT"


def _ask_claude_client(rounds):
    class _Ev:
        def __init__(self, text):
            self.type = "content_block_delta"
            self.delta = types.SimpleNamespace(text=text, thinking=None)

    class _Ctx:
        def __init__(self, text):
            self._text = text

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield _Ev(self._text)
            yield types.SimpleNamespace(type="content_block_stop")

        async def get_final_message(self):
            return types.SimpleNamespace(stop_reason="end_turn", content=[], usage=None)

    class _Messages:
        def __init__(self):
            self.calls = []

        def stream(self, **kwargs):
            self.calls.append(json.loads(json.dumps(kwargs, default=str)))
            return _Ctx(rounds[len(self.calls) - 1])

    class _Client:
        def __init__(self):
            self.messages = _Messages()

    return _Client()


async def _drive(monkeypatch, client, *, claude, oai_rounds=None):
    monkeypatch.setenv("CONTEXT_GUARD", "0")
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: claude)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: not claude)
    monkeypatch.setattr(pipeline, "_is_gpt_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_grok_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})
    monkeypatch.setattr(
        pipeline, "_get_client_for_model",
        lambda model, user_id="", session_id="": object(),
    )
    import services.repo_tools as repo_tools
    monkeypatch.setattr(repo_tools, "session_repo", lambda session_id: {"name": "repo"})
    monkeypatch.setattr(repo_tools, "execute_repo_tool", lambda *a, **k: REPO_RESULT)
    captured = []

    def _chat_create(client_obj, **kwargs):
        captured.append(kwargs)
        text = (oai_rounds or [])[len(captured) - 1]
        choice = types.SimpleNamespace(delta=types.SimpleNamespace(content=text))
        return iter([types.SimpleNamespace(choices=[choice])])

    monkeypatch.setattr(pipeline, "_chat_create", _chat_create)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "Review the plan."}],
        model="claude-sonnet-5-5" if claude else "gemini-test",
        user_id="",
        session_id="dangling-tag",
        session_files=[{"filename": "utils.py", "content": "def compute_total(items):\n    return 1\n"}],
        mode="plan",
    ))
    return events, captured


def _tokens(events):
    return [e.get("content") or "" for e in events if e.get("type") == "token"]


def _nudges(messages):
    return [m for m in messages if m.get("content") == _ASK_PLAN_MALFORMED_NUDGE]


@pytest.mark.asyncio
async def test_claude_repairs_the_stored_reply_and_runs_it(monkeypatch):
    client = _ask_claude_client([BROKEN_FIRST_REPLY, "The plan stands."])
    events, _captured = await _drive(monkeypatch, client, claude=True)
    assert len(client.messages.calls) == 2
    last = client.messages.calls[1]["messages"][-1]
    assert last["role"] == "user"
    assert REPO_RESULT in last["content"]
    assert all("</parameter>" not in t for t in _tokens(events))
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_claude_nudges_a_truncated_call_once(monkeypatch):
    client = _ask_claude_client([TRUNCATED, "The plan stands."])
    events, _captured = await _drive(monkeypatch, client, claude=True)
    msgs = client.messages.calls[1]["messages"]
    assert msgs[-2]["role"] == "assistant"
    assert msgs[-2]["content"] == "Still looking."
    assert msgs[-1]["content"] == _ASK_PLAN_MALFORMED_NUDGE
    assert "The plan stands." in "".join(_tokens(events))
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_claude_stops_after_two_nudges(monkeypatch):
    client = _ask_claude_client([TRUNCATED, TRUNCATED, TRUNCATED, "never sent"])
    events, _captured = await _drive(monkeypatch, client, claude=True)
    assert len(client.messages.calls) == 3
    assert len(_nudges(client.messages.calls[-1]["messages"])) == 2
    shown = "".join(_tokens(events))
    assert "<repo_request>" not in shown
    assert "Still looking." in shown
    assert "never sent" not in shown


@pytest.mark.asyncio
async def test_openai_compat_repairs_and_stops_after_two_nudges(monkeypatch):
    events, captured = await _drive(
        monkeypatch, _ask_claude_client([]), claude=False,
        oai_rounds=[BROKEN_FIRST_REPLY, "The plan stands."],
    )
    assert len(captured) == 2
    last = captured[1]["messages"][-1]
    assert last["role"] == "user"
    assert REPO_RESULT in last["content"]
    assert all("</parameter>" not in t for t in _tokens(events))
    assert events[-1]["type"] == "done"

    events_c, captured_c = await _drive(
        monkeypatch, _ask_claude_client([]), claude=False,
        oai_rounds=[TRUNCATED, TRUNCATED, TRUNCATED, "never sent"],
    )
    assert len(captured_c) == 3
    assert len(_nudges(captured_c[-1]["messages"])) == 2
    shown = "".join(_tokens(events_c))
    assert "<repo_request>" not in shown
    assert "Still looking." in shown
