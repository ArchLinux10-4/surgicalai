"""Client-side context window guard.

Clears old, re-fetchable tool results before a multi-turn loop overflows.
Provider capacities are packaged; optional user budgets come from settings.
The fitter fails open: a bug here returns the caller's messages unchanged.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

STUB_PREFIX = "[Earlier tool result removed to save context"
IMAGE_BLOCK_CHARS = 6000
_IMAGE_TYPES = frozenset({"image", "image_url", "document"})
_MIN_FREE_TOKENS = 5000
_FALLBACK_RESERVE = 64000
_DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "context_windows.json"


@dataclass(frozen=True)
class Limits:
    window: int
    usable: int
    trigger: int
    hard: int
    known: bool


@dataclass(frozen=True)
class FitResult:
    messages: list
    acted: bool
    cleared: int
    freed_tokens: int
    est_before: int
    est_after: int
    trigger: int
    hard: int
    hard_stop: bool
    known_window: bool


def guard_mode() -> str:
    """``CONTEXT_GUARD``: ``0`` off, ``log`` dry-run, ``1`` act. Default ``1``."""
    raw = (os.environ.get("CONTEXT_GUARD") or "1").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return "0"
    if raw in ("1", "on", "true", "yes"):
        return "1"
    return "log"


@lru_cache(maxsize=1)
def _load() -> dict:
    with _DATA_PATH.open(encoding="utf-8") as fh:
        doc = json.load(fh)
    if not isinstance(doc, dict):
        raise ValueError("context_windows.json must be an object")
    return doc


def _documented_model_id(model: str, models: dict) -> str:
    mid = (model or "").strip()
    if mid in models:
        return mid
    return max((key for key in models if key and mid.startswith(key + "-")), key=len, default="")


def context_window(model: str) -> tuple[int, bool]:
    """Return provider capacity, or the conservative default for an unknown model."""
    doc = _load()
    models = doc.get("models") or {}
    defaults = doc.get("default_tokens") or {}
    mid = _documented_model_id(model, models)
    if mid:
        return int(models[mid]), True
    if (model or "").strip().lower().startswith("claude"):
        return int(defaults.get("claude", 200000)), False
    return int(defaults.get("other", 128000)), False


def _reserve_output(model: str, max_output: int | None) -> int:
    if max_output is not None:
        try:
            return max(0, int(max_output))
        except (TypeError, ValueError):
            return _FALLBACK_RESERVE
    try:
        from services.pipeline.model_caps import _max_output_tokens
        return max(0, int(_max_output_tokens(model)))
    except Exception:
        return _FALLBACK_RESERVE


def _budget_floor(reserved_output: int) -> int:
    # SurgicalAI policy, not a provider spec. Leave at least one minimum
    # useful trim's worth of input before the usual 50% trim threshold.
    return reserved_output + 2 * _MIN_FREE_TOKENS


@lru_cache(maxsize=128)
def context_budget_bounds(model: str) -> tuple[int, int] | None:
    """(App minimum, provider maximum), for exact documented IDs only."""
    maximum = (_load().get("models") or {}).get(model)
    if maximum is None:
        return None
    floor = _budget_floor(_reserve_output(model, None))
    return (floor, int(maximum)) if floor < int(maximum) else None


def context_budget_setting_key(user_id: str, model: str) -> str:
    return f"context_budget:{user_id}:{model}"


def saved_context_budget(model: str, user_id: str, settings: dict | None = None) -> int | None:
    """Read a user's budget without rewriting it if limits change in an update."""
    if not user_id:
        return None
    mid = _documented_model_id(model, _load().get("models") or {})
    if not mid:
        return None
    key = context_budget_setting_key(user_id, mid)
    from database import get_setting
    raw = settings.get(key) if settings is not None else get_setting(key)
    try:
        tokens = int(raw)
    except (TypeError, ValueError):
        return None
    bounds = context_budget_bounds(mid)
    if tokens <= 0 or bounds is None:
        return None
    return max(bounds[0], min(tokens, bounds[1]))


def limits(model: str, max_output: int | None = None, *, budget: int | None = None) -> Limits:
    """Usable input is the effective window minus the reserved completion."""
    window, known = context_window(model)
    reserve = _reserve_output(model, max_output)
    if known and budget is not None:
        window = min(window, max(_budget_floor(reserve), budget))
    usable = max(1, window - reserve)
    override = (os.environ.get("CONTEXT_TRIGGER_TOKENS") or "").strip()
    if override:
        try:
            trigger = max(1, int(override))
        except ValueError:
            trigger = int(0.50 * usable)
    else:
        trigger = int(0.50 * usable)
    hard = int(0.90 * usable)
    return Limits(window=window, usable=usable, trigger=trigger, hard=hard, known=known)


def _chars_per_token() -> float:
    raw = (os.environ.get("CONTEXT_CHARS_PER_TOKEN") or "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return 3.0


def _tokens_from_chars(chars: int) -> int:
    if chars <= 0:
        return 0
    return int(math.ceil(chars / _chars_per_token()))


def _block_chars(block) -> int:
    if isinstance(block, str):
        return len(block)
    if not isinstance(block, dict):
        try:
            return len(json.dumps(block, default=str))
        except Exception:
            return 0
    kind = block.get("type")
    if kind in _IMAGE_TYPES:
        return IMAGE_BLOCK_CHARS
    text = block.get("text")
    if isinstance(text, str) and kind in (None, "text"):
        return len(text)
    if isinstance(text, str):
        # A typed block that also carries text (rare). Count the text, not base64.
        return len(text)
    try:
        return len(json.dumps(block, default=str))
    except Exception:
        return 0


def _message_chars(message) -> int:
    if not isinstance(message, dict):
        return 0
    total = 0
    content = message.get("content")
    if isinstance(content, str):
        total += len(content)
    elif isinstance(content, list):
        total += sum(_block_chars(b) for b in content)
    elif content is not None:
        total += _block_chars(content)
    tool_calls = message.get("tool_calls")
    if tool_calls:
        try:
            total += len(json.dumps(tool_calls, default=str))
        except Exception:
            pass
    return total


def estimate_tokens(messages: list, extra_chars: int = 0) -> int:
    chars = max(0, int(extra_chars or 0))
    for message in messages or []:
        chars += _message_chars(message)
    return _tokens_from_chars(chars)


def _steer_intro() -> str:
    try:
        from services.steering import _INTRO
        return _INTRO or ""
    except Exception:
        return ""


def _first_line(content: str, limit: int = 120) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:limit]
    return ""


def _stub_text(content: str, stub_suffix: str, intro: str) -> str:
    stub = (
        f"{STUB_PREFIX} (~{len(content)} chars; was: {_first_line(content)}). "
        "Request it again if you still need it.]"
        + (stub_suffix or "")
    )
    if intro:
        at = content.find(intro)
        if at >= 0:
            stub += "\n\n" + content[at:]
    return stub


def clear_old_tool_results(
    messages,
    *,
    base_len,
    keep_assistant_turns=3,
    min_chars=3000,
    result_marker=None,
    stub_suffix="\nContinue.",
):
    """Replace old tool-result strings in place. Same list object when nothing changes."""
    msgs = list(messages or [])
    assistant_at = [
        i for i, m in enumerate(msgs)
        if isinstance(m, dict) and m.get("role") == "assistant"
    ]
    keep = int(keep_assistant_turns)
    if keep > 0 and len(assistant_at) < keep:
        return messages, 0, 0
    cutoff = assistant_at[-keep] if keep > 0 else len(msgs)
    floor = max(0, int(base_len or 0))
    intro = _steer_intro()
    replacements: list[tuple[int, str, int]] = []
    for i, message in enumerate(msgs):
        if i < floor or i >= cutoff or not isinstance(message, dict):
            continue
        if message.get("role") not in ("user", "tool"):
            continue
        content = message.get("content")
        if not isinstance(content, str) or len(content) < int(min_chars):
            continue
        if content.startswith(STUB_PREFIX):
            continue
        body = content
        if intro:
            at = content.find(intro)
            if at >= 0:
                body = content[:at]
        if result_marker is not None and not body.rstrip().endswith(result_marker):
            continue
        stub = _stub_text(content, stub_suffix, intro)
        replacements.append((i, stub, len(content) - len(stub)))
    if not replacements:
        return messages, 0, 0
    out = list(msgs)
    freed = 0
    for i, stub, delta in replacements:
        out[i] = {**msgs[i], "content": stub}
        freed += max(0, delta)
    return out, len(replacements), freed


def _unchanged(messages, lim: Limits, est: int) -> FitResult:
    return FitResult(
        messages=messages,
        acted=False,
        cleared=0,
        freed_tokens=0,
        est_before=est,
        est_after=est,
        trigger=lim.trigger,
        hard=lim.hard,
        hard_stop=False,
        known_window=lim.known,
    )


def _log(dlog, event: str, **fields) -> None:
    if dlog is None:
        return
    try:
        dlog(event, **fields)
    except Exception:
        pass


def fit_messages(
    messages,
    *,
    model,
    base_len,
    extra_chars=0,
    max_output=None,
    aggressive=False,
    result_marker=None,
    stub_suffix="\nContinue.",
    where="",
    dlog=None,
    session_id="",
    user_id="",
) -> FitResult:
    """Clear old tool results when the estimate crosses the trigger.

    ``CONTEXT_GUARD=log`` reports what it would do and returns the original
    list, except ``aggressive=True`` (used only after a real overflow).
    Below the trigger the original list object is returned and nothing is logged.
    """
    original = messages if isinstance(messages, list) else list(messages or [])
    try:
        mode = guard_mode()
        budget = saved_context_budget(model, user_id) if mode != "0" else None
        if budget is not None:
            from database import get_setting
            if get_setting("ollama_enabled", "false") == "true":
                budget = None
        lim = limits(model, max_output, budget=budget)
        if mode == "0":
            return _unchanged(original, lim, 0)
        est_before = estimate_tokens(original, extra_chars)
        if est_before <= lim.trigger and not aggressive:
            return _unchanged(original, lim, est_before)
        keep = 1 if aggressive else 3
        min_chars = 500 if aggressive else 3000
        new_msgs, cleared, freed_chars = clear_old_tool_results(
            original,
            base_len=base_len,
            keep_assistant_turns=keep,
            min_chars=min_chars,
            result_marker=result_marker,
            stub_suffix=stub_suffix,
        )
        freed_tokens = _tokens_from_chars(freed_chars)
        est_after = estimate_tokens(new_msgs, extra_chars) if cleared else est_before
        fields = dict(
            where=where,
            est_before=est_before,
            est_after=est_after,
            cleared=cleared,
            freed_tokens=freed_tokens,
            trigger=lim.trigger,
            hard=lim.hard,
            known_window=lim.known,
            session_id=session_id,
            user_id=user_id,
        )
        if mode == "log" and not aggressive:
            _log(dlog, "context_guard_dry_run", **fields)
            return FitResult(
                messages=original,
                acted=False,
                cleared=0,
                freed_tokens=0,
                est_before=est_before,
                est_after=est_before,
                trigger=lim.trigger,
                hard=lim.hard,
                hard_stop=False,
                known_window=lim.known,
            )
        worth = bool(aggressive or freed_tokens >= _MIN_FREE_TOKENS)
        if not worth or cleared == 0:
            return _unchanged(original, lim, est_before)
        hard_stop = est_after > lim.hard
        _log(dlog, "context_guard_trim", **fields)
        if hard_stop:
            _log(dlog, "context_guard_over_budget", **fields)
        return FitResult(
            messages=new_msgs,
            acted=True,
            cleared=cleared,
            freed_tokens=freed_tokens,
            est_before=est_before,
            est_after=est_after,
            trigger=lim.trigger,
            hard=lim.hard,
            hard_stop=hard_stop,
            known_window=lim.known,
        )
    except Exception as exc:
        _log(
            dlog, "context_guard_error",
            error=str(exc)[:300], where=where,
            session_id=session_id, user_id=user_id,
        )
        return FitResult(
            messages=original,
            acted=False,
            cleared=0,
            freed_tokens=0,
            est_before=0,
            est_after=0,
            trigger=0,
            hard=0,
            hard_stop=False,
            known_window=False,
        )


def is_context_overflow(exc: BaseException) -> bool:
    """Match documented overflow text only. Status codes alone do not qualify."""
    text = str(exc or "").lower()
    return (
        "prompt is too long" in text
        or "context_length_exceeded" in text
        or "maximum context length" in text
    )
