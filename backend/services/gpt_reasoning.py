"""
GPT-5.x reasoning-model hardening + Responses API adapter for SurgicalAI.

WHY THIS MODULE EXISTS (verified against official OpenAI docs, 2026-07-03):
  - Reasoning tokens are billed as output tokens and count against
    max_completion_tokens. OpenAI: "reserve at least 25,000 tokens for
    reasoning and outputs" and truncation "might occur before any visible
    output tokens are produced." The pipeline previously used 16,384.
  - finish_reason == "length" was never checked anywhere, so truncated or
    empty output was silently parsed downstream.
  - OpenAI: "Reasoning models work better with the Responses API"
    (3% SWE-bench improvement, same prompt).

DESIGN RULES:
  - Dependency injection only: get_setting / dlog are passed in as arguments.
    This module imports nothing from pipeline.py — zero circular-import risk.
  - Claude models NEVER reach this module: pipeline only calls it inside the
    NO_TEMPERATURE_MODELS branch of _chat_create (GPT-5.x / o-series only).
  - Every function degrades gracefully: any internal error is logged and the
    caller falls back to the exact pre-existing behavior.

FEATURE FLAGS (settings table):
  gpt5_hardening    default "true"  — Phase 1: budget / effort / truncation retry
  gpt_responses_api default "false" — Phase 3: route non-stream calls to Responses API
"""

# ── Constants (values sourced from official OpenAI documentation) ────────────
HARDENED_MAX_COMPLETION_TOKENS = 32768  # docs: reserve >= 25,000 for reasoning+output
RETRY_MAX_COMPLETION_TOKENS = 65536     # single retry budget after truncation
DEFAULT_REASONING_EFFORT = "low"        # docs (reasoning best practices): low effort
                                        # for execution-oriented coding tasks; also
                                        # maximizes visible-output share of the budget
_VALID_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


# ── Flag helpers ──────────────────────────────────────────────────────────────

def hardening_enabled(get_setting) -> bool:
    """Phase 1 flag. Default ON — GPT-5.x was non-functional without it."""
    try:
        return str(get_setting("gpt5_hardening", "true")).strip().lower() != "false"
    except Exception:
        return True


def responses_api_enabled(get_setting) -> bool:
    """Phase 3 flag. Default OFF."""
    try:
        return str(get_setting("gpt_responses_api", "false")).strip().lower() == "true"
    except Exception:
        return False


# ── Phase 1: kwargs hardening ────────────────────────────────────────────────

def apply_hardening_kwargs(base_model: str, kwargs: dict, effort_models,
                           get_setting, dlog) -> bool:
    """Mutate kwargs in place with hardened defaults for a reasoning model.
    Returns True if hardening was applied, False if the flag is off (caller
    must then apply legacy defaults). Caller-supplied kwargs always win."""
    if not hardening_enabled(get_setting):
        dlog("gpt_hardening_disabled", base_model=base_model)
        return False

    # Budget: OpenAI docs say reserve >= 25k for reasoning + output.
    if "max_completion_tokens" not in kwargs:
        kwargs["max_completion_tokens"] = HARDENED_MAX_COMPLETION_TOKENS
        dlog("gpt_hardening_budget", base_model=base_model,
             max_completion_tokens=HARDENED_MAX_COMPLETION_TOKENS)

    # Effort: explicit per-call value > settings override > hardened default.
    # Only for models that accept the parameter (REASONING_EFFORT_MODELS).
    if base_model in effort_models and "reasoning_effort" not in kwargs:
        _setting = ""
        try:
            _setting = str(get_setting("reasoning_effort", "") or "").strip().lower()
        except Exception:
            _setting = ""
        if _setting in _VALID_EFFORTS:
            kwargs["reasoning_effort"] = _setting
            dlog("gpt_hardening_effort", base_model=base_model,
                 reasoning_effort=_setting, source="settings")
        else:
            try:
                from services.model_capabilities import app_default_effort
                _fallback = app_default_effort(base_model) or DEFAULT_REASONING_EFFORT
            except Exception:
                _fallback = DEFAULT_REASONING_EFFORT
            kwargs["reasoning_effort"] = _fallback
            dlog("gpt_hardening_effort", base_model=base_model,
                 reasoning_effort=_fallback, source="default")
    return True


# ── Phase 1: truncation detection + single retry ─────────────────────────────

def is_truncated(resp, dlog, model: str = "") -> bool:
    """True if the completion was cut off by the token budget, or the model
    produced no visible content at all (budget consumed by reasoning)."""
    try:
        choice = resp.choices[0]
    except Exception:
        return False
    finish = getattr(choice, "finish_reason", None)
    if finish == "length":
        dlog("gpt_truncation_detected", model=model, finish_reason="length")
        return True
    msg = getattr(choice, "message", None)
    content = getattr(msg, "content", None) if msg is not None else None
    tool_calls = getattr(msg, "tool_calls", None) if msg is not None else None
    if not (content or "").strip() and not tool_calls:
        dlog("gpt_truncation_detected", model=model,
             finish_reason=str(finish), reason="empty_content_no_tool_calls")
        return True
    return False


def mark_truncated(resp, dlog, model: str = ""):
    """Attach _sai_truncated=True to the response so downstream parsers can
    refuse partial output. object.__setattr__ bypasses pydantic restrictions;
    if even that fails, we log and return the response unmarked (degrades to
    pre-existing behavior — never raises)."""
    try:
        object.__setattr__(resp, "_sai_truncated", True)
    except Exception as err:
        dlog("gpt_mark_truncated_failed", model=model, error=str(err)[:200])
    return resp


def create_with_truncation_retry(create_fn, kwargs: dict, dlog, model: str = ""):
    """Run create_fn(kwargs); if the result is truncated, retry ONCE with a
    doubled budget. If still truncated, mark the response so parsers refuse it.
    Never called for stream=True (streams cannot be inspected here)."""
    resp = create_fn(kwargs)
    if not is_truncated(resp, dlog, model=model):
        return resp

    retry_kwargs = dict(kwargs)
    retry_kwargs["max_completion_tokens"] = max(
        RETRY_MAX_COMPLETION_TOKENS,
        int(retry_kwargs.get("max_completion_tokens") or 0),
    )
    dlog("gpt_truncation_retry", model=model,
         retry_max_completion_tokens=retry_kwargs["max_completion_tokens"])
    try:
        retry_resp = create_fn(retry_kwargs)
    except Exception as err:
        dlog("gpt_truncation_retry_error", model=model, error=str(err)[:300])
        return mark_truncated(resp, dlog, model=model)

    if is_truncated(retry_resp, dlog, model=model):
        dlog("gpt_truncation_retry_still_truncated", model=model)
        return mark_truncated(retry_resp, dlog, model=model)
    dlog("gpt_truncation_retry_success", model=model)
    return retry_resp


# ── Phase 3: Responses API adapter ───────────────────────────────────────────
# Shims mimic the exact chat-completions attributes the pipeline reads:
#   resp.choices[0].message.content
#   resp.choices[0].message.tool_calls[i].id/.function.name/.function.arguments
#   resp.choices[0].finish_reason

class _ShimFunction:
    def __init__(self, name: str, arguments: str):
        self.name = name
        self.arguments = arguments


class _ShimToolCall:
    def __init__(self, call_id: str, name: str, arguments: str):
        self.id = call_id
        self.type = "function"
        self.function = _ShimFunction(name, arguments)


class _ShimMessage:
    def __init__(self, content, tool_calls, reasoning_items=None):
        self.role = "assistant"
        self.content = content
        self.tool_calls = tool_calls or None
        # Reasoning items emitted alongside function calls. Per OpenAI docs,
        # these must be replayed verbatim ahead of the matching function_call
        # items on the NEXT turn (otherwise the tool-call turn is rejected /
        # the model loses its chain of thought). Captured here so callers
        # that round-trip this shim back into `messages` can preserve them.
        self.reasoning_items = reasoning_items or None


class _ShimChoice:
    def __init__(self, message, finish_reason):
        self.index = 0
        self.message = message
        self.finish_reason = finish_reason


class _ShimResponse:
    def __init__(self, choice, response_id):
        self.id = response_id
        self.choices = [choice]
        self.usage = None
        self._sai_truncated = False
        self._sai_via_responses_api = True


def _convert_tools_to_responses(tools, dlog):
    """Chat Completions tools are externally tagged ({"type":"function",
    "function":{...}}); Responses tools are internally tagged (flattened).
    Per docs, Responses attempts strict mode when strict is omitted — we set
    strict=False explicitly to preserve Chat Completions (non-strict) behavior."""
    converted = []
    for t in tools or []:
        try:
            fn = t.get("function", {}) if isinstance(t, dict) else {}
            converted.append({
                "type": "function",
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {}),
                "strict": False,
            })
        except Exception as err:
            dlog("gpt_responses_tool_convert_error", error=str(err)[:200])
            return None
    return converted


def _convert_content_parts_for_responses(content, dlog):
    """Map Chat Completions multimodal parts to Responses input_* types.

    Chat Completions uses type=text / type=image_url. Responses rejects those
    with 400 ("Invalid value: 'text'") and wants input_text / input_image.
    Proven after screenshot_app injects a vision user message for gpt-6.2-sol.
    Returns None if a part cannot be mapped safely.
    """
    if not isinstance(content, list):
        return content
    out = []
    for part in content:
        if not isinstance(part, dict):
            dlog("gpt_responses_unmapped_content_part", part=str(part)[:200])
            return None
        ptype = part.get("type")
        if ptype in ("input_text", "output_text", "refusal", "input_audio", "input_file"):
            out.append(part)
            continue
        if ptype == "input_image":
            out.append(part)
            continue
        if ptype == "text":
            out.append({"type": "input_text", "text": part.get("text") or ""})
            continue
        if ptype == "image_url":
            raw = part.get("image_url")
            if isinstance(raw, dict):
                url = raw.get("url") or ""
            elif isinstance(raw, str):
                url = raw
            else:
                url = ""
            if not url:
                dlog("gpt_responses_unmapped_image_url", part=str(part)[:200])
                return None
            out.append({"type": "input_image", "image_url": url})
            continue
        dlog("gpt_responses_unmapped_content_part", part_type=str(ptype)[:80])
        return None
    return out


def _convert_messages_to_responses_input(messages, dlog):
    """Flatten chat-completions-shaped history into Responses API input
    items. Handles the two shapes Chat Completions uses for tool turns that
    Responses does NOT accept verbatim:
      - role="tool" messages (tool results) → {"type":"function_call_output"}
      - assistant messages with tool_calls → {"type":"function_call"} items,
        with any reasoning items captured by _adapt_response replayed first
        (docs: reasoning items must be passed back alongside the matching
        tool call/output on the next turn).
      - multimodal content parts type=text / image_url → input_text / input_image
    Returns None if a message shape can't be mapped safely (caller falls back
    to Chat Completions rather than guessing)."""
    input_items = []
    for msg in messages or []:
        is_dict = isinstance(msg, dict)
        role = msg.get("role") if is_dict else getattr(msg, "role", None)

        if role == "tool":
            call_id = msg.get("tool_call_id") if is_dict else getattr(msg, "tool_call_id", None)
            content = msg.get("content") if is_dict else getattr(msg, "content", None)
            if not call_id:
                dlog("gpt_responses_unmapped_tool_message", message=str(msg)[:200])
                return None
            input_items.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": content if isinstance(content, str) else str(content),
            })
            continue

        tool_calls = msg.get("tool_calls") if is_dict else getattr(msg, "tool_calls", None)
        if role == "assistant" and tool_calls:
            reasoning_items = msg.get("reasoning_items") if is_dict else getattr(msg, "reasoning_items", None)
            for r_item in reasoning_items or []:
                input_items.append(r_item)

            content = msg.get("content") if is_dict else getattr(msg, "content", None)
            if content:
                if isinstance(content, list):
                    content = _convert_content_parts_for_responses(content, dlog)
                    if content is None:
                        return None
                input_items.append({"role": "assistant", "content": content})

            for tc in tool_calls:
                tc_is_dict = isinstance(tc, dict)
                tc_id = tc.get("id") if tc_is_dict else getattr(tc, "id", None)
                fn = tc.get("function") if tc_is_dict else getattr(tc, "function", None)
                fn_is_dict = isinstance(fn, dict)
                fn_name = fn.get("name") if fn_is_dict else getattr(fn, "name", None)
                fn_args = fn.get("arguments") if fn_is_dict else getattr(fn, "arguments", None)
                if not tc_id or not fn_name:
                    dlog("gpt_responses_unmapped_tool_call", tool_call=str(tc)[:200])
                    return None
                input_items.append({
                    "type": "function_call",
                    "call_id": tc_id,
                    "name": fn_name,
                    "arguments": fn_args or "{}",
                })
            continue

        if is_dict and isinstance(msg.get("content"), list):
            converted = _convert_content_parts_for_responses(msg["content"], dlog)
            if converted is None:
                return None
            remapped = dict(msg)
            remapped["content"] = converted
            input_items.append(remapped)
            continue

        input_items.append(msg)
    return input_items


def _build_responses_kwargs(model: str, messages: list, kwargs: dict, dlog):
    """Translate chat-completions kwargs → responses kwargs (per migration guide).
    Returns None if any argument cannot be mapped safely (caller falls back)."""
    converted_input = _convert_messages_to_responses_input(messages, dlog)
    if converted_input is None:
        return None
    rk = {"model": model, "input": converted_input, "store": False}

    if "max_completion_tokens" in kwargs:
        rk["max_output_tokens"] = kwargs["max_completion_tokens"]
    if "reasoning_effort" in kwargs:
        rk["reasoning"] = {"effort": kwargs["reasoning_effort"]}

    rf = kwargs.get("response_format")
    if rf is not None:
        rf_type = rf.get("type") if isinstance(rf, dict) else None
        if rf_type == "json_object":
            rk["text"] = {"format": {"type": "json_object"}}
        else:
            # Unrecognized response_format — don't guess, fall back.
            dlog("gpt_responses_unmapped_response_format", format=str(rf)[:200])
            return None

    if "tools" in kwargs:
        converted = _convert_tools_to_responses(kwargs["tools"], dlog)
        if converted is None:
            return None
        rk["tools"] = converted
    if 'parallel_tool_calls' in kwargs:
        rk['parallel_tool_calls'] = kwargs['parallel_tool_calls']
    if "tool_choice" in kwargs:
        tc = kwargs["tool_choice"]
        if tc in ("auto", "required", "none"):
            rk["tool_choice"] = tc
        else:
            dlog("gpt_responses_unmapped_tool_choice", tool_choice=str(tc)[:100])
            return None

    if kwargs.get("prompt_cache_key"):
        rk["prompt_cache_key"] = kwargs["prompt_cache_key"]

    # Any kwargs we don't explicitly map → fall back rather than guess.
    _handled = {"max_completion_tokens", "reasoning_effort", "response_format",
                "tools", "tool_choice", "parallel_tool_calls", "stream", "prompt_cache_key"}
    _unmapped = [k for k in kwargs if k not in _handled]
    if _unmapped:
        dlog("gpt_responses_unmapped_kwargs", unmapped=_unmapped)
        return None
    return rk


def _adapt_response(resp, dlog, model: str = ""):
    """Convert a Responses API result into a chat-completions-shaped shim."""
    text_parts = []
    tool_calls = []
    reasoning_items = []
    for item in getattr(resp, "output", None) or []:
        itype = getattr(item, "type", "")
        if itype == "message":
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", "") == "output_text":
                    text_parts.append(getattr(part, "text", "") or "")
        elif itype == "function_call":
            tool_calls.append(_ShimToolCall(
                getattr(item, "call_id", "") or getattr(item, "id", ""),
                getattr(item, "name", ""),
                getattr(item, "arguments", "") or "{}",
            ))
        elif itype == "reasoning":
            # Captured (not discarded) so it can be replayed ahead of the
            # matching function_call item(s) on the next turn, as required
            # by OpenAI's reasoning-items guidance for tool-calling turns.
            try:
                reasoning_items.append(item.model_dump(exclude_none=True))
            except Exception:
                reasoning_items.append({
                    "type": "reasoning",
                    "id": getattr(item, "id", ""),
                    "summary": getattr(item, "summary", []),
                })

    status = getattr(resp, "status", "") or ""
    incomplete_reason = ""
    if status == "incomplete":
        details = getattr(resp, "incomplete_details", None)
        incomplete_reason = getattr(details, "reason", "") or "" if details else ""

    if status == "incomplete" and incomplete_reason == "max_output_tokens":
        finish_reason = "length"
    elif tool_calls:
        finish_reason = "tool_calls"
    else:
        finish_reason = "stop"

    content = "".join(text_parts)
    shim = _ShimResponse(
        _ShimChoice(_ShimMessage(content, tool_calls, reasoning_items), finish_reason),
        getattr(resp, "id", ""),
    )
    dlog("gpt_responses_adapted", model=model, status=status,
         incomplete_reason=incomplete_reason, finish_reason=finish_reason,
         content_len=len(content), tool_call_count=len(tool_calls),
         reasoning_item_count=len(reasoning_items))
    return shim


def responses_create(client, model: str, messages: list, kwargs: dict,
                     retry_fn, dlog, raise_api_errors: bool = False):
    """Phase 3 entry point. Calls client.responses.create and returns a
    chat-completions-shaped shim, with the same single truncation retry as
    Phase 1. Returns None on mapping problems — caller may fall back to Chat
    Completions. Raises API errors when ``raise_api_errors`` is True."""
    try:
        rk = _build_responses_kwargs(model, messages, kwargs, dlog)
        if rk is None:
            return None

        def _call(k):
            return _adapt_response(retry_fn(lambda: client.responses.create(**k)),
                                   dlog, model=model)

        shim = _call(rk)
        if shim.choices[0].finish_reason == "length" or is_truncated(shim, dlog, model=model):
            retry_rk = dict(rk)
            retry_rk["max_output_tokens"] = max(
                RETRY_MAX_COMPLETION_TOKENS,
                int(retry_rk.get("max_output_tokens") or 0),
            )
            dlog("gpt_responses_truncation_retry", model=model,
                 retry_max_output_tokens=retry_rk["max_output_tokens"])
            shim2 = _call(retry_rk)
            if shim2.choices[0].finish_reason == "length" or is_truncated(shim2, dlog, model=model):
                dlog("gpt_responses_retry_still_truncated", model=model)
                return mark_truncated(shim2, dlog, model=model)
            return shim2
        return shim
    except Exception as err:
        dlog("gpt_responses_adapter_error", model=model,
             error_type=type(err).__name__, error=str(err)[:400])
        if raise_api_errors:
            raise
        return None


def shim_as_stream(shim):
    """One chat-completions chunk carrying the whole Responses result."""
    msg = shim.choices[0].message
    calls = _tool_deltas_from_shim(msg.tool_calls)
    yield _chat_chunk(
        content=msg.content or None,
        tool_calls=calls or None,
        finish_reason=shim.choices[0].finish_reason,
        reasoning_items=msg.reasoning_items,
    )


def _is_completed_response(obj) -> bool:
    """A finished Responses object has a materialized ``output`` list.

    A live ``stream=True`` iterator does not. Tests fake ``responses.create``
    with the finished object, so that shape stays on ``shim_as_stream``.
    """
    output = getattr(obj, "output", None)
    return isinstance(output, (list, tuple))


def _ev_get(event, name, default=None):
    if isinstance(event, dict):
        return event.get(name, default)
    return getattr(event, name, default)


def _chat_chunk(content=None, tool_calls=None, finish_reason=None, reasoning_items=None):
    from types import SimpleNamespace as _ns
    return _ns(
        choices=[_ns(
            finish_reason=finish_reason,
            delta=_ns(content=content, tool_calls=tool_calls, reasoning_content=None),
        )],
        usage=None,
        reasoning_items=reasoning_items,
    )


def _tool_deltas_from_shim(tool_calls):
    from types import SimpleNamespace as _ns
    return [
        _ns(index=i, id=tc.id,
            function=_ns(name=tc.function.name, arguments=tc.function.arguments))
        for i, tc in enumerate(tool_calls or [])
    ]


def _tool_delta(index, call_id=None, name=None, arguments=None):
    """One ``delta.tool_calls`` fragment.

    ``StreamedToolCallAccumulator`` keys on ``index``. The first fragment
    carries ``id`` and ``function.name``; later fragments append
    ``function.arguments`` only.
    """
    from types import SimpleNamespace as _ns
    return _ns(
        index=index,
        id=call_id,
        function=_ns(name=name, arguments=arguments),
    )


def _item_field(item, name, default=None):
    if item is None:
        return default
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _iter_response_events(events, dlog, model: str = ""):
    """Yield chat-completions chunks as Responses events arrive.

    Does not parse edits. Prose stays ``delta.content`` so the agent tag
    parser and ``LiveEditStreamer`` keep owning the live cards. Function-call
    fragments match ``StreamedToolCallAccumulator.add_delta``.
    """
    saw_text = False
    saw_tools = False
    # index -> arguments already forwarded (do not append the full string again)
    args_sent = set()
    opened = set()
    terminal = False

    def _index_of(event, item):
        idx = _ev_get(event, "output_index", None)
        if idx is None:
            idx = _item_field(item, "output_index", None)
        if idx is None:
            idx = 0
        return idx

    def _emit_new_call(index, item, arguments):
        nonlocal saw_tools
        call_id = _item_field(item, "call_id") or _item_field(item, "id")
        name = _item_field(item, "name")
        first = index not in opened
        send_args = arguments if (arguments and index not in args_sent) else None
        if not first and not send_args:
            return None
        if first:
            opened.add(index)
        if send_args:
            args_sent.add(index)
        saw_tools = True
        return _chat_chunk(tool_calls=[_tool_delta(
            index,
            call_id if first else None,
            name if first else None,
            send_args,
        )])

    for event in events:
        etype = _ev_get(event, "type", "") or ""
        if etype == "response.output_text.delta":
            delta = _ev_get(event, "delta", "") or ""
            if delta:
                saw_text = True
                yield _chat_chunk(content=delta)
            continue
        if etype == "response.output_item.added":
            item = _ev_get(event, "item")
            if _item_field(item, "type") == "function_call":
                chunk = _emit_new_call(_index_of(event, item), item, None)
                if chunk is not None:
                    yield chunk
            continue
        if etype == "response.function_call_arguments.delta":
            frag = _ev_get(event, "delta", "") or ""
            if frag:
                idx = _index_of(event, None)
                args_sent.add(idx)
                saw_tools = True
                yield _chat_chunk(tool_calls=[_tool_delta(idx, None, None, frag)])
            continue
        if etype == "response.function_call_arguments.done":
            full = _ev_get(event, "arguments", "") or ""
            idx = _index_of(event, None)
            item = {
                "call_id": _ev_get(event, "item_id", None),
                "name": _ev_get(event, "name", None),
            }
            chunk = _emit_new_call(idx, item, full)
            if chunk is not None:
                yield chunk
            continue
        if etype == "response.output_item.done":
            item = _ev_get(event, "item")
            if _item_field(item, "type") == "function_call":
                idx = _index_of(event, item)
                args = _item_field(item, "arguments", "") or ""
                chunk = _emit_new_call(idx, item, args if idx not in args_sent else None)
                if chunk is not None:
                    yield chunk
            continue
        if etype in ("response.completed", "response.incomplete"):
            resp = _ev_get(event, "response")
            if resp is None:
                resp = event
            shim = _adapt_response(resp, dlog, model=model)
            msg = shim.choices[0].message
            reason = shim.choices[0].finish_reason
            if saw_tools and reason == "stop":
                reason = "tool_calls"
            content = None if saw_text else (msg.content or None)
            calls = None if saw_tools else (_tool_deltas_from_shim(msg.tool_calls) or None)
            yield _chat_chunk(
                content=content,
                tool_calls=calls,
                finish_reason=reason,
                reasoning_items=msg.reasoning_items,
            )
            terminal = True
            continue
        if etype in ("response.failed", "error"):
            resp = _ev_get(event, "response")
            err = _ev_get(event, "message", "") or ""
            if not err and resp is not None:
                err_obj = _item_field(resp, "error")
                err = _item_field(err_obj, "message", "") or ""
            raise RuntimeError(err or f"Responses stream {etype}")
    if not terminal:
        raise RuntimeError("Responses stream ended before completion")


def responses_stream(client, model: str, messages: list, kwargs: dict,
                     retry_fn, dlog, raise_api_errors: bool = False):
    """Lazy chat-chunk iterator for a Responses ``stream=True`` call.

    Returns None when the request cannot be mapped (caller may retry without
    internal keys, or fall back). Does not drain the iterator. A finished
    response object — the shape current tests return — stays one chunk via
    ``shim_as_stream``.
    """
    try:
        rk = _build_responses_kwargs(model, messages, kwargs, dlog)
        if rk is None:
            return None
        rk = dict(rk)
        rk["stream"] = True
        created = retry_fn(lambda: client.responses.create(**rk))
        if _is_completed_response(created):
            return shim_as_stream(_adapt_response(created, dlog, model=model))
        return _iter_response_events(created, dlog, model=model)
    except Exception as err:
        dlog("gpt_responses_adapter_error", model=model,
             error_type=type(err).__name__, error=str(err)[:400])
        if raise_api_errors:
            raise
        return None
