"""Context guard wired into the Edit and Ask/Plan loops. No network."""
import asyncio
import json
import queue
import types

import pytest

from services import pipeline
from services.context_guard import STUB_PREFIX
from services.tool_activity import note_at
from tests.loop_harness import (
    _collect,
    _install,
    _run,
    _text_events,
    _tokens,
    tool_turn,
)
from tests.test_grok_ask_plan_native import (
    _Chunk,
    _Delta,
    _TCDelta,
    _drain,
    _iter_chunks_fn,
    _sse_events,
)
from services import grok_ask_plan_native as gapn


def _search_rounds(n, final="The logout hook clears the session."):
    rounds = [
        tool_turn("Looking. ", "<search_request>", json.dumps({"terms": [f"t{i}"]}), "</search_request>")
        for i in range(n)
    ]
    rounds.append(_text_events(final))
    return rounds


def _stubs(messages):
    return [
        m for m in messages
        if isinstance(m, dict) and isinstance(m.get("content"), str)
        and m["content"].startswith(STUB_PREFIX)
    ]


def _enable_huge_search(monkeypatch):
    monkeypatch.setattr(pipeline, "_resolve_search_multifile", lambda *a, **k: "R" * 20000)


@pytest.mark.asyncio
async def test_edit_loop_clears_old_results_once(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    _enable_huge_search(monkeypatch)
    client, events = await _run(
        monkeypatch, "what does the logout hook do?", _search_rounds(4),
    )
    calls = client.messages.calls
    assert calls
    assert _stubs(calls[0]["messages"]) == []
    later = calls[-1]["messages"]
    stubs = _stubs(later)
    assert len(stubs) == 1
    roles = [m.get("role") for m in later]
    assert roles.count("assistant") >= 4
    progress = [
        e for e in events
        if e.get("type") == "progress" and "Freed ~" in (e.get("content") or "")
    ]
    assert len(progress) == 1
    assert events[-1]["type"] == "done"
    for i, message in enumerate(later):
        if message.get("role") != "assistant":
            continue
        if i + 1 < len(later) and str(later[i + 1].get("content", "")).startswith(STUB_PREFIX):
            assert note_at(later, i).startswith(STUB_PREFIX)
            break
    else:
        raise AssertionError("stub was not the note after an assistant message")


@pytest.mark.asyncio
async def test_edit_loop_below_trigger_matches_kill_switch(monkeypatch):
    def _stable(events):
        out = []
        for event in events:
            item = dict(event)
            item.pop("id", None)
            out.append(item)
        return out

    monkeypatch.setenv("CONTEXT_GUARD", "0")
    client_off, events_off = await _run(
        monkeypatch, "what does the logout hook do?", _search_rounds(1),
    )
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    client_on, events_on = await _run(
        monkeypatch, "what does the logout hook do?", _search_rounds(1),
    )
    assert _stable(events_on) == _stable(events_off)
    assert client_on.messages.calls[0]["messages"] == client_off.messages.calls[0]["messages"]


@pytest.mark.asyncio
async def test_edit_loop_dry_run_does_not_change_messages(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "log")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    _enable_huge_search(monkeypatch)
    logs = []
    client, events = await _run(
        monkeypatch, "what does the logout hook do?", _search_rounds(4), logs=logs,
    )
    assert _stubs(client.messages.calls[-1]["messages"]) == []
    assert any(name == "context_guard_dry_run" for name, _fields in logs)
    assert not any(
        e.get("type") == "progress" and "Freed ~" in (e.get("content") or "")
        for e in events
    )


@pytest.mark.asyncio
async def test_edit_loop_hard_stop(monkeypatch):
    import services.context_guard as cg

    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "10")
    monkeypatch.setattr(cg, "context_window", lambda model: (30_000, True))
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda model: 20_000)
    _enable_huge_search(monkeypatch)
    _client, events = await _run(
        monkeypatch, "rename the logout hook", _search_rounds(4, final="unused"),
    )
    text = _tokens(events)
    assert "used up the model's context window" in text
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_edit_loop_overflow_retries_once_then_raises(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "log")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    _enable_huge_search(monkeypatch)
    sleeps = []

    async def _sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("services.pipeline.natural_pipeline.asyncio.sleep", _sleep)

    class _Ctx:
        def __init__(self, events):
            self._events = events

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for event in self._events:
                yield event

        async def get_final_message(self):
            return types.SimpleNamespace(stop_reason="end_turn", stop_sequence=None, usage=None)

    class _Messages:
        def __init__(self):
            self.calls = []

        def stream(self, **kwargs):
            self.calls.append(kwargs)
            n = len(self.calls)
            if n <= 4:
                return _Ctx(tool_turn(
                    "Looking. ", "<search_request>",
                    json.dumps({"terms": [f"t{n}"]}), "</search_request>",
                ))
            raise RuntimeError("prompt is too long: 1050500 tokens > 1000000 maximum")

    class _Client:
        def __init__(self):
            self.messages = _Messages()

    client = _Client()
    monkeypatch.setattr(pipeline, "get_setting", lambda key, default=None: (
        "claude-opus-4-8" if key == "architect_model" else ("" if default is None else default)
    ))
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "sk-test")
    monkeypatch.setattr(
        "services.github_natural_tag.natural_github_availability",
        lambda user_id, dlog=None: (False, []),
    )
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key=None: client)

    events = await _collect(pipeline.run_natural_pipeline_stream(
        session_files=[],
        user_request="what does the logout hook do?",
        conversation_history=[],
        session_id="overflow",
    ))
    # The pipeline reports a terminal model error as an SSE event. It must not
    # finish as a normal answer after the overflow retry is exhausted.
    assert events[-1]["type"] == "error"
    assert "prompt is too long" in events[-1]["content"]
    stubbed = [c for c in client.messages.calls if _stubs(c["messages"])]
    assert stubbed, "overflow recovery did not retry with cleared tool results"
    first_stub = next(i for i, c in enumerate(client.messages.calls) if _stubs(c["messages"]))
    assert _stubs(client.messages.calls[first_stub - 1]["messages"]) == []
    # Recovery itself does not sleep. The pre-existing transient matcher can
    # sleep only after that retry has already been sent.
    assert len(sleeps) < len(client.messages.calls)


@pytest.mark.asyncio
async def test_steer_survives_clearing(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    _enable_huge_search(monkeypatch)
    inbox = queue.Queue()
    inbox.put({"type": "steer", "id": "s1", "text": "please also rename the helper"})
    client = _install(monkeypatch, _search_rounds(4))
    events = await _collect(pipeline.run_natural_pipeline_stream(
        session_files=[],
        user_request="what does the logout hook do?",
        conversation_history=[],
        session_id="",
        steer_inbox=inbox,
    ))
    assert events[-1]["type"] == "done"
    later = "\n".join(
        m.get("content") for m in client.messages.calls[-1]["messages"]
        if isinstance(m.get("content"), str)
    )
    assert "please also rename the helper" in later
    assert "The user sent a follow-up while you were working." in later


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


async def _drive_ask(monkeypatch, client, model, **patches):
    claude = bool(patches.get("claude", False))
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: claude)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})
    monkeypatch.setattr(pipeline, "_get_client_for_model", lambda model, user_id="", session_id="": object())
    captured = []

    def _chat_create(client_obj, **kwargs):
        captured.append(kwargs)
        text = patches["oai_rounds"][len(captured) - 1]
        choice = types.SimpleNamespace(delta=types.SimpleNamespace(content=text))
        return iter([types.SimpleNamespace(choices=[choice])])

    monkeypatch.setattr(pipeline, "_chat_create", _chat_create)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model=model,
        user_id="",
        session_id="guard-ask",
        session_files=[{"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"}],
        mode="ask",
    ))
    return events, captured


def _tag(i):
    return f'<search_request>{{"terms": ["t{i}"]}}</search_request>'


@pytest.mark.asyncio
async def test_ask_plan_claude_and_gemini_clear_old_results(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    _enable_huge_search(monkeypatch)
    rounds = [_tag(i) for i in range(4)] + ["done"]
    client = _ask_claude_client(rounds)
    events, _captured = await _drive_ask(monkeypatch, client, "claude-opus-4-8", claude=True)
    assert client.messages.calls, [(e.get("type"), (e.get("content") or "")[:180]) for e in events]
    later = client.messages.calls[-1]["messages"]
    assert _stubs(later)
    assert events[-1]["type"] == "done"
    assert any(e.get("type") == "progress" and "Freed ~" in (e.get("content") or "") for e in events)

    monkeypatch.setenv("CONTEXT_GUARD", "0")
    client_off = _ask_claude_client(rounds)
    events_off, _c = await _drive_ask(monkeypatch, client_off, "claude-opus-4-8", claude=True)
    assert _stubs(client_off.messages.calls[-1]["messages"]) == []
    assert not any("Freed ~" in (e.get("content") or "") for e in events_off)

    monkeypatch.setenv("CONTEXT_GUARD", "1")
    gemini_events, captured = await _drive_ask(
        monkeypatch, _ask_claude_client([]), "gemini-test",
        claude=False, oai_rounds=rounds,
    )
    later = captured[-1]["messages"]
    assert _stubs(later)
    assert gemini_events[-1]["type"] == "done"


def test_ask_plan_native_keeps_tool_call_ids(monkeypatch):
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", "50")
    calls = []

    def _chat(client, model=None, messages=None, **kwargs):
        calls.append(messages)
        n = len(calls)
        if n <= 4:
            args = json.dumps({"terms": [f"t{n}"], "reason": "r"})
            return [
                _Chunk(_Delta(tool_calls=[_TCDelta(
                    0, id=f"call_{n}", name="request_search", arguments=args,
                )])),
                _Chunk(finish_reason="tool_calls"),
            ]
        return [
            _Chunk(_Delta(content="done")),
            _Chunk(finish_reason="stop"),
        ]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "How does login work?"}],
        mode="ask", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: ["R" * 20000],
        chat_create_fn=_chat, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=8, deadline_s=30, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    later = calls[-1]
    stubs = [m for m in later if isinstance(m.get("content"), str) and m["content"].startswith(STUB_PREFIX)]
    assert stubs
    assert all(m.get("tool_call_id") for m in stubs)
    assert events[-1]["type"] != "error"
    monkeypatch.setenv("CONTEXT_GUARD", "0")
    calls.clear()
    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "How does login work?"}],
        mode="ask", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: ["R" * 20000],
        chat_create_fn=_chat, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=8, deadline_s=30, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    _sse_events(_drain(agen))
    assert not any(
        isinstance(m.get("content"), str) and m["content"].startswith(STUB_PREFIX)
        for m in calls[-1]
    )
