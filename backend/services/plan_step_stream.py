"""Forward a plan step's model tokens to the live-edit card.

The model call may run on the event loop (Claude) or in a worker thread
(GPT and Grok). ``PlanStepLive.on_text`` only stores the latest full text.
The plan loop drains that slot and feeds ``LiveEditStreamer``, which still
owns throttling and ``edit_live`` events.

Nothing here imports the pipeline, and nothing here raises into a caller.
"""
import asyncio
import threading
from typing import Callable, Optional

EDIT_TAGS = ("<surgical_edit>", "</surgical_edit>")
FILE_TAGS = ("<new_file>", "</new_file>")


def body_so_far(text: str, tags=EDIT_TAGS) -> Optional[str]:
    """Text after the open tag and before the close tag.

    Returns None until the open tag appears. A trailing close tag is not
    part of the body. Text before the open tag is ignored.
    """
    if not isinstance(text, str) or not tags or len(tags) != 2:
        return None
    open_tag, close_tag = tags
    i = text.find(open_tag)
    if i == -1:
        return None
    body = text[i + len(open_tag):]
    j = body.find(close_tag)
    return body if j == -1 else body[:j]


def _safe_log(dlog, event: str, **kwargs) -> None:
    if dlog is None:
        return
    try:
        dlog(event, **kwargs)
    except Exception:
        pass


class PlanStepLive:
    """One plan step. ``on_text`` may run on any thread. ``drain`` runs on the loop."""

    def __init__(self, live, key, kind, loop, dlog=None):
        self._live = live
        self._key = key
        self._kind = kind if kind in ("edit", "new_file") else "edit"
        self._tags = FILE_TAGS if self._kind == "new_file" else EDIT_TAGS
        self._loop = loop
        self._dlog = dlog
        self._latest = ""
        self._dirty = False
        self.opened = False

    def on_text(self, text: str) -> None:
        try:
            self._loop.call_soon_threadsafe(self._set, text)
        except Exception:
            pass

    def _set(self, text: str) -> None:
        if not isinstance(text, str):
            return
        self._latest = text
        self._dirty = True

    def drain(self) -> list:
        try:
            if not self._dirty:
                return []
            self._dirty = False
            body = body_so_far(self._latest, self._tags)
            if body is None:
                return []
            events = self._live.feed(self._key, self._kind, body) or []
            if events:
                self.opened = True
            return list(events)
        except Exception as exc:
            _safe_log(self._dlog, "plan_step_live_drain_error", error=str(exc)[:200])
            return []

    def close(self, raw_final: str) -> list:
        try:
            events = self._live.close(self._key, raw_final, kind=self._kind) or []
            return list(events)
        except Exception as exc:
            _safe_log(self._dlog, "plan_step_live_close_error", error=str(exc)[:200])
            return []

    def discard(self, reason: str) -> list:
        try:
            events = self._live.discard(self._key, reason) or []
            return list(events)
        except Exception as exc:
            _safe_log(self._dlog, "plan_step_live_discard_error", error=str(exc)[:200])
            return []


async def stream_chat_text(
    chat_create,
    client,
    model: str,
    messages: list,
    extra: Optional[dict],
    on_text: Callable[[str], None],
    timeout_s: float,
    dlog=None,
):
    """Stream one chat-completions call and return ``(text, finish_reason)``.

    ``chat_create`` is the injected client wrapper. ``stream=True`` is only
    passed here, never by the non-streaming fallback. Chunks with an empty
    ``choices`` list are skipped. A stop flag is set when this coroutine
    ends or is cancelled so a worker blocked on the next chunk can leave.
    """
    stop = threading.Event()
    kwargs = dict(extra or {})

    def _run():
        acc = ""
        finish = ""
        stream = chat_create(
            client, model=model, messages=messages, stream=True, **kwargs,
        )
        try:
            for chunk in stream:
                if stop.is_set():
                    break
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                choice = choices[0]
                delta = getattr(choice, "delta", None)
                piece = getattr(delta, "content", None) if delta is not None else None
                if piece:
                    acc += piece
                    try:
                        on_text(acc)
                    except Exception:
                        pass
                reason = getattr(choice, "finish_reason", None)
                if reason:
                    finish = reason
        finally:
            closer = getattr(stream, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        return acc, finish or "stop"

    _safe_log(
        dlog, "plan_step_stream_open",
        model=model, timeout_s=timeout_s, message_count=len(messages or []),
    )
    try:
        acc, finish = await asyncio.to_thread(_run)
    finally:
        stop.set()
    _safe_log(
        dlog, "plan_step_stream_done",
        model=model, text_len=len(acc), finish_reason=finish,
    )
    return acc, finish
