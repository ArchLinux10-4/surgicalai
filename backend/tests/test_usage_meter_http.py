"""Real SDK classes + httpx.MockTransport: exercises install() end to end.

The OpenAI and Anthropic clients run unmodified; only the transport is faked.
This is the test that fails loudly if an SDK upgrade changes a patched surface.
"""
from __future__ import annotations

import asyncio
import gc
import json
import os
import queue
import sys
import threading

import httpx
import pytest

try:  # anthropic >= 2 is built on httpx2 and rejects plain httpx clients
    import httpx2 as anthropic_httpx
except ImportError:  # pragma: no cover - older anthropic SDKs
    anthropic_httpx = httpx

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def metered(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USAGE_TRACKING", "1")
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "http.db"))
    db.init_db()

    import services.usage_meter as um
    from services import usage_context as uc

    monkeypatch.setattr(um, "_SPILL_PATH", tmp_path / "spill.jsonl")
    monkeypatch.setattr(um, "_BATCH_WAIT_S", 0.05)
    um._no_stream_usage_models.clear()
    um.install()
    assert um._installed == {
        "anthropic_stream": True, "anthropic_create": True,
        "openai_chat": True, "openai_responses": True,
    }
    uc.set_usage_context("sess-http", "u1", purpose="chat", turn_id="t1")
    yield um
    um.uninstall()
    uc._var.set(None)


def rows(um):
    from database import get_db_ctx

    um.flush(3.0)
    with get_db_ctx() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM llm_usage_events ORDER BY created_at").fetchall()]


# ---------------------------------------------------------------------------
# OpenAI chat completions
# ---------------------------------------------------------------------------

def _oai_chunk(content=None, usage=None, choices=True, model="gpt-4.1"):
    body = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1, "model": model,
            "choices": ([{"index": 0, "delta": {"content": content} if content else {}, "finish_reason": None}]
                        if choices else [])}
    if usage:
        body["usage"] = usage
    return "data: " + json.dumps(body) + "\n\n"


USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
         "prompt_tokens_details": {"cached_tokens": 40}, "completion_tokens_details": {"reasoning_tokens": 5}}


def _sse(parts):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(parts + ["data: [DONE]\n\n"]).encode())


def _openai_client(handler, base_url="https://api.openai.com/v1"):
    from openai import OpenAI

    return OpenAI(api_key="k", base_url=base_url, max_retries=0,
                  http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_openai_stream_injects_usage_and_consumer_never_sees_usage_chunk(metered):
    um = metered
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        # the usage chunk only arrives if include_usage was requested
        parts = [_oai_chunk("Hel"), _oai_chunk("lo")]
        if (seen["body"].get("stream_options") or {}).get("include_usage"):
            parts.append(_oai_chunk(usage=USAGE, choices=False))
        return _sse(parts)

    client = _openai_client(handler)
    chunks = list(client.chat.completions.create(model="gpt-4.1", messages=[{"role": "user", "content": "hi"}],
                                                 stream=True))
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert len(chunks) == 2 and all(c.choices for c in chunks)  # every consumer-side chunk has choices[0]
    (r,) = rows(um)
    assert (r["provider"], r["status"], r["estimated"]) == ("openai", "ok", 0)
    assert (r["input_tokens"], r["cache_read_tokens"], r["output_tokens"], r["reasoning_tokens"]) == (60, 40, 20, 5)
    assert r["session_id"] == "sess-http" and r["cost_nano_usd"] > 0


def test_openai_caller_supplied_stream_options_are_respected(metered):
    um = metered
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return _sse([_oai_chunk("x"), _oai_chunk(usage=USAGE, choices=False)])

    client = _openai_client(handler)
    list(client.chat.completions.create(model="gpt-4.1", messages=[], stream=True,
                                        stream_options={"include_usage": True}))
    assert seen["body"]["stream_options"] == {"include_usage": True}
    assert len(rows(um)) == 1


def test_xai_gets_no_stream_options_and_last_usage_wins(metered):
    um = metered
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        u1 = dict(USAGE, completion_tokens=3)
        u2 = dict(USAGE, completion_tokens=9)
        return _sse([_oai_chunk("a", usage=u1, model="grok-4.5"), _oai_chunk("b", usage=u2, model="grok-4.5")])

    client = _openai_client(handler, base_url="https://api.x.ai/v1")
    list(client.chat.completions.create(model="grok-4.5", messages=[], stream=True))
    assert "stream_options" not in seen["body"]
    (r,) = rows(um)
    assert r["provider"] == "xai" and r["output_tokens"] == 9


def test_stream_options_400_retries_without_it_and_flags_estimated(metered):
    um = metered
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append("stream_options" in body)
        if "stream_options" in body:
            return httpx.Response(400, json={"error": {"message": "Unknown parameter: 'stream_options'.",
                                                       "type": "invalid_request_error"}})
        return _sse([_oai_chunk("some text that is long enough to estimate " * 5)])

    client = _openai_client(handler)
    list(client.chat.completions.create(model="o-legacy", messages=[{"role": "user", "content": "hi"}], stream=True))
    assert calls == [True, False]
    assert "o-legacy" in um._no_stream_usage_models
    (r,) = rows(um)
    assert r["estimated"] == 1 and r["output_tokens"] > 0 and r["input_tokens"] > 0

    # remembered: the next call does not even try stream_options
    list(client.chat.completions.create(model="o-legacy", messages=[], stream=True))
    assert calls[-1] is False and len(calls) == 3


def test_client_that_stops_reading_records_one_aborted_estimated_row(metered):
    um = metered

    def handler(req):
        return _sse([_oai_chunk("word " * 50), _oai_chunk("more"), _oai_chunk("more")])

    client = _openai_client(handler)

    def consume():
        stream = client.chat.completions.create(model="gpt-4.1", messages=[{"role": "user", "content": "q" * 400}],
                                                stream=True)
        for _ in stream:
            break

    consume()
    gc.collect()
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("aborted", 1)
    assert r["input_tokens"] > 0 and r["output_tokens"] > 0


def test_openai_non_stream_usage_split(metered):
    um = metered

    def handler(req):
        return httpx.Response(200, json={
            "id": "chatcmpl-2", "object": "chat.completion", "created": 1, "model": "gpt-4.1-2025",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": USAGE})

    _openai_client(handler).chat.completions.create(model="gpt-4.1", messages=[])
    (r,) = rows(um)
    assert (r["input_tokens"], r["cache_read_tokens"], r["output_tokens"]) == (60, 40, 20)
    assert r["model"] == "gpt-4.1-2025" and r["requested_model"] == "gpt-4.1"
    assert r["provider_request_id"] == "chatcmpl-2"


def test_async_openai_stream(metered):
    um = metered
    from openai import AsyncOpenAI

    def handler(req):
        return _sse([_oai_chunk("a"), _oai_chunk(usage=USAGE, choices=False)])

    async def go():
        client = AsyncOpenAI(api_key="k", base_url="https://api.openai.com/v1", max_retries=0,
                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        stream = await client.chat.completions.create(model="gpt-4.1", messages=[], stream=True)
        return [c async for c in stream]

    assert len(asyncio.run(go())) == 1
    (r,) = rows(um)
    assert r["output_tokens"] == 20 and r["status"] == "ok"


# ---------------------------------------------------------------------------
# Responses API
# ---------------------------------------------------------------------------

def test_responses_create_counts_web_search_calls(metered):
    um = metered

    def handler(req):
        return httpx.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "gpt-4.1",
            "output": [{"type": "web_search_call", "id": "ws_1", "status": "completed"},
                       {"type": "web_search_call", "id": "ws_2", "status": "completed"},
                       {"type": "message", "id": "m1", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "hi", "annotations": []}]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 200, "output_tokens": 30, "total_tokens": 230,
                      "input_tokens_details": {"cached_tokens": 50},
                      "output_tokens_details": {"reasoning_tokens": 0}}})

    _openai_client(handler).responses.create(model="gpt-4.1", input="hi")
    (r,) = rows(um)
    assert (r["input_tokens"], r["cache_read_tokens"], r["output_tokens"], r["web_search_calls"]) == (150, 50, 30, 2)


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------

def _anthropic_events(text_parts, *, stop=True):
    ev = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 25, "output_tokens": 1, "cache_read_input_tokens": 5,
                      "cache_creation_input_tokens": 2}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
    ]
    for t in text_parts:
        ev.append(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": t}}))
    if stop:
        ev += [
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 12}}),
            ("message_stop", {"type": "message_stop"}),
        ]
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in ev).encode()


def _anthropic_client(body: bytes):
    from anthropic import AsyncAnthropic

    def handler(req):
        return anthropic_httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    return AsyncAnthropic(api_key="k", base_url="https://api.anthropic.com", max_retries=0,
                          http_client=anthropic_httpx.AsyncClient(transport=anthropic_httpx.MockTransport(handler)))


def test_anthropic_stream_full_read_exact_usage(metered):
    um = metered

    async def go():
        client = _anthropic_client(_anthropic_events(["Hel", "lo"]))
        async with client.messages.stream(model="claude-sonnet-5", max_tokens=100,
                                          messages=[{"role": "user", "content": "hi"}]) as stream:
            text = "".join([t async for t in stream.text_stream])
            final = await stream.get_final_message()
        return text, final

    text, final = asyncio.run(go())
    assert text == "Hello" and final.stop_reason == "end_turn"  # consumer behaviour unchanged
    (r,) = rows(um)
    assert (r["provider"], r["status"], r["estimated"]) == ("anthropic", "ok", 0)
    assert (r["input_tokens"], r["cache_read_tokens"], r["cache_write_tokens"], r["output_tokens"]) == (25, 5, 2, 12)
    assert r["provider_request_id"] == "msg_1" and r["cost_nano_usd"] > 0


def test_anthropic_stream_stopped_early_is_aborted_with_exact_input(metered):
    um = metered

    async def go():
        client = _anthropic_client(_anthropic_events(["word " * 300], stop=False))
        async with client.messages.stream(model="claude-sonnet-5", max_tokens=100,
                                          messages=[{"role": "user", "content": "hi"}]) as stream:
            async for _ in stream.text_stream:
                break  # user hit Stop: leave the context manager early

    asyncio.run(go())
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("aborted", 1)
    assert r["input_tokens"] == 25 and r["cache_read_tokens"] == 5
    assert r["output_tokens"] > 1


def test_anthropic_timeout_around_real_stream(metered):
    um = metered

    async def go():
        client = _anthropic_client(_anthropic_events(["word " * 300], stop=False))
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                async with client.messages.stream(model="claude-sonnet-5", max_tokens=100,
                                                  messages=[{"role": "user", "content": "hi"}]) as stream:
                    async for _ in stream.text_stream:
                        pass
                    await asyncio.sleep(5)  # stalls after the canned body ends

    asyncio.run(go())
    rs = rows(um)
    assert len(rs) == 1 and rs[0]["status"] in ("aborted", "ok")


def test_anthropic_create_non_stream(metered):
    um = metered
    from anthropic import Anthropic

    def handler(req):
        return anthropic_httpx.Response(200, json={
            "id": "msg_2", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
            "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 11, "output_tokens": 7, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}})

    client = Anthropic(api_key="k", base_url="https://api.anthropic.com", max_retries=0,
                       http_client=anthropic_httpx.Client(transport=anthropic_httpx.MockTransport(handler)))
    client.messages.create(model="claude-sonnet-5", max_tokens=10, messages=[{"role": "user", "content": "hi"}])
    (r,) = rows(um)
    assert (r["input_tokens"], r["output_tokens"], r["status"]) == (11, 7, "ok")


def test_probe_scope_is_not_metered(metered):
    um = metered
    from anthropic import Anthropic
    from services.usage_context import usage_probe

    def handler(req):
        return anthropic_httpx.Response(200, json={
            "id": "msg_3", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
            "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = Anthropic(api_key="k", base_url="https://api.anthropic.com", max_retries=0,
                       http_client=anthropic_httpx.Client(transport=anthropic_httpx.MockTransport(handler)))
    with usage_probe():
        client.messages.create(model="claude-sonnet-5", max_tokens=1, messages=[{"role": "user", "content": "ping"}])
    assert rows(um) == []


def test_uninstall_restores_sdk():
    import services.usage_meter as um
    from openai.resources.chat.completions import Completions

    orig = Completions.create
    um.install()
    assert Completions.create is not orig
    um.uninstall()
    assert Completions.create is orig


# ---------------------------------------------------------------------------
# OpenAI Responses API, stream=True (GPT Ask / Plan / Agent replies)
# ---------------------------------------------------------------------------

def _responses_sse(model="gpt-6.2-sol", in_tokens=1000, cached=400, out_tokens=30):
    def ev(etype, **body):
        return f"event: {etype}\ndata: " + json.dumps({"type": etype, **body}) + "\n\n"

    final = {
        "id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": model,
        "output": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "ok", "annotations": []}]}],
        "usage": {"input_tokens": in_tokens, "output_tokens": out_tokens, "total_tokens": in_tokens + out_tokens,
                  "input_tokens_details": {"cached_tokens": cached},
                  "output_tokens_details": {"reasoning_tokens": 0}},
    }
    parts = [
        ev("response.created", response={**final, "status": "in_progress", "output": []}),
        ev("response.output_text.delta", item_id="msg_1", output_index=0, content_index=0, delta="ok"),
        ev("response.completed", response=final),
    ]
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content="".join(parts).encode())


def test_responses_stream_records_usage_from_the_completed_event(metered):
    um = metered
    client = _openai_client(lambda req: _responses_sse())
    events = list(client.responses.create(model="gpt-6.2-sol", input="hi", stream=True))
    assert [e.type for e in events][-1] == "response.completed"  # consumer sees every event
    (r,) = rows(um)
    assert (r["provider"], r["purpose"], r["status"]) == ("openai", "chat", "ok")
    assert r["input_tokens"] == 600 and r["cache_read_tokens"] == 400 and r["output_tokens"] == 30
    assert r["session_id"] == "sess-http"


def test_responses_stream_records_once_even_when_the_consumer_keeps_reading(metered):
    um = metered
    client = _openai_client(lambda req: _responses_sse())
    stream = client.responses.create(model="gpt-6.2-sol", input="hi", stream=True)
    list(stream)
    list(stream)
    assert len(rows(um)) == 1


def test_responses_stream_works_as_a_context_manager(metered):
    um = metered
    client = _openai_client(lambda req: _responses_sse())
    with client.responses.create(model="gpt-6.2-sol", input="hi", stream=True) as stream:
        n = sum(1 for _ in stream)
    assert n == 3
    assert len(rows(um)) == 1


def test_responses_stream_dropped_early_records_nothing_rather_than_zeros(metered):
    um = metered
    client = _openai_client(lambda req: _responses_sse())
    stream = client.responses.create(model="gpt-6.2-sol", input="hi", stream=True)
    next(iter(stream))  # read one event then walk away
    assert rows(um) == []


def test_async_responses_stream_records_usage(metered):
    um = metered
    from openai import AsyncOpenAI

    async def run():
        client = AsyncOpenAI(api_key="k", base_url="https://api.openai.com/v1", max_retries=0,
                             http_client=httpx.AsyncClient(
                                 transport=httpx.MockTransport(lambda req: _responses_sse())))
        stream = await client.responses.create(model="gpt-6.2-sol", input="hi", stream=True)
        return [e async for e in stream]

    events = asyncio.run(run())
    assert events[-1].type == "response.completed"
    (r,) = rows(um)
    assert r["input_tokens"] == 600 and r["cache_read_tokens"] == 400
