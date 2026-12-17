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
_state = os.environ.get("SURGICALAI_STATE_DIR", "").strip()
_SPILL_PATH = (Path(_state) if _state else Path.home() / ".surgicalai") / "usage_spill.jsonl"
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
    if ctx is not None and ctx.purpose == "probe":
        return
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
            # Callers with no session by design (Image Studio) pass unattributed=0.
            payload["unattributed"] = payload.get("unattributed", 1)
        _enqueue(payload)
    except Exception:
        pass


def _enqueue(payload: dict) -> None:
    """Non-blocking hand-off to the writer; spill to disk if it cannot take it."""
    try:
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


def _is_lock_error(e: Exception) -> bool:
    m = str(e).lower()
    return "locked" in m or "busy" in m or "deadlock" in m or "could not serialize" in m


def _write_rows(rows: list[dict]) -> None:
    from database import get_db_ctx
    with get_db_ctx() as conn:
        if not getattr(conn, "_conn", None) and hasattr(conn, "execute"):  # plain sqlite3
            try:
                conn.execute("PRAGMA busy_timeout=5000")
            except Exception:
                pass
        for row in rows:
            _insert_row(conn, row)
        conn.commit()


def _write_batch(batch: list[dict]) -> None:
    """One transaction for the batch. If it fails, retry lock errors with backoff,
    then isolate: write rows one by one so a single bad row cannot drop the rest.
    Rows that still fail are spilled to disk, never lost silently."""
    rows = []
    for b in batch:
        try:
            rows.append(_enrich_cost({**b, "id": b.get("id") or str(uuid.uuid4())}))
        except Exception as e:
            _log.warning("usage_meter dropped unreadable event: %s", e)
            _spill_append(b)
    if not rows:
        return
    for attempt in range(4):
        try:
            _write_rows(rows)
            return
        except Exception as e:
            if not _is_lock_error(e):
                break
            time.sleep(0.05 * (attempt + 1))
    for row in rows:
        for attempt in range(5):
            try:
                _write_rows([row])
                break
            except Exception as e:
                if _is_lock_error(e) and attempt < 4:
                    time.sleep(0.05 * (attempt + 1))
                    continue
                _log.warning("usage_meter spilled one row (%s): %s", row.get("model"), e)
                _spill_append(row)
                break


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
                # Spilled rows already carry their ctx fields; do not re-attribute.
                _enqueue(json.loads(line))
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
    cache_read_tokens: int = 0,
    purpose: str = "manual",
    session_id: str | None = None,
    status: str = "ok",
    estimated: bool = False,
    unattributed: bool | None = None,
    ctx: UsageCtx | None = None,
) -> None:
    event = {
        "provider": provider,
        "model": model,
        "requested_model": model,
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "output_tokens": output_tokens,
        "status": status,
        "estimated": 1 if estimated else 0,
        "session_id": session_id,
        "purpose": purpose,
    }
    if unattributed is not None:
        event["unattributed"] = 1 if unattributed else 0
    record(event, ctx)


def record_gemini_chunk(chunk: Any, model: str, *, ctx: UsageCtx | None = None) -> None:
    um = getattr(chunk, "usage_metadata", None)
    if um is None:
        return
    prompt = int(getattr(um, "prompt_token_count", 0) or 0)
    cached = int(getattr(um, "cached_content_token_count", 0) or 0)
    # Thinking tokens are billed as output but reported separately from candidates.
    out = int(getattr(um, "candidates_token_count", 0) or 0) + int(getattr(um, "thoughts_token_count", 0) or 0)
    if prompt == 0 and out == 0:
        return
    record_manual(
        "google",
        model,
        input_tokens=max(0, prompt - cached),
        cache_read_tokens=cached,
        output_tokens=out,
        purpose="chat",
        ctx=ctx or snapshot_usage_context(),
    )


def record_openai_response_usage(data: dict, tool_model: str, *, purpose: str = "image") -> None:
    """Image Studio: a Responses call whose text model drives an image_generation tool.

    ``usage`` belongs to the top-level text model; the image tool reports its own tokens under
    ``tool_usage.image_gen``. They are billed at different rates, so they become separate rows:
    the text model, the image model (text input + image output) and ``<image model>#image-input``.
    If the response carries no ``tool_usage.image_gen`` the image cost is unknown, so the text row
    is flagged estimated (a lower bound) instead of silently implying the image was free.
    """
    if not isinstance(data, dict):
        return
    top_model = str(data.get("model") or "")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    tool = ((data.get("tool_usage") or {}).get("image_gen")) if isinstance(data.get("tool_usage"), dict) else None
    if usage and top_model:
        inp = int(usage.get("input_tokens") or 0)
        out = int(usage.get("output_tokens") or 0)
        cached = int(((usage.get("input_tokens_details") or {}).get("cached_tokens")) or 0)
        record_manual(
            "openai", top_model,
            input_tokens=max(0, inp - cached), cache_read_tokens=cached, output_tokens=out,
            purpose=purpose, session_id=None, unattributed=False,
            estimated=not isinstance(tool, dict),
            ctx=None,
        )
    if isinstance(tool, dict):
        details = tool.get("input_tokens_details") if isinstance(tool.get("input_tokens_details"), dict) else {}
        total_in = int(tool.get("input_tokens") or 0)
        img_in = int(details.get("image_tokens") or 0)
        txt_in = int(details.get("text_tokens")) if details.get("text_tokens") is not None else max(0, total_in - img_in)
        record_manual(
            "openai", tool_model,
            input_tokens=txt_in, output_tokens=int(tool.get("output_tokens") or 0),
            purpose=purpose, session_id=None, unattributed=False, ctx=None,
        )
        if img_in:
            record_manual(
                "openai", f"{tool_model}#image-input",
                input_tokens=img_in, output_tokens=0,
                purpose=purpose, session_id=None, unattributed=False, ctx=None,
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
    if status != "ok":
        # Aborted/errored: message_start gave exact input, but output is only
        # cumulative at message_delta. Never under-report below what we saw.
        seen = estimate_tokens(partial_text)
        if seen > int(usage.get("output_tokens") or 0):
            usage["output_tokens"] = seen
        estimated = 1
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


def _snap_text(snap) -> str:
    """Text + thinking collected so far in an Anthropic message snapshot."""
    parts: list[str] = []
    try:
        for block in getattr(snap, "content", None) or []:
            t = getattr(block, "text", None)
            if t:
                parts.append(t)
            th = getattr(block, "thinking", None)
            if th:
                parts.append(th)
    except Exception:
        pass
    return "".join(parts)


class _AnthropicState:
    """Record-once state shared by sync/async Anthropic stream proxies."""

    def __init__(self, ctx, requested_model):
        self.ctx = ctx
        self.requested_model = requested_model
        self.stream = None
        self.recorded = False
        self.t0 = time.monotonic()

    def emit(self, status: str) -> None:
        if self.recorded:
            return
        self.recorded = True
        try:
            snap = getattr(self.stream, "current_message_snapshot", None) if self.stream is not None else None
            if status == "ok" and snap is not None and not getattr(snap, "stop_reason", None):
                status = "aborted"
            _anthropic_emit(
                self.ctx, self.requested_model, snap, status,
                partial_text=_snap_text(snap) if snap is not None else "",
                latency_ms=int((time.monotonic() - self.t0) * 1000),
            )
        except Exception:
            pass


def _exit_status(exc_type) -> str:
    if exc_type is None:
        return "ok"
    if isinstance(exc_type, type) and issubclass(exc_type, (asyncio.CancelledError, GeneratorExit, KeyboardInterrupt)):
        return "aborted"
    return "error"


class _AsyncAnthropicStreamProxy:
    def __init__(self, mgr, ctx, requested_model):
        self._mgr = mgr
        self._state = _AnthropicState(ctx, requested_model)

    async def __aenter__(self):
        self._state.stream = await self._mgr.__aenter__()
        return self._state.stream

    async def __aexit__(self, exc_type, exc, tb):
        self._state.emit(_exit_status(exc_type))
        return await self._mgr.__aexit__(exc_type, exc, tb)


class _SyncAnthropicStreamProxy:
    def __init__(self, mgr, ctx, requested_model):
        self._mgr = mgr
        self._state = _AnthropicState(ctx, requested_model)

    def __enter__(self):
        self._state.stream = self._mgr.__enter__()
        return self._state.stream

    def __exit__(self, exc_type, exc, tb):
        self._state.emit(_exit_status(exc_type))
        return self._mgr.__exit__(exc_type, exc, tb)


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


class _OpenAIStreamState:
    """Record-once state for an OpenAI-shaped stream.

    Lives separately from the proxy so ``weakref.finalize`` can reference it
    without keeping the proxy alive (a bound method of the proxy would make
    the finalizer unreachable forever).
    """

    def __init__(self, ctx, requested_model, provider, messages_hint: str = ""):
        self.ctx = ctx
        self.requested_model = requested_model
        self.provider = provider
        self.messages_hint = messages_hint
        self.last_usage = None
        self.partial: list[str] = []
        self.recorded = False
        self.t0 = time.monotonic()

    def observe(self, chunk) -> bool:
        """Track usage/text. Returns False when the chunk must be swallowed
        (usage-only chunk with empty ``choices``)."""
        if getattr(chunk, "usage", None):
            self.last_usage = chunk.usage
        choices = getattr(chunk, "choices", None)
        if not choices:
            return not getattr(chunk, "usage", None)
        try:
            d = choices[0].delta
            c = getattr(d, "content", None)
            if c:
                self.partial.append(c)
        except Exception:
            pass
        return True

    def emit(self, status: str, estimated: bool = False) -> None:
        if self.recorded:
            return
        self.recorded = True
        try:
            usage = _openai_usage_from_response(self.last_usage, self.provider) if self.last_usage else None
            est = bool(estimated) or bool((usage or {}).get("estimated", 0))
            inp = int((usage or {}).get("input_tokens") or 0) + int((usage or {}).get("cache_read_tokens") or 0)
            out = int((usage or {}).get("output_tokens") or 0)
            if not usage or (inp == 0 and out == 0):
                est = True
                inp = estimate_tokens(self.messages_hint)
                out = estimate_tokens("".join(self.partial))
                cache_read = 0
                reasoning = 0
            else:
                cache_read = int(usage.get("cache_read_tokens") or 0)
                inp = int(usage.get("input_tokens") or 0)
                reasoning = int(usage.get("reasoning_tokens") or 0)
            record({
                "provider": self.provider,
                "model": self.requested_model,
                "requested_model": self.requested_model,
                "status": status,
                "estimated": 1 if est else 0,
                "latency_ms": int((time.monotonic() - self.t0) * 1000),
                "input_tokens": inp,
                "cache_read_tokens": cache_read,
                "output_tokens": out,
                "reasoning_tokens": reasoning,
            }, self.ctx)
        except Exception:
            pass


def _finalize_openai_state(state: _OpenAIStreamState) -> None:
    # Stream was dropped without being exhausted or closed.
    state.emit("aborted", estimated=True)


class _OpenAIAsyncStreamProxy:
    def __init__(self, stream, ctx, requested_model, provider, messages_hint: str = ""):
        self._stream = stream
        self._state = _OpenAIStreamState(ctx, requested_model, provider, messages_hint)
        f = weakref.finalize(self, _finalize_openai_state, self._state)
        f.atexit = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        st = self._state
        while True:
            try:
                chunk = await self._stream.__anext__()
            except StopAsyncIteration:
                st.emit("ok", estimated=not st.last_usage)
                raise
            except asyncio.CancelledError:
                st.emit("aborted", estimated=True)
                raise
            except BaseException:
                st.emit("error", estimated=True)
                raise
            if st.observe(chunk):
                return chunk

    def __getattr__(self, name):
        return getattr(self._stream, name)

    async def close(self):
        self._state.emit("aborted", estimated=True)
        return await self._stream.close()

    async def __aenter__(self):
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if exc_type is None:
            self._state.emit("aborted", estimated=True)  # no-op if already exhausted
        else:
            self._state.emit(_exit_status(exc_type), estimated=True)
        return await self._stream.__aexit__(exc_type, exc, tb)


class _OpenAIStreamProxy:
    def __init__(self, stream, ctx, requested_model, provider, messages_hint: str = ""):
        self._stream = stream
        self._it = None
        self._state = _OpenAIStreamState(ctx, requested_model, provider, messages_hint)
        f = weakref.finalize(self, _finalize_openai_state, self._state)
        f.atexit = False

    def __iter__(self):
        return self

    def __next__(self):
        st = self._state
        if self._it is None:
            self._it = iter(self._stream)
        while True:
            try:
                chunk = next(self._it)
            except StopIteration:
                st.emit("ok", estimated=not st.last_usage)
                raise
            except GeneratorExit:
                st.emit("aborted", estimated=True)
                raise
            except BaseException:
                st.emit("error", estimated=True)
                raise
            if st.observe(chunk):
                return chunk

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def close(self):
        self._state.emit("aborted", estimated=True)
        return self._stream.close()

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._state.emit("aborted" if exc_type is None else _exit_status(exc_type), estimated=True)
        return self._stream.__exit__(exc_type, exc, tb)


def _as_obj(value):
    """Dicts (tests, raw events) become attribute-style objects; others pass through."""
    if isinstance(value, dict):
        from types import SimpleNamespace
        return SimpleNamespace(**{k: _as_obj(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return [_as_obj(v) for v in value]
    return value


_RESPONSES_TERMINAL = ("response.completed", "response.incomplete")


def _responses_terminal_response(event):
    """The finished Response carried by a terminal stream event, else None."""
    etype = event.get("type") if isinstance(event, dict) else getattr(event, "type", "")
    if etype not in _RESPONSES_TERMINAL:
        return None
    resp = event.get("response") if isinstance(event, dict) else getattr(event, "response", None)
    return _as_obj(resp) if resp is not None else None


class _ResponsesStreamProxy:
    """Passes a Responses ``stream=True`` iterator through unchanged and
    records usage from its terminal event.

    A raw event stream has no ``.usage`` object, so the plain wrapper cannot
    see it; the finished Response arrives on ``response.completed``.
    """

    def __init__(self, stream, record_fn):
        self._stream = stream
        self._record_fn = record_fn
        self._it = None
        self._done = False

    def _observe(self, event) -> None:
        if self._done:
            return
        resp = _responses_terminal_response(event)
        if resp is not None:
            self._done = True
            try:
                self._record_fn(resp)
            except Exception:
                pass

    def __iter__(self):
        return self

    def __next__(self):
        if self._it is None:
            self._it = iter(self._stream)
        event = next(self._it)
        self._observe(event)
        return event

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def close(self):
        return self._stream.close()

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._stream.__exit__(exc_type, exc, tb)


class _ResponsesAsyncStreamProxy:
    def __init__(self, stream, record_fn, fallback: _OpenAIStreamState | None = None):
        self._stream = stream
        self._record_fn = record_fn
        self._done = False
        self._fallback = fallback

    def _observe(self, event) -> None:
        if self._done:
            return
        resp = _responses_terminal_response(event)
        if self._fallback is not None:
            if getattr(event, "type", "") == "response.output_text.delta":
                self._fallback.partial.append(getattr(event, "delta", "") or "")
            if getattr(event, "type", "") == "response.failed":
                resp = getattr(event, "response", None)
            if getattr(resp, "usage", None) is None:
                return  # No final counts. Estimate once on context exit instead.
        if resp is not None:
            self._done = True
            try:
                self._record_fn(resp)
            except Exception:
                pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        event = await self._stream.__anext__()
        self._observe(event)
        return event

    def __getattr__(self, name):
        return getattr(self._stream, name)

    async def close(self):
        return await self._stream.close()

    async def __aenter__(self):
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._fallback is not None and not self._done:
            self._done = True
            self._fallback.emit("aborted", estimated=True)
        return await self._stream.__aexit__(exc_type, exc, tb)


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


_patched: list[tuple[Any, str, Any]] = []


def _patch(cls, name: str, new) -> None:
    _patched.append((cls, name, getattr(cls, name)))
    setattr(cls, name, new)


def uninstall() -> None:
    """Restore the SDK classes (tests only)."""
    while _patched:
        cls, name, orig = _patched.pop()
        setattr(cls, name, orig)
    _installed.clear()
    setattr(install, "_sai_metered", False)
    global _event_queue, _worker
    _shutdown.set()
    if _worker is not None and _worker.is_alive():
        _worker.join(timeout=3.0)
    _worker = None
    _event_queue = None


def install(targets: dict | None = None) -> None:
    global _event_queue, _worker
    if getattr(install, "_sai_metered", False):
        return
    setattr(install, "_sai_metered", True)
    _shutdown.clear()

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
            # Must stay a plain def: the SDK's stream() returns a manager, it is not a coroutine.
            ctx = snapshot_usage_context()
            model = kwargs.get("model", "")
            return _AsyncAnthropicStreamProxy(_orig_async_stream(self, **kwargs), ctx, str(model))

        def _sync_stream(self, **kwargs):
            ctx = snapshot_usage_context()
            model = kwargs.get("model", "")
            return _SyncAnthropicStreamProxy(_orig_sync_stream(self, **kwargs), ctx, str(model))

        _patch(AsyncMessages, "stream", _async_stream)
        _patch(Messages, "stream", _sync_stream)
        _installed["anthropic_stream"] = True

        _orig_async_create = AsyncMessages.create
        _orig_sync_create = Messages.create

        async def _async_create(self, **kwargs):
            ctx = snapshot_usage_context()
            t0 = time.monotonic()
            model = str(kwargs.get("model", ""))
            resp = await _orig_async_create(self, **kwargs)
            if not kwargs.get("stream"):  # raw streams carry no .usage; nothing in the repo uses them
                _anthropic_emit(ctx, model, resp, "ok", latency_ms=int((time.monotonic() - t0) * 1000))
            return resp

        def _sync_create(self, **kwargs):
            ctx = snapshot_usage_context()
            t0 = time.monotonic()
            model = str(kwargs.get("model", ""))
            resp = _orig_sync_create(self, **kwargs)
            if not kwargs.get("stream"):
                _anthropic_emit(ctx, model, resp, "ok", latency_ms=int((time.monotonic() - t0) * 1000))
            return resp

        _patch(AsyncMessages, "create", _async_create)
        _patch(Messages, "create", _sync_create)
        _installed["anthropic_create"] = True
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

        _patch(Completions, "create", _patch_chat_create(_orig_chat, False))
        _patch(AsyncCompletions, "create", _patch_chat_create(_orig_achat, True))
        _installed["openai_chat"] = True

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
                extra = {}
                if ctx and ctx.purpose == "prompt_engineer":
                    details = getattr(usage_obj, "output_tokens_details", None)
                    # Reasoning is a subset of billed output, never add it twice.
                    extra["reasoning_tokens"] = int(getattr(details, "reasoning_tokens", 0) or 0)
                    extra["provider_request_id"] = getattr(resp, "id", "") or ""
                record({
                    "provider": "openai",
                    "model": getattr(resp, "model", None) or model,
                    "requested_model": model,
                    "status": "error" if extra and getattr(resp, "status", None) == "failed" else "ok",
                    **extra,
                    "input_tokens": max(0, inp - cached),
                    "cache_read_tokens": cached,
                    "output_tokens": out,
                    "web_search_calls": web,
                    "latency_ms": int((time.monotonic() - t0) * 1000),
                }, ctx)

            def _is_finished(resp) -> bool:
                return isinstance(getattr(resp, "output", None), (list, tuple))

            def wrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                t0 = time.monotonic()
                resp = orig(self, **kwargs)
                if kwargs.get("stream") and not _is_finished(resp):
                    # A live event stream has no .usage; read it off the
                    # terminal response.completed event instead.
                    return _ResponsesStreamProxy(
                        resp, lambda r: _one(r, ctx, model, t0))
                _one(resp, ctx, model, t0)
                return resp

            async def awrapper(self, **kwargs):
                ctx = snapshot_usage_context()
                model = str(kwargs.get("model", ""))
                t0 = time.monotonic()
                resp = await orig(self, **kwargs)
                if kwargs.get("stream") and not _is_finished(resp):
                    # Only the one-turn draft editor opts into estimated spend
                    # on Stop/timeout. Other Responses consumers are unchanged.
                    fallback = None
                    if ctx and ctx.purpose == "prompt_engineer":
                        source = kwargs.get('input', '')
                        if isinstance(source, list):
                            # Without final usage, estimate text only. Base64 is not billed as text.
                            source = '\n'.join(part['text'] for msg in source for part in msg['content']
                                               if part['type'] == 'input_text')
                        hint = f"{kwargs.get('instructions', '')}\n{source}"
                        fallback = _OpenAIStreamState(ctx, model, "openai", hint)
                    return _ResponsesAsyncStreamProxy(
                        resp, lambda r: _one(r, ctx, model, t0), fallback)
                _one(resp, ctx, model, t0)
                return resp

            return awrapper if is_async else wrapper

        _patch(Responses, "create", _patch_responses(_orig_resp, False))
        _patch(AsyncResponses, "create", _patch_responses(_orig_aresp, True))
        _installed["openai_responses"] = True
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