"""SDK-boundary LLM usage metering (fail-open)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field
from decimal import Decimal
from math import ceil
from pathlib import Path
from typing import Any, Iterator

from services.pricing import UsageTokens, compute_cost, load_prices, nano_to_usd_str, catalog_model_ids_missing_price
from services.usage_context import UsageCtx, snapshot_usage_context

_log = logging.getLogger("usage_meter")

_QUEUE_MAX = 10000
_BATCH_MAX = 50
_BATCH_WAIT_S = 1.0
_SPILL_PATH = Path.home() / ".surgicalai" / "usage_spill.jsonl"
_installed: dict[str, bool] = {}
_tracking_cache: tuple[float, bool] = (0.0, True)
_no_stream_usage_models: set[str] = set()

_event_queue: queue.Queue | None = None
_worker: threading.Thread | None = None
_shutdown = threading.Event()


def _tracking_enabled() -> bool:
    global _tracking_cache
    env = os.environ.get("USAGE_TRACKING", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    if env in ("1", "true", "yes", "on"):
        return True
    now = time.monotonic()
    if now - _tracking_cache[0] < 30:
        return _tracking_cache[1]
    try:
        from database import get_setting
        val = get_setting("usage_tracking", "true").lower()
        enabled = val not in ("0", "false", "no", "off")
    except Exception:
        enabled = True
    _tracking_cache = (now, enabled)
    return enabled


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        import tiktoken  # optional
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        return max(1, ceil(len(text) / 3.5))


def _spill_append(payload: dict) -> None:
    try:
        _SPILL_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_SPILL_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, default=str) + "\n")
    except Exception:
        pass


def record(event: dict, ctx: UsageCtx | None) -> None:
    if not _tracking_enabled():
        return
    try:
        payload = dict(event)
        if ctx is not None:
            payload["session_id"] = ctx.session_id or None
            payload["user_id"] = ctx.user_id or ""
            payload["turn_id"] = ctx.turn_id or ""
            payload["purpose"] = ctx.purpose or "chat"
            payload["unattributed"] = 0
        else:
            payload["unattributed"] = 1
        if _event_queue is None:
            _spill_append(payload)
            return
        _event_queue.put_nowait(payload)
    except queue.Full:
        _spill_append(payload)
    except Exception:
        pass


def _insert_row(conn, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO llm_usage_events (
            id, session_id, turn_id, user_id, provider, model, requested_model,
            purpose, input_tokens, cache_read_tokens, cache_write_tokens,
            output_tokens, reasoning_tokens, web_search_calls,
            cost_nano_usd, price_version, rates_json, status, estimated,
            unpriced, unattributed, provider_request_id, latency_ms, service_tier
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["id"],
            row.get("session_id"),
            row.get("turn_id") or "",
            row.get("user_id") or "",
            row.get("provider") or "",
            row.get("model") or "",
            row.get("requested_model") or "",
            row.get("purpose") or "chat",
            int(row.get("input_tokens") or 0),
            int(row.get("cache_read_tokens") or 0),
            int(row.get("cache_write_tokens") or 0),
            int(row.get("output_tokens") or 0),
            int(row.get("reasoning_tokens") or 0),
            int(row.get("web_search_calls") or 0),
            row.get("cost_nano_usd"),
            row.get("price_version") or "",
            row.get("rates_json") or "{}",
            row.get("status") or "ok",
            int(row.get("estimated") or 0),
            int(row.get("unpriced") or 0),
            int(row.get("unattributed") or 0),
            row.get("provider_request_id") or "",
            row.get("latency_ms"),
            row.get("service_tier") or "",
        ),
    )


def _enrich_cost(row: dict) -> dict:
    model = row.get("model") or row.get("requested_model") or ""
    usage = UsageTokens(
        input_tokens=int(row.get("input_tokens") or 0),
        cache_read_tokens=int(row.get("cache_read_tokens") or 0),
        cache_write_tokens=int(row.get("cache_write_tokens") or 0),
        output_tokens=int(row.get("output_tokens") or 0),
        web_search_calls=int(row.get("web_search_calls") or 0),
    )
    cost = compute_cost(model, usage)
    row["cost_nano_usd"] = cost.cost_nano_usd
    row["price_version"] = cost.price_version
    row["unpriced"] = 1 if cost.unpriced else 0
    try:
        row["rates_json"] = json.dumps(cost.rates)
    except Exception:
        row["rates_json"] = "{}"
    return row


def _write_batch(batch: list[dict]) -> None:
    from database import get_db_ctx
    rows = [_enrich_cost({**b, "id": b.get("id") or str(uuid.uuid4())}) for b in batch]
    for attempt in range(5):
        try:
            with get_db_ctx() as conn:
                if not getattr(conn, "_conn", None) and hasattr(conn, "execute"):
                    try:
                        conn.execute("PRAGMA busy_timeout=5000")
                    except Exception:
                        pass
                for row in rows:
                    _insert_row(conn, row)
                conn.commit()
            return
        except Exception as e:
            if attempt == 4:
                for row in rows:
                    _spill_append(row)
                _log.warning("usage_meter batch spill after retries: %s", e)
            time.sleep(0.05 * (attempt + 1))


def _worker_loop() -> None:
    assert _event_queue is not None
    while not _shutdown.is_set():
        try:
            first = _event_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        batch = [first]
        deadline = time.monotonic() + _BATCH_WAIT_S
        while len(batch) < _BATCH_MAX:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                batch.append(_event_queue.get(timeout=rem))
            except queue.Empty:
                break
        try:
            _write_batch(batch)
        except Exception:
            for item in batch:
                _spill_append(item)
        finally:
            for _ in batch:
                _event_queue.task_done()


def _replay_spill() -> None:
    if not _SPILL_PATH.is_file():
        return
    try:
        lines = _SPILL_PATH.read_text(encoding="utf-8").splitlines()
        _SPILL_PATH.unlink(missing_ok=True)
        for line in lines:
            if not line.strip():
                continue
            try:
                record(json.loads(line), None)
            except Exception:
                pass
    except Exception:
        pass


def flush(timeout: float = 5.0) -> None:
    if _event_queue is None:
        return
    deadline = time.monotonic() + max(0.1, float(timeout))
    while time.monotonic() < deadline:
        if _event_queue.unfinished_tasks == 0:
            return
        time.sleep(0.02)


def shutdown() -> None:
    _shutdown.set()
    flush(5.0)
    if _worker and _worker.is_alive():
        _worker.join(timeout=3.0)


def diagnostics() -> dict:
    qdepth = _event_queue.qsize() if _event_queue else 0
    spill = _SPILL_PATH.stat().st_size if _SPILL_PATH.is_file() else 0
    try:
        from database import get_setting
        started = get_setting("usage_tracking_started_at", "")
    except Exception:
        started = ""
    return {
        "installed": dict(_installed),
        "queue_depth": qdepth,
        "spill_bytes": spill,
        "price_version": load_prices().get("version"),
        "usage_tracking_started_at": started,
        "tracking_enabled": _tracking_enabled(),
    }


def record_manual(
    provider: str,
    model: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    purpose: str = "manual",
    session_id: str | None = None,
    status: str = "ok",
    estimated: bool = False,
    ctx: UsageCtx | None = None,
) -> None:
    record({
        "provider": provider,
        "model": model,
        "requested_model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "status": status,
        "estimated": 1 if estimated else 0,
        "session_id": session_id,
        "purpose": purpose,
    }, ctx)


def record_gemini_chunk(chunk: Any, model: str, *, ctx: UsageCtx | None = None) -> None:
    um = getattr(chunk, "usage_metadata", None)
    if um is None:
        return
    inp = int(getattr(um, "prompt_token_count", 0) or 0)
    out = int(getattr(um, "candidates_token_count", 0) or 0)
    if inp == 0 and out == 0:
        return
    record_manual(
        "google",
        model,
        input_tokens=inp,
        output_tokens=out,
        purpose="chat",
        ctx=ctx or snapshot_usage_context(),
    )


def record_openai_response_usage(data: dict, model: str, *, purpose: str = "image") -> None:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    cached = 0
    details = usage.get("input_tokens_details")
    if isinstance(details, dict):
        cached = int(details.get("cached_tokens") or 0)
    record_manual(
        "openai",
        model,
        input_tokens=max(0, inp - cached),
        output_tokens=out,
        purpose=purpose,
        session_id=None,
        ctx=None,
    )


# ---------------------------------------------------------------------------
# Anthropic normalization + patches
# ---------------------------------------------------------------------------

def _anthropic_usage_from_snapshot(snap, partial_text: str = "") -> dict:
    u = getattr(snap, "usage", None)
    if u is None:
        est_out = estimate_tokens(partial_text)
        return {
            "input_tokens": 0,
            "output_tokens": est_out,
            "estimated": 1,
        }
    stu = getattr(u, "server_tool_use", None)
    web = 0
    if stu is not None:
        web = int(getattr(stu, "web_search_requests", 0) or 0)
    reasoning = 0
    otd = getattr(u, "output_tokens_details", None)
    if otd is not None:
        reasoning = int(getattr(otd, "reasoning_tokens", 0) or 0)
    return {
        "input_tokens": int(getattr(u, "input_tokens", 0) or 0),
        "cache_read_tokens": int(getattr(u, "cache_read_input_tokens", 0) or 0),
        "cache_write_tokens": int(getattr(u, "cache_creation_input_tokens", 0) or 0),
        "output_tokens": int(getattr(u, "output_tokens", 0) or 0),
        "reasoning_tokens": reasoning,
        "web_search_calls": web,
        "service_tier": str(getattr(u, "service_tier", "") or ""),
        "estimated": 0,
    }


def _anthropic_emit(ctx, requested_model, snap, status, partial_text="", latency_ms=None):
    if snap is None:
        return
    if hasattr(snap, "usage") and snap.usage is not None:
        usage = _anthropic_usage_from_snapshot(snap, partial_text)
    else:
        usage = {"input_tokens": 0, "output_tokens": estimate_tokens(partial_text), "estimated": 1}
    estimated = usage.pop("estimated", 0)
    tier = usage.pop("service_tier", "")
    speed = str(getattr(getattr(snap, "usage", None), "speed", "") or "")
    if tier and tier != "standard":
        estimated = 1
    if speed == "fast":
        estimated = 1
    record({
        "provider": "anthropic",
        "model": getattr(snap, "model", None) or requested_model,
        "requested_model": requested_model,
        "provider_request_id": getattr(snap, "id", "") or "",
        "status": status,
        "estimated": estimated,
        "latency_ms": latency_ms,
        "service_tier": tier,
        **usage,
    }, ctx)


class _AsyncAnthropicStreamProxy:
    def __init__(self, mgr, ctx, requested_model):
        self._mgr = mgr
        self._ctx = ctx
        self._requested_model = requested_model
        self._stream = None
        self._partial: list[str] = []
        self._recorded = False
        self._t0 = time.monotonic()

    async def __aenter__(self):
        self._stream = await self._mgr.__aenter__()
        return self._stream

    async def __aexit__(self, exc_type, exc, tb):
        status = "ok"
        if exc_type is not None:
            if exc_type is asyncio.CancelledError or exc_type is GeneratorExit:
                status = "aborted"
            else:
                status = "error"
        try:
            snap = self._stream.current_message_snapshot if self._stream else None
            if status == "ok" and snap and not getattr(snap, "stop_reason", None):
                status = "aborted"
            if not self._recorded:
                self._recorded = True
                _anthropic_emit(
                    self._ctx, self._requested_model, snap, status,
                    partial_text="".join(self._partial),
                    latency_ms=int((time.monotonic() - self._t0) * 1000),
                )
        except Exception:
            pass
        return await self._mgr.__aexit__(exc_type, exc, tb)


# ---------------------------------------------------------------------------
# OpenAI-shaped streams
# ---------------------------------------------------------------------------

def _openai_provider_from_client(client) -> str:
    try:
        host = (client.base_url.host or "").lower()
    except Exception:
        return "openai"
    if "x.ai" in host:
        return "xai"
    if "google" in host or "generativelanguage" in host:
        return "google"
    return "openai"


def _openai_usage_from_response(usage, provider: str) -> dict:
    if usage is None:
        return {"estimated": 1}
    pt = int(getattr(usage, "prompt_tokens", 0) or 0)
    ct = int(getattr(usage, "completion_tokens", 0) or 0)
    cached = 0
    ptd = getattr(usage, "prompt_tokens_details", None)
    if ptd is not None:
        cached = int(getattr(ptd, "cached_tokens", 0) or 0)
    reasoning = 0
    ctd = getattr(usage, "completion_tokens_details", None)
    if ctd is not None:
        reasoning = int(getattr(ctd, "reasoning_tokens", 0) or 0)
    return {
        "input_tokens": max(0, pt - cached),
        "cache_read_tokens": cached,
        "output_tokens": ct,
        "reasoning_tokens": reasoning,
        "estimated": 0,
    }


class _OpenAIAsyncStreamProxy:
    def __init__(self, stream, ctx, requested_model, provider, messages_hint: str = ""):
        self._stream = stream
        self._ctx = ctx
        self._requested_model = requested_model
        self._provider = provider
        self._messages_hint = messages_hint
        self._last_usage = None
        self._partial: list[str] = []
        self._recorded = False
        self._t0 = time.monotonic()
        weakref.finalize(self, self._finalize_once)

    def _finalize_once(self):
        if self._recorded:
            return
        self._recorded = True
        self._emit("aborted", estimated=True)

    def _emit(self, status: str, estimated: bool = False):
        usage = _openai_usage_from_response(self._last_usage, self._provider) if self._last_usage else None
        est = estimated or (usage or {}).get("estimated", 0)
        inp = int((usage or {}).get("input_tokens") or 0)
        out = int((usage or {}).get("output_tokens") or 0)
        if not usage or (inp == 0 and out == 0):
            est = 1
            if inp == 0:
                inp = estimate_tokens(self._messages_hint)
            if out == 0:
                out = estimate_tokens("".join(self._partial))
        record({
            "provider": self._provider,
            "model": self._requested_model,
            "requested_model": self._requested_model,
            "status": status,
            "estimated": 1 if est else 0,
            "latency_ms": int((time.monotonic() - self._t0) * 1000),
            "input_tokens": inp,
            "cache_read_tokens": int((usage or {}).get("cache_read_tokens") or 0),
            "output_tokens": out,
            "reasoning_tokens": int((usage or {}).get("reasoning_tokens") or 0),
        }, self._ctx)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            chunk = await self._stream.__anext__()
        except StopAsyncIteration:
            if not self._recorded:
                self._recorded = True
                self._emit("ok", estimated=not self._last_usage)
            raise
        if getattr(chunk, "usage", None):
            self._last_usage = chunk.usage
            if not chunk.choices:
                return await self.__anext__()
        if chunk.choices:
            d = chunk.choices[0].delta
            if getattr(d, "content", None):
                self._partial.append(d.content)
        return chunk

    def __getattr__(self, name):
        return getattr(self._stream, name)

    async def close(self):
        try:
            await self._stream.close()
        except Exception:
            pass


class _OpenAIStreamProxy:
    def __init__(self, stream, ctx, requested_model, provider, messages_hint: str = ""):
        self._stream = stream
        self._ctx = ctx
        self._requested_model = requested_model
        self._provider = provider
        self._messages_hint = messages_hint
        self._last_usage = None
        self._partial: list[str] = []
        self._recorded = False
        self._t0 = time.monotonic()
        weakref.finalize(self, self._finalize_once)

    def _finalize_once(self):
        if self._recorded:
            return
        self._recorded = True
        self._emit("aborted", estimated=True)

    def _emit(self, status: str, estimated: bool = False):
        usage = _openai_usage_from_response(self._last_usage, self._provider) if self._last_usage else None
        est = estimated or (usage or {}).get("estimated", 0)
        inp = int((usage or {}).get("input_tokens") or 0)
        out = int((usage or {}).get("output_tokens") or 0)
        if not usage or (inp == 0 and out == 0):
            est = 1
            if inp == 0:
                inp = estimate_tokens(self._messages_hint)
            if out == 0:
                out = estimate_tokens("".join(self._partial))
        record({
            "provider": self._provider,
            "model": self._requested_model,
            "requested_model": self._requested_model,
            "status": status,
            "estimated": 1 if est else 0,
            "latency_ms": int((time.monotonic() - self._t0) * 1000),
            "input_tokens": inp,
            "cache_read_tokens": int((usage or {}).get("cache_read_tokens") or 0),
            "output_tokens": out,
            "reasoning_tokens": int((usage or {}).get("reasoning_tokens") or 0),
        }, self._ctx)

    def __iter__(self):
        for chunk in self._stream:
            if getattr(chunk, "usage", None):
                self._last_usage = chunk.usage
                if not chunk.choices:
                    continue
            if chunk.choices:
                d = chunk.choices[0].delta
                if getattr(d, "content", None):
                    self._partial.append(d.content)
            yield chunk
        if not self._recorded:
            self._recorded = True
            self._emit("ok", estimated=not self._last_usage)

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def close(self):
        try:
            self._stream.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# install()
# ---------------------------------------------------------------------------

def _startup_price_check() -> None:
    try:
        from routers.settings import CLAUDE_MODELS, OPENAI_MODELS, GROK_MODELS
        ids = [m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS]
        from routers import images as images_router
        ids.extend(images_router.ALLOWED_IMAGE_MODELS)
        ids.extend(images_router.IMAGE_TOOL_MODELS.keys())
        missing = catalog_model_ids_missing_price(ids)
        if missing:
            _log.error("usage_meter missing prices for catalog models: %s", ", ".join(missing[:20]))
    except Exception as e:
        _log.warning("usage_meter price self-check skipped: %s", e)


def install(targets: dict | None = None) -> None:
    global _event_queue, _worker
    if getattr(install, "_sai_metered", False):
        return
    setattr(install, "_sai_metered", True)

    try:
        from database import get_setting, set_setting
        if not get_setting("usage_tracking_started_at", ""):
            set_setting("usage_tracking_started_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    except Exception:
        pass

    _event_queue = queue.Queue(maxsize=_QUEUE_MAX)
    _worker = threading.Thread(target=_worker_loop, name="usage-meter", daemon=True)
    _worker.start()
    _replay_spill()
    _startup_price_check()

    try:
        import anthropic
        from anthropic.resources.messages import AsyncMessages, Messages

        _orig_async_stream = AsyncMessages.stream
        _orig_sync_stream = Messages.stream

        def _async_stream(self, **kwargs):
            ctx = snapshot_usage_context()
            model = kwargs.get("model", "")
            mgr = _orig_async_stream(self, **kwargs)
            _installed["anthropic_stream"] = True
            proxy = _AsyncAnthropicStreamProxy(mgr, ctx, str(model))

            class _MgrWrapper:
                async def __aenter__(_self):
                    await proxy.__aenter__()
                    return proxy._stream

                async def __aexit__(_self, *a):
                    return await proxy.__aexit__(*a)

            return _MgrWrapper()

        def _sync_stream(self, **kwargs):
            ctx = snapshot_usage_context()
            model = kwargs.get("model", "")
            return _orig_sync_stream(self, **kwargs)  # sync path rare; minimal for v1

        AsyncMessages.stream = _async_stream
        Messages.stream = _sync_stream

        _orig_async_create = AsyncMessages.create
        _orig_sync_create = Messages.create

        async def _async_create(self, **kwargs):
            ctx = snapshot_usage_context()
            t0 = time.monotonic()
            model = str(kwargs.get("model", ""))
            resp = await _orig_async_create(self, **kwargs)
            _installed["anthropic_create"] = True
            _anthropic_emit(ctx, model, resp, "ok", latency_ms=int((time.monotonic() - t0) * 1000))
            return resp

        def _sync_create(self, **kwargs):
            ctx = snapshot_usage_context()
            t0 = time.monotonic()
            model = str(kwargs.get("model", ""))
            resp = _orig_sync_create(self, **kwargs)
            _installed["anthropic_create"] = True
            _anthropic_emit(ctx, model, resp, "ok", latency_ms=int((time.monotonic() - t0) * 1000))
            return resp

        AsyncMessages.create = _async_create
        Messages.create = _sync_create
    except Exception as e:
        _log.warning("anthropic patch failed: %s", e)

    try:
        from openai.resources.chat.completions import Completions, AsyncCompletions
        from openai.resources.responses import Responses, AsyncResponses

        _orig_chat = Completions.create
        _orig_achat = AsyncCompletions.create
        _orig_resp = Responses.create
        _orig_aresp = AsyncResponses.create

        def _messages_len(kwargs) -> str:
            try:
                return json.dumps(kwargs.get("messages") or [])[:200000]
            except Exception:
                return ""

        def _patch_chat_create(orig, is_async=False):
            def wrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                provider = _openai_provider_from_client(self._client)
                stream = bool(kwargs.get("stream", False))
                if stream:
                    inject = provider == "openai" and model not in _no_stream_usage_models
                    so = kwargs.get("stream_options")
                    if inject and so is None:
                        kwargs = {**kwargs, "stream_options": {"include_usage": True}}
                    try:
                        raw = orig(self, **kwargs)
                    except Exception as e:
                        if inject and "stream_options" in str(e).lower():
                            _no_stream_usage_models.add(model)
                            kwargs.pop("stream_options", None)
                            raw = orig(self, **kwargs)
                        else:
                            raise
                    _installed["openai_chat"] = True
                    return _OpenAIStreamProxy(raw, ctx, model, provider, _messages_len(kwargs))
                t0 = time.monotonic()
                resp = orig(self, **kwargs)
                _installed["openai_chat"] = True
                usage = _openai_usage_from_response(getattr(resp, "usage", None), provider)
                est = usage.pop("estimated", 0)
                record({
                    "provider": provider,
                    "model": getattr(resp, "model", None) or model,
                    "requested_model": model,
                    "provider_request_id": getattr(resp, "id", "") or "",
                    "status": "ok",
                    "estimated": est,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    **usage,
                }, ctx)
                return resp

            async def awrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                provider = _openai_provider_from_client(self._client)
                stream = bool(kwargs.get("stream", False))
                if stream:
                    inject = provider == "openai" and model not in _no_stream_usage_models
                    if inject and kwargs.get("stream_options") is None:
                        kwargs = {**kwargs, "stream_options": {"include_usage": True}}
                    try:
                        raw = await orig(self, **kwargs)
                    except Exception as e:
                        if inject and "stream_options" in str(e).lower():
                            _no_stream_usage_models.add(model)
                            kwargs.pop("stream_options", None)
                            raw = await orig(self, **kwargs)
                        else:
                            raise
                    _installed["openai_chat"] = True
                    return _OpenAIAsyncStreamProxy(raw, ctx, model, provider, _messages_len(kwargs))
                t0 = time.monotonic()
                resp = await orig(self, **kwargs)
                _installed["openai_chat"] = True
                usage = _openai_usage_from_response(getattr(resp, "usage", None), provider)
                est = usage.pop("estimated", 0)
                record({
                    "provider": provider,
                    "model": getattr(resp, "model", None) or model,
                    "requested_model": model,
                    "provider_request_id": getattr(resp, "id", "") or "",
                    "status": "ok",
                    "estimated": est,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                    **usage,
                }, ctx)
                return resp

            return awrapper if is_async else wrapper

        Completions.create = _patch_chat_create(_orig_chat, False)
        AsyncCompletions.create = _patch_chat_create(_orig_achat, True)

        def _patch_responses(orig, is_async=False):
            def _one(resp, ctx, model, t0):
                usage_obj = getattr(resp, "usage", None)
                inp = int(getattr(usage_obj, "input_tokens", 0) or 0) if usage_obj else 0
                out = int(getattr(usage_obj, "output_tokens", 0) or 0) if usage_obj else 0
                cached = 0
                if usage_obj:
                    itd = getattr(usage_obj, "input_tokens_details", None)
                    if itd:
                        cached = int(getattr(itd, "cached_tokens", 0) or 0)
                web = 0
                for item in getattr(resp, "output", None) or []:
                    if getattr(item, "type", "") == "web_search_call":
                        web += 1
                record({
                    "provider": "openai",
                    "model": getattr(resp, "model", None) or model,
                    "requested_model": model,
                    "status": "ok",
                    "input_tokens": max(0, inp - cached),
                    "cache_read_tokens": cached,
                    "output_tokens": out,
                    "web_search_calls": web,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                }, ctx)

            def wrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                t0 = time.monotonic()
                resp = orig(self, **kwargs)
                _installed["openai_responses"] = True
                _one(resp, ctx, model, t0)
                return resp

            async def awrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                t0 = time.monotonic()
                resp = await orig(self, **kwargs)
                _installed["openai_responses"] = True
                _one(resp, ctx, model, t0)
                return resp

            return awrapper if is_async else wrapper

        Responses.create = _patch_responses(_orig_resp, False)
        AsyncResponses.create = _patch_responses(_orig_aresp, True)
    except Exception as e:
        _log.warning("openai patch failed: %s", e)


def reprice_unpriced_rows() -> int:
    from database import get_db_ctx
    updated = 0
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT id, model, input_tokens, cache_read_tokens, cache_write_tokens, "
            "output_tokens, web_search_calls FROM llm_usage_events WHERE unpriced = 1"
        ).fetchall()
        for row in rows:
            usage = UsageTokens(
                input_tokens=row["input_tokens"],
                cache_read_tokens=row["cache_read_tokens"],
                cache_write_tokens=row["cache_write_tokens"],
                output_tokens=row["output_tokens"],
                web_search_calls=row["web_search_calls"],
            )
            cost = compute_cost(row["model"], usage)
            if cost.unpriced or cost.cost_nano_usd is None:
                continue
            conn.execute(
                "UPDATE llm_usage_events SET cost_nano_usd = ?, price_version = ?, "
                "rates_json = ?, unpriced = 0 WHERE id = ?",
                (cost.cost_nano_usd, cost.price_version, json.dumps(cost.rates), row["id"]),
            )
            updated += 1
        conn.commit()
    return updated