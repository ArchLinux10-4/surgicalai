"""Unit tests for usage_meter: recording, writer, proxies, abort accounting.

No network. Streams are faked with SimpleNamespace objects shaped like the SDK's.
"""
from __future__ import annotations

import asyncio
import gc
import json
import os
import queue
import sys
import threading
import time
from types import SimpleNamespace as NS

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def meter_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USAGE_TRACKING", "1")
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "usage.db"))
    db.init_db()

    import services.usage_meter as um
    from services import usage_context as uc

    monkeypatch.setattr(um, "_SPILL_PATH", tmp_path / "spill.jsonl")
    monkeypatch.setattr(um, "_BATCH_WAIT_S", 0.05)
    um._shutdown.clear()
    um._no_stream_usage_models.clear()
    um._event_queue = queue.Queue(maxsize=500)
    um._worker = threading.Thread(target=um._worker_loop, name="usage-meter-test", daemon=True)
    um._worker.start()
    uc._var.set(None)
    yield um
    um.shutdown()
    uc._var.set(None)


def rows(um, where="1=1", args=()):
    from database import get_db_ctx

    um.flush(3.0)
    with get_db_ctx() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM llm_usage_events WHERE {where} ORDER BY created_at", args
        ).fetchall()]


def chunk(text=None, usage=None, choices=True):
    ch = [NS(delta=NS(content=text))] if choices else []
    return NS(choices=ch, usage=usage)


def oai_usage(prompt=10, completion=5, cached=4, reasoning=2):
    return NS(
        prompt_tokens=prompt,
        completion_tokens=completion,
        prompt_tokens_details=NS(cached_tokens=cached),
        completion_tokens_details=NS(reasoning_tokens=reasoning),
    )


def ctx(session="sess-1", purpose="chat"):
    from services.usage_context import UsageCtx

    return UsageCtx(session_id=session, user_id="u1", turn_id="t1", purpose=purpose)


# ---------------------------------------------------------------------------
# record / writer
# ---------------------------------------------------------------------------

def test_estimate_tokens_without_tiktoken():
    from services.usage_meter import estimate_tokens

    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") >= 1


def test_record_persists_attributed_priced_row(meter_env):
    um = meter_env
    um.record({"provider": "openai", "model": "gpt-4.1", "input_tokens": 100,
               "output_tokens": 50, "status": "ok"}, ctx())
    (r,) = rows(um, "session_id = ?", ("sess-1",))
    assert r["purpose"] == "chat" and r["unattributed"] == 0
    assert r["input_tokens"] == 100 and r["output_tokens"] == 50
    assert r["cost_nano_usd"] and r["cost_nano_usd"] > 0 and r["unpriced"] == 0


def test_no_context_is_unattributed_with_null_session(meter_env):
    um = meter_env
    um.record({"provider": "openai", "model": "gpt-4.1", "input_tokens": 1, "output_tokens": 1}, None)
    (r,) = rows(um)
    assert r["session_id"] is None and r["unattributed"] == 1


def test_record_manual_image_is_sessionless_but_attributed(meter_env):
    um = meter_env
    um.record_manual("openai", "gpt-image-1", input_tokens=10, output_tokens=0,
                     purpose="image", session_id=None, unattributed=False, ctx=None)
    (r,) = rows(um, "purpose = ?", ("image",))
    assert r["session_id"] is None and r["unattributed"] == 0


def test_tracking_disabled_records_nothing(meter_env, monkeypatch):
    um = meter_env
    monkeypatch.setenv("USAGE_TRACKING", "0")
    um.record({"provider": "x", "model": "y", "input_tokens": 1, "output_tokens": 1}, ctx())
    assert rows(um) == []


def test_probe_calls_are_dropped(meter_env):
    um = meter_env
    from services.usage_context import usage_probe, snapshot_usage_context

    with usage_probe():
        um.record({"provider": "anthropic", "model": "claude-sonnet-5", "input_tokens": 9,
                   "output_tokens": 1}, snapshot_usage_context())
    assert rows(um) == []


def test_unpriced_row_then_admin_reprice(meter_env, monkeypatch, tmp_path):
    um = meter_env
    from services import pricing

    price_file = tmp_path / "prices.json"
    price_file.write_text(json.dumps({"version": "t.1", "models": {}, "prefix_rules": [], "free_prefixes": []}))
    monkeypatch.setattr(pricing, "_PRICES_PATH", price_file)
    monkeypatch.setattr(pricing, "_cache_data", None)

    um.record({"provider": "openai", "model": "brand-new-model", "input_tokens": 1_000_000,
               "output_tokens": 0}, ctx())
    (r,) = rows(um)
    assert r["unpriced"] == 1 and r["cost_nano_usd"] is None

    price_file.write_text(json.dumps({
        "version": "t.2",
        "models": {"brand-new-model": {"provider": "openai", "input": "2", "output": "8"}},
        "prefix_rules": [], "free_prefixes": [],
    }))
    monkeypatch.setattr(pricing, "_cache_data", None)
    assert um.reprice_unpriced_rows() == 1
    (r,) = rows(um)
    assert r["unpriced"] == 0 and r["cost_nano_usd"] == 2_000_000_000  # 1M tokens at $2/M
    assert r["price_version"] == "t.2"


def test_poison_row_does_not_drop_the_batch(meter_env, monkeypatch):
    um = meter_env
    real_insert = um._insert_row

    def flaky(conn, row):
        if row.get("model") == "poison":
            raise RuntimeError("bad row")
        return real_insert(conn, row)

    monkeypatch.setattr(um, "_insert_row", flaky)
    for m in ("a", "poison", "b"):
        um.record({"provider": "openai", "model": m, "input_tokens": 1, "output_tokens": 1}, ctx())
    got = {r["model"] for r in rows(um)}
    assert {"a", "b"} <= got, got
    assert "poison" not in got
    # the bad row is preserved in the spill file, not lost silently
    assert um._SPILL_PATH.exists() and "poison" in um._SPILL_PATH.read_text()


def test_spill_replay_keeps_attribution(meter_env):
    um = meter_env
    row = {"id": "spilled-1", "provider": "openai", "model": "gpt-4.1", "input_tokens": 3,
           "output_tokens": 4, "session_id": "sess-9", "user_id": "u9", "turn_id": "t9",
           "purpose": "plan", "unattributed": 0, "status": "ok"}
    um._SPILL_PATH.write_text(json.dumps(row) + "\n")
    um._replay_spill()
    (r,) = rows(um, "id = ?", ("spilled-1",))
    assert r["session_id"] == "sess-9" and r["purpose"] == "plan" and r["unattributed"] == 0
    assert not um._SPILL_PATH.exists()


def test_full_queue_spills_instead_of_blocking(meter_env):
    um = meter_env
    real = um._event_queue
    full = queue.Queue(maxsize=1)
    full.put_nowait({"x": 1})
    um._event_queue = full  # nobody drains this one
    t0 = time.monotonic()
    um.record({"provider": "openai", "model": "gpt-4.1", "input_tokens": 1, "output_tokens": 1}, ctx())
    elapsed = time.monotonic() - t0
    um._event_queue = real
    assert elapsed < 0.5
    assert um._SPILL_PATH.exists()


# ---------------------------------------------------------------------------
# OpenAI-shaped streams (sync)
# ---------------------------------------------------------------------------

def _sync_proxy(um, chunks, provider="openai", model="gpt-4.1", hint="hello " * 50):
    return um._OpenAIStreamProxy(iter(chunks), ctx(), model, provider, hint)


def test_sync_proxy_passes_chunks_and_swallows_only_usage_chunk(meter_env):
    um = meter_env
    c1, c2 = chunk("Hel"), chunk("lo")
    usage_only = chunk(choices=False, usage=oai_usage())
    out = list(_sync_proxy(um, [c1, c2, usage_only]))
    assert out == [c1, c2]  # identical objects, usage-only chunk removed
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("ok", 0)
    assert (r["input_tokens"], r["cache_read_tokens"], r["output_tokens"], r["reasoning_tokens"]) == (6, 4, 5, 2)


def test_xai_per_chunk_usage_uses_last_not_sum(meter_env):
    um = meter_env
    chunks = [chunk("a", usage=oai_usage(10, 1, 0, 0)), chunk("b", usage=oai_usage(10, 3, 0, 0)),
              chunk("c", usage=oai_usage(10, 7, 0, 0))]
    out = list(_sync_proxy(um, chunks, provider="xai", model="grok-4.5"))
    assert len(out) == 3  # chunks that carry choices are never swallowed
    (r,) = rows(um)
    assert r["provider"] == "xai" and r["input_tokens"] == 10 and r["output_tokens"] == 7


def test_normal_end_without_usage_is_estimated_never_zero(meter_env):
    um = meter_env
    list(_sync_proxy(um, [chunk("some words here " * 20)]))
    (r,) = rows(um)
    assert r["estimated"] == 1 and r["status"] == "ok"
    assert r["input_tokens"] > 0 and r["output_tokens"] > 0


def test_break_out_of_loop_records_one_aborted_row_via_finalizer(meter_env):
    um = meter_env

    def consume():
        p = _sync_proxy(um, [chunk("a" * 70), chunk("b"), chunk("c")])
        for _ in p:
            break  # abandon without closing, like a cancelled generator

    consume()
    gc.collect()
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("aborted", 1)
    assert r["output_tokens"] > 0


def test_close_then_gc_records_exactly_once(meter_env):
    um = meter_env
    inner = NS(close=lambda: None, __iter__=None)
    p = um._OpenAIStreamProxy(iter([chunk("x")]), ctx(), "gpt-4.1", "openai", "hi")
    p._stream = NS(close=lambda: None)
    p.close()
    p.close()
    del p
    gc.collect()
    assert len(rows(um)) == 1


def test_error_midstream_records_error_row_and_reraises(meter_env):
    um = meter_env

    def gen():
        yield chunk("partial text")
        raise ConnectionError("boom")

    p = um._OpenAIStreamProxy(gen(), ctx(), "gpt-4.1", "openai", "hint")
    with pytest.raises(ConnectionError):
        list(p)
    (r,) = rows(um)
    assert r["status"] == "error" and r["estimated"] == 1


def test_context_captured_at_call_time_survives_gc_in_other_context(meter_env):
    um = meter_env
    from services import usage_context as uc

    uc.set_usage_context("sess-call", "u1", purpose="agent", turn_id="t1")
    p = um._OpenAIStreamProxy(iter([chunk("hey")]), uc.snapshot_usage_context(), "gpt-4.1", "openai", "hi")
    uc._var.set(None)  # request context is gone by the time the finalizer fires
    del p
    gc.collect()
    (r,) = rows(um)
    assert r["session_id"] == "sess-call" and r["purpose"] == "agent" and r["unattributed"] == 0


def test_proxy_overhead_is_negligible(meter_env):
    um = meter_env
    chunks = [chunk("x") for _ in range(10_000)] + [chunk(choices=False, usage=oai_usage())]
    t0 = time.perf_counter()
    n = sum(1 for _ in _sync_proxy(um, chunks))
    assert n == 10_000
    assert time.perf_counter() - t0 < 1.0


def test_retries_make_separate_rows(meter_env):
    um = meter_env
    for _ in range(3):
        list(_sync_proxy(um, [chunk("x"), chunk(choices=False, usage=oai_usage())]))
    assert len(rows(um)) == 3


# ---------------------------------------------------------------------------
# OpenAI-shaped streams (async)
# ---------------------------------------------------------------------------

class AsyncFake:
    def __init__(self, chunks, then=None):
        self._chunks = list(chunks)
        self._then = then
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._chunks:
            return self._chunks.pop(0)
        if self._then:
            raise self._then
        raise StopAsyncIteration

    async def close(self):
        self.closed = True


def test_async_proxy_normal_exact_usage(meter_env):
    um = meter_env

    async def go():
        p = um._OpenAIAsyncStreamProxy(
            AsyncFake([chunk("a"), chunk(choices=False, usage=oai_usage())]), ctx(), "gpt-4.1", "openai", "hi")
        return [c async for c in p]

    assert len(asyncio.run(go())) == 1
    (r,) = rows(um)
    assert r["status"] == "ok" and r["estimated"] == 0 and r["output_tokens"] == 5


def test_async_cancel_midstream_records_one_aborted_row(meter_env):
    um = meter_env

    async def go():
        fake = AsyncFake([chunk("partial " * 30)], then=asyncio.CancelledError())
        p = um._OpenAIAsyncStreamProxy(fake, ctx(), "gpt-4.1", "openai", "hint " * 40)
        with pytest.raises(asyncio.CancelledError):
            async for _ in p:
                pass

    asyncio.run(go())
    gc.collect()
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("aborted", 1) and r["output_tokens"] > 0


def test_async_aclose_records_aborted_once(meter_env):
    um = meter_env

    async def go():
        fake = AsyncFake([chunk("x"), chunk("y")])
        p = um._OpenAIAsyncStreamProxy(fake, ctx(), "gpt-4.1", "openai", "hint")
        await p.__anext__()
        await p.close()
        await p.close()
        assert fake.closed

    asyncio.run(go())
    gc.collect()
    (r,) = rows(um)
    assert r["status"] == "aborted"


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------

def a_snap(*, text="", stop="end_turn", inp=25, out=12, cache_read=0, cache_write=0, tier="standard", speed=None):
    return NS(
        id="msg_1", model="claude-sonnet-5", stop_reason=stop,
        content=[NS(text=text)],
        usage=NS(input_tokens=inp, output_tokens=out, cache_read_input_tokens=cache_read,
                 cache_creation_input_tokens=cache_write, service_tier=tier, speed=speed,
                 server_tool_use=None, output_tokens_details=None),
    )


class FakeMgr:
    def __init__(self, snap):
        self.stream = NS(current_message_snapshot=snap)

    async def __aenter__(self):
        return self.stream

    async def __aexit__(self, *a):
        return False


def test_anthropic_normalization_cache_and_reasoning():
    from services.usage_meter import _anthropic_usage_from_snapshot

    snap = NS(usage=NS(input_tokens=10, cache_read_input_tokens=3, cache_creation_input_tokens=2,
                       output_tokens=7, server_tool_use=NS(web_search_requests=1),
                       output_tokens_details=NS(reasoning_tokens=4), service_tier="standard"))
    u = _anthropic_usage_from_snapshot(snap)
    assert (u["input_tokens"], u["cache_read_tokens"], u["cache_write_tokens"], u["output_tokens"],
            u["web_search_calls"], u["reasoning_tokens"]) == (10, 3, 2, 7, 1, 4)


def test_anthropic_stream_normal_exit_is_ok_and_exact(meter_env):
    um = meter_env

    async def go():
        mgr = FakeMgr(a_snap(text="done", cache_read=5, cache_write=2))
        p = um._AsyncAnthropicStreamProxy(mgr, ctx(), "claude-sonnet-5")
        async with p as s:
            assert s is mgr.stream  # consumers get the real stream untouched

    asyncio.run(go())
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("ok", 0)
    assert (r["input_tokens"], r["cache_read_tokens"], r["cache_write_tokens"], r["output_tokens"]) == (25, 5, 2, 12)
    assert r["provider_request_id"] == "msg_1"


def test_anthropic_cancel_keeps_exact_input_and_does_not_underreport_output(meter_env):
    um = meter_env
    partial = "word " * 400  # ~570 tokens seen, but message_delta only said 1

    async def go():
        mgr = FakeMgr(a_snap(text=partial, stop=None, inp=77, out=1))
        p = um._AsyncAnthropicStreamProxy(mgr, ctx(), "claude-sonnet-5")
        with pytest.raises(asyncio.CancelledError):
            async with p:
                raise asyncio.CancelledError()

    asyncio.run(go())
    (r,) = rows(um)
    assert (r["status"], r["estimated"]) == ("aborted", 1)
    assert r["input_tokens"] == 77
    assert r["output_tokens"] > 100


def test_anthropic_asyncio_timeout_around_stream_records_one_aborted_row(meter_env):
    um = meter_env

    class SlowMgr(FakeMgr):
        async def __aenter__(self):
            return self.stream

    async def go():
        mgr = SlowMgr(a_snap(text="partial", stop=None, inp=9, out=1))
        p = um._AsyncAnthropicStreamProxy(mgr, ctx(), "claude-sonnet-5")
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                async with p:
                    await asyncio.sleep(5)

    asyncio.run(go())
    (r,) = rows(um)
    assert r["status"] == "aborted" and r["input_tokens"] == 9


def test_anthropic_api_error_is_error_row(meter_env):
    um = meter_env

    async def go():
        mgr = FakeMgr(a_snap(text="", stop=None, inp=4, out=1))
        p = um._AsyncAnthropicStreamProxy(mgr, ctx(), "claude-sonnet-5")
        with pytest.raises(ValueError):
            async with p:
                raise ValueError("api error")

    asyncio.run(go())
    (r,) = rows(um)
    assert r["status"] == "error"


@pytest.mark.parametrize("kw", [{"tier": "priority"}, {"tier": "batch"}, {"speed": "fast"}])
def test_nonstandard_tier_or_speed_flags_estimated(meter_env, kw):
    um = meter_env
    um._anthropic_emit(ctx(), "claude-sonnet-5", a_snap(**kw), "ok")
    (r,) = rows(um)
    assert r["estimated"] == 1


def test_metering_never_raises_on_garbage_snapshot(meter_env):
    um = meter_env
    um._anthropic_emit(ctx(), "claude-sonnet-5", object(), "ok")
    um._anthropic_emit(ctx(), "claude-sonnet-5", None, "ok")
    um.record(object(), ctx())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# context propagation
# ---------------------------------------------------------------------------

def test_context_survives_asyncio_to_thread_and_create_task():
    from services import usage_context as uc

    async def go():
        uc.set_usage_context("sess-t", "u1", purpose="agent", turn_id="t1")
        in_thread = await asyncio.to_thread(uc.snapshot_usage_context)
        in_task = await asyncio.create_task(_get())
        return in_thread, in_task

    async def _get():
        return uc.snapshot_usage_context()

    a, b = asyncio.run(go())
    assert a.session_id == "sess-t" and b.session_id == "sess-t"


def test_usage_purpose_restores_after_async_generator_is_closed():
    from services import usage_context as uc

    async def go():
        uc.set_usage_context("s", "u", purpose="chat", turn_id="t")

        async def agen():
            with uc.usage_purpose("qa"):
                yield 1
                yield 2

        g = agen()
        await g.__anext__()
        assert uc.get_usage_context().purpose == "qa"
        await g.aclose()  # closes mid-purpose; must not raise (no token reset)

    asyncio.run(go())


# ---------------------------------------------------------------------------
# Image Studio (text model drives an image_generation tool)
# ---------------------------------------------------------------------------

def test_image_usage_splits_text_model_and_image_tool_rows(meter_env):
    um = meter_env
    um.record_openai_response_usage({
        "model": "gpt-5.5-2026-01-01",
        "usage": {"input_tokens": 1000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 0}},
        "tool_usage": {"image_gen": {"input_tokens": 700, "output_tokens": 4000,
                                     "input_tokens_details": {"text_tokens": 100, "image_tokens": 600}}},
    }, "gpt-image-2")
    rs = {r["model"]: r for r in rows(um, "purpose = ?", ("image",))}
    assert set(rs) == {"gpt-5.5-2026-01-01", "gpt-image-2", "gpt-image-2#image-input"}
    assert rs["gpt-image-2"]["input_tokens"] == 100 and rs["gpt-image-2"]["output_tokens"] == 4000
    assert rs["gpt-image-2#image-input"]["input_tokens"] == 600
    assert all(r["session_id"] is None and r["unattributed"] == 0 for r in rs.values())
    assert all(r["unpriced"] == 0 for r in rs.values())  # every part resolves to a verified price
    # 4000 image output tokens at $30/M = $0.12 (+ $0.0005 text input) must be in the total
    assert rs["gpt-image-2"]["cost_nano_usd"] == 120_000_000 + 500_000
    assert rs["gpt-5.5-2026-01-01"]["estimated"] == 0


def test_image_usage_without_tool_usage_is_flagged_lower_bound(meter_env):
    um = meter_env
    um.record_openai_response_usage({"model": "gpt-5.5", "usage": {"input_tokens": 10, "output_tokens": 5}},
                                    "gpt-image-2")
    (r,) = rows(um, "purpose = ?", ("image",))
    assert r["model"] == "gpt-5.5" and r["estimated"] == 1
