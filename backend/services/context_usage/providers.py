"""Provider token counters for the context-usage meter.

Every displayed number comes from these counters or from llm_usage_events.
Never fall back to character heuristics.
"""

from __future__ import annotations

from typing import Any, Callable


def _noop_dlog(*_a, **_k):
    return None


async def count_claude(
    *,
    model: str,
    system,
    messages: list,
    user_id: str,
    thinking: dict | None = None,
    output_config: dict | None = None,
    tools: list | None = None,
    cache_control: dict | None = None,
) -> dict[str, Any]:
    """Call Anthropic messages.count_tokens. Returns input_tokens or available:false."""
    try:
        from anthropic import AsyncAnthropic
        from services.pipeline.llm_calls import _get_anthropic_key
    except Exception as e:
        return {"available": False, "reason": f"import_error:{e}"}

    try:
        api_key = _get_anthropic_key(user_id)
    except Exception as e:
        return {"available": False, "reason": f"no_key:{e}"}

    client = AsyncAnthropic(api_key=api_key)
    if not hasattr(client.messages, "count_tokens"):
        return {"available": False, "reason": "sdk_missing_count_tokens"}

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages or [],
    }
    if system is not None:
        kwargs["system"] = system
    if thinking:
        kwargs["thinking"] = thinking
    if output_config:
        kwargs["output_config"] = output_config
    if tools:
        kwargs["tools"] = tools
    if cache_control:
        kwargs["cache_control"] = cache_control

    try:
        resp = await client.messages.count_tokens(**kwargs)
        input_tokens = int(getattr(resp, "input_tokens", 0) or 0)
        return {
            "available": True,
            "input_tokens": input_tokens,
            "source": "anthropic.count_tokens",
        }
    except Exception as e:
        err = str(e)[:300]
        # Web-search tool may be rejected by count_tokens; retry without tools once.
        if tools and ("tool" in err.lower() or "400" in err):
            try:
                kwargs.pop("tools", None)
                resp = await client.messages.count_tokens(**kwargs)
                input_tokens = int(getattr(resp, "input_tokens", 0) or 0)
                return {
                    "available": True,
                    "input_tokens": input_tokens,
                    "source": "anthropic.count_tokens",
                    "warning": "tools_omitted_for_count",
                }
            except Exception as e2:
                return {"available": False, "reason": f"count_failed:{e2}"[:300]}
        return {"available": False, "reason": f"count_failed:{err}"}


async def count_openai(
    *,
    model: str,
    messages: list,
    user_id: str,
    tools: list | None = None,
    reasoning: dict | None = None,
) -> dict[str, Any]:
    """Call OpenAI responses.input_tokens.count with only accepted keys."""
    try:
        from services.pipeline.llm_calls import _get_client
        from services.gpt_reasoning import (
            _convert_messages_to_responses_input,
            _convert_tools_to_responses,
        )
    except Exception as e:
        return {"available": False, "reason": f"import_error:{e}"}

    try:
        client = _get_client(user_id)
    except Exception as e:
        return {"available": False, "reason": f"no_client:{e}"}

    input_tokens_api = getattr(getattr(client, "responses", None), "input_tokens", None)
    if input_tokens_api is None or not hasattr(input_tokens_api, "count"):
        return {"available": False, "reason": "sdk_missing_input_tokens_count"}

    converted = _convert_messages_to_responses_input(messages, _noop_dlog)
    if converted is None:
        return {"available": False, "reason": "unmappable_messages"}

    kwargs: dict[str, Any] = {
        "model": model,
        "input": converted,
    }
    if tools:
        converted_tools = _convert_tools_to_responses(tools, _noop_dlog)
        if converted_tools is None:
            return {"available": False, "reason": "unmappable_tools"}
        kwargs["tools"] = converted_tools
        kwargs["tool_choice"] = "auto"
    if reasoning:
        kwargs["reasoning"] = reasoning

    try:
        # Prefer async if the client supports it; otherwise run sync in thread.
        count_fn: Callable = input_tokens_api.count
        import asyncio
        import inspect
        if inspect.iscoroutinefunction(count_fn):
            resp = await count_fn(**kwargs)
        else:
            resp = await asyncio.to_thread(count_fn, **kwargs)
        # Response shapes vary across SDK versions.
        input_tokens = (
            getattr(resp, "input_tokens", None)
            or getattr(resp, "total_tokens", None)
            or (resp.get("input_tokens") if isinstance(resp, dict) else None)
            or (resp.get("total_tokens") if isinstance(resp, dict) else None)
        )
        if input_tokens is None and hasattr(resp, "usage"):
            usage = resp.usage
            input_tokens = getattr(usage, "input_tokens", None) or getattr(usage, "total_tokens", None)
        if input_tokens is None:
            return {"available": False, "reason": "empty_count_response"}
        return {
            "available": True,
            "input_tokens": int(input_tokens),
            "source": "openai.responses.input_tokens.count",
        }
    except Exception as e:
        return {"available": False, "reason": f"count_failed:{e}"[:300]}


async def count_from_payload(payload: dict[str, Any], *, user_id: str) -> dict[str, Any]:
    """Dispatch to the right provider counter from a composer payload."""
    if not payload.get("available", True):
        return {
            "available": False,
            "reason": payload.get("reason") or "unavailable",
            "hidden": bool(payload.get("hidden")),
        }

    if "claude_kwargs" in payload:
        kw = payload["claude_kwargs"]
        return await count_claude(
            model=kw["model"],
            system=kw.get("system"),
            messages=kw.get("messages") or [],
            user_id=user_id,
            thinking=kw.get("thinking"),
            output_config=kw.get("output_config"),
            tools=kw.get("tools"),
            cache_control=kw.get("cache_control"),
        )

    if "openai_messages" in payload:
        return await count_openai(
            model=payload.get("model") or "",
            messages=payload["openai_messages"],
            user_id=user_id,
            tools=payload.get("openai_tools"),
            reasoning=payload.get("openai_reasoning"),
        )

    return {"available": False, "reason": "no_count_payload"}
