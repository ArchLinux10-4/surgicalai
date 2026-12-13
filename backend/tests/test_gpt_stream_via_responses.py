"""GPT Ask/Plan stream+tools routes through the Responses shim (one-chunk stream)."""
from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.gpt_reasoning import (
    _convert_messages_to_responses_input,
    _adapt_response,
    responses_create,
    shim_as_stream,
)
from services.grok_agent_tools import StreamedToolCallAccumulator, translate_tool_calls


class _Fn:
    def __init__(self, name=None, arguments=None):
        self.name = name
        self.arguments = arguments


class _TCDelta:
    def __init__(self, index, id=None, name=None, arguments=None):
        self.index = index
        self.id = id
        self.function = _Fn(name, arguments)


def _drain(agen):
    async def _run():
        return [x async for x in agen]
    return asyncio.run(_run())


def _sse_events(chunks_yielded):
    return [json.loads(c[6:]) for c in chunks_yielded]


def test_shim_as_stream_feeds_accumulator_and_translate():
    class _Part:
        type = "output_text"
        text = "hi"

    class _MsgItem:
        type = "message"
        content = [_Part()]

    class _FcItem:
        type = "function_call"
        call_id = "c1"
        name = "request_search"
        arguments = '{"terms":["x"]}'

    class _Resp:
        id = "r1"
        status = "completed"
        output = [_MsgItem(), _FcItem()]
        incomplete_details = None

    shim = _adapt_response(_Resp(), lambda *a, **k: None, model="gpt-6.2-sol")
    chunk = next(shim_as_stream(shim))
    acc = StreamedToolCallAccumulator()
    acc.add_delta(chunk.choices[0].delta.tool_calls)
    calls = acc.finalize()
    translated = translate_tool_calls(calls)
    assert calls[0]["id"] == "c1"
    assert calls[0]["name"] == "request_search"
    assert json.loads(calls[0]["arguments"])["terms"] == ["x"]
    assert translated.context_request and translated.context_request[0] == "search"


def test_shim_as_stream_text_only_and_length_finish():
    class _Part:
        type = "output_text"
        text = "answer"

    class _MsgItem:
        type = "message"
        content = [_Part()]

    class _Resp:
        id = "r1"
        status = "incomplete"
        output = [_MsgItem()]
        incomplete_details = type("D", (), {"reason": "max_output_tokens"})()

    shim = _adapt_response(_Resp(), lambda *a, **k: None, model="gpt-5.5")
    chunk = next(shim_as_stream(shim))
    assert chunk.choices[0].delta.content == "answer"
    assert chunk.choices[0].finish_reason == "length"


def test_reasoning_items_exclude_none_on_capture():
    class _Reason:
        type = "reasoning"

        def model_dump(self, exclude_none=False):
            if exclude_none:
                return {"type": "reasoning", "id": "ri_1", "summary": []}
            return {"type": "reasoning", "id": "ri_1", "summary": [], "async_": None}

    class _Fc:
        type = "function_call"
        call_id = "c1"
        name = "t"
        arguments = "{}"

    class _Resp:
        id = "r1"
        status = "completed"
        output = [_Reason(), _Fc()]
        incomplete_details = None

    shim = _adapt_response(_Resp(), lambda *a, **k: None, model="gpt-6.2-sol")
    items = shim.choices[0].message.reasoning_items
    assert items and "async_" not in items[0] and None not in items[0].values()


def test_replay_converter_order_and_strip_internal_keys():
    dlog = lambda *a, **k: None
    msgs = [{
        "role": "assistant",
        "content": "",
        "reasoning_items": [{"type": "reasoning", "id": "ri", "summary": []}],
        "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "t", "arguments": "{}"},
        }],
    }, {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    items = _convert_messages_to_responses_input(msgs, dlog)
    types = [x.get("type") or x.get("role") for x in items]
    assert types[:3] == ["reasoning", "function_call", "function_call_output"]

    from services.pipeline import _strip_internal_keys
    stripped = _strip_internal_keys(msgs)
    assert "reasoning_items" not in stripped[0]


def test_screenshot_vision_parts_remap_to_input_text_and_input_image():
    """Chat Completions vision parts must not reach Responses as type=text."""
    dlog = lambda *a, **k: None
    data_url = "data:image/jpeg;base64,/9j/4AAQ"
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "see the app"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "screenshot_app", "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": "c1",
         "content": "Screenshot of the SurgicalAI UI the user is looking at."},
        # Exact shape natural_pipeline injects after screenshot_app
        {"role": "user", "content": [
            {"type": "text", "text": "Screenshot of the SurgicalAI UI the user is looking at."},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]},
    ]
    items = _convert_messages_to_responses_input(msgs, dlog)
    assert items is not None
    vision = items[-1]
    assert vision["role"] == "user"
    types = [p["type"] for p in vision["content"]]
    assert types == ["input_text", "input_image"]
    assert "text" not in types and "image_url" not in types
    assert vision["content"][1]["image_url"] == data_url


class _Completions:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("stream"):
            class _Delta:
                content = "ok"
                tool_calls = None

            class _Choice:
                delta = _Delta()
                finish_reason = "stop"

            class _Chunk:
                choices = [_Choice()]

            return iter([_Chunk()])

        class _Msg:
            content = "ok"
            tool_calls = None

        class _Choice:
            message = _Msg()
            finish_reason = "stop"

        class _Resp:
            choices = [_Choice()]

        return _Resp()


class _Responses:
    def __init__(self, fail_first=False):
        self.calls = []
        self.fail_first = fail_first
        self._n = 0

    def create(self, **kw):
        self.calls.append(kw)
        self._n += 1
        inp = kw.get("input") or []
        has_tool_output = any(
            isinstance(x, dict) and x.get("type") == "function_call_output" for x in inp
        )
        if has_tool_output:
            class _Part:
                type = "output_text"
                text = "The answer is 42."

            class _Item:
                type = "message"
                content = [_Part()]

            output = [_Item()]
        else:
            class _FC:
                type = "function_call"
                call_id = "call_1"
                name = "request_search"
                arguments = '{"terms":["x"]}'

            output = [_FC()]
        return type("_Resp", (), {"id": "r1", "status": "completed",
                                   "output": output, "incomplete_details": None})()


class _Client:
    def __init__(self):
        self.chat = type("C", (), {"completions": _Completions()})()
        self.responses = _Responses()


def test_gpt62_sol_stream_tools_sends_configured_effort_not_none():
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:
        pytest.skip(f"dependency unavailable: {exc}")
    client = _Client()
    list(p._chat_create(
        client, "gpt-6-sol", [{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "t", "description": "d",
                "parameters": {"type": "object", "properties": {}}}}],
        stream=True,
    ))
    assert client.responses.calls
    assert client.responses.calls[0]["reasoning"] == {"effort": "low"}


def test_responses_billing_error_propagates_for_responses_only_model():
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:
        pytest.skip(f"dependency unavailable: {exc}")

    class _BillingClient:
        def __init__(self):
            self.chat = type("C", (), {"completions": _Completions()})()
            self.responses = self

        def create(self, **kw):
            raise RuntimeError("429 insufficient_quota billing")

    from services.gpt_retry import GPTBillingCapError

    with pytest.raises(GPTBillingCapError, match="billing"):
        list(p._chat_create(
            _BillingClient(), "gpt-6.2-sol", [{"role": "user", "content": "hi"}],
            tools=[{"type": "function", "function": {"name": "t", "description": "d",
                    "parameters": {"type": "object", "properties": {}}}}],
            stream=True,
        ))


def test_strip_and_retry_when_responses_returns_none(monkeypatch):
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:
        pytest.skip(f"dependency unavailable: {exc}")
    from services import gpt_reasoning as gr

    attempts = {"n": 0}
    real = gr.responses_stream

    def _wrapped(client, model, messages, kwargs, retry_fn, dlog, raise_api_errors=False):
        attempts["n"] += 1
        if attempts["n"] == 1:
            assert p._has_internal_keys(messages)
            return None
        return real(client, model, messages, kwargs, retry_fn, dlog,
                    raise_api_errors=raise_api_errors)

    monkeypatch.setattr(gr, "responses_stream", _wrapped)
    client = _Client()
    tools = [{"type": "function", "function": {"name": "t", "description": "d",
            "parameters": {"type": "object", "properties": {}}}}]
    msgs = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "reasoning_items": [{"type": "reasoning", "id": "r"}],
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    list(p._chat_create(client, "gpt-6.2-sol", msgs, tools=tools, stream=True))
    assert attempts["n"] == 2
    assert client.responses.calls


def test_effort_none_stream_falls_back_to_chat_with_none(monkeypatch):
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:
        pytest.skip(f"dependency unavailable: {exc}")
    from services import gpt_reasoning as gr

    monkeypatch.setattr(gr, "responses_stream", lambda *a, **k: None)
    client = _Client()
    tools = [{"type": "function", "function": {"name": "t", "description": "d",
            "parameters": {"type": "object", "properties": {}}}}]
    list(p._chat_create(client, "gpt-5.5", [{"role": "user", "content": "hi"}],
                        tools=tools, stream=True))
    assert client.chat.completions.calls
    assert client.chat.completions.calls[0]["reasoning_effort"] == "none"


def test_ask_loop_two_rounds_gpt62_sol_via_responses():
    from services import grok_ask_plan_native as gapn
    import services.pipeline as pipe

    client = _Client()
    call_log = []

    def _fake_execute_tool_round(*, sr_match, fr_match, gr_match, **_kw):
        assert sr_match is not None
        return ["search hit"]

    def _chat_create_fn(client_obj, model=None, messages=None, temperature=None, **kw):
        call_log.append({"messages": list(messages), **kw})
        return pipe._chat_create(client_obj, model, messages, temperature=temperature, **kw)

    agen = gapn.run_grok_ask_plan_native_stream(
        client=client,
        chat_model="gpt-6.2-sol",
        all_messages=[
            {"role": "system", "content": "You are SurgicalAI."},
            {"role": "user", "content": "Find x"},
        ],
        mode="ask",
        gh_nat_enabled=False,
        gh_known_repos=[],
        symbol_maps_by_name={},
        file_content_lookup={},
        execute_tool_round_fn=_fake_execute_tool_round,
        chat_create_fn=_chat_create_fn,
        iter_chunks_fn=lambda stream, **k: iter(stream),
        max_rounds=24,
        deadline_s=480,
        session_id="s", user_id="u", dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    assert len(client.responses.calls) == 2
    round2_input = client.responses.calls[1]["input"]
    assert any(x.get("type") == "function_call_output" for x in round2_input if isinstance(x, dict))
    tokens = [e for e in events if e.get("type") == "token"]
    assert tokens and "42" in tokens[-1]["content"]


def _ns(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(**kw)


def test_responses_text_deltas_stay_separate_chunks():
    try:
        import services.pipeline as p
    except ModuleNotFoundError as exc:
        pytest.skip(f"dependency unavailable: {exc}")

    class _StreamResponses:
        def __init__(self):
            self.calls = []

        def create(self, **kw):
            self.calls.append(kw)
            completed = _ns(
                id="r1", status="completed", incomplete_details=None,
                output=[_ns(type="message", content=[_ns(type="output_text", text="The answer")])],
            )
            return iter([
                _ns(type="response.output_text.delta", delta="The "),
                _ns(type="response.output_text.delta", delta="answer"),
                _ns(type="response.completed", response=completed),
            ])

    class _Client:
        def __init__(self):
            self.chat = type("C", (), {"completions": _Completions()})()
            self.responses = _StreamResponses()

    client = _Client()
    tools = [{"type": "function", "function": {"name": "t", "description": "d",
            "parameters": {"type": "object", "properties": {}}}}]
    chunks = list(p._chat_create(
        client, "gpt-6.2-sol", [{"role": "user", "content": "hi"}],
        tools=tools, stream=True,
    ))
    assert client.responses.calls[0]["stream"] is True
    texts = [c.choices[0].delta.content for c in chunks if c.choices[0].delta.content]
    assert texts == ["The ", "answer"]
    assert chunks[-1].choices[0].finish_reason == "stop"
    assert chunks[-1].choices[0].delta.content is None


def test_responses_tool_argument_deltas_accumulate():
    from services.gpt_reasoning import _iter_response_events

    events = [
        _ns(type="response.output_item.added", output_index=0, item=_ns(
            type="function_call", call_id="c1", name="request_search", arguments="")),
        _ns(type="response.function_call_arguments.delta", output_index=0, delta='{"terms":'),
        _ns(type="response.function_call_arguments.delta", output_index=0, delta='["x"]}'),
        _ns(type="response.completed", response=_ns(
            id="r1", status="completed", incomplete_details=None, output=[])),
    ]
    chunks = list(_iter_response_events(events, lambda *a, **k: None, model="gpt-6.2-sol"))
    acc = StreamedToolCallAccumulator()
    for chunk in chunks:
        calls = chunk.choices[0].delta.tool_calls
        if calls:
            acc.add_delta(calls)
    finalized = acc.finalize()
    translated = translate_tool_calls(finalized)
    assert finalized[0]["id"] == "c1"
    assert finalized[0]["name"] == "request_search"
    assert json.loads(finalized[0]["arguments"])["terms"] == ["x"]
    assert translated.context_request and translated.context_request[0] == "search"
    assert chunks[-1].choices[0].finish_reason == "tool_calls"
    assert chunks[-1].choices[0].delta.tool_calls is None


def test_responses_incomplete_max_tokens_finish_length():
    from services.gpt_reasoning import _iter_response_events

    events = [
        _ns(type="response.output_text.delta", delta="partial"),
        _ns(type="response.incomplete", response=_ns(
            id="r1", status="incomplete",
            incomplete_details=_ns(reason="max_output_tokens"),
            output=[_ns(type="message", content=[_ns(type="output_text", text="partial")])],
        )),
    ]
    chunks = list(_iter_response_events(events, lambda *a, **k: None, model="gpt-6.2-sol"))
    assert chunks[0].choices[0].delta.content == "partial"
    assert chunks[-1].choices[0].finish_reason == "length"
    assert chunks[-1].choices[0].delta.content is None