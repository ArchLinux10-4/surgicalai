"""Build a context-usage report for the composer meter."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from .windows import WindowInfo, percent_full, window_info
from .load_session import load_session_readonly
from .last_usage import last_usage_for_session
from .providers import count_from_payload

# In-memory cache: key -> (monotonic_ts, report)
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_S = 8.0
_CACHE_MAX = 64


def _cache_get(key: str) -> dict | None:
    hit = _CACHE.get(key)
    if not hit:
        return None
    ts, report = hit
    if time.monotonic() - ts > _CACHE_TTL_S:
        return None
    return dict(report)


def _cache_set(key: str, report: dict) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        # Drop oldest
        oldest = min(_CACHE.items(), key=lambda kv: kv[1][0])
        _CACHE.pop(oldest[0], None)
    _CACHE[key] = (time.monotonic(), dict(report))


def clear_report_cache() -> None:
    _CACHE.clear()


def _research_flag(session_id: str, enable_web_research: bool | None) -> bool:
    """Mirror smart_stream's per-session research flag WITHOUT writing settings.

    When the client passes enable_web_research, use that. Otherwise read the
    existing per-session setting (written by the last real send). Never call
    set_setting from the meter.
    """
    if enable_web_research is not None:
        return bool(enable_web_research)
    try:
        from database import get_setting
        return get_setting(f"web_search_research_session_{session_id}", "false") == "true"
    except Exception:
        return False


def _base_report(model: str, *, win: WindowInfo | None = None, **extra) -> dict[str, Any]:
    if win is None:
        win = window_info(model)
    out = {
        "model": model,
        "window": win.window,
        "model_maximum": win.model_maximum,
        "window_known": win.known,
        "reserved_reply": win.reserved_reply,
        "usable": win.usable,
        "input_tokens": None,
        "percent_full": None,
        "scope": None,
        "will_compact": False,
        "available": False,
        "reason": "",
        "hidden": False,
        "last_usage": None,
        "buckets": [],
        "label": "",
    }
    out.update(extra)
    return out


async def build_context_usage_report(
    *,
    session_id: str,
    message: str,
    mode: str,
    user_id: str,
    enable_web_research: bool | None = None,
) -> dict[str, Any]:
    """Return the meter report. Read-only; never inserts messages or settings."""
    from database import get_setting
    from services.context_guard import guard_mode, saved_context_budget
    from services.pipeline.llm_calls import _should_use_ollama
    from services.pipeline.model_caps import _is_claude_model, _is_gpt_model
    from services.grok_provider import _is_grok_model

    model = get_setting("architect_model", "gpt-4.1")
    mode = (mode or "edit").lower().strip()
    draft = message or ""
    research = _research_flag(session_id, enable_web_research)

    if _should_use_ollama(model, user_id):
        return _base_report(
            model,
            available=False,
            hidden=True,
            reason="offline",
            label="",
        )

    budget = saved_context_budget(model, user_id) if guard_mode() != "0" else None
    loaded = load_session_readonly(session_id, user_id=user_id)
    last = last_usage_for_session(session_id, model=model)

    cache_key = "|".join([
        user_id or "",
        session_id or "",
        model,
        str(budget or ""),
        mode,
        "1" if research else "0",
        hashlib.sha256(draft.encode("utf-8", errors="replace")).hexdigest()[:24],
        loaded.get("file_signature") or "",
        str(loaded.get("history_len") or 0),
    ])
    cached = _cache_get(cache_key)
    if cached is not None:
        cached["last_usage"] = last
        return cached

    report = _base_report(
        model,
        win=window_info(model, budget=budget),
        will_compact=bool(loaded.get("will_compact")),
        last_usage=last,
    )

    # Claude + Agent: no truthful live preview (planner is tiny; tasks sized later).
    if mode == "agent" and _is_claude_model(model):
        report["available"] = False
        report["reason"] = "claude_agent_per_task"
        report["label"] = "Agent sizes each task when it runs"
        if last:
            report["scope"] = "last_usage"
            report["input_tokens"] = last["input_tokens"]
            report["percent_full"] = percent_full(last["input_tokens"], report["window"])
            report["available"] = True
            report["reason"] = ""
        _cache_set(cache_key, report)
        return report

    # Empty draft: show last request (recommended product choice).
    if not draft.strip():
        if last:
            report["scope"] = "last_usage"
            report["input_tokens"] = last["input_tokens"]
            report["percent_full"] = percent_full(last["input_tokens"], report["window"])
            report["available"] = True
            report["label"] = "last request"
            if loaded.get("will_compact"):
                report["label"] = "last request (before compaction)"
        else:
            report["available"] = False
            report["reason"] = "empty_draft"
            report["label"] = ""
        _cache_set(cache_key, report)
        return report

    # Grok: no full-request counter.
    if _is_grok_model(model):
        report["available"] = False
        report["reason"] = "grok_no_full_request_counter"
        report["label"] = "Preview unavailable for this model"
        if last:
            report["scope"] = "last_usage"
            report["input_tokens"] = last["input_tokens"]
            report["percent_full"] = percent_full(last["input_tokens"], report["window"])
            report["available"] = True
            report["reason"] = ""
            report["label"] = "last request"
        _cache_set(cache_key, report)
        return report

    payload: dict[str, Any]
    if mode in ("ask", "plan"):
        from .compose_ask_plan import compose_ask_plan_count_payload
        payload = compose_ask_plan_count_payload(
            draft=draft,
            mode=mode,
            chat_model=model,
            conversation_history=loaded["conversation_history"],
            session_files=loaded["session_files"],
            project_memory=loaded["project_memory"],
            session_summary=loaded["session_summary"],
            web_search_enabled=research,
            user_id=user_id,
            session_id=session_id,
        )
    else:
        # edit, or non-Claude agent (single-pass)
        from .compose_edit import compose_edit_count_payload
        payload = compose_edit_count_payload(
            draft=draft,
            chat_model=model,
            conversation_history=loaded["conversation_history"],
            session_files=loaded["session_files"],
            project_memory=loaded["project_memory"],
            session_summary=loaded["session_summary"],
            web_search_enabled=research,
            user_id=user_id,
            session_id=session_id,
            is_agent_task=(mode == "agent"),
        )

    if payload.get("hidden"):
        report["hidden"] = True
        report["available"] = False
        report["reason"] = payload.get("reason") or "hidden"
        _cache_set(cache_key, report)
        return report

    if not payload.get("available", True):
        report["available"] = False
        report["reason"] = payload.get("reason") or "unavailable"
        report["label"] = "Preview unavailable for this model"
        if last:
            report["scope"] = "last_usage"
            report["input_tokens"] = last["input_tokens"]
            report["percent_full"] = percent_full(last["input_tokens"], report["window"])
            report["available"] = True
            report["reason"] = ""
            report["label"] = "last request"
        _cache_set(cache_key, report)
        return report

    # Ensure model is on openai payload for the counter.
    if "openai_messages" in payload and not payload.get("model"):
        payload["model"] = model

    counted = await count_from_payload(payload, user_id=user_id)
    if not counted.get("available"):
        report["available"] = False
        report["reason"] = counted.get("reason") or "count_failed"
        report["label"] = "Preview unavailable for this model"
        if last:
            report["scope"] = "last_usage"
            report["input_tokens"] = last["input_tokens"]
            report["percent_full"] = percent_full(last["input_tokens"], report["window"])
            report["available"] = True
            report["reason"] = ""
            report["label"] = "last request"
        _cache_set(cache_key, report)
        return report

    tokens = int(counted["input_tokens"])
    report["available"] = True
    report["scope"] = "first_request"
    report["input_tokens"] = tokens
    report["percent_full"] = percent_full(tokens, report["window"])
    report["source"] = counted.get("source")
    if counted.get("warning"):
        report["warning"] = counted["warning"]
    report["label"] = "before compaction" if loaded.get("will_compact") else ""
    _cache_set(cache_key, report)
    return report
