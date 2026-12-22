"""services.pipeline.llm_calls: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import httpx
from crypto_utils import decrypt_api_key
from database import (
    get_setting,
    get_user_api_key,
)
from openai import OpenAI
from services.anthropic_billing import (
    AnthropicCreditExhaustedError as _AnthropicCreditExhaustedError,
    anthropic_credit_user_message as _anthropic_credit_user_message,
)
from services.gpt_retry import (
    GPTBillingCapError as _GPTBillingCapError,
    GPT_429_BILLING as _GPT_429_BILLING,
    api_call_with_billing_guard as _gpt_api_call_with_billing_guard,
    gpt_429_user_message as _gpt_429_user_message,
)
from services.grok_provider import (
    GROK_429_BILLING,
    _is_grok_model,
    get_grok_client,
    grok_429_user_message,
)
from services.grok_retry import GrokBillingCapError as _GrokBillingCapError
from services.prompt_cache import openai_prompt_cache_kwargs
from typing import Optional
from .common import (
    _dlog,
)
from .model_caps import (
    NO_TEMPERATURE_MODELS,
    REASONING_EFFORT_MODELS,
    _GPT62_MODELS,
    _GPT6_TOOLS_REQUIRE_NONE_EFFORT,
    _bounded_thinking_params,
    _chat_rejects_tools_with_effort,
    _is_claude_model,
    _is_gemini_model,
    _is_starved,
)

# ── QA-correction payload budgeter ──────────────────────────────────────────
# Guarantees a correction/retry payload fits the model context WITHOUT ever
# starving it. Replaces the old blind per-message `str(content)[:8000]` chop
# (~2k tokens) that silently deleted the full symbol code and the model's prior
# changes on any non-trivial file. Shared by BOTH OpenAI and Claude correction
# paths so neither can silently overflow or under-feed.
#
# ~300k chars ≈ ~75k tokens: >15x a realistic max correction payload (a
# 2,140-line file ≈ ~20k tokens) yet safely under the smallest context window
# we run. Realistic payloads pass through UNTOUCHED — clipping is a last resort
# for a pathological single message, and when it happens we clip head+tail
# (both ends preserved, never a blind head-chop) and emit a _dlog.
_CORRECTION_INPUT_CHAR_BUDGET = 300_000


def _fit_correction_messages(messages, *, session_id: str = "", user_id: str = ""):
    """Return messages guaranteed to fit context, preserving content when it fits.

    - Total under budget  -> returned unchanged (the normal case).
    - Total over budget   -> clip ONLY the single largest string message,
      head+tail, just enough to fit; emit a _dlog so traces show the clip.
    Never raises; on any error returns the input untouched.
    """
    try:
        msgs = list(messages or [])

        def _clen(m):
            c = m.get("content")
            return len(c) if isinstance(c, str) else 0

        total = sum(_clen(m) for m in msgs)
        if total <= _CORRECTION_INPUT_CHAR_BUDGET:
            return msgs

        # Over budget: find the single largest string message and clip it head+tail.
        idx = max(range(len(msgs)), key=lambda i: _clen(msgs[i]), default=-1)
        if idx < 0:
            return msgs
        content = msgs[idx].get("content", "")
        others = total - len(content)
        allow = max(4000, _CORRECTION_INPUT_CHAR_BUDGET - others)
        if len(content) <= allow:
            return msgs
        head = allow * 2 // 3
        tail = allow - head - 200  # room for the marker
        clipped = (
            content[:head]
            + f"\n\n... [{len(content) - head - tail} chars omitted to fit context] ...\n\n"
            + content[-tail:]
        )
        new_msgs = list(msgs)
        new_msgs[idx] = {**msgs[idx], "content": clipped}
        _dlog("correction_payload_clipped",
              original_chars=len(content), kept_chars=len(clipped),
              total_before=total, budget=_CORRECTION_INPUT_CHAR_BUDGET,
              message_index=idx, session_id=session_id, user_id=user_id)
        return new_msgs
    except Exception as _fce:
        _dlog("correction_payload_fit_error", error=str(_fce)[:200])
        return list(messages or [])


async def _stream_and_collect(aclient, **kwargs):
    """Stream a Claude call and return the final Message object.

    Used instead of aclient.messages.create() for large-token calls that would
    exceed the Anthropic SDK's 10-minute non-streaming limit (e.g. Opus 4.5
    with max_tokens=64000).  Returns the same Message object as .create().
    Retries automatically on transient API errors (429, 500, 503, overloaded).
    """
    from services.api_retry import async_api_call_with_retry
    async def _call():
        async with aclient.messages.stream(**kwargs) as strm:
            return await strm.get_final_message()
    return await async_api_call_with_retry(_call)


def _iter_openai_stream_chunks(stream, model: str = "", session_id: str = "", user_id: str = ""):
    """Yield only well-formed chunks from an OpenAI-SDK-shaped streaming
    iterator, skipping any chunk with an empty ``choices`` array.

    Real-world Grok-reachable streaming loops in this file used to do
    ``chunk.choices[0]`` unconditionally. xAI's own streaming docs
    (docs.x.ai/developers/model-capabilities/text/streaming) show a full
    ``usage`` object on every SSE chunk, and OpenRouter's documented
    error/debug streaming chunk format (openrouter.ai/docs/api_reference/
    errors-and-debugging) shows real chunks with ``"choices": []`` (mid-stream
    provider errors / debug-echo chunks). An empty ``choices`` array on an
    unconditional ``chunk.choices[0]`` access raises an unhandled
    ``IndexError`` and kills the whole response stream with no graceful
    fallback. This generator is a pure pass-through no-op for every normal
    chunk (GPT, Grok, or otherwise) that has a non-empty ``choices`` list —
    it only ever skips the previously-crashing empty-choices case.
    """
    for chunk in stream:
        if not chunk.choices:
            _dlog("grok_stream_chunk_empty_choices", session_id=session_id,
                  user_id=user_id, model=model,
                  has_usage=bool(getattr(chunk, "usage", None)))
            continue
        yield chunk


def _claude_image_blocks(messages: list) -> list:
    """Rewrite OpenAI ``image_url`` data parts as Claude ``image`` blocks.

    A build on a GPT or Grok model hands its message list to Claude for the
    correction call. Claude rejects the OpenAI shape with a 400, so the retry
    never reached a model (session d5a49d0b). Lists without such parts are
    returned unchanged; the caller's messages are never mutated.
    """
    out, changed = [], False
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            parts = []
            for part in content:
                url = ""
                if isinstance(part, dict) and part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url") or ""
                header, _, data = url.partition(",")
                if header.startswith("data:") and header.endswith(";base64") and data:
                    parts.append({"type": "image", "source": {
                        "type": "base64", "media_type": header[5:-len(";base64")], "data": data}})
                    changed = True
                else:
                    parts.append(part)
            message = {**message, "content": parts}
        out.append(message)
    return out if changed else messages


async def _safe_claude_call(aclient_inst, *, model: str,
                             desired_text_tokens: int,
                             thinking_budget: int | None = None,
                             retry_on_starve: bool = True,
                             **kwargs):
    """Starvation-proof async Claude API call.

    Guarantees:
      1. Always streams internally (prevents Anthropic timeout rejection).
      2. Thinking is budget-capped (text headroom is mathematically safe).
      3. If starvation still occurs, auto-retries with 2× budget + reduced
         effort before returning.

    Returns an Anthropic ``Message`` object (same as ``messages.create``).
    """
    params = _bounded_thinking_params(model, desired_text_tokens, thinking_budget)
    if "messages" in kwargs:
        kwargs["messages"] = _claude_image_blocks(kwargs["messages"])

    _dlog("safe_claude_call_entry",
          model=model, desired_text=desired_text_tokens,
          max_tokens=params.get("max_tokens"),
          budget=params.get("thinking", {}).get("budget_tokens"),
          effort=params.get("output_config", {}).get("effort"))

    msg = await _stream_and_collect(aclient_inst, model=model, **params, **kwargs)

    # A safeguard refusal has no text either, but re-asking the same model just
    # refuses again — hand it back so the caller can fall back to another model.
    if not _is_starved(msg) or _is_refusal_response(msg):
        _dlog("safe_claude_call_ok",
              model=model,
              output_tokens=getattr(getattr(msg, "usage", None), "output_tokens", None),
              stop_reason=getattr(msg, "stop_reason", None))
        return msg

    # ── Starvation detected — log + retry ────────────────────────────
    _dlog("thinking_starvation_detected",
          model=model, desired_text=desired_text_tokens,
          max_tokens=params.get("max_tokens"),
          budget=params.get("thinking", {}).get("budget_tokens"),
          stop_reason=getattr(msg, "stop_reason", None),
          block_types=[getattr(b, "type", "?") for b in msg.content])

    if not retry_on_starve:
        return msg

    # Starvation rescue: double the budget AND drop effort to "low".
    # This path fires only after the model already overthought so hard it
    # burned the whole token budget before writing text. Two counter-levers:
    # (1) 2x budget = more room, (2) lower thinking depth = less appetite for
    # thinking. Never escalate depth here — deeper thinking is the exact cause
    # of the starve. On an emergency retry, forcing text out beats overthinking.
    retry_budget = (thinking_budget or min(desired_text_tokens, 16_000)) * 2
    retry_params = _bounded_thinking_params(
        model, desired_text_tokens * 2, retry_budget)
    if "output_config" in retry_params:
        retry_params["output_config"] = {"effort": "low"}

    _dlog("thinking_starvation_retry",
          model=model, retry_max=retry_params.get("max_tokens"),
          retry_budget=retry_params.get("thinking", {}).get("budget_tokens"))

    msg = await _stream_and_collect(aclient_inst, model=model,
                                     **retry_params, **kwargs)
    if _is_starved(msg):
        _dlog("thinking_starvation_final_fail",
              model=model, stop_reason=getattr(msg, "stop_reason", None))
    else:
        _dlog("thinking_starvation_retry_ok",
              model=model,
              output_tokens=getattr(getattr(msg, "usage", None), "output_tokens", None),
              stop_reason=getattr(msg, "stop_reason", None))
    return msg


# Sonnet 5.5's safeguard classifiers decline in more categories than Sonnet 5
# (cyber, bio, frontier_llm, reasoning_extraction, general_harms). A decline is
# HTTP 200 with stop_reason "refusal", so it never raises — QA callers must
# check for it explicitly or they would parse the refusal text as a verdict.
def _qa_refusal_fallback_model() -> str:
    from services.model_roles import model_for
    return model_for("qa_refusal_fallback")


_QA_REFUSAL_FALLBACK_MODEL = _qa_refusal_fallback_model()


class _QARefusalError(ValueError):
    """QA model (and its fallback) declined the review; retrying will not help."""


def _is_refusal_response(msg) -> bool:
    """True when a Claude response was declined by the safeguard classifiers."""
    return getattr(msg, "stop_reason", None) == "refusal"


async def _safe_claude_call_refusal_fallback(aclient_inst, *, model: str,
                                             fallback_model: str | None = None,
                                             **kwargs):
    if fallback_model is None:
        fallback_model = _qa_refusal_fallback_model()
    """``_safe_claude_call`` that retries once on ``fallback_model`` after a refusal.

    Returns the fallback response, or the original refusal when the fallback is
    unset / identical to ``model`` (callers still see stop_reason == "refusal").
    """
    msg = await _safe_claude_call(aclient_inst, model=model, **kwargs)
    if not _is_refusal_response(msg) or not fallback_model or fallback_model == model:
        return msg
    _details = getattr(msg, "stop_details", None)
    _dlog("claude_refusal_fallback",
          model=model, fallback_model=fallback_model,
          category=getattr(_details, "category", None))
    return await _safe_claude_call(aclient_inst, model=fallback_model, **kwargs)


def _safe_claude_call_sync(sync_client, *, model: str,
                            desired_text_tokens: int,
                            thinking_budget: int | None = None,
                            retry_on_starve: bool = True,
                            **kwargs):
    """Starvation-proof **sync** Claude API call (surgeon thread-pool paths).

    Same guarantees as ``_safe_claude_call`` but blocking.  Uses
    ``api_call_with_retry`` for transient-error resilience.
    """
    from services.api_retry import api_call_with_retry

    params = _bounded_thinking_params(model, desired_text_tokens, thinking_budget)

    _dlog("safe_claude_call_sync_entry",
          model=model, desired_text=desired_text_tokens,
          max_tokens=params.get("max_tokens"),
          budget=params.get("thinking", {}).get("budget_tokens"),
          effort=params.get("output_config", {}).get("effort"))

    msg = api_call_with_retry(lambda: sync_client.messages.create(
        model=model, **params, **kwargs))

    if not _is_starved(msg):
        _dlog("safe_claude_call_sync_ok",
              model=model,
              output_tokens=getattr(getattr(msg, "usage", None), "output_tokens", None),
              stop_reason=getattr(msg, "stop_reason", None))
        return msg

    _dlog("thinking_starvation_detected_sync",
          model=model, desired_text=desired_text_tokens,
          max_tokens=params.get("max_tokens"),
          stop_reason=getattr(msg, "stop_reason", None),
          block_types=[getattr(b, "type", "?") for b in msg.content])

    if not retry_on_starve:
        return msg

    # Starvation rescue (sync): double the budget AND drop effort to "low".
    # Same rationale as the async path — this fires only after an overthink
    # starve, so counter with more room + shallower thinking. Never escalate.
    retry_budget = (thinking_budget or min(desired_text_tokens, 16_000)) * 2
    retry_params = _bounded_thinking_params(
        model, desired_text_tokens * 2, retry_budget)
    if "output_config" in retry_params:
        retry_params["output_config"] = {"effort": "low"}

    _dlog("thinking_starvation_retry_sync",
          model=model, retry_max=retry_params.get("max_tokens"))

    msg = api_call_with_retry(lambda: sync_client.messages.create(
        model=model, **retry_params, **kwargs))

    if _is_starved(msg):
        _dlog("thinking_starvation_final_fail_sync",
              model=model, stop_reason=getattr(msg, "stop_reason", None))
    else:
        _dlog("thinking_starvation_retry_ok_sync",
              model=model,
              output_tokens=getattr(getattr(msg, "usage", None), "output_tokens", None),
              stop_reason=getattr(msg, "stop_reason", None))
    return msg


def _extract_claude_text(response) -> str:
    """Safely extract text from a Claude API response.

    Models with adaptive/always-on thinking (Sonnet 5, Fable 5, Opus 4.x)
    return ThinkingBlock(s) before the TextBlock.  content[0].text crashes
    on a ThinkingBlock.  This iterates to find the first TextBlock instead.
    Returns '' if no text block is found (graceful degradation).
    """
    for block in response.content:
        if getattr(block, "type", None) == "text":
            return block.text or ""
    _dlog("extract_claude_text_no_text_block",
          stop_reason=getattr(response, "stop_reason", None),
          block_types=[getattr(b, "type", "?") for b in response.content])
    return ""


def _resolve_key(user_id: str, key_type: str) -> str:
    """Decrypt per-user API key. No global fallback — keys are per-user only."""
    if user_id:
        encrypted = get_user_api_key(user_id, key_type)
        if encrypted:
            try:
                return decrypt_api_key(encrypted)
            except Exception:
                _dlog("api_key_decrypt_failed", user_id=user_id, key_type=key_type)
    return ""


def _get_anthropic_key(user_id: str = "") -> str:
    key = _resolve_key(user_id, "anthropic")
    if not key:
        raise ValueError("Anthropic API key not configured. Go to Settings → API Keys to add it.")
    return key


def _friendly_error(e: Exception) -> str:
    """Translate technical API/pipeline errors into plain-English messages for the user."""
    msg = str(e)
    low = msg.lower()
    cls = type(e).__name__.lower()
    mod = (type(e).__module__ or "").lower()

    # Anthropic-specific errors
    # NOTE: the real anthropic SDK exception class is named e.g. "APIStatusError" -
    # the vendor name only appears in __module__ (e.g. "anthropic._exceptions" /
    # "anthropic"), never in __name__. Checking __name__ alone silently failed to
    # match any real SDK exception; kept as a fallback for wrapped/custom errors.
    if "anthropic" in cls or "anthropic" in mod or (("500" in msg or "529" in msg or "overload" in low) and "anthropic" in (cls + low)):
        if "overloaded" in low or "529" in msg:
            return ("The AI service is temporarily overloaded. "
                    "Please wait a moment and try again — it usually clears in a few seconds.")
        if "500" in msg or "internal_server_error" in low:
            return ("The AI service hit a temporary server error (500). "
                    "This usually resolves quickly — please try again.")
        if "context_length" in low or "too long" in low or "max_tokens" in low:
            return ("Your file may be too large to process in one pass. "
                    "Try uploading just the specific function or section you want to change.")
        if "rate_limit" in low or "429" in msg:
            return "You've hit the API rate limit. Wait a few seconds and try again."
        if "invalid" in low and "key" in low:
            return "Your Anthropic API key appears to be invalid. Check **Settings → API Keys**."
        if "content filtering" in low or "content_filter" in low:
            _dlog("friendly_error_anthropic_content_filter", raw_error=msg[:500])
            return ("Claude's content filter blocked this response. This can happen on certain "
                    "code patterns (e.g. security- or scraping-related logic) even when the code "
                    "itself is legitimate. Try rephrasing your request or breaking the change into "
                    "a smaller step.")
        # Session cb380321: Anthropic credit 400 must not fall through to the
        # generic "Something went wrong" / "file too large" copy.
        if isinstance(e, _AnthropicCreditExhaustedError) or any(
            m in low for m in (
                "credit balance is too low",
                "purchase credits",
                "plans & billing",
            )
        ):
            _dlog("friendly_error_anthropic_credit", raw_error=msg[:300])
            return _anthropic_credit_user_message()

    if isinstance(e, _AnthropicCreditExhaustedError):
        _dlog("friendly_error_anthropic_credit", raw_error=str(e)[:300])
        return _anthropic_credit_user_message()

    # Grok (xAI)-specific errors — additive only, never touches any branch
    # above. Reuses the classified-billing-429 marker exception raised by
    # services/grok_retry.py's grok_chat_create_with_billing_guard (gap #2):
    # a hard spend-cap 429 gets its own specific "add credits" copy instead
    # of falling through to the generic fallback message below.
    if isinstance(e, _GrokBillingCapError):
        return grok_429_user_message(GROK_429_BILLING, dlog=None)

    # OpenAI (GPT)-specific billing/quota-cap errors — additive only, never
    # touches any branch above or below. Reuses the classified-billing-429
    # marker exception raised by services/gpt_retry.py's
    # api_call_with_billing_guard (Gap D): a hard billing/quota/spend-limit
    # 429 gets its own specific "add credits / raise the limit" copy instead
    # of falling through to the generic "You've hit the OpenAI rate limit"
    # message in the OpenAI branch below, which would be actively misleading
    # for this case (retrying will never help).
    if isinstance(e, _GPTBillingCapError):
        _dlog("friendly_error_gpt_billing_cap", raw_error=str(e)[:300])
        return _gpt_429_user_message(_GPT_429_BILLING, dlog=None)

    # Gemini-specific errors
    if "google" in cls or "gemini" in low or "generativelanguage" in low:
        if "api_key" in low or "invalid" in low or "401" in msg:
            return "Your Google Gemini API key appears to be invalid. Check **Settings → API Keys**."
        if "quota" in low or "429" in msg:
            return "You've hit the Gemini API quota. Wait a moment and try again."
        if "safety" in low or "blocked" in low:
            return "Gemini blocked this request due to safety filters. Try rephrasing your request."
        if "not found" in low or "404" in msg:
            return "This Gemini model isn't available. Try a different model in Settings."

    # OpenAI-specific errors
    if "openai" in cls or ("openai" in low and ("error" in low or "429" in msg or "500" in msg)):
        if "rate_limit" in low or "429" in msg:
            return "You've hit the OpenAI rate limit. Wait a moment and try again."
        if "invalid" in low and "key" in low:
            return "Your OpenAI API key appears to be invalid. Check **Settings → API Keys**."
        if "context_length" in low or "too long" in low:
            return ("The context window is full. Try uploading a smaller file or asking about "
                    "a specific function.")

    # Connection / timeout
    if "timeout" in low or "timed out" in low:
        return ("The request timed out. This can happen with large files — "
                "try again or ask about a specific function instead of the whole file.")
    if "connect" in low and ("refused" in low or "error" in low):
        return "Couldn't reach the AI service. Check your internet connection and try again."

    # Already-friendly messages from our own validators (pass through as-is)
    if "not configured" in low and "api key" in low:
        return msg

    # Generic fallback — never show raw Python dict/object representations
    _dlog(
        "friendly_error_fallback_unmatched",
        error_type=cls,
        error_module=mod,
        message_snippet=msg[:300],
    )
    short = msg[:150].replace("{", "(").replace("}", ")").replace("'type'", "type")
    return f"Something went wrong. Please try again in a moment. *(Detail: {short})*"


def rename_openai_max_tokens(kwargs: dict, model: str = "") -> dict:
    """Move max_tokens onto max_completion_tokens. Mutates and returns kwargs.

    Same conversion _chat_create uses. Does not add temperature, cache
    headers, or retries. Safe for every OpenAI chat.completions call.
    """
    if "max_tokens" not in kwargs:
        return kwargs
    if "max_completion_tokens" not in kwargs:
        kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
        _dlog("chat_create_max_tokens_renamed",
              model=model, max_completion_tokens=kwargs["max_completion_tokens"])
    else:
        _popped = kwargs.pop("max_tokens")
        _dlog("chat_create_max_tokens_dropped",
              model=model, dropped=_popped,
              kept_max_completion_tokens=kwargs["max_completion_tokens"])
    return kwargs


def _chat_create(client: OpenAI, model: str, messages: list, temperature: float = 0.3, session_id: str = "", **kwargs):
    """Wrapper around client.chat.completions.create that drops temperature
    for reasoning models and injects reasoning_effort when configured.
    Also injects max_completion_tokens for reasoning models that require it.
    Retries automatically on transient API errors (429, 500, 503, overloaded)."""
    from services.api_retry import api_call_with_retry as _base_api_call_with_retry
    # Private flag, never sent to the API: the caller will split a cut-off reply into smaller
    # edits itself, so the single doubled-budget retry below would only pay for the same
    # oversized reply again (and outlast the step's time budget).
    _no_trunc_retry = bool(kwargs.pop("no_truncation_retry", False))
    # normalize_model: lowercases/strips ":suffix" like before, and also maps the `gpt-5.6` alias to
    # Sol and dated snapshots (gpt-5.5-2026-04-23) to the base id so they get the same request shape.
    from services.openai_model_caps import (
        normalize_model as _caps_normalize, clamp_effort as _caps_clamp,
        chat_supported as _caps_chat_ok, responses_only_for_tools as _caps_resp_only_tools,
        tools_chat_policy as _caps_tools_chat_policy,
    )
    base_model = _caps_normalize(model)
    if _is_grok_model(model) and "reasoning_effort" not in kwargs:
        try:
            from services.model_capabilities import grok_effort_kwargs as _grok_effort
            _grok_added = _grok_effort(model)
            if _grok_added:
                kwargs.update(_grok_added)
                _dlog("grok_reasoning_effort", model=model, effort=_grok_added.get("reasoning_effort"))
        except Exception as _grok_effort_err:
            _dlog("grok_reasoning_effort_error", model=model, error=str(_grok_effort_err)[:200])
    for _ck, _cv in openai_prompt_cache_kwargs(model, session_id).items():
        kwargs.setdefault(_ck, _cv)
    # Gap D: _chat_create is the single shared choke point (~24 call sites:
    # architect turns, corrections, QA, Surgeon, lint-fix, etc.) for every
    # provider that uses the OpenAI SDK shape. Plain api_call_with_retry
    # treats ANY 429 as transient and retries it — wrong for OpenAI billing/
    # quota/spend-limit 429s, which can never succeed on retry (see
    # services/gpt_retry.py docstring for the OpenAI-docs + community-report
    # citations backing this). Scope the new guard to models that are NOT
    # Grok/Gemini/Claude — Grok already has its own dedicated guard at its
    # primary call site (services/grok_retry.py, Gap #2) and Claude never
    # reaches this function (different SDK) — so this is additive-only and
    # cannot regress existing Grok/Gemini/Claude behavior through here.
    if _is_grok_model(model) or _is_gemini_model(model) or _is_claude_model(model):
        api_call_with_retry = _base_api_call_with_retry
        _dlog("chat_create_billing_guard_skipped_non_gpt", model=model)
    else:
        def api_call_with_retry(fn, max_retries=2, backoff=(1, 3)):
            return _gpt_api_call_with_billing_guard(
                fn, max_retries=max_retries, backoff=backoff,
                dlog=_dlog, model=model)
        _dlog("chat_create_billing_guard_active", model=model)
    # OpenAI deprecated max_tokens; newer models (GPT-4.1+, o-series, GPT-5.x)
    # require max_completion_tokens instead.  _chat_create is ONLY used with the
    # OpenAI SDK, so this conversion is always safe.
    rename_openai_max_tokens(kwargs, model)
    # Reasoning models (GPT-5.x, o-series) do not support the `stop` parameter.
    # Strip it centrally so no call site can accidentally trigger the 400 error.
    if base_model in NO_TEMPERATURE_MODELS and "stop" in kwargs:
        _popped_stop = kwargs.pop("stop")
        _dlog("chat_create_stop_stripped",
              model=model, base_model=base_model,
              stripped_stop=_popped_stop)
    if base_model in NO_TEMPERATURE_MODELS:
        # ── GPT-5.x / o-series reasoning branch (Claude models never enter here) ──
        # Phase 1 hardening (flag: gpt5_hardening, default ON): 32k budget,
        # explicit low reasoning_effort, finish_reason truncation retry.
        # Docs: reasoning tokens bill against max_completion_tokens; OpenAI says
        # reserve >= 25k, and truncation can occur with ZERO visible output.
        _gpt_hardened = False
        try:
            from services.gpt_reasoning import (
                apply_hardening_kwargs as _gh_apply,
                create_with_truncation_retry as _gh_create,
                responses_api_enabled as _gh_responses_on,
                responses_create as _gh_responses_create,
                responses_stream as _gh_responses_stream,
            )
            _gpt_hardened = _gh_apply(base_model, kwargs, REASONING_EFFORT_MODELS,
                                      get_setting, _dlog)
        except Exception as _gh_err:
            _dlog("gpt_hardening_import_error", model=model,
                  error_type=type(_gh_err).__name__, error=str(_gh_err)[:300])
            _gh_create = None
            _gh_responses_on = None
            _gh_responses_create = None
            _gh_responses_stream = None
        if not _gpt_hardened:
            # Legacy defaults — byte-for-byte the pre-hardening behavior.
            # NOTE (Grok): this injection is an exact-string membership test
            # against OpenAI o-series ids in REASONING_EFFORT_MODELS, so it can
            # never fire for a "grok-*" model id — xAI would reject/ignore the
            # o-series-shaped kwarg. No functional change is needed here; the
            # guarantee is asserted by
            # backend/tests/test_grok_tool_call_handling.py via
            # grok_provider.o_series_injection_can_misfire(), which fails if a
            # Grok-shaped id is ever added to that set.
            if base_model in REASONING_EFFORT_MODELS and "reasoning_effort" not in kwargs:
                _re = get_setting("reasoning_effort", "")
                if _re and _re.lower() in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
                    kwargs["reasoning_effort"] = _re.lower()
            if "max_completion_tokens" not in kwargs:
                kwargs["max_completion_tokens"] = 16384
        if base_model in _GPT62_MODELS and kwargs.get("reasoning_effort") == "none":
            kwargs["reasoning_effort"] = "low"
            _dlog("gpt62_none_effort_rewritten", model=model, effort="low")
        # Every model accepts a different set of effort values (docs, per model page): e.g. `max` is
        # a 400 on gpt-5.5, `none` is a 400 on gpt-6-astra/6.1-sol/6.2, `low` is a 400 on the -pro
        # models. The global `reasoning_effort` setting and call-site values are therefore snapped to
        # the nearest supported level here, the one place every OpenAI request passes through.
        if kwargs.get("reasoning_effort"):
            _clamped = _caps_clamp(base_model, kwargs["reasoning_effort"])
            if _clamped != kwargs["reasoning_effort"]:
                _dlog("reasoning_effort_clamped", model=model, requested=kwargs["reasoning_effort"],
                      sent=_clamped)
                if _clamped is None:
                    kwargs.pop("reasoning_effort", None)
                else:
                    kwargs["reasoning_effort"] = _clamped
        _is_stream = bool(kwargs.get("stream", False))
        _via_responses_stream = (
            _is_stream
            and kwargs.get("tools")
            and _caps_tools_chat_policy(base_model) in ("no", "effort_none")
            and _gh_responses_create is not None
        )

        def _force_none_for_chat():
            if (base_model in _GPT6_TOOLS_REQUIRE_NONE_EFFORT
                    and kwargs.get("tools")
                    and kwargs.get("reasoning_effort") != "none"):
                _prev_re = kwargs.get("reasoning_effort")
                kwargs["reasoning_effort"] = "none"
                _dlog("gpt6_sol_luna_tools_force_none_effort",
                      model=model, previous_effort=_prev_re)

        if not _via_responses_stream:
            _force_none_for_chat()
        _dlog("chat_create_reasoning_model",
              model=model, base_model=base_model,
              reasoning_effort=kwargs.get("reasoning_effort", "<not set>"),
              max_completion_tokens=kwargs.get("max_completion_tokens"),
              has_response_format="response_format" in kwargs,
              stream=kwargs.get("stream", False),
              gpt_hardened=_gpt_hardened)
        # Models whose Chat Completions has no function calling at all (GPT-6 Astra, 6.1 Sol/Terra,
        # 6.2 Astra/Sol) and models that are Responses-only (the -pro ids): always the Responses API.
        _must_responses_for_tools = (
            not _is_stream
            and (base_model in _GPT62_MODELS or _caps_resp_only_tools(base_model))
            and kwargs.get("tools")
            and _gh_responses_create is not None
        )
        if not _is_stream and not _caps_chat_ok(base_model) and not kwargs.get("tools") \
                and _gh_responses_create is not None:
            _shim = _gh_responses_create(client, model, messages, kwargs,
                                         api_call_with_retry, _dlog)
            if _shim is None:
                raise RuntimeError(
                    f"{base_model} is Responses-API-only; request mapping failed — "
                    "check logs for gpt_responses_*."
                )
            return _shim
        if _via_responses_stream:
            _policy = _caps_tools_chat_policy(base_model)
            _resp_stream = _gh_responses_stream(
                client, model, messages, kwargs, api_call_with_retry, _dlog,
                raise_api_errors=(_policy == "no"),
            )
            if _resp_stream is None and _has_internal_keys(messages):
                _resp_stream = _gh_responses_stream(
                    client, model, _strip_internal_keys(messages), kwargs,
                    api_call_with_retry, _dlog, raise_api_errors=(_policy == "no"),
                )
            if _resp_stream is not None:
                return _resp_stream
            if _policy == "no":
                raise RuntimeError(
                    f"{base_model} requires the Responses API for tool use; "
                    "request mapping failed — check logs for gpt_responses_*."
                )
            _force_none_for_chat()
        if _is_stream and not _caps_chat_ok(base_model):
            raise ValueError(
                f"{base_model} is available only through the Responses API and cannot be streamed "
                "through Chat Completions. Pick another model in Settings."
            )
        if _must_responses_for_tools:
            _shim = _gh_responses_create(client, model, messages, kwargs,
                                         api_call_with_retry, _dlog,
                                         raise_api_errors=True)
            if _shim is None:
                raise RuntimeError(
                    f"{base_model} requires the Responses API for tool use; "
                    "request mapping failed — check logs for gpt_responses_*."
                )
            return _shim
        # gpt-5.4+/5.5: Chat Completions 400s on function tools + reasoning
        # effort. Non-stream calls go to the Responses API (keeps reasoning).
        # If mapping fails, or the call is a stream (the Responses shim is
        # non-stream only), fall through with effort forced to "none" below.
        _tools_reject_effort = bool(kwargs.get("tools")) and _chat_rejects_tools_with_effort(base_model)
        if _tools_reject_effort and not _is_stream and _gh_responses_create is not None:
            _shim = _gh_responses_create(client, model, messages, kwargs,
                                         api_call_with_retry, _dlog)
            if _shim is not None:
                return _shim
            _dlog("gpt55_tools_responses_unavailable", model=model)
        if _tools_reject_effort and kwargs.get("reasoning_effort") != "none":
            _dlog("gpt55_stream_tools_force_none_effort",
                  model=model, previous_effort=kwargs.get("reasoning_effort"),
                  stream=_is_stream)
            kwargs["reasoning_effort"] = "none"
        # Phase 3 (flag: gpt_responses_api, default OFF): route non-stream calls
        # to the Responses API via a chat-completions-shaped shim. Any mapping
        # or API problem returns None and we fall back to Chat Completions.
        if not _is_stream and _gh_responses_on is not None and _gh_responses_on(get_setting):
            _shim = _gh_responses_create(client, model, messages, kwargs,
                                         api_call_with_retry, _dlog)
            if _shim is not None:
                return _shim
            _dlog("gpt_responses_fallback_to_chat_completions", model=model)
        if _is_stream or not _gpt_hardened or _gh_create is None or _no_trunc_retry:
            # Streams cannot be inspected for finish_reason here; hardening-off
            # keeps the original single-shot call.
            _chat_msgs = _strip_internal_keys(messages)
            return api_call_with_retry(
                lambda: client.chat.completions.create(model=model, messages=_chat_msgs, **kwargs))
        # Phase 1: single truncation retry on finish_reason=length / empty output.
        _chat_msgs = _strip_internal_keys(messages)
        return _gh_create(
            lambda _kw: api_call_with_retry(
                lambda: client.chat.completions.create(model=model, messages=_chat_msgs, **_kw)),
            kwargs, _dlog, model=model)
    return api_call_with_retry(
        lambda: client.chat.completions.create(
            model=model, messages=_strip_internal_keys(messages),
            temperature=temperature, **kwargs))


def _has_internal_keys(messages: list) -> bool:
    return any(isinstance(m, dict) and m.get("reasoning_items") for m in (messages or []))


def _strip_internal_keys(messages: list) -> list:
    out = []
    for m in messages or []:
        if isinstance(m, dict) and "reasoning_items" in m:
            m = {k: v for k, v in m.items() if k != "reasoning_items"}
        out.append(m)
    return out


def _get_client(user_id: str = "") -> OpenAI:
    key = _resolve_key(user_id, "openai")
    if not key:
        raise ValueError("OpenAI API key not configured. Go to Settings to add your key.")
    return OpenAI(api_key=key)


def _get_gemini_key(user_id: str = "") -> str:
    """Resolve Gemini/Google API key for user. Per-user only — no global fallback."""
    if user_id:
        encrypted = get_user_api_key(user_id, "gemini")
        if encrypted:
            try:
                return decrypt_api_key(encrypted)
            except Exception:
                _dlog("api_key_decrypt_failed", user_id=user_id, key_type="gemini")
    raise ValueError("Google Gemini API key not configured. Go to Settings → API Keys to add it.")


def _get_client_for_model(model: str, user_id: str = "", session_id: str = "") -> OpenAI:
    """Return an OpenAI-compatible client for the given model.
    Gemini models use Google's OpenAI-compat endpoint.
    Grok models use xAI's OpenAI-compat endpoint (https://api.x.ai/v1).
    All other models use the standard OpenAI endpoint.

    ``session_id`` is optional and purely additive: when a Grok model is
    routed, it is forwarded to ``get_grok_client`` so the returned client
    carries a stable ``x-grok-conv-id`` prompt-cache header for this
    conversation. Existing callers that omit it keep working unchanged
    (falls back to a user_id-only cache key).
    """
    if _is_grok_model(model):
        # xAI's Chat Completions API is OpenAI-SDK-compatible, so this is the
        # same base_url-swap pattern already proven for Gemini below — purely
        # additive, the Gemini and OpenAI branches are unchanged.
        return get_grok_client(user_id, dlog=_dlog, session_id=session_id)
    if _is_gemini_model(model):
        key = _get_gemini_key(user_id)
        return OpenAI(
            api_key=key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        )
    return _get_client(user_id)


def _should_use_ollama(model: Optional[str] = None, user_id: str = "") -> bool:
    """Check if we should use Ollama for this model."""
    if model and model.startswith("ollama:"):
        return True
    if get_setting("ollama_enabled", "false") == "true":
        return True
    return False


def _ollama_chat(messages: list, model: str, stream: bool = False):
    """Call Ollama API."""
    from services.offline.offline_client import (
        DEFAULT_KEEP_ALIVE,
        effective_num_ctx,
        ollama_connect_url,
        ollama_request_options,
        protect_system_prompt,
    )
    base_url = ollama_connect_url(get_setting("ollama_base_url", "http://localhost:11434"))
    ollama_model = model.replace("ollama:", "") if model.startswith("ollama:") else get_setting("ollama_model", "qwen2.5-coder:7b")
    safe = protect_system_prompt(messages, effective_num_ctx(ollama_model))

    payload = {
        "model": ollama_model,
        "messages": safe,
        "stream": stream,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        **ollama_request_options(ollama_model, {"temperature": 0.3}),
    }

    resp = httpx.post(f"{base_url}/api/chat", json=payload, timeout=120)
    resp.raise_for_status()

    if stream:
        return resp
    data = resp.json()
    try:
        from services.usage_meter import record_manual
        from services.usage_context import snapshot_usage_context
        record_manual(
            "ollama",
            model,
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            ctx=snapshot_usage_context(),
        )
    except Exception:
        pass
    return data["message"]["content"]


def _record_gemini_stream_usage(chunk, model: str) -> None:
    if chunk is None:
        return
    try:
        from services.usage_meter import record_gemini_chunk
        from services.usage_context import snapshot_usage_context
        record_gemini_chunk(chunk, model, ctx=snapshot_usage_context())
    except Exception:
        pass


async def _gemini_metered(stream, model: str):
    """Pass chunks through; record the last-seen usage_metadata even when the
    consumer stops early (cancel/disconnect), since Gemini bills what it generated."""
    last = None
    try:
        async for gpiece in stream:
            last = gpiece
            yield gpiece
    finally:
        _record_gemini_stream_usage(last, model)


def _record_ollama_stream_usage(data, model: str) -> None:
    if not data:
        return
    try:
        from services.usage_meter import record_manual
        from services.usage_context import snapshot_usage_context
        record_manual(
            "ollama",
            model,
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            ctx=snapshot_usage_context(),
        )
    except Exception:
        pass
