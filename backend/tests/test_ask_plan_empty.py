"""An Ask/Plan Claude round with no text is rescued or reported honestly.

The reported session returned two 133-character "lookup budget" answers in
4.5 seconds with 2 of 60 rounds used: the model produced no text and the loop
blamed a budget it never touched.
"""
import json
import types

import pytest

from services import pipeline
from services.ask_plan_empty import empty_answer_text, is_empty_answer


def test_empty_answer_text_names_the_real_cause():
    assert "output limit" in empty_answer_text("max_tokens")
    assert "declined" in empty_answer_text("refusal")
    other = empty_answer_text("end_turn")
    assert "empty response" in other
    assert "budget" not in other.lower()
    assert empty_answer_text() == other


def test_is_empty_answer():
    assert is_empty_answer("")
    assert is_empty_answer("  \n")
    for stop in ("max_tokens", "refusal", None):
        assert is_empty_answer(empty_answer_text(stop))
    assert not is_empty_answer("The function sums the items.")


class _Ev:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


def _text(text):
    return [_Ev("content_block_delta", delta=types.SimpleNamespace(text=text, thinking=None))]


def _thinking_only():
    return [_Ev("content_block_delta", delta=types.SimpleNamespace(text=None, thinking="hmm"))]


class _Ctx:
    def __init__(self, events, stop_reason, content):
        self._events, self._stop, self._content = events, stop_reason, content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._events:
            yield e

    async def get_final_message(self):
        return types.SimpleNamespace(stop_reason=self._stop, content=self._content)


class _Messages:
    def __init__(self, rounds):
        self._rounds = list(rounds)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=str)))
        events, stop, content = self._rounds.pop(0)
        return _Ctx(events, stop, content)


class _Client:
    def __init__(self, rounds):
        self.messages = _Messages(rounds)


async def _run(monkeypatch, rounds, effort=None):
    client = _Client(rounds)
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: effort or {})
    out = []
    async for chunk in pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="claude-fake-model",
        user_id="",
        session_id="test-empty-round",
        session_files=[{"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"}],
    ):
        out.append(json.loads(chunk[6:]))
    tokens = "".join(e["content"] for e in out if e.get("type") == "token")
    return client, out, tokens


@pytest.mark.asyncio
async def test_pause_turn_is_resumed_not_reported_as_a_budget(monkeypatch):
    paused = [{"type": "server_tool_use", "name": "web_search"}]
    client, events, tokens = await _run(monkeypatch, [
        ([], "pause_turn", paused),
        (_text("compute_total sums the items."), "end_turn", []),
    ])
    assert len(client.messages.calls) == 2
    resumed = client.messages.calls[1]["messages"][-1]
    assert resumed["role"] == "assistant"
    assert "web_search" in json.dumps(resumed["content"])
    assert "compute_total sums" in tokens
    assert "budget" not in tokens.lower()
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_empty_round_retries_at_low_effort_then_answers(monkeypatch):
    client, _events, tokens = await _run(
        monkeypatch,
        [
            (_thinking_only(), "end_turn", []),
            (_text("It sums a list."), "end_turn", []),
        ],
        effort={"output_config": {"effort": "high"}},
    )
    assert len(client.messages.calls) == 2
    assert client.messages.calls[0]["output_config"] == {"effort": "high"}
    assert client.messages.calls[1]["output_config"] == {"effort": "low"}
    assert tokens.strip() == "It sums a list."


@pytest.mark.asyncio
async def test_retry_does_not_send_effort_to_a_model_without_it(monkeypatch):
    client, _e, _t = await _run(monkeypatch, [
        ([], "end_turn", []),
        (_text("ok"), "end_turn", []),
    ])
    assert "output_config" not in client.messages.calls[1]


@pytest.mark.asyncio
async def test_retries_are_bounded_and_the_final_text_is_honest(monkeypatch):
    client, _e, tokens = await _run(monkeypatch, [([], "end_turn", [])] * 3)
    assert len(client.messages.calls) == 3
    assert "empty response" in tokens
    assert "lookup budget" not in tokens


@pytest.mark.asyncio
async def test_refusal_is_not_retried(monkeypatch):
    client, _e, tokens = await _run(monkeypatch, [([], "refusal", [])])
    assert len(client.messages.calls) == 1
    assert "declined" in tokens


@pytest.mark.asyncio
async def test_max_tokens_is_reported_as_an_output_limit(monkeypatch):
    _c, _e, tokens = await _run(monkeypatch, [([], "max_tokens", [])] * 3)
    assert "output limit" in tokens
