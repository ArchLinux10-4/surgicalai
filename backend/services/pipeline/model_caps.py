"""services.pipeline.model_caps: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import re
from .common import (
    _dlog,
)

# ── Per-model max output tokens (verified vs Anthropic docs) ─────────────────
# 128k-output models. Everything else falls back to 64000 (previous behavior).
_MODEL_MAX_OUTPUT = {
    "claude-sonnet-5-6": 128000,
    "claude-sonnet-5-5": 128000,
    "claude-sonnet-5": 128000,
    "claude-fable-5": 128000,       # also matches claude-fable-5-1 via prefix
    "claude-opus-5": 128000,        # also matches claude-opus-5-5 via prefix
    "claude-opus-4-8": 128000,
    "claude-opus-4-7": 128000,
    "claude-opus-4-6": 128000,
    "claude-sonnet-4-6": 128000,
    "claude-haiku-5-5": 128000,
    # OpenAI 4.1 family tops out at 32768 output tokens; the 64000 default made
    # every Ask/Plan call 400 ("max_tokens is too large: 64000"). The prefix
    # rule also covers gpt-4.1-mini and gpt-4.1-nano.
    "gpt-4.1": 32768,
}


_MAX_OUTPUT_DEFAULT = 64000


def _max_output_tokens(model: str) -> int:
    """Return the max output tokens for a model, with a safe default.

    Matches exact IDs and dated variants (e.g. "claude-sonnet-5-20260101").
    Never raises — unknown/blank models get the conservative default.
    """
    try:
        base = (model or "").strip().lower()
        for known, cap in _MODEL_MAX_OUTPUT.items():
            if base == known or base.startswith(known + "-"):
                _dlog("max_output_lookup", model=model, matched=known, cap=cap)
                return cap
        _dlog("max_output_lookup", model=model, matched="default", cap=_MAX_OUTPUT_DEFAULT)
        return _MAX_OUTPUT_DEFAULT
    except Exception as _moe:
        _dlog("max_output_lookup_error", error=str(_moe)[:200])
        return _MAX_OUTPUT_DEFAULT


# Models that do NOT accept a temperature parameter (reasoning / latest-gen models)
NO_TEMPERATURE_MODELS = {
    "gpt-5", "gpt-5-mini", "gpt-5-nano",
    "gpt-5.1", "gpt-5.1-mini", "gpt-5.1-codex",
    "gpt-5.2", "gpt-5.2-pro",
    "gpt-5.3",
    "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano",
    "gpt-5.5", "gpt-5.5-pro",
    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
    "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra",
    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
    "o1", "o1-mini", "o1-preview", "o3", "o3-mini", "o4-mini",
}


# Models that support the reasoning_effort parameter (none/low/medium/high/xhigh/max).
# When set in settings, _chat_create will pass it automatically.
REASONING_EFFORT_MODELS = {
    "gpt-5", "gpt-5-mini", "gpt-5-nano",
    "gpt-5.1", "gpt-5.1-mini", "gpt-5.1-codex",
    "gpt-5.2", "gpt-5.2-pro",
    "gpt-5.3",
    "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano",
    "gpt-5.5", "gpt-5.5-pro",
    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
    "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra",
    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
    "o3", "o3-mini", "o4-mini",
}


# GPT-6.2 Astra/Sol: tool calling requires Responses API; none effort is rejected.
_GPT62_MODELS = ("gpt-6.2-astra", "gpt-6.2-sol")


_GPT_TOOLS_EFFORT_REJECTED_RE = re.compile(r"^gpt-5\.[456](?:$|[-:])")


def _chat_rejects_tools_with_effort(model: str) -> bool:
    """True for models whose /v1/chat/completions rejects function tools when
    reasoning_effort is set to anything but "none" (gpt-5.4, gpt-5.5 and
    gpt-5.6 families, including dated snapshots and -mini/-nano/-pro/-sol/
    -terra/-luna). OpenAI's 400: "Function tools with reasoning_effort are not
    supported for gpt-5.6-luna in /v1/chat/completions. To use function tools,
    use /v1/responses"."""
    return bool(_GPT_TOOLS_EFFORT_REJECTED_RE.match((model or "").split(":")[0].lower()))


# GPT-6 Sol/Luna: Chat Completions function calling only works with
# reasoning_effort="none" (official model pages). Astra has no "none" level.
_GPT6_TOOLS_REQUIRE_NONE_EFFORT = ("gpt-6-sol", "gpt-6-luna")


def _is_claude_model(model: str) -> bool:
    """Check if a model ID is a Claude/Anthropic model."""
    return bool(model and model.startswith("claude-"))


def _is_gemini_model(model: str) -> bool:
    """Check if a model ID is a Gemini/Google model."""
    return bool(model and (model.startswith("gemini-") or model.startswith("models/gemini")))


def _is_gpt_model(model: str) -> bool:
    """OpenAI chat models. Ask/Plan gives these native lookup tools, like Grok."""
    if not model:
        return False
    base = model.split(":")[0].lower()
    return base.startswith("gpt-") or base.startswith(("o1", "o3", "o4"))


# Models confirmed to support extended thinking (budget_tokens).
# Extended-thinking support. All Claude 4.x families (Opus/Sonnet/Haiku 4.5+)
# emit thinking blocks; 3.7 also supports it. 3.5 does NOT and is excluded.
_THINKING_CAPABLE_PATTERNS = ("claude-opus-4", "claude-sonnet-4", "claude-haiku-4-5", "claude-3-7")


# Specific model versions that match a thinking-capable pattern above but do
# NOT actually support manual extended thinking (type:enabled / budget_tokens).
# Checked first inside _supports_thinking() so they are never sent that shape.
# NOTE: 4-7 and 4-8 use ADAPTIVE thinking only — handled by _uses_adaptive_thinking().
_THINKING_EXCLUDED_MODELS = ("claude-opus-4-7", "claude-opus-4-8")


# Models that require adaptive thinking (type:"adaptive") instead of manual
# budget_tokens.  On these models, type:"enabled" returns a 400 error.
# Adaptive mode also auto-enables interleaved thinking (no beta header needed).
# display defaults to "omitted" on these models — must set "summarized" explicitly
# or thinking panel content will come back as empty strings (silent bug).
# claude-opus-5 also matches claude-opus-5-5 (substring). claude-fable-5
# also matches claude-fable-5-1. Manual type:enabled is a 400 on all of these.
_ADAPTIVE_THINKING_MODELS = (
    "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    "claude-sonnet-4-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-fable-5",
    "claude-haiku-5-5",
)


# Opus 5.5, Fable 5.1, Sonnet 5.5 and Sonnet 5.6 reject tool_choice type "any"/"tool" with
# a 400 (docs: Migrating to Claude Opus 5.5 / Sonnet 5.5 / 5.6). Use auto + strict
# instead. Opus 5 and Sonnet 5 (without -5) still accept forced tool choice.
_NO_FORCED_TOOL_CHOICE_MODELS = (
    "claude-opus-5-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5",
    "claude-sonnet-5-6",
)


# 4-6 generation models support adaptive thinking and effort, but NOT 'xhigh'.
# Supported levels: max, high, medium, low.  Sending effort='xhigh' returns 400.
# Omitting effort entirely defaults to 'high' which is correct for these models.
_NO_XHIGH_EFFORT_MODELS = ("claude-opus-4-6", "claude-sonnet-4-6")


def _supports_thinking(model: str) -> bool:
    """Return True for models that support MANUAL extended thinking (type:enabled / budget_tokens).
    Adaptive thinking models (4.8, 4.7) are excluded here — they use _get_thinking_kwargs() instead.
    """
    if _is_claude_model(model):
        # Exclude specific versions that match a capable pattern but lack thinking support
        if any(excl in model for excl in _THINKING_EXCLUDED_MODELS):
            return False
        return any(model.startswith(p) or p in model for p in _THINKING_CAPABLE_PATTERNS)
    if _is_gemini_model(model):
        # Gemini 2.5+ models support thinking
        return "gemini-2.5" in model
    return False


def _uses_adaptive_thinking(model: str) -> bool:
    """Return True for Claude models that require adaptive thinking (type:'adaptive').
    These models reject type:'enabled'/budget_tokens with a 400 error.
    """
    return _is_claude_model(model) and any(m in model for m in _ADAPTIVE_THINKING_MODELS)


_STRICT_UNSUPPORTED_SCHEMA_KEYS = (
    "minimum", "maximum", "multipleOf", "minLength", "maxLength",
)


def _rejects_forced_tool_choice(model: str) -> bool:
    """True when the model 400s on tool_choice type any/tool (Opus 5.5, Fable 5.1, Sonnet 5.5/5.6)."""
    if not model:
        return False
    base = model.strip().lower()
    return any(base == m or base.startswith(m + "-") for m in _NO_FORCED_TOOL_CHOICE_MODELS)


def _claude_tool_choice_kwargs(model: str, forced_name: str, tools: list) -> dict:
    """Return tool_choice (+ maybe strict tools) for a Claude call that wants one tool.

    Opus 5.5 / Fable 5.1 / Sonnet 5.5 / 5.6 reject forced tool_choice; use auto + strict instead.
    Every other model keeps the historical forced shape.
    """
    if _rejects_forced_tool_choice(model):
        strict_tools = []
        for t in tools or []:
            if not isinstance(t, dict):
                strict_tools.append(t)
                continue
            patched = dict(t)
            patched["strict"] = True
            schema = patched.get("input_schema")
            if isinstance(schema, dict):
                schema = dict(schema)
                schema["additionalProperties"] = False
                # Nested objects in properties also need additionalProperties:false
                # for Anthropic strict mode — patch top-level object schemas only
                # here; tool schemas in this codebase are flat objects.
                props = schema.get("properties")
                if isinstance(props, dict):
                    new_props = {}
                    for pk, pv in props.items():
                        if isinstance(pv, dict):
                            # Strict mode 400s on numeric/length constraints
                            # (e.g. submit_file_rewrite.confidence min/max).
                            pv = {k: v for k, v in pv.items()
                                  if k not in _STRICT_UNSUPPORTED_SCHEMA_KEYS}
                        if isinstance(pv, dict) and pv.get("type") == "object":
                            nested = dict(pv)
                            nested.setdefault("additionalProperties", False)
                            new_props[pk] = nested
                        elif isinstance(pv, dict) and pv.get("type") == "array":
                            items = pv.get("items")
                            if isinstance(items, dict) and items.get("type") == "object":
                                nested_items = dict(items)
                                nested_items.setdefault("additionalProperties", False)
                                arr = dict(pv)
                                arr["items"] = nested_items
                                new_props[pk] = arr
                            else:
                                new_props[pk] = pv
                        else:
                            new_props[pk] = pv
                    schema["properties"] = new_props
                patched["input_schema"] = schema
            strict_tools.append(patched)
        _dlog("claude_forced_tool_downgraded_to_auto_strict",
              model=model, tool_name=forced_name)
        return {
            "tools": strict_tools,
            "tool_choice": {"type": "auto"},
        }
    return {
        "tools": tools,
        "tool_choice": {"type": "tool", "name": forced_name},
    }


def _get_thinking_kwargs(model: str, budget: int) -> dict:
    """Return the correct `thinking` kwarg dict for any model.

    - Adaptive models (4.8, 4.7): {"thinking": {"type": "adaptive", "display": "summarized"}}
      IMPORTANT: display defaults to "omitted" on these models — must be set to "summarized"
      explicitly or thinking blocks come back as empty strings (silent failure).
      No budget_tokens parameter — effort is set separately via _get_effort_kwargs().

    - Manual thinking models (4.6, 3.7): {"thinking": {"type": "enabled", "budget_tokens": N}}

    - All other models: {} (no thinking params, safe to ** spread)
    """
    if _uses_adaptive_thinking(model):
        # Adaptive models REJECT type:"enabled" / budget_tokens with a 400.
        # Must use type:"adaptive" — budget caps aren't possible.
        # Starvation protection comes from _safe_claude_call's retry layer.
        # display must be "summarized" or thinking blocks are empty strings.
        return {"thinking": {"type": "adaptive", "display": "summarized"}}
    if _supports_thinking(model):
        return {"thinking": {"type": "enabled", "budget_tokens": budget}}
    return {}


def _get_effort_kwargs(model: str) -> dict:
    """Return output_config kwargs for models that support effort control.

    Adaptive models send the user's saved effort (Settings → Effort), clamped to
    the levels in data/model_capabilities.json. With nothing saved they send
    ``medium``. That is the app default, not the vendor default: ``xhigh`` and
    ``high`` drove thinking phases past the streaming no-text ceiling (trace
    7c213236: 181s of thinking on a 3-file task, then a ceiling abort with zero
    edits). Returns {} for models that do not take effort (safe to ** spread).
    A broken capability file falls back to ``medium`` rather than failing the call.
    """
    if not _uses_adaptive_thinking(model):
        return {}
    try:
        from services import model_capabilities as _mc
        if _mc.row_for(model) is None:
            return {"output_config": {"effort": "medium"}}
        return _mc.claude_effort_kwargs(model)
    except Exception as _e:
        _dlog("claude_effort_config_error", model=model, error=str(_e)[:200])
        return {"output_config": {"effort": "medium"}}


# ── Starvation-proof Claude API helpers ──────────────────────────────────
#
# Problem: adaptive-thinking models (Sonnet 5, Opus 4.x) have NO thinking
# budget cap.  With small max_tokens + complex input the model can spend
# ALL tokens thinking → zero text output ("thinking starvation").
#
# Solution: Manual-thinking models use {"type": "enabled", "budget_tokens": N}
# which hard-caps thinking within max_tokens.  Adaptive models REJECT
# type:"enabled" so they use {"type": "adaptive"} — starvation protection
# comes from _safe_claude_call's detection + retry layer instead.
#
# Three layers of protection:
#   1. _bounded_thinking_params() — correct params, budget < max_tokens
#   2. _is_starved()             — detects zero-text responses
#   3. _safe_claude_call()       — streams + starvation retry
# ─────────────────────────────────────────────────────────────────────────

def _bounded_thinking_params(model: str, desired_text_tokens: int,
                              thinking_budget: int | None = None) -> dict:
    """Build Claude params with text headroom protection.

    Manual-thinking models: ``{"type": "enabled", "budget_tokens": N}``
    hard-caps thinking so the model cannot consume all max_tokens.

    Adaptive models: ``{"type": "adaptive"}`` — these REJECT type:"enabled"
    with a 400 error.  Starvation protection shifts to _safe_claude_call's
    detection + retry layer.

    Formula (manual models):
        max_tokens = min(desired_text + budget, model_limit)
        budget     = min(budget, max_tokens // 2)   # never >50 % thinking
    """
    if not (_uses_adaptive_thinking(model) or _supports_thinking(model)):
        return {"max_tokens": desired_text_tokens}

    budget = thinking_budget if thinking_budget is not None else min(desired_text_tokens, 16_000)
    model_limit = _max_output_tokens(model)
    max_tok = min(desired_text_tokens + budget, model_limit)

    if _uses_adaptive_thinking(model):
        # Adaptive models REJECT type:"enabled" / budget_tokens with a 400.
        # Can't hard-cap thinking — starvation protection comes from
        # _safe_claude_call's detection + retry layer.
        result: dict = {
            "max_tokens": max_tok,
            "thinking": {"type": "adaptive", "display": "summarized"},
        }
        effort = _get_effort_kwargs(model)
        if effort:
            result.update(effort)
        return result

    # Manual thinking models (3.7, older 4.x) — budget_tokens IS supported
    # Hard rule: thinking never takes more than half of max_tokens
    budget = min(budget, max_tok // 2)
    budget = max(budget, 1024)  # floor — always allow some thinking

    return {
        "max_tokens": max_tok,
        "thinking": {"type": "enabled", "budget_tokens": budget},
    }


def _is_starved(response) -> bool:
    """True when a response contains zero usable text (all thinking)."""
    if not hasattr(response, "content"):
        return False
    return not any(
        hasattr(b, "text") and b.text.strip()
        for b in response.content
    )
