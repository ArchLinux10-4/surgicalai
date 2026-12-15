"""
Ask/Plan mode tool-loop test (search_request / file_request).

Evidence for this fix: run_chat_stream (used by Ask/Plan mode) had zero
tag-handling for ANY model, so Claude could never search the codebase or
pull a full file when answering a question — it only saw a 300-line
preview of one file. This test proves the new bounded tool-round loop
(reusing the proven _resolve_search_multifile / _parse_filereq_content
helpers from the Edit pipeline) actually executes a search_request,
feeds results back to the model, and emits a clean final answer with no
raw tag markup — using a fully mocked Anthropic client (no live API call).
"""
import json
import sys
import types
import pytest

sys.path.insert(0, ".")

from services import pipeline


class _FakeEvent:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


class _FakeDelta:
    def __init__(self, text=None, thinking=None):
        self.text = text
        self.thinking = thinking


def _text_events(text):
    """Simulate a Claude stream emitting one big text delta then stopping."""
    return [
        _FakeEvent("content_block_delta", delta=_FakeDelta(text=text)),
        _FakeEvent("content_block_stop"),
    ]


class _FakeStreamCtx:
    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._events:
            yield e


class _FakeMessages:
    def __init__(self, rounds):
        self._rounds = list(rounds)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        events = self._rounds.pop(0)
        return _FakeStreamCtx(events)


class _FakeClient:
    def __init__(self, rounds):
        self.messages = _FakeMessages(rounds)


async def _collect(agen):
    out = []
    async for chunk in agen:
        assert chunk.startswith("data: ")
        out.append(json.loads(chunk[6:]))
    return out


@pytest.mark.asyncio
async def test_ask_plan_search_request_round_trip(monkeypatch):
    session_files = [
        {"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"},
        {"filename": "main.py", "content": "from utils import compute_total\n\ndef run():\n    return compute_total([1, 2, 3])\n"},
    ]

    round1_text = '<search_request>{"terms": ["compute_total"]}</search_request>'
    round2_text = "compute_total sums a list of items. No tags here."

    fake_client = _FakeClient([_text_events(round1_text), _text_events(round2_text)])

    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: fake_client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="claude-fake-model",
        user_id="",
        session_id="test-session-123",
        session_files=session_files,
    ))

    # Two model calls happened: initial + one tool round.
    assert len(fake_client.messages.calls) == 2

    # Second call's messages must include the tool (search) results, proving
    # the search was actually executed and fed back — not just dropped.
    second_call_msgs = fake_client.messages.calls[1]["messages"]
    joined = json.dumps(second_call_msgs)
    assert "Search results for" in joined
    assert "compute_total" in joined

    # Final token event must be clean prose with no raw tag markup leaked
    # to the user, and must not contain the round-1 tag text.
    token_events = [e for e in events if e.get("type") == "token"]
    assert token_events, "expected at least one token event"
    final_text = "".join(e["content"] for e in token_events)
    assert "<search_request>" not in final_text
    assert "compute_total sums a list" in final_text

    # Progress event shown to the user while the tool round executes.
    assert any(e.get("type") == "progress" for e in events)

    # Stream must always end with a done event.
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_ask_plan_gpt_search_request_round_trip(monkeypatch):
    """GPT Ask/Plan runs the NATIVE tool loop (grok_ask_plan_native, routed in
    chat_stream.run_chat_stream), not the XML tag loop Claude/Gemini use.
    Round 1 is a native ``request_search`` tool call; the loop must execute
    it against the session files, feed the result back as a ``role: tool``
    message, and stream the round-2 answer with no raw markup."""
    session_files = [
        {"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"},
        {"filename": "main.py", "content": "from utils import compute_total\n\ndef run():\n    return compute_total([1, 2, 3])\n"},
    ]

    class _Fn:
        def __init__(self, name=None, arguments=None):
            self.name = name
            self.arguments = arguments

    class _TCDelta:
        def __init__(self, index, id=None, name=None, arguments=None):
            self.index = index
            self.id = id
            self.function = _Fn(name, arguments)

    class _Delta:
        def __init__(self, content=None, tool_calls=None):
            self.content = content
            self.tool_calls = tool_calls
            self.reasoning_content = None

    class _Choice:
        def __init__(self, delta=None, finish_reason=None):
            self.delta = delta
            self.finish_reason = finish_reason

    class _Chunk:
        def __init__(self, delta=None, finish_reason=None):
            self.choices = [_Choice(delta, finish_reason)]

    round1 = [
        _Chunk(_Delta(tool_calls=[_TCDelta(
            0, id="call_1", name="request_search",
            arguments=json.dumps({"terms": ["compute_total"], "reason": "find it"}),
        )])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round2 = [
        _Chunk(_Delta(content="compute_total sums a list of items.")),
        _Chunk(finish_reason="stop"),
    ]
    rounds = [round1, round2]
    calls = []

    def _fake_chat_create(client, model=None, messages=None, **kwargs):
        calls.append({"messages": list(messages), "tools": kwargs.get("tools")})
        return iter(rounds[len(calls) - 1])

    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_client_for_model", lambda model, user_id="", session_id="": object())
    monkeypatch.setattr(pipeline, "_chat_create", _fake_chat_create)

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="gpt-4.1",
        user_id="",
        session_id="test-session-gpt",
        session_files=session_files,
    ))

    # Two model calls: the tool call, then the answer.
    assert len(calls) == 2
    tool_names = {t["function"]["name"] for t in calls[0]["tools"]}
    assert "request_search" in tool_names
    assert not tool_names & {"write_surgical_edit", "write_new_file", "write_edit_plan"}
    # The search really ran against the session files and came back as a tool message.
    tool_msgs = [m for m in calls[1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs, "expected the search result fed back as a tool message"
    assert "compute_total" in json.dumps(tool_msgs)

    token_events = [e for e in events if e.get("type") == "token"]
    assert token_events, "expected at least one token event"
    final_text = "".join(e["content"] for e in token_events)
    assert "<search_request>" not in final_text
    assert "compute_total sums a list" in final_text
    assert any(e.get("type") == "progress" for e in events)
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_ask_plan_ollama_unchanged(monkeypatch):
    """Ollama is the one deliberate exclusion (it runs a fully separate
    offline streaming path that never reaches the tag protocol either
    way). This proves the exclusion and the legacy behavior are both
    still exactly what they were before this patch, even when
    session_files is supplied."""
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: True)

    captured = {}

    class _FakeResp:
        def iter_lines(self):
            return iter([json.dumps({"message": {"content": "plain ollama answer, no tools"}})])

    class _FakeStreamCtx:
        def __enter__(self):
            return _FakeResp()

        def __exit__(self, *a):
            return False

    def _fake_httpx_stream(method, url, json=None, timeout=None):
        captured["messages"] = json["messages"]
        return _FakeStreamCtx()

    monkeypatch.setattr(pipeline.httpx, "stream", _fake_httpx_stream)

    session_files = [{"filename": "a.py", "content": "x = 1\n"}]

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "hi"}],
        model="ollama:qwen2.5-coder:7b",
        user_id="",
        session_id="s-ollama",
        session_files=session_files,
    ))

    system_msg = next(m["content"] for m in captured["messages"] if m["role"] == "system")
    assert "search_request" not in system_msg
    assert "Session Files (index only)" not in system_msg
    assert any(e.get("type") == "token" and "plain ollama answer" in e.get("content", "") for e in events)


_PLAN_ID = "11111111-2222-4333-8444-555555555555"
_PLAN_LINE = f'- [Billing retries](#plan/{_PLAN_ID}) · chat "Billing" · updated today · 1/3 steps done'


def _enable_plans(monkeypatch):
    monkeypatch.setattr("services.plan_search.user_has_plans", lambda user_id: True)
    monkeypatch.setattr("services.plan_search.execute_plans_request", lambda user_id, req: _PLAN_LINE)


@pytest.mark.asyncio
async def test_ask_plan_claude_plans_request_records_a_row_with_hits(monkeypatch):
    """Proven gap: Ask and Plan ran the lookup but never recorded a plans row, so
    the app had nothing to draw an Open plan card from."""
    _enable_plans(monkeypatch)
    fake_client = _FakeClient([
        _text_events('<plans_request>{"action":"search","query":"billing"}</plans_request>'),
        _text_events("It is the Billing retries plan."),
    ])
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: fake_client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "find my billing plan"}],
        model="claude-fake-model", user_id="u1", session_id="s1", session_files=[],
    ))

    assert _PLAN_ID in json.dumps(fake_client.messages.calls[1]["messages"])
    starts = [e for e in events if e.get("type") == "tool_activity" and e.get("phase") == "start"]
    ends = [e for e in events if e.get("type") == "tool_activity" and e.get("phase") == "end"]
    assert len(starts) == 1 and starts[0]["kind"] == "plans"
    assert len(ends) == 1 and ends[0]["id"] == starts[0]["id"]
    assert ends[0]["plans"][0]["id"] == _PLAN_ID
