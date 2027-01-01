"""services.pipeline.natural_pipeline: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import os as _os
import asyncio
import copy
import json
import logging
import re
import time
import uuid
from database import get_setting
from services.model_roles import model_for
from services.cli_approval import approval_wait_s as _approval_wait_s
from models.schemas import (
    SurgicalChange,
    SymbolInfo,
    SymbolType,
)
from services.anthropic_billing import (
    AnthropicCreditExhaustedError as _AnthropicCreditExhaustedError,
    anthropic_credit_user_message as _anthropic_credit_user_message,
    credit_pause_public_view as _credit_pause_public_view,
    get_credit_pause as _get_credit_pause,
    raise_if_anthropic_credit_error as _raise_if_anthropic_credit_error,
    save_credit_pause as _save_credit_pause,
)
from services.best_practices import BUILD_BEST_PRACTICES
from services.edit_composition import (
    covers as _covers_op,
    foreign_lines as _foreign_lines,
    has_foreign_block as _has_foreign_block,
    merge_companion_ops as _merge_companion_ops,
)
from services.symbol_label import resolve_symbol_for_edit as _resolve_symbol_for_edit
from services import correction_snapshot as _correction_snapshot
from services.change_overlap import collapse_contained
from services.log_safe import exc_fields, log_swallowed


def _sys_exc():
    import sys
    return sys.exc_info()[1]

from services.project_files import project_file_oracle as _project_file_oracle
from services.plan_step_outcome import parse_step_outcome as _parse_step_outcome, STEP_OUTCOME_RULES, bare_reply
from services.build_syntax_check import _parse_error
from services.model_context import (
    MAX_READS, NEED_CONTEXT_RULES, budget_chars, fit, parse_need_context, read_more, run_with_reads,
)
from services.plan_questions import edit_questions_allowed
from services.plan_step_outcome import UNVERIFIED_NOOP_REASON, VERIFIED_EXISTING_REASON
from services.step_evidence import (
    excerpts_for_review as _excerpts_for_review,
    identity_outcome as _identity_outcome,
    verify_existing as _verify_existing,
)
from services.change_operations import (
    build_operations as _build_operations,
    sentinel_dropped as _sentinel_dropped,
)
from services.grok_agent_tools import (
    StreamedToolCallAccumulator as _GrokToolCallAccumulator,
    aiter_sync as _grok_aiter_sync,
    build_grok_agent_instruction as _grok_build_agent_instruction,
    build_grok_agent_tools as _grok_build_tools,
    build_grok_system_suffix as _grok_build_system_suffix,
    extract_reasoning_delta as _grok_extract_reasoning_delta,
    format_tool_call_progress as _grok_format_tool_progress,
    normalize_dispatch_pair as _grok_normalize_dispatch_pair,
    summarize_translation_progress as _grok_summarize_translation_progress,
    translate_tool_calls as _grok_translate_tool_calls,
)
from services.grok_loop_guard import check_repeated_calls as _grok_check_repeated_calls
from services.grok_provider import (
    _is_grok_model,
    get_grok_client,
    strip_unsupported_params,
)
from services.grok_retry import (
    grok_api_error_fields as _grok_api_error_fields,
    grok_chat_create_with_billing_guard as _grok_chat_create_with_billing_guard,
    grok_request_fields as _grok_request_fields,
)
from services.prompt_cache import claude_cache_control
from services.prose_break import separate_turn_prose
from .common import (
    AsyncAnthropic,
    LARGE_FILE_WINDOW,
    _DEFAULT_ARCH_MODEL,
    _dlog,
    _sse_line,
    logger,
    parser,
)
from .file_context import (
    _build_codebase_context_for_creator,
    _build_symbol_correction,
    _fetch_requested_files_context,
    _fuzzy_find_symbol,
    _resolve_search_multifile,
)
from .file_requests import (
    CLAUDE_CONTEXT_TAG_KINDS,
    CONTEXT_TAG_KINDS,
    _eos_recover_blocks,
    _extract_edit_blocks,
    _looks_like_edit_block,
    _parse_filereq_content,
    _parse_history_content,
    _parse_sheet_content,
    _parse_plan_content,
    _parse_search_content,
    _recover_stopped_plan_tag,
    build_filereq_search_variants,
    check_filereq_hard_limit,
    file_not_found_message,
    filereq_path_matches,
    pick_no_edits_notice,
    recover_stopped_context_tag,
    resolve_chat_file,
    resolve_file_request_batch,
)
from .json_repair import (
    _build_architect_checkpoint_resolved,
    _extract_json_from_text,
    _infer_new_file_from_raw,
    _regex_extract_edit_block,
    _repair_json,
    normalize_plan_new_file,
)
from .llm_calls import (
    _chat_create,
    _friendly_error,
    _get_anthropic_key,
    _get_client,
    _get_client_for_model,
    _iter_openai_stream_chunks,
    _safe_claude_call,
    _safe_claude_call_refusal_fallback,
    _stream_and_collect,
)
from .model_caps import (
    _get_effort_kwargs,
    _get_thinking_kwargs,
    _is_claude_model,
    _is_gpt_model,
    _max_output_tokens,
)
from .plan_window import (
    PLAN_DECOMPOSE_MAX_PARTS,
    PLAN_EXECUTE_MAX_WINDOW,
    apply_plan_edit_to_content,
    compiler_context,
    compute_plan_execute_window,
    expand_plan_execute_window_for_declarations,
    import_companion_op,
    step_import_context,
    names_introduced_by_edit,
    window_text_without_names,
    parse_plan_followup_verdict,
    parse_plan_step_refusal,
    plan_step_excerpt,
    symbol_outline,
)
from .prompts import (
    NATURAL_SYSTEM,
    _CODE_QUALITY_SECTION,
    _NATURAL_DATA_SECTION,
    _assemble_natural,
    grok_natural_system,
)
from .qa import (
    MAX_QA_RETRIES,
    _log_qa_result,
    qa_needs_heal,
    companion_may_elevate,
    _run_qa_for_new_file,
    _verify_cannot_anchor_claim,
    attribute_tsc_errors_to_indices,
    diff_introduced_errors,
    companion_context,
    run_qa_agent,
    wrong_symbol_reason,
)
from .snippet_apply import (
    _apply_correction_line_splice,
    _apply_file_level_insertion,
    _apply_fuzzy_splice,
    _apply_snippet_by_lines,
    _apply_snippet_to_symbol,
    _augment_windows_with_qa_refs,
    _bracket_balance_reason,
    _brace_delta_reason,
    _splice_balance_regression_reason,
    _build_cross_edit_context,
    _compute_target_element,
    _extract_local_declared_identifiers,
    _find_changed_windows,
    _fragment_reason,
    _line_splice_would_lose_content,
    _locate_snippet_fuzzy,
    _locate_snippet_in_text,
    _make_diff,
    _mw_window_content_duplication,
    _mw_window_content_gain,
    _mw_window_content_loss,
    _plan_chain_splice_method,
    _supersede_correction_insertions,
    compose_symbol_edits,
    should_defer_no_fixes_for_collapse,
    should_try_path_l_linesplice,
)


def _qa_heal_correction_model(aclient, arch_model: str) -> str:
    """Model that writes the fix in the QA heal loop.

    Claude when the user has an Anthropic client. Without one (an OpenAI-only
    or Grok-only user) the loop used to skip its fix call entirely and leave
    the blocked code on the card, so use the user's Grok model for a Grok
    architect and the OpenAI correction role otherwise.
    """
    if aclient is not None:
        return model_for("qa_correction")
    if _is_grok_model(arch_model):
        return arch_model
    return model_for("qa_correction_openai")


async def _qa_heal_correction_call(aclient, *, arch_model: str, user_id: str,
                                   session_id: str, **claude_kwargs):
    """The fix call of the QA heal loop, on whichever provider the user has.

    With a Claude client this is exactly ``_stream_and_collect(aclient, ...)``.
    Without one it goes to the Grok or GPT correction helper, which return a
    message-shaped object (``.content`` blocks with ``.text``), so callers read
    the reply the same way. ``claude_kwargs`` carries Claude-only arguments
    (thinking, effort); the fallback helpers take only model, system and
    messages.
    """
    started = time.monotonic()
    provider = "claude" if aclient is not None else ("grok" if _is_grok_model(arch_model) else "gpt")
    try:
        msg = await _qa_heal_correction_call_inner(
            aclient, arch_model=arch_model, user_id=user_id, session_id=session_id, **claude_kwargs)
    except Exception as exc:
        _dlog("heal_call_failed", session_id=session_id, user_id=user_id, provider=provider,
              model=claude_kwargs.get("model"), elapsed_ms=int((time.monotonic() - started) * 1000),
              **exc_fields(exc))
        raise
    from services.heal_reply import describe_reply
    _dlog("heal_call_done", session_id=session_id, user_id=user_id,
          elapsed_ms=int((time.monotonic() - started) * 1000),
          **describe_reply(msg, provider=provider, model=str(claude_kwargs.get("model") or "")))
    return msg


async def _qa_heal_correction_call_inner(aclient, *, arch_model: str, user_id: str,
                                         session_id: str, **claude_kwargs):
    if aclient is not None:
        return await _stream_and_collect(aclient, **claude_kwargs)
    common = dict(
        model=claude_kwargs["model"], desired_text_tokens=12000,
        system=claude_kwargs["system"], messages=claude_kwargs["messages"],
        chat_create=_chat_create, dlog=_dlog, get_setting=get_setting,
        session_id=session_id, user_id=user_id,
    )
    if _is_grok_model(arch_model):
        from services.grok_correction import safe_grok_correction_call
        return await safe_grok_correction_call(
            _get_client_for_model(arch_model, user_id, session_id=session_id), **common)
    from services.gpt_correction import safe_gpt_correction_call
    return await safe_gpt_correction_call(_get_client(user_id), **common)


async def _retry_truncated_edit(
    aclient,
    arch_model: str,
    filename: str,
    symbol_name: str,
    file_content: str,
    smap,
    user_request: str,
    session_id: str = "",
    user_id: str = "",
) -> str | None:
    """
    Retry a single truncated edit with a focused Claude call.
    
    Instead of asking Claude to produce ALL edits in one response,
    this gives it just ONE file and asks for ONE edit block.
    Returns the raw edit block JSON string, or None on failure.
    """
    import asyncio
    import json as _json

    # Build a focused symbol index for this file
    sym_index = ""
    if smap:
        lines = []
        for sym in smap.symbols:
            lines.append(f"  {sym.symbol_type.value}: {sym.name} (L{sym.start_line}-L{sym.end_line})")
        sym_index = "SYMBOL INDEX:\n" + "\n".join(lines) + "\n\n"

    focused_system = (
        "You are SurgicalAI. Write EXACTLY ONE <surgical_edit> block for the "
        f"symbol '{symbol_name}' in '{filename}'.\n\n"
        "For JSX/TSX/HTML: before writing the edit, verify your tag balance — "
        "count opening vs closing tags at each nesting level and confirm they match. "
        "Then emit the edit block.\n\n"
        "Format:\n"
        "<surgical_edit>\n"
        '{"filename": "...", "symbol": "...", "description": "...", "new_code": "..."}\n'
        "</surgical_edit>\n\n"
        "For large symbols, use a targeted edit with old_code + new_code instead of "
        "rewriting the entire symbol."
    )

    focused_messages = [{
        "role": "user",
        "content": (
            f"User request: {user_request}\n\n"
            f"━━━ FILE: {filename} ━━━\n"
            f"{sym_index}"
            f"{file_content}"
        ),
    }]

    try:
        _retry_edit_kwargs = {
            "model": arch_model,
            "max_tokens": _max_output_tokens(arch_model),
            "system": focused_system,
            "messages": focused_messages,
        }
        _retry_edit_thinking_kwargs = _get_thinking_kwargs(arch_model, 10000)
        _retry_edit_effort_kwargs = _get_effort_kwargs(arch_model)
        _retry_edit_kwargs.update(_retry_edit_thinking_kwargs)
        _retry_edit_kwargs.update(_retry_edit_effort_kwargs)
        _dlog("retry_truncated_edit_kwargs",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              model=arch_model,
              thinking_kwargs=_retry_edit_thinking_kwargs,
              effort_kwargs=_retry_edit_effort_kwargs)

        _chunks = []
        _retry_t0 = time.time()
        try:
            async with asyncio.timeout(120):
                async with aclient.messages.stream(**_retry_edit_kwargs) as _stream:
                    async for _t in _stream.text_stream:
                        _chunks.append(_t)
        except TimeoutError:
            _dlog("retry_truncated_edit_timeout",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name,
                  duration_s=round(time.time() - _retry_t0, 1),
                  chunks_so_far=len(_chunks))
            return None

        _dlog("retry_truncated_edit_stream_done",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              duration_s=round(time.time() - _retry_t0, 1),
              chunk_count=len(_chunks),
              text_len=len("".join(_chunks)))
        text = "".join(_chunks).strip()

        EDIT_OPEN = "<surgical_edit>"
        EDIT_CLOSE = "</surgical_edit>"
        start = text.find(EDIT_OPEN)
        end = text.find(EDIT_CLOSE)

        if start != -1 and end != -1:
            raw = text[start + len(EDIT_OPEN):end].strip()
            _json.loads(raw)  # validate parseable
            _dlog("retry_truncated_success",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name,
                  raw_len=len(raw))
            return raw

        _dlog("retry_truncated_no_block",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              response_preview=text[:200])
        return None

    except Exception as e:
        _dlog("retry_truncated_error",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              error=str(e))
        return None


async def _retry_truncated_newfile(
    aclient,
    arch_model: str,
    filename: str,
    user_request: str,
    session_id: str = "",
    user_id: str = "",
) -> str | None:
    """
    Retry a single truncated new-file creation with a focused Claude call.

    Mirrors _retry_truncated_edit but for <new_file> blocks: instead of
    asking Claude to produce ALL files in one response, this gives it just
    ONE filename and asks it to write the complete file from scratch.
    Returns the raw new_file block JSON string, or None on failure.
    """
    import asyncio
    import json as _json

    focused_system = (
        "You are SurgicalAI. Write EXACTLY ONE <new_file> block for the "
        f"file '{filename}'.\n\n"
        "Format:\n"
        "<new_file>\n"
        '{"filename": "...", "language": "...", "summary": "...", "content": "..."}\n'
        "</new_file>\n\n"
        "Write production-ready code — no stubs, no TODOs, no placeholders. "
        "Include all necessary imports. The file should be immediately usable."
    )

    focused_messages = [{
        "role": "user",
        "content": (
            f"User request: {user_request}\n\n"
            f"Write the complete file '{filename}' now, in full."
        ),
    }]

    try:
        _retry_newfile_kwargs = {
            "model": arch_model,
            "max_tokens": _max_output_tokens(arch_model),
            "system": focused_system,
            "messages": focused_messages,
        }
        _retry_newfile_thinking_kwargs = _get_thinking_kwargs(arch_model, 10000)
        _retry_newfile_effort_kwargs = _get_effort_kwargs(arch_model)
        _retry_newfile_kwargs.update(_retry_newfile_thinking_kwargs)
        _retry_newfile_kwargs.update(_retry_newfile_effort_kwargs)
        _dlog("retry_truncated_newfile_kwargs",
              session_id=session_id, user_id=user_id,
              filename=filename,
              model=arch_model,
              thinking_kwargs=_retry_newfile_thinking_kwargs,
              effort_kwargs=_retry_newfile_effort_kwargs)

        _chunks = []
        _retry_t0 = time.time()
        try:
            async with asyncio.timeout(120):
                async with aclient.messages.stream(**_retry_newfile_kwargs) as _stream:
                    async for _t in _stream.text_stream:
                        _chunks.append(_t)
        except TimeoutError:
            _dlog("retry_truncated_newfile_timeout",
                  session_id=session_id, user_id=user_id,
                  filename=filename,
                  duration_s=round(time.time() - _retry_t0, 1),
                  chunks_so_far=len(_chunks))
            return None

        _dlog("retry_truncated_newfile_stream_done",
              session_id=session_id, user_id=user_id,
              filename=filename,
              duration_s=round(time.time() - _retry_t0, 1),
              chunk_count=len(_chunks),
              text_len=len("".join(_chunks)))
        text = "".join(_chunks).strip()

        FILE_OPEN = "<new_file>"
        FILE_CLOSE = "</new_file>"
        start = text.find(FILE_OPEN)
        end = text.find(FILE_CLOSE)

        if start != -1 and end != -1:
            raw = text[start + len(FILE_OPEN):end].strip()
            _json.loads(raw)  # validate parseable
            _dlog("retry_truncated_newfile_success",
                  session_id=session_id, user_id=user_id,
                  filename=filename, raw_len=len(raw))
            return raw

        _dlog("retry_truncated_newfile_no_block",
              session_id=session_id, user_id=user_id,
              filename=filename, response_preview=text[:200])
        return None

    except Exception as e:
        _dlog("retry_truncated_newfile_error",
              session_id=session_id, user_id=user_id,
              filename=filename, error=str(e))
        return None


class _PlanSymbolNotFound(Exception):
    """The plan step's symbol is not in the file. Do not call the model."""


class _PlanStepTimeout(Exception):
    """One plan step's model call exceeded its timeout."""


async def _execute_single_new_file(
    aclient, model: str,
    filename: str, description: str, user_request: str,
    session_id: str = "", user_id: str = "",
    max_wait_s: float = 120.0,
    *,
    on_text=None,
    hard_ceiling_s: float | None = None,
) -> str | None:
    """One <new_file> block for a plan step that creates a file."""
    focused_system = (
        "You are SurgicalAI. Write EXACTLY ONE <new_file> block.\n\n"
        "<new_file>\n"
        '{"filename": "...", "language": "...", "summary": "...", "content": "..."}\n'
        "</new_file>\n\n"
        "Write the complete file. No placeholders."
    )
    focused_user = (
        f"Create `{filename}`.\n"
        f"What it should do: {description}\n\n"
        f"User's original request: {user_request}\n"
    )
    try:
        chunks = []
        _acc = ""
        _idle_s = 45.0
        _t0 = time.monotonic()
        _first_s = None
        _loop = asyncio.get_running_loop()
        _window = max(5.0, float(max_wait_s))
        _hard_stop = _loop.time() + max(_window, float(hard_ceiling_s or 0))
        async with asyncio.timeout(_window) as _cm:
            async with aclient.messages.stream(
                model=model,
                max_tokens=_max_output_tokens(model),
                system=focused_system,
                messages=[{"role": "user", "content": focused_user}],
            ) as stream:
                async for piece in stream.text_stream:
                    chunks.append(piece)
                    if _first_s is None:
                        _first_s = round(time.monotonic() - _t0, 1)
                    _cm.reschedule(min(_hard_stop, max(_cm.when() or 0.0, _loop.time() + _idle_s)))
                    if on_text is not None:
                        _acc += piece
                        try:
                            on_text(_acc)
                        except Exception:
                            pass
                _final = None
                if hasattr(stream, "get_final_message"):
                    _final = await stream.get_final_message()
        if _final is not None and getattr(_final, "stop_reason", None) == "refusal":
            _fb = model_for("qa_refusal_fallback")
            if _fb and _fb != model:
                _dlog("plan_step_refusal_fallback", session_id=session_id, user_id=user_id,
                      filename=filename, model=model, fallback_model=_fb)
                return await _execute_single_new_file(
                    aclient, _fb, filename, description, user_request,
                    session_id, user_id, max_wait_s=max_wait_s, on_text=on_text,
                    hard_ceiling_s=hard_ceiling_s)
        text = "".join(chunks)
        start = text.find("<new_file>")
        end = text.find("</new_file>")
        if start != -1 and end != -1 and end > start:
            raw = text[start + len("<new_file>"):end].strip()
            _dlog("plan_create_success", session_id=session_id, user_id=user_id,
                  filename=filename, raw_len=len(raw))
            return raw
        _dlog("plan_create_no_block", session_id=session_id, user_id=user_id,
              filename=filename, response_preview=text[:200])
        return None
    except TimeoutError:
        # Say whether the stream was silent or still producing when it was cut.
        _dlog("plan_execute_timeout", session_id=session_id, user_id=user_id,
              filename=filename, symbol=filename, timeout_sec=max_wait_s,
              chars_streamed=sum(len(c) for c in chunks), first_text_s=_first_s,
              idle_s_limit=_idle_s, hard_ceiling_s=hard_ceiling_s)
        raise _PlanStepTimeout(filename)
    except Exception as e:
        _raise_if_anthropic_credit_error(
            e, dlog=_dlog, session_id=session_id, user_id=user_id)
        _dlog("plan_create_error", session_id=session_id, user_id=user_id,
              filename=filename, error=str(e)[:300])
        return None


def _build_single_edit_prompt(
    filename: str, symbol_name: str, change_description: str,
    file_content: str, symbol_map, user_request: str,
    session_id: str = "", user_id: str = "",
    *,
    window_description: str | None = None,
    anchored_only: bool = False,
    model: str = "",
) -> tuple[str, str]:
    """The (system, user) prompt of one focused plan-step edit, for every provider.

    This is the body ``_execute_single_edit`` has always built, moved here unchanged so
    a GPT or Grok executor shows the model the same windowed, numbered file and the
    same anchored-edit rules as the Claude one. Raises ``_PlanSymbolNotFound`` when
    the target cannot be located.
    """
    import json as _json

    # Follow-up passes apply by exact text only, so they are not offered add_imports.
    _offer_imports = not anchored_only

    # Build symbol index for this file
    _symbol_in_index = False
    sym_index = ""
    if symbol_map and hasattr(symbol_map, "symbols") and symbol_map.symbols:
        sym_lines = []
        for s in symbol_map.symbols:
            size = s.end_line - s.start_line + 1
            sym_lines.append(
                f"  [{s.symbol_type.value}] {s.full_path:<45} "
                f"L{s.start_line}\u2013{s.end_line}  ({size}L)"
            )
            if symbol_name and symbol_name in (
                getattr(s, "name", ""), getattr(s, "full_path", ""),
            ):
                _symbol_in_index = True
        sym_index = "SYMBOL INDEX:\n" + "\n".join(sym_lines) + "\n\n"

    from services.agent_tool_spec import plan_step_lead as _plan_step_lead
    _step_lead = _plan_step_lead(symbol_name, filename, _symbol_in_index)

    file_lines = file_content.splitlines()
    file_line_count = len(file_lines)
    _own_range = None
    if symbol_map and hasattr(symbol_map, "symbols"):
        for _s in symbol_map.symbols:
            if symbol_name and symbol_name in (
                getattr(_s, "name", ""), getattr(_s, "full_path", ""),
            ):
                _own_range = (_s.start_line, _s.end_line)
                break
    diagnostic_view = compiler_context(
        filename, window_description or change_description, file_lines,
        within=_own_range,
    )
    if diagnostic_view:
        anchored_only = True
        _step_lead += (
            "\nFix the compiler errors using the current source. Copy a contiguous "
            "old_code anchor without line numbers. Never span omitted lines."
        )

    if anchored_only:
        _edit_form_rules = (
            "- Use old_code and new_code. Copy old_code exactly from the file shown, without the "
            "line-number prefixes. It must match one place only, so add a neighbouring line if it "
            "could match twice. To insert code, put the existing line next to the insertion point "
            "in old_code and repeat it in new_code with your addition. "
            "Do NOT use edit_start_line/edit_end_line.\n"
        )
        _edit_fields_rule = (
            "- The JSON must have: filename, symbol, description, old_code, new_code\n"
        )
    else:
        _edit_form_rules = (
            "- For large files: use edit_start_line/edit_end_line (absolute line numbers shown in context)\n"
            "- For small symbols you can see entirely: include the COMPLETE edited symbol in new_code\n"
            "- For large symbols (>200 lines): PREFER old_code/new_code — copy only the few lines changing. "
            "Avoid edit_start_line/edit_end_line unless the change is a contiguous block you can fully output without truncation.\n"
        )
        _edit_fields_rule = (
            "- The JSON must have: filename, symbol, description, new_code (and optionally old_code, "
            "or edit_start_line + edit_end_line)\n"
        )
    focused_system = (
        "You are SurgicalAI. Produce exactly ONE <surgical_edit> block for the requested change.\n\n" + STEP_OUTCOME_RULES + "\n"
        "Rules:\n"
        + _edit_form_rules
        + "- Match original indentation exactly\n"
        "- Copy ALL unchanged lines verbatim\n"
        + _edit_fields_rule
        + "- Do NOT produce explanatory text outside the <surgical_edit> block\n"
        + NEED_CONTEXT_RULES
        + "\n\n"
        + BUILD_BEST_PRACTICES
    )

    _import_context = ""
    # For large files, show a focused window around the target symbol
    # instead of the full file content (prevents output truncation).
    if file_line_count > LARGE_FILE_WINDOW and symbol_map and hasattr(symbol_map, 'symbols'):
        # Find target symbol to center the window
        target_sym = None
        for s in symbol_map.symbols:
            if getattr(s, 'full_path', '') == symbol_name or getattr(s, 'name', '') == symbol_name:
                target_sym = s
                break

        if target_sym and diagnostic_view:
            file_display = diagnostic_view
            if _offer_imports:
                _import_context = step_import_context(filename, file_content, file_line_count)
        elif target_sym:
            # Session 3a6150e9: full-symbol dump of FilterSidebar (689L) /
            # MongoRecordManager (819L) caused truncated/duplicated bodies.
            # Cap mega-symbols to PLAN_EXECUTE_MAX_WINDOW, centered on the
            # change-description terms inside the symbol.
            _padding = 50
            try:
                _ss = max(1, int(target_sym.start_line))
                _se = max(_ss, int(target_sym.end_line))
                _ws, _we = max(0, _ss - 1 - _padding), min(file_line_count, _se + _padding)
                _whole = sum(len(l) + 8 for l in file_lines[_ws:_we]) <= budget_chars(model, 0.5)
                # The whole symbol whenever this model can hold it; a window only
                # when it cannot (the rest is then readable with need_context).
                _win = {
                    "ws": _ws, "we": _we, "capped": False, "reason": "whole_symbol",
                    "symbol_lines": _se - _ss + 1, "center_line": _ss + (_se - _ss) // 2,
                    "terms": [], "term_hit": False,
                } if _whole else compute_plan_execute_window(
                    file_lines,
                    target_sym.start_line,
                    target_sym.end_line,
                    change_description=window_description or change_description or "",
                )
                # Round7: after capping, pull in declaration sites named (or
                # camelCase-token-reordered) in the plan item that sit just
                # outside the 300-line slice — e.g. researchDeep 7 lines above
                # a send() window focused on deepResearch.
                _win = _win if _whole else expand_plan_execute_window_for_declarations(
                    file_lines,
                    _win,
                    target_sym.start_line,
                    target_sym.end_line,
                    change_description=window_description or change_description or "",
                )
            except Exception as _win_err:
                # Fail soft to legacy full-symbol+pad — never abort execute.
                _ss = max(1, int(getattr(target_sym, "start_line", 1) or 1))
                _se = max(_ss, int(getattr(target_sym, "end_line", _ss) or _ss))
                ws = max(0, _ss - 1 - _padding)
                we = min(file_line_count, _se + _padding)
                _win = {
                    "ws": ws, "we": we, "capped": False,
                    "reason": "compute_error_fallback",
                    "symbol_lines": _se - _ss + 1,
                    "center_line": _ss + (_se - _ss) // 2,
                    "terms": [], "term_hit": False,
                }
                _dlog("execute_task_window_compute_error",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      error=str(_win_err)[:300],
                      symbol_start=_ss, symbol_end=_se,
                      fallback_ws=ws + 1, fallback_we=we)
            ws = int(_win["ws"])
            we = int(_win["we"])
            window_parts = []
            if ws > 0:
                window_parts.append(f"... [{ws} lines above] ...\n")
            numbered = "\n".join(
                f"{i+1:5d}: {file_lines[i]}" for i in range(ws, we)
            )
            window_parts.append(numbered)
            if we < file_line_count:
                window_parts.append(
                    f"\n... [{file_line_count - we} lines below] ..."
                )
            if _win.get("capped"):
                window_parts.append(
                    f"\n⚠️ MEGA-SYMBOL ({_win['symbol_lines']} lines) — showing "
                    f"focused {we - ws}-line window only. Prefer old_code/new_code "
                    f"for the few lines that change; do NOT rewrite the whole component. "
                    f"Read the rest with need_context before relying on it."
                )
            elif _win.get("symbol_lines", 0) > PLAN_EXECUTE_MAX_WINDOW:
                window_parts.append(
                    f"\n`{symbol_name}` is shown complete ({_win['symbol_lines']} lines). "
                    "Use old_code/new_code for the few lines that change; do NOT rewrite it all."
                )
            file_display = "\n".join(window_parts)
            if _offer_imports:
                # A whole-symbol view can reach the imports; the add_imports rule still applies.
                _import_context = step_import_context(
                    filename, file_content, file_line_count if _win.get("reason") == "whole_symbol" else ws)

            _dlog("execute_task_windowed",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name,
                  total_lines=file_line_count,
                  window_start=ws + 1, window_end=we,
                  window_lines=we - ws,
                  symbol_start=target_sym.start_line,
                  symbol_end=target_sym.end_line,
                  symbol_lines=_win.get("symbol_lines"),
                  capped=bool(_win.get("capped")),
                  window_reason=_win.get("reason"),
                  center_line=_win.get("center_line"),
                  term_hit=bool(_win.get("term_hit")),
                  phrase_anchored=bool(_win.get("phrase_anchored")),
                  terms=(_win.get("terms") or [])[:12],
                  decl_expand_pulled=_win.get("decl_expand_pulled") or [],
                  description=(change_description or "")[:200])
            if _win.get("decl_expand_pulled"):
                _dlog("execute_task_mega_window_decl_expanded",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      window_start=ws + 1, window_end=we,
                      window_lines=we - ws,
                      pulled=_win.get("decl_expand_pulled"),
                      description=(change_description or "")[:200])
            if _win.get("capped"):
                _dlog("execute_task_mega_window_capped",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      symbol_lines=_win.get("symbol_lines"),
                      window_lines=we - ws,
                      center_line=_win.get("center_line"),
                      term_hit=bool(_win.get("term_hit")),
                      terms=(_win.get("terms") or [])[:12])
        else:
            from services.plan_artifact import module_assignment_window, text_anchor_window
            file_display = module_assignment_window(file_content, symbol_name)
            if file_display:
                _dlog("execute_task_assignment_window",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      total_lines=file_line_count)
            else:
                _anchor = text_anchor_window(file_content, symbol_name, change_description or "")
                if not _anchor:
                    _dlog("execute_task_no_window",
                          session_id=session_id, user_id=user_id,
                          filename=filename, symbol=symbol_name,
                          total_lines=file_line_count,
                          reason="symbol_not_found")
                    raise _PlanSymbolNotFound(symbol_name)
                file_display = _anchor["text"] + (
                    f"\n\n`{symbol_name}` is text in this file, not a function. "
                    "Put the exact current lines in old_code and the replacement in new_code."
                )
                if _anchor["other_lines"]:
                    file_display += (
                        f"\n\n`{_anchor['anchor']}` also appears on lines "
                        + ", ".join(str(n) for n in _anchor["other_lines"])
                        + ". Edit only the lines shown above."
                    )
                _dlog("execute_task_text_anchor_window",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      total_lines=file_line_count,
                      anchor=_anchor["anchor"],
                      window_start=_anchor["start"], window_end=_anchor["end"],
                      other_lines=_anchor["other_lines"])

        if diagnostic_view and not target_sym:
            file_display += "\n\nCompiler locations:\n" + diagnostic_view
        focused_user = (
            f"{_step_lead}\n\n"
            f"Change: {change_description}\n\n"
            f"User's original request: {user_request}\n\n"
            f"{sym_index}"
            f"{_import_context}"
            f"⚠️ LARGE FILE ({file_line_count} lines) — this is part of the file, "
            f"with absolute line numbers.\n"
            + (
                "Use old_code/new_code for precise edits: copy old_code exactly from the file "
                "below, without the line numbers.\n\n"
                if anchored_only else
                "Use edit_start_line/edit_end_line for precise edits.\n\n"
            ) +
            f"File content (focused):\n```\n{file_display}\n```\n\n"
            "Produce exactly ONE <surgical_edit> block now."
        )
    else:
        _small_body = diagnostic_view or file_content
        _text_hint = ""
        if not _symbol_in_index:
            from services.plan_artifact import module_assignment_window, text_anchor_window
            _small_body = module_assignment_window(file_content, symbol_name)
            if not _small_body:
                _anchor = text_anchor_window(file_content, symbol_name, change_description or "")
                if not _anchor:
                    _dlog("execute_task_no_window",
                          session_id=session_id, user_id=user_id,
                          filename=filename, symbol=symbol_name,
                          total_lines=file_line_count,
                          reason="symbol_not_found")
                    raise _PlanSymbolNotFound(symbol_name)
                _small_body = (
                    file_content if file_line_count <= LARGE_FILE_WINDOW
                    else _anchor["text"]
                )
                _text_hint = (
                    f"`{symbol_name}` is text in this file, not a function. "
                    f"It is on line {_anchor['line']}. "
                    "Put the exact current lines in old_code and the replacement in new_code.\n\n"
                )
                _dlog("execute_task_text_anchor_window",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name,
                      total_lines=file_line_count,
                      anchor=_anchor["anchor"],
                      window_start=_anchor["start"], window_end=_anchor["end"],
                      other_lines=_anchor["other_lines"])
            if diagnostic_view:
                _small_body += "\n\nCompiler locations:\n" + diagnostic_view
        focused_user = (
            f"{_step_lead}\n\n"
            f"Change: {change_description}\n\n"
            f"User's original request: {user_request}\n\n"
            f"{sym_index}"
            f"File content:\n```\n{_small_body}\n```\n\n"
            f"{_text_hint}"
            "Produce exactly ONE <surgical_edit> block now."
        )

    return focused_system, focused_user


async def _execute_single_edit(
    aclient, model: str,
    filename: str, symbol_name: str, change_description: str,
    file_content: str, symbol_map, user_request: str,
    session_id: str = "", user_id: str = "",
    max_wait_s: float = 120.0,
    *,
    on_text=None,
    hard_ceiling_s: float | None = None,
    window_description: str | None = None,
    anchored_only: bool = False,
    report_truncation: bool = False,
    read_sources: dict | None = None,
    _read_log: str = "",
    _reads_left: int = MAX_READS,
) -> str | None:
    """
    Focused single-symbol edit call for Plan→Execute orchestration.
    Sends only the relevant file's content and asks Claude to produce
    exactly ONE <surgical_edit> block. Returns the raw edit JSON string
    or None if the call fails.

    ``window_description`` (follow-up passes): text used ONLY to place the
    window. The model still reads ``change_description``. A follow-up carries
    the whole step's wording in the prompt, but only the one remaining part
    should pull the window, or the generic words win again.

    ``anchored_only`` (follow-up passes): ask for old_code/new_code only. A
    follow-up block is applied by exact text match, so a line-range block or a
    whole-symbol block would be dropped (session 5f3fb45a).
    """
    focused_system, focused_user = _build_single_edit_prompt(
        filename, symbol_name, change_description, file_content, symbol_map,
        user_request, session_id, user_id,
        window_description=window_description, anchored_only=anchored_only, model=model,
    )
    focused_user += _read_log

    import asyncio as _asyncio_se

    # Per-item timeout: cap any single Anthropic call.
    # Prevents a hung API call from blocking the entire pipeline until
    # the SSE connection is killed externally (see session c72cfe5d).
    # Clamped by the caller (`max_wait_s`) to the pipeline's REMAINING
    # budget so a hung call near the deadline can never push the pipeline
    # past Railway's 900s SSE wall.  Session aaade983: two dead symbols
    # (_load_env, AutoMatchModal) each burned the full 120s producing no
    # block — 240s of pure waste that pushed QA past 900s and lost all work.
    SINGLE_EDIT_TIMEOUT = max(5.0, float(max_wait_s))

    try:
        call_kwargs = {
            "model": model,
            "max_tokens": _max_output_tokens(model),
            "system": focused_system,
            "messages": [{"role": "user", "content": focused_user}],
        }
        call_kwargs.update(_get_thinking_kwargs(model, 10000))
        call_kwargs.update(_get_effort_kwargs(model))

        _chunks = []
        _acc = ""
        _t_step = time.monotonic()
        _t_first = None
        _IDLE_S = 45.0
        loop = _asyncio_se.get_running_loop()
        _hard_stop = loop.time() + max(SINGLE_EDIT_TIMEOUT, float(hard_ceiling_s or 0))
        async with _asyncio_se.timeout(SINGLE_EDIT_TIMEOUT) as _cm:
            async with aclient.messages.stream(**call_kwargs) as _stream:
                async for _t in _stream.text_stream:
                    _chunks.append(_t)
                    if _t_first is None:
                        _t_first = time.monotonic() - _t_step
                    _cm.reschedule(min(_hard_stop, max(_cm.when() or 0.0, loop.time() + _IDLE_S)))
                    if on_text is not None:
                        _acc += _t
                        try:
                            on_text(_acc)
                        except Exception:
                            pass
                _final = None
                if hasattr(_stream, "get_final_message"):
                    _final = await _stream.get_final_message()
        if _final is not None and getattr(_final, "stop_reason", None) == "refusal":
            _fb = model_for("qa_refusal_fallback")
            if _fb and _fb != model:
                _dlog("plan_step_refusal_fallback", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, model=model, fallback_model=_fb)
                return await _execute_single_edit(
                    aclient, _fb, filename, symbol_name, change_description, file_content,
                    symbol_map, user_request, session_id, user_id,
                    max_wait_s=max_wait_s, on_text=on_text, hard_ceiling_s=hard_ceiling_s,
                    window_description=window_description, anchored_only=anchored_only,
                    read_sources=read_sources, _read_log=_read_log, _reads_left=_reads_left)

        text = "".join(_chunks)

        EDIT_OPEN = "<surgical_edit>"
        EDIT_CLOSE = "</surgical_edit>"
        start = text.find(EDIT_OPEN)
        end = text.find(EDIT_CLOSE)

        if start != -1 and end != -1:
            raw = text[start + len(EDIT_OPEN):end].strip()
            # Don't validate with json.loads here — Claude's JSX/CSS
            # output often contains unescaped quotes that break JSON.
            # The downstream edit parse chain has 4 fallbacks including
            # regex extraction that handles these cases.
            _dlog("plan_execute_block_received",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name,
                  raw_len=len(raw),
                  elapsed_s=round(time.monotonic() - _t_step, 1))
            return raw

        # The prompt lets the editor answer with one bare JSON block instead of
        # an edit: read more, a question, "already satisfied", or why it cannot.
        bare = bare_reply(text)
        wanted = parse_need_context(bare)
        if wanted:
            sources = read_sources or {filename: (symbol_map, {"content": file_content})}
            _dlog("plan_execute_read",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, requests=wanted, reads_left=_reads_left)
            if _reads_left <= 0:
                return None
            spent = time.monotonic() - _t_step
            return await _execute_single_edit(
                aclient, model, filename, symbol_name, change_description, file_content,
                symbol_map, user_request, session_id, user_id,
                max_wait_s=max(30.0, SINGLE_EDIT_TIMEOUT - spent), on_text=on_text,
                hard_ceiling_s=max(30.0, float(hard_ceiling_s) - spent) if hard_ceiling_s else None,
                window_description=window_description, anchored_only=anchored_only,
                report_truncation=report_truncation, read_sources=sources,
                _read_log=_read_log + read_more(
                    wanted, sources, budget=budget_chars(model, 0.2), reads_left=_reads_left - 1),
                _reads_left=_reads_left - 1,
            )
        if bare:
            _dlog("plan_execute_reply_without_edit",
                  session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name,
                  response_preview=text[:300])
            return bare

        _dlog("plan_execute_no_block",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              response_preview=text[:300])
        if report_truncation and getattr(_final, "stop_reason", None) == "max_tokens":
            # Cut off at the output limit: too big for one block, so the Build splits it.
            from services.plan_step_refusal import truncated_step_refusal
            return truncated_step_refusal(filename, symbol_name)
        return None

    except TimeoutError:
        _dlog("plan_execute_timeout",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              timeout_sec=SINGLE_EDIT_TIMEOUT,
              chars_streamed=sum(len(c) for c in _chunks),
              first_text_s=_t_first,
              idle_s_limit=45.0,
              hard_ceiling_s=hard_ceiling_s)
        raise _PlanStepTimeout(f"{symbol_name} in {filename}")

    except Exception as e:
        # Session cb380321: credit exhaustion must NOT be swallowed as None
        # (that remapped to "Focused edit call produced no valid edit block").
        _raise_if_anthropic_credit_error(
            e, dlog=_dlog, session_id=session_id, user_id=user_id)
        _dlog("plan_execute_error",
              session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name,
              error=str(e))
        return None


_PLAN_FOLLOWUP_SYSTEM = (
    "You check whether ONE code edit finished a plan step.\n"
    "A plan step can name several places in a large file: a declaration, the JSX "
    "that renders it, navigation links, a style rule. The edit may have reached "
    "only some of them.\n\n"
    "Compare the step with the edit. Reply with JSON only, nothing else.\n"
    "- Every place the step names inside the symbol is covered: "
    '{"complete": true}\n'
    "- Otherwise: "
    '{"complete": false, "remaining": [{"what": "one concrete change, naming the '
    'code it sits next to in backticks"}]}\n\n'
    "Rules: list at most 3 items, one place each. List only places inside the "
    "named symbol; other symbols have their own steps. Do not list work the edit "
    "already did. Do not invent work the step does not ask for. If unsure, "
    '{"complete": true}.'
)


def _read_sources(symbol_maps_by_name: dict, contents: dict) -> dict:
    """What the editor may read: every session file, with this turn's staged edits."""
    sources = {}
    for name, (smap, sf) in (symbol_maps_by_name or {}).items():
        text = (contents or {}).get(name)
        if isinstance(text, str) and isinstance(sf, dict) and text != sf.get("content"):
            try:
                smap = parser.parse(text, name)
            except Exception as e:
                log_swallowed("natural_pipeline.read_sources_reparse", e, filename=name)
                smap = None
            sf = {**sf, "content": text}
        sources[name] = (smap, sf)
    return sources


def _followup_raw_to_json(raw) -> str | None:
    """One plan or follow-up block as strict JSON, or None if unreadable.

    A follow-up pass answers in whatever form an edit block takes: strict JSON,
    JSON that needs repair, or the ``<filename>``/``<old_code>``/``<new_code>``
    tag form the model prefers. Session 5f3fb45a: two of three follow-up blocks
    were correct and exactly anchored, were in tag form, and were dropped because
    only ``json.loads`` was tried. This is the same fallback chain the main edit
    parser uses, in the same order.
    """
    import json as _j

    text = (raw or "").strip() if isinstance(raw, str) else ""
    if not text:
        return None

    def _repaired():
        cleaned = _extract_json_from_text(text)
        return _j.loads(_repair_json(
            cleaned.strip() if isinstance(cleaned, str) else _j.dumps(cleaned)
        ))

    attempts = (
        lambda: _j.loads(text),
        lambda: _j.loads(_repair_json(text)),
        _repaired,
        lambda: _regex_extract_edit_block(text),
    )
    for attempt in attempts:
        try:
            data = attempt()
        except Exception:
            continue
        # The JSON extractor can return a JS object literal from inside XML
        # (bed240bc: `.catch(() => {})`). That is not an edit.
        if isinstance(data, dict) and data.get("filename") and (
            isinstance(data.get("new_code"), str)
            or (data.get("file_level_anchor") and data.get("file_level_insert"))
        ):
            data.pop("_extraction_format", None)
            return _j.dumps(data)
    return None


_PLAN_DECOMPOSE_SYSTEM = (
    "A plan step could not be written as ONE code edit. The editor declined and said why.\n"
    "Split the step into the separate single-place changes it needs, in the order they "
    "should be made, so each can be written as its own small edit.\n\n"
    "Reply with JSON only, nothing else: "
    '{"complete": false, "remaining": [{"what": "one concrete change, naming the code it '
    'sits next to in backticks"}]}\n\n'
    "Rules: at most 6 items, one place each. Include EVERY place the step names inside the "
    "named symbol; other symbols have their own steps. Each item must stand alone and say "
    "exactly what to add or change there. Do not invent work the step does not ask for.\n"
    "An OUTLINE of the symbol's members (line: text) follows the plan step. In every item, "
    "name in backticks the exact member from the outline that the change sits in or next to, "
    "copied as written; the editor finds the place by that name.\n"
    "The plan's own text for the step may follow. Use every identifier exactly as the plan "
    "writes it; never invent a name the plan or the outline does not contain."
)


def _outline_for(symbol_map, symbol_name: str, content: str) -> str:
    """The members of ``symbol_name`` as ``line: text``, or ``""`` when it cannot be found."""
    for s_ in getattr(symbol_map, "symbols", None) or []:
        if symbol_name in (getattr(s_, "full_path", ""), getattr(s_, "name", "")):
            try:
                return symbol_outline(content, int(s_.start_line), int(s_.end_line))
            except Exception:
                return ""
    return ""


def _plan_text_block(user_request: str, filename: str, symbol_name: str) -> str:
    """The saved plan's paragraph for this step, ready to append to a judge prompt."""
    ex = plan_step_excerpt(user_request or "", filename, symbol_name)
    return f"\n\nPLAN TEXT for this step (authoritative for names):\n{ex}" if ex else ""


def _is_satisfied_noop(parsed) -> bool:
    """A part answered with identical old and new code: that place already has the change."""
    return (
        isinstance(parsed, dict)
        and isinstance(parsed.get("old_code"), str)
        and bool(parsed["old_code"].strip())
        and parsed["old_code"] == parsed.get("new_code")
    )


def _noop_satisfies_part(parsed, part: str, introduced: set) -> bool:
    """A part answered "no change": true only if the place really holds what the part adds.

    Identical old and new code used to mean "already done". A model that cannot place the
    change answers the same way ("No change: the statement has no `repository_id`"), and the
    part was then counted as done (session 53541a52, Postgres CREATE: the column was never
    written, QA blocked the step). When the part names code the step itself is writing,
    the shown place must contain every such name to count as done.
    """
    if not _is_satisfied_noop(parsed):
        return False
    import re as _re
    written = sorted({t for t in _re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", part or "") if t in introduced})
    return all(t in parsed["old_code"] for t in written)


async def _plan_part_edit(
    aclient, model: str, arch_model: str, *,
    filename: str, symbol_name: str, description: str, content: str, symbol_map,
    user_request: str, session_id: str, user_id: str, window_description: str,
    max_wait_s: float,
):
    """One anchored single-place edit of a plan step, on whichever provider runs the Build.

    Claude is exactly ``_execute_single_edit``. GPT and Grok show the model the SAME
    windowed, numbered prompt (``_build_single_edit_prompt``) through their own executors;
    before this they could not run a follow-up part at all.
    """
    if aclient is not None:
        return await _execute_single_edit(
            aclient, model, filename, symbol_name, description, content, symbol_map,
            user_request, session_id, user_id,
            max_wait_s=max_wait_s, hard_ceiling_s=max_wait_s,
            window_description=window_description, anchored_only=True,
        )
    prompt = _build_single_edit_prompt(
        filename, symbol_name, description, content, symbol_map, user_request,
        session_id, user_id, window_description=window_description, anchored_only=True,
        model=arch_model,
    )
    if _is_grok_model(arch_model):
        from services.grok_correction import execute_single_edit_grok
        return await execute_single_edit_grok(
            _get_client_for_model(arch_model, user_id, session_id=session_id), arch_model,
            filename, symbol_name, description, content, symbol_map, user_request,
            _chat_create, _dlog, get_setting=get_setting, session_id=session_id,
            user_id=user_id, max_wait_s=max_wait_s, prompt=prompt,
        )
    from services.gpt_correction import execute_single_edit_gpt
    return await execute_single_edit_gpt(
        _get_client(user_id), "gpt-5.6-terra", filename, symbol_name, description,
        content, symbol_map, user_request, _chat_create, _dlog, get_setting=get_setting,
        session_id=session_id, user_id=user_id, max_wait_s=max_wait_s, prompt=prompt,
    )


async def _plan_step_judge_reading(
    aclient, model, arch_model, system, user_text, *, sources: dict,
    session_id: str = "", user_id: str = "", max_tokens: int = 600,
) -> str:
    """The judge, allowed to read more before it decides."""
    async def _ask(text):
        return await _plan_step_judge(
            aclient, model, arch_model, system, text,
            session_id=session_id, user_id=user_id, max_tokens=max_tokens)

    return await run_with_reads(
        _ask, user_text, sources=sources,
        budget=budget_chars(model if aclient is not None else arch_model, 0.2))


async def _plan_step_judge(
    aclient, model: str, arch_model: str, system: str, user_text: str, *,
    session_id: str, user_id: str, max_tokens: int = 700,
) -> str:
    """The judge's reply text, from Claude or from the user's GPT/Grok correction model."""
    if aclient is not None:
        msg = await _stream_and_collect(
            aclient, model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user_text}],
        )
    else:
        msg = await _qa_heal_correction_call(
            None, arch_model=arch_model, user_id=user_id, session_id=session_id,
            model=_qa_heal_correction_model(None, arch_model), max_tokens=max_tokens,
            system=system, messages=[{"role": "user", "content": user_text}],
        )
    return "".join(
        getattr(b, "text", "") or ""
        for b in (getattr(msg, "content", None) or [])
        if getattr(b, "type", "text") == "text"
    )


def _claims_existing_part(raw, part: str, content: str) -> bool:
    """True when the reply proves, by quoting the file, that the part is already there."""
    outcome = _parse_step_outcome(raw)
    return bool(
        outcome and outcome["kind"] == "already_satisfied"
        and _verify_existing(outcome, part, content)["ok"]
    )


async def _decompose_refused_step(
    aclient, model: str, arch_model: str, *,
    filename: str, symbol_name: str, description: str, refusal: str,
    content: str, symbol_map, user_request: str,
    session_id: str = "", user_id: str = "", budget_s: float = 120.0,
):
    """A step the editor declined as one block, split into single-place edits.

    The editor answered "this needs several separate edits" and wrote none. One judge call
    lists the places; the first that applies to ``content`` is returned as the step's
    edit and the rest as ``remaining`` for ``_plan_step_followups`` to chain. Parts that
    could not be written come back in ``unapplied`` so the step is never reported whole.

    Returns ``(first_raw_json | None, remaining, unapplied, status)``. Never raises.
    """
    import asyncio as _aio
    import re as _re

    t0 = time.monotonic()

    def _left() -> float:
        return max(5.0, budget_s - (time.monotonic() - t0))

    try:
        text = await _aio.wait_for(_plan_step_judge_reading(
            aclient, model, arch_model, _PLAN_DECOMPOSE_SYSTEM + " " + NEED_CONTEXT_RULES,
            f"Symbol: {symbol_name} in {filename}\n\nPlan step:\n{description}\n\n"
            f"The editor declined to write one edit and said:\n{refusal}"
            + _plan_text_block(user_request, filename, symbol_name)
            + (lambda o: f"\n\nOUTLINE of `{symbol_name}` (line: text):\n{o}" if o else "")(
                _outline_for(symbol_map, symbol_name, content)),
            session_id=session_id, user_id=user_id, max_tokens=900,
            sources={filename: (symbol_map, {"content": content})},
        ), timeout=_left())
    except _AnthropicCreditExhaustedError:
        return None, [], [], "credit_exhausted"
    except Exception as e:
        _dlog("plan_decompose_judge_error", session_id=session_id, user_id=user_id,
              filename=filename, symbol=symbol_name, error=str(e)[:200])
        return None, [], [], "judge_error"
    parts = parse_plan_followup_verdict(text, max_parts=PLAN_DECOMPOSE_MAX_PARTS)
    _dlog("plan_decompose_verdict", session_id=session_id, user_id=user_id,
          filename=filename, symbol=symbol_name, parts=parts, refusal=refusal[:300])
    if not parts:
        return None, [], [], "no_parts"
    unapplied: list = []
    for n, part_text in enumerate(parts):
        try:
            raw = await _plan_part_edit(
                aclient, model, arch_model, filename=filename, symbol_name=symbol_name,
                description=(
                    f"{part_text}\n\n(This is one part of the plan step: {description}\n"
                    "The other parts are made separately. Do ONLY this part.)"
                ),
                content=content, symbol_map=symbol_map, user_request=user_request,
                session_id=session_id, user_id=user_id,
                window_description=part_text, max_wait_s=_left(),
            )
        except _AnthropicCreditExhaustedError:
            unapplied.extend(parts[n:])
            return None, [], unapplied, "credit_exhausted"
        except Exception as e:
            _dlog("plan_decompose_part_error", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, part=part_text[:200], error=str(e)[:200])
            unapplied.append(part_text)
            continue
        if _claims_existing_part(raw, part_text, content):
            _dlog("plan_decompose_part_already_satisfied", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, part=part_text[:200])
            continue
        raw_json = _followup_raw_to_json(raw) if raw else None
        new_content, _parsed_part = apply_plan_edit_to_content(raw_json or raw or "", content)
        if _is_satisfied_noop(_parsed_part):
            # The editor found the change already in place: nothing to write, nothing missing.
            _dlog("plan_decompose_part_already_satisfied", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, part=part_text[:200])
            continue
        if new_content is None or new_content == content:
            _dlog("plan_decompose_part_not_applicable", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, part=part_text[:200], raw_len=len(raw or ""))
            unapplied.append(part_text)
            continue
        return raw_json, parts[n + 1:], unapplied, "split"
    return None, [], unapplied, "no_part_applied"


async def _plan_step_followups(
    aclient, model: str, *,
    filename: str, symbol_name: str, description: str,
    first_raw: str, content: str, symbol_map,
    user_request: str, chain_seq: int,
    session_id: str = "", user_id: str = "",
    budget_s: float = 120.0, on_progress=None,
    unapplied: list | None = None,
    arch_model: str = "",
    preset_parts: list | None = None,
    rounds: int = 1,
    before: str | None = None,
):
    """Finish the parts of a plan step that one focused window could not reach.

    ``content`` is the file AFTER ``first_raw`` was applied; ``before`` is the file
    it was applied to. Returns
    ``(extra_raw_blocks, new_content, status)``. Never raises: a failed judge or
    pass leaves the first edit exactly as it was. Credit exhaustion and timeouts
    stop the follow-ups and are reported through ``status``; the next plan step
    surfaces them itself.

    ``unapplied``: when given, every part the judge listed that did not make it
    into the file (no block, unreadable block, no exact match, timeout) is
    appended to it, so the caller can say so instead of reporting a finished step.

    Small symbols are judged too. Session 5f3fb45a: the ConfidenceBadge step
    ("render 'Editor 9/10' when compact") came back as a signature-only edit in
    3 of 3 replays, and the judge named the missing button text 3 of 3 times.
    ``plan_step_followup_small=false`` restores the old mega-symbol-only judge.

    Provider: with a Claude client (``aclient``) every call is exactly what it always was.
    Without one, the judge and the parts run on the user's GPT or Grok model
    (``arch_model``). Before, those users got no follow-up at all.

    ``preset_parts``: parts already listed by ``_decompose_refused_step``; the first
    judge call is skipped. ``rounds``: after the parts of one round are applied, the
    judge looks again (with every edit so far) up to this many rounds in total, so a
    step with more places than one judge may list still finishes.
    """
    import asyncio as _aio
    import json as _json

    t0 = time.monotonic()

    def _left() -> float:
        return max(5.0, budget_s - (time.monotonic() - t0))

    # The caller's map describes the file before the edit; line numbers have moved.
    try:
        fresh_map = parser.parse(content, filename)
        if any(symbol_name in (getattr(s_, "full_path", ""), getattr(s_, "name", ""))
               for s_ in getattr(fresh_map, "symbols", None) or []):
            symbol_map = fresh_map
    except Exception as e:
        log_swallowed("natural_pipeline.followup_reparse", e, filename=filename)

    target = None
    for s_ in getattr(symbol_map, "symbols", None) or []:
        if symbol_name in (getattr(s_, "full_path", ""), getattr(s_, "name", "")):
            target = s_
            break
    if target is None:
        # Parts already listed by a decomposed step must not vanish with the step.
        if unapplied is not None:
            unapplied.extend(preset_parts or [])
        return [], content, "symbol_not_in_map"
    sym_lines = int(target.end_line) - int(target.start_line) + 1
    if (
        not preset_parts
        and sym_lines <= PLAN_EXECUTE_MAX_WINDOW
        and get_setting("plan_step_followup_small", "true") == "false"
    ):
        return [], content, "small_symbol"

    # Names an earlier edit just created exist in the file only because of that
    # edit. They say where the work WAS, not where it still is, so they must not
    # pull the next window back to it.
    import re as _re

    def _symbol_text(file_text: str, smap=None) -> str:
        # Names are judged against the symbol the part edits: a name that an earlier
        # step wrote into ANOTHER symbol is still new to this one.
        try:
            tgt = target
            if smap is None and file_text is not content:
                smap = parser.parse(file_text, filename)
            for s_ in getattr(smap, "symbols", None) or []:
                if symbol_name in (getattr(s_, "full_path", ""), getattr(s_, "name", "")):
                    tgt = s_
                    break
            file_lines = file_text.split("\n")
            return "\n".join(file_lines[int(tgt.start_line) - 1:int(tgt.end_line)])
        except Exception:
            return file_text

    def _new_names(raw: str, file_text: str, smap=None) -> set:
        return names_introduced_by_edit(raw, _symbol_text(file_text, smap))

    introduced = _new_names(first_raw, content, symbol_map)

    def _miss(p: str) -> None:
        if unapplied is not None:
            unapplied.append(p)

    extra: list = []
    cur = content
    cur_map = symbol_map
    status = "done"
    for round_no in range(max(1, rounds)):
        if round_no == 0 and preset_parts:
            parts = list(preset_parts)
        else:
            try:
                if before is not None:
                    from services.serial_edit import _patch
                    judge_view = (
                        f"Changes made to the file:\n{_patch(filename, before, cur)}\n\n"
                        f"`{symbol_name}` as it is now, complete:\n{_symbol_text(cur, cur_map)}"
                    )
                else:
                    judge_view = (
                        f"The edit{'s' if round_no else ''} made for it:\n"
                        + "\n".join([first_raw or ""] + extra)
                    )
                verdict_text = await _aio.wait_for(
                    _plan_step_judge_reading(
                        aclient, model, arch_model, _PLAN_FOLLOWUP_SYSTEM + " " + NEED_CONTEXT_RULES,
                        f"Symbol: {symbol_name} in {filename}\n\n"
                        f"Plan step:\n{description}\n\n"
                        f"{judge_view}"
                        + (_plan_text_block(user_request, filename, symbol_name) if preset_parts else "")
                        + (lambda o: f"\n\nOUTLINE of `{symbol_name}` (line: text):\n{o}" if o else "")(
                            _outline_for(cur_map, symbol_name, cur) if preset_parts else ""),
                        session_id=session_id, user_id=user_id,
                        sources={filename: (cur_map, {"content": cur})},
                    ),
                    timeout=_left(),
                )
            except _AnthropicCreditExhaustedError:
                return extra, cur, "credit_exhausted"
            except Exception as e:
                _dlog("plan_followup_judge_error", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, error=str(e)[:200])
                return extra, cur, "judge_error"
            if parse_need_context(verdict_text):
                return extra, cur, "judge_undecided"
            parts = parse_plan_followup_verdict(verdict_text)
            _dlog("plan_followup_verdict", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, remaining=parts,
                  complete=not parts, response_preview=verdict_text[:300], round=round_no)
        if not parts:
            return extra, cur, ("complete" if not extra else status)

        applied_before = len(extra)
        for n, part in enumerate(parts):
            if on_progress is not None:
                try:
                    on_progress(f"Finishing the rest of this step ({n + 1}/{len(parts)})...")
                except Exception:
                    pass
            # Later passes must see earlier ones: re-parse so symbol lines are current.
            if n or round_no:
                try:
                    cur_map = parser.parse(cur, filename)
                except Exception:
                    pass
            try:
                raw = await _plan_part_edit(
                    aclient, model, arch_model, filename=filename, symbol_name=symbol_name,
                    description=(
                        f"{part}\n\n(This is one remaining part of the plan step: "
                        f"{description}\nThe other parts are handled separately or are "
                        "already in the file shown. Do ONLY this part. If the part names a "
                        "neighbouring line that is not in the statement you are editing, do "
                        "not decline: make the change in that statement, where it fits its "
                        "existing order.)"
                    ),
                    content=cur, symbol_map=cur_map, user_request=user_request,
                    session_id=session_id, user_id=user_id,
                    window_description=window_text_without_names(part, introduced),
                    max_wait_s=_left(),
                )
            except _PlanStepTimeout:
                status = "timeout"
                for p_ in parts[n:]:
                    _miss(p_)
                return extra, cur, status
            except _AnthropicCreditExhaustedError:
                status = "credit_exhausted"
                for p_ in parts[n:]:
                    _miss(p_)
                return extra, cur, status
            except Exception as e:
                _dlog("plan_followup_pass_error", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200], error=str(e)[:200])
                status = "pass_error"
                _miss(part)
                continue
            if not raw:
                _dlog("plan_followup_no_block", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200])
                _miss(part)
                continue
            if _claims_existing_part(raw, part, cur):
                _dlog("plan_followup_already_satisfied", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200])
                continue
            # The model answers in the forms any edit block can take, not only strict
            # JSON. Read it the way the main edit parser does (session 5f3fb45a).
            raw_json = _followup_raw_to_json(raw)
            new_content, parsed = apply_plan_edit_to_content(raw_json or raw, cur)
            if preset_parts and _noop_satisfies_part(parsed, part, introduced):
                # A part of a split step the file already satisfies (an earlier part wrote it).
                _dlog("plan_followup_already_satisfied", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200])
                continue
            if new_content is None or new_content == cur:
                _dlog("plan_followup_not_applicable", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200],
                      has_old_code=bool(parsed and parsed.get("old_code")),
                      old_code_in_file=bool(parsed and parsed.get("old_code") and parsed.get("old_code") in cur),
                      parsed=bool(raw_json), raw_len=len(raw))
                _miss(part)
                continue
            broke = _parse_error(filename, new_content)
            if broke and not _parse_error(filename, cur):
                _dlog("plan_followup_broke_syntax", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol_name, part=part[:200], detail=broke[:300])
                _miss(part)
                continue
            parsed["_chain_seq"] = chain_seq
            extra.append(_json.dumps(parsed))
            introduced |= _new_names(raw_json or raw, new_content)
            cur = new_content
            _dlog("plan_followup_applied", session_id=session_id, user_id=user_id,
                  filename=filename, symbol=symbol_name, part=part[:200],
                  file_len_before=len(content), file_len_after=len(cur))
        if len(extra) == applied_before:
            break
    return extra, cur, status


async def run_natural_pipeline_stream(
    session_files: list,
    user_request: str,
    conversation_history: list,
    session_id: str = None,
    project_memory: str = None,
    session_summary: str = "",
    user_id: str = "",
    client_inbox=None,
    steer_inbox=None,
    is_agent_task: bool = False,
    answer_only: bool = False,
    web_search_enabled: bool = False,
    forced_edit_plan: list = None,
    resume_completed_edit_blocks: list = None,
    resume_completed_new_file_blocks: list = None,
    resume_held_grok_writes: list = None,
    resume_file_content_snapshot: dict = None,
    resume_pause_id: str = None,
    plan_run_id: str = None,
    segment_budget_s: float | None = None,
    plan_step_timeouts: dict | None = None,
    allow_build_handoff: bool = False,
    creation_repair: tuple[str, str] | tuple[str, str, bool] | None = None,
):
    """
    Natural conversation pipeline — Claude talks like Claude.

    allow_build_handoff : set by Edit smart_stream and Agent execute_task.
        Agent may hand large plans off to Build. Ordinary Edit plans stay
        inline: handing off to an applying supervisor would bypass manual Apply.

    web_search_enabled : per-request, per-session opt-in for Claude's native
        web-search tool during Edit/Agent-mode turns (Ask/Plan mode has its
        own separate, global `web_search_enabled` Settings toggle — see
        run_chat_stream). This one is a one-shot "research before editing"
        checkbox: routers/chat.py's /smart-stream reads it fresh off each
        request body and stores it per-session (services/claude_web_search.py
        has the full rationale), so it defaults False and never changes
        behaviour unless the user explicitly checks the box for a message.
        Threaded into services/task_runner.py and the /execute-task branch
        of chat.py too, so tasks spawned from a "research-enabled" message
        keep the capability across the whole task run. No-op on non-Claude
        architect models (_natural_use_claude gates it below) and adds
        nothing to the request unless True — byte-identical behaviour
        otherwise.

    forced_edit_plan / resume_* : credit-pause resume path (session cb380321).
        When ``forced_edit_plan`` is set, the agent loop is skipped and the
        existing Plan→Execute + QA machinery runs against the saved remaining
        plan, seeded with any completed blocks / held Grok writes / chained
        file snapshot persisted at pause time. Normal chat/edit calls leave
        these kwargs unset — byte-identical behaviour.

    is_agent_task : True only when this call is one task of a Claude Agent
        Mode run (task_runner.py's server-side runner, or chat.py's
        /execute-task SSE stream). Defaults False, which is what every
        direct single-pass chat/edit call (any model, incl. GPT and the
        offline pipeline's own separate code path) passes — i.e. never
        passes this kwarg at all. Gates the <history_request> tool (see
        below): registered into TAG_DEFS only when True, so on the
        single-pass path TAG_DEFS, the system prompt, and the stop-sequence
        list are byte-identical to before this feature existed.

    client_inbox : optional asyncio.Queue back-channel to the client. Present
        only on the WebSocket transport (bidirectional). When the agent loop
        needs a file that is neither in the session nor fetchable from GitHub,
        it pauses, emits a `file_needed` event, and awaits the user's reply on
        this queue (human-in-the-loop). Absent (None) on plain HTTP/SSE and
        offline transports → the loop degrades gracefully to the old
        "tell the user and stop" behaviour. See `_await_user_file` below.

    Claude responds in natural markdown. When it wants to edit code,
    it embeds <surgical_edit> XML tags. This function:
      1. Streams Claude's natural response (text tokens to frontend)
      2. Parses <surgical_edit> blocks out of the stream
      3. Runs the existing QA cycle on each edit
      4. Yields smart_result with structured diff cards

    SSE event types emitted:
      progress    — status messages
      token       — natural text chunks (stream directly to chat)
      thinking_*  — Claude extended thinking blocks
      edit_start  — entering an edit block (show indicator)
      edit_end    — edit block complete
      edit_live   — partial code while an edit or new file is still being written.
                    Plan steps include "step" (the plan index) when stream_plan_edits is on.
      smart_result — structured edit result (diff cards)
      done        — stream complete
      error       — error message
    """
    import asyncio

    def sse(obj: dict) -> str:
        return _sse_line(obj)

    _pipeline_t0 = time.time()

    # ── Pipeline deadline — Railway kills SSE at 15 min (900s). ────────────
    # We use 810s (13.5 min) to leave a 90s safety margin for final result
    # assembly + SSE flush.  When the deadline fires, every post-execution
    # phase (QA retries, corrections, re-QA) is skipped and the pipeline
    # ships whatever it has.  Losing polish is always better than losing
    # everything.
    # Evidence: session 37d20c8b — 6 changes executed + QA passed, but
    # multi-window correction window 4/5 was still running at 899.9s when
    # Railway severed the connection.  All work was lost.
    PIPELINE_DEADLINE_S = 810

    # ── Streaming-phase deadlines (session a50319ca evidence) ──────────
    # Opus 4.6 adaptive thinking consumed 277s (Stream 2) and 570s
    # (Stream 3) without producing a single text token, hitting
    # Railway's 15-min SSE limit.  These caps abort the streaming
    # phase early so the pipeline can process whatever it has.
    STREAMING_PHASE_DEADLINE_S = 480   # 8 min max for entire streaming phase (leaves 7 min for QA/fixes)
    # Completeness checks a native-tool (GPT) agent gets after it records edits.
    NATIVE_COMPLETENESS_MAX_CHECKS = 8
    STREAMING_THINKING_STALL_S = 120   # 2 min of thinking-only in a round → abort

    def _pipeline_elapsed() -> float:
        """Pipeline seconds spent working. Time spent waiting on an approval card is not."""
        return time.time() - _pipeline_t0 - _approval_wait_s(client_inbox)

    def _pipeline_over_budget() -> bool:
        """True when elapsed pipeline time exceeds the Railway safety margin."""
        return _pipeline_elapsed() >= PIPELINE_DEADLINE_S

    # ── Human-in-the-loop: pause and ask the user for a missing file ───────
    # Max time to wait for the user to respond to a file request. The socket
    # stays warm the whole time because `_with_heartbeat` (chat.py) emits an
    # SSE keepalive every 5s during any stall, and we also cap the wait so a
    # silent user never hangs the pipeline against its Railway deadline.
    FILE_WAIT_TIMEOUT_S = 240
    # Phase seconds held back so the model still gets a turn to WRITE edits
    # after gathering files, instead of spending the whole phase gathering
    # and then aborting with nothing (session 05190c82).
    FILEREQ_EDIT_RESERVE_S = 90

    async def _await_user_file(missing_fn: str, outcome: dict,
                               is_retry: bool = False,
                               max_wait: float | None = None):
        """Pause the agent loop and ask the user to supply a file that is not
        in the session and could not be auto-fetched from GitHub.

        Yields SSE strings (`file_needed`, then `file_needed_cleared`). The
        result is written into the caller-supplied `outcome` dict:
          outcome["content"]  — file text if the user provided it
          outcome["filename"] — the name under which it was provided
          outcome["message"]  — instruction text for the model otherwise

        Degrades gracefully when there is no back-channel (plain HTTP/SSE or
        offline transport): it never blocks, it just returns a "tell the user
        and stop" instruction so the model won't fabricate file contents.
        """
        # No back-channel → cannot pause. Preserve prior behaviour.
        if client_inbox is None:
            outcome["message"] = (
                f"FILE NOT FOUND: '{missing_fn}' — it is not in this session "
                f"and no source is available to fetch it automatically. Tell "
                f"the user you need this file to continue and stop. Do NOT "
                f"fabricate or guess its contents.")
            _dlog("agent_filereq_no_backchannel", session_id=session_id,
                  user_id=user_id, filename=missing_fn)
            return

        # ── Phase-budget cap (session 05190c82) ──────────────────────────
        # Never open a pause we cannot afford within the streaming phase.
        # The caller passes the fair-share budget still available (already
        # net of FILEREQ_EDIT_RESERVE_S); clamp it to [0, FILE_WAIT_TIMEOUT_S].
        _wait_cap = (float(FILE_WAIT_TIMEOUT_S) if max_wait is None
                     else max(0.0, min(float(FILE_WAIT_TIMEOUT_S), float(max_wait))))
        if _wait_cap <= 0:
            # No phase budget left to wait on a human: tell the model to
            # proceed with what it has so the reserved edit budget is not
            # spent waiting and the turn ends promptly (no deadline overshoot).
            outcome["message"] = (
                f"FILE NOT PROVIDED: '{missing_fn}' — no time left this phase to "
                f"wait for an upload. Proceed with the files you already have. "
                f"Do NOT guess this file's contents; if you cannot proceed "
                f"safely, say so clearly with <blocked>…</blocked>.")
            _dlog("agent_filereq_pause_skipped_phase_budget",
                  session_id=session_id, user_id=user_id,
                  filename=missing_fn,
                  max_wait=round(float(max_wait or 0.0), 1))
            return

        # Discard any stale replies so we never consume a previous file's answer.
        try:
            while True:
                client_inbox.get_nowait()
        except Exception:
            pass

        _dlog("agent_filereq_pause_ask", session_id=session_id,
              user_id=user_id, filename=missing_fn, is_retry=is_retry,
              wait_cap_s=round(_wait_cap, 1),
              capped=(max_wait is not None and _wait_cap < float(FILE_WAIT_TIMEOUT_S)))
        yield sse({
            "type": "file_needed",
            "filename": missing_fn,
            "retry": is_retry,
            "content": (
                (f"That doesn't look like the right **{missing_fn}** for what I "
                 f"need — could you upload the correct one? Or skip and I'll "
                 f"work without it.")
                if is_retry else
                (f"I need **{missing_fn}** to continue, but it isn't in "
                 f"this session and I couldn't fetch it automatically. "
                 f"Upload it and I'll pick up right where I left off — "
                 f"or skip and I'll work without it.")),
        })

        _wait_t0 = time.time()
        _resp = None
        while (time.time() - _wait_t0) < _wait_cap:
            if _pipeline_over_budget():
                break
            try:
                _resp = await asyncio.wait_for(client_inbox.get(), timeout=5)
                break
            except asyncio.TimeoutError:
                continue  # keepalive from _with_heartbeat keeps the socket warm

        if _resp is None:
            outcome["message"] = (
                f"FILE NOT PROVIDED: '{missing_fn}' — the user did not supply "
                f"it in time. Proceed with the files you already have. Do NOT "
                f"guess this file's contents; if you cannot proceed safely, "
                f"say so clearly.")
            _dlog("agent_filereq_pause_timeout", session_id=session_id,
                  user_id=user_id, filename=missing_fn,
                  waited_s=round(time.time() - _wait_t0, 1))
            yield sse({"type": "file_needed_cleared", "filename": missing_fn})
            return

        _action = str(_resp.get("action") or "").lower()
        _provided_name = _resp.get("filename") or missing_fn
        _provided_content = _resp.get("content")
        if _action == "skip" or not _provided_content:
            outcome["message"] = (
                f"FILE SKIPPED: '{missing_fn}' — the user chose not to provide "
                f"it. Proceed without it. Do NOT fabricate its contents.")
            _dlog("agent_filereq_pause_skip", session_id=session_id,
                  user_id=user_id, filename=missing_fn)
            yield sse({"type": "file_needed_cleared", "filename": missing_fn})
            return

        outcome["content"] = _provided_content
        outcome["filename"] = _provided_name
        _dlog("agent_filereq_pause_provided", session_id=session_id,
              user_id=user_id, filename=missing_fn,
              provided_as=_provided_name, content_len=len(_provided_content))
        yield sse({"type": "file_needed_cleared", "filename": missing_fn})

    EDIT_OPEN = "<surgical_edit>"
    EDIT_CLOSE = "</surgical_edit>"
    FILE_OPEN = "<new_file>"
    FILE_CLOSE = "</new_file>"
    SEARCH_OPEN = "<search_request>"
    SEARCH_CLOSE = "</search_request>"
    FILE_REQ_OPEN = "<file_request>"
    FILE_REQ_CLOSE = "</file_request>"
    PLAN_OPEN = "<edit_plan>"
    PLAN_CLOSE = "</edit_plan>"

    # ── Tag definitions table (Phase 2: unified tag handling) ──
    TAG_DEFS = {
        "edit":    {"open": EDIT_OPEN,     "close": EDIT_CLOSE},
        "file":    {"open": FILE_OPEN,     "close": FILE_CLOSE},
        "search":  {"open": SEARCH_OPEN,   "close": SEARCH_CLOSE},
        "filereq": {"open": FILE_REQ_OPEN, "close": FILE_REQ_CLOSE},
        "plan":    {"open": PLAN_OPEN,     "close": PLAN_CLOSE},
    }

    # Conservative until the request is classified. A failure to classify
    # keeps the strict edit loop, so a real change is never dropped.
    _wants_edit = True
    _agent_loop_done = False
    _grok_loop_phase = "before_loop"
    _agent_loop_turn = None
    _grok_reasoning_text = ""

    try:
        _user_arch_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)
        arch_model = _user_arch_model
        _model_used = arch_model
        _diff_first_sent = False
        _qa_enabled = True
        _qa_diff_first = False
        _qa_auto_fix_rounds = 0
        _natural_use_claude = _is_claude_model(arch_model)
        # Grok and GPT use real function tools in Edit/Agent. Claude/Gemini keep
        # XML tags. GPT-6.2-sol (and kin) narrate tags instead of emitting them
        # (Ask/Plan already went native for the same reason — session dff697c8).
        _native_edit_tools = _is_grok_model(arch_model) or _is_gpt_model(arch_model)

        # ── Claude-only web research (Edit/Agent mode, per-request opt-in) ──
        # New, additive. See the `web_search_enabled` docstring above and
        # services/claude_web_search.py for the full rationale. Mirrors the
        # Ask/Plan wiring in run_chat_stream exactly (same tool, same tracker
        # class), just gated on the per-request flag instead of the global
        # Settings toggle, and injected into the Edit/Agent turn loop below
        # instead of the single-shot Ask/Plan loop.
        _natural_web_search_enabled = web_search_enabled and _natural_use_claude
        _natural_ws_tracker = None
        _natural_ws_sources: list = []
        # GPT and Grok search through a separate OpenAI Responses sub-call.
        # Claude's gate above is unchanged. Off unless the checkbox, the
        # kill switch, and an OpenAI key all say yes.
        _oa_search_enabled = False
        _oa_budget = None
        try:
            from services.openai_web_search import (
                model_uses_openai_web_search as _oa_model_ok,
                search_available as _oa_search_available,
                SearchBudget as _OaSearchBudget,
            )
            if web_search_enabled and _oa_model_ok(arch_model):
                _oa_search_enabled = bool(_oa_search_available(user_id))
            if _oa_search_enabled:
                _oa_budget = _OaSearchBudget()
        except Exception as _oa_gate_err:
            _oa_search_enabled = False
            _oa_budget = None
            _dlog("openai_web_search_gate_error", session_id=session_id,
                  user_id=user_id, error=str(_oa_gate_err)[:200])
        _dlog("openai_web_search_gate", session_id=session_id, user_id=user_id,
              requested=web_search_enabled, model=arch_model,
              enabled=_oa_search_enabled)
        if _natural_web_search_enabled:
            from services.claude_web_search import (
                build_web_search_tool as _build_natural_web_search_tool,
                ClaudeWebSearchStreamTracker as _NaturalClaudeWebSearchStreamTracker,
            )
            _natural_ws_tracker = _NaturalClaudeWebSearchStreamTracker(
                session_id=session_id, user_id=user_id)
        _dlog("natural_pipeline_web_search_gate",
              session_id=session_id, user_id=user_id,
              requested=web_search_enabled, is_claude=_natural_use_claude,
              enabled=_natural_web_search_enabled, is_agent_task=is_agent_task)

        # A plain question in Edit mode is answered in place. Agent-task and
        # task-runner steps stay on the strict edit loop (is_agent_task).
        try:
            from services.edit_intent import (
                message_wants_edit as _message_wants_edit,
                pending_saved_plan as _pending_saved_plan,
            )
            _wants_edit = _message_wants_edit(
                user_request,
                has_saved_plan=_pending_saved_plan(
                    session_id, forced_edit_plan, plan_run_id),
                is_agent_task=bool(is_agent_task),
                answer_only=bool(answer_only),
            )
        except Exception as _intent_err:
            _wants_edit = True
            _dlog("edit_intent_classify_error",
                  session_id=session_id, user_id=user_id,
                  error_type=type(_intent_err).__name__,
                  error=str(_intent_err)[:200])
        _dlog("edit_intent_classified",
              session_id=session_id, user_id=user_id,
              wants_edit=_wants_edit, is_agent_task=bool(is_agent_task))
        # A reply to a message that did not ask for a change needs no
        # "no code was changed" line. Agent tasks and plan builds always do.
        try:
            from services.edit_intent import answer_without_edit as _answer_without_edit
            _edit_requested = bool(is_agent_task or forced_edit_plan or plan_run_id) \
                or not _answer_without_edit(user_request)
        except Exception:
            _edit_requested = True
        from services.edit_intent import stop_after_command as _stop_after_command_fn
        _stop_after_command = _stop_after_command_fn(user_request, _wants_edit)

        def _natural_done_payload(_dp_model_used):
            """Shared `done` payload builder for every exit point below — the
            single-shot Edit path and all Agent-mode loop exits alike. Keeps
            the web_search_sources merge in exactly one place instead of
            duplicated at each of the 4 `done` yield sites."""
            _dp = {"type": "done", "content": "", "model": _dp_model_used}
            if _natural_ws_sources:
                _dp["web_search_sources"] = _natural_ws_sources
                _dlog("natural_pipeline_web_search_done",
                      session_id=session_id, user_id=user_id,
                      source_count=len(_natural_ws_sources))
            return _dp

        if _natural_use_claude:
            anthropic_key = _get_anthropic_key(user_id)
            aclient = AsyncAnthropic(api_key=anthropic_key)
        else:
            # GPT mode: try to create aclient for corrections (symbol fix, QA);
            # if no Anthropic key, corrections degrade gracefully (try/except).
            try:
                _corr_key = _get_anthropic_key(user_id)
                aclient = AsyncAnthropic(api_key=_corr_key)
            except Exception:
                aclient = None
                _dlog("natural_gpt_no_anthropic_key",
                      session_id=session_id, user_id=user_id,
                      note="no Claude client: symbol and QA fixes use the GPT or Grok correction model")
            _dlog("natural_pipeline_gpt_mode",
                  model=arch_model, has_aclient=aclient is not None,
                  session_id=session_id, user_id=user_id)

        # Files from outside the folder are reloaded while the chat has no edits to them.
        from services import outside_access as _outside
        _outside.refresh_clean(session_id or "", session_files)

        # ── Parse all session files into symbol maps ──────────────────────
        symbol_maps_by_name: dict = {}
        for sf in session_files:
            fname = sf["filename"]
            content = sf.get("content", "")
            file_type = sf.get("file_type", "code")
            if file_type in ("image", "pdf", "csv", "excel", "text"):
                symbol_maps_by_name[fname] = (None, sf)
                continue
            try:
                smap = parser.parse(content, fname)
                symbol_maps_by_name[fname] = (smap, sf)
            except Exception:
                symbol_maps_by_name[fname] = (None, sf)

        # ── Classify files + build file context (shared with context-usage meter) ──
        from services.context_usage.compose_edit import build_edit_file_context
        _edit_ctx = build_edit_file_context(
            session_files=session_files,
            user_request=user_request,
            conversation_history=conversation_history,
            project_memory=project_memory,
            session_summary=session_summary,
            session_id=session_id or "",
            user_id=user_id,
            persist=True,
            mark_shown=True,
            symbol_maps_by_name=symbol_maps_by_name,
        )
        _file_statuses = _edit_ctx["file_statuses"]
        file_context = _edit_ctx["file_context"]
        _tier1_names = _edit_ctx["tier1_names"]
        _tier1_excerpt_only = _edit_ctx["tier1_excerpt_only"]
        _dlog("file_context_built",
              session_id=session_id,
              num_files=len(session_files),
              filenames=[sf["filename"] for sf in session_files],
              context_chars=len(file_context),
              context_preview=file_context,
                  user_id=user_id)

        # ── Build system prompt (with Anthropic prompt caching) ───────────
        # This system prompt is re-sent on every Claude call in the natural
        # pipeline: the streaming search loop (up to MAX_SEARCH_ROUNDS + 2
        # rounds), the symbol-correction call, and each per-edit fix call.
        # Without caching, every one of those repeats re-pays full input cost
        # for the (often very large) uploaded file. We mark cache breakpoints
        # so repeats become ~90%-cheaper cache reads with lower latency:
        #   • NATURAL_SYSTEM — static across every request/session (global)
        #   • file_context   — static within this request's search+fix loop
        # Passing `system` as a list of text blocks is accepted everywhere it
        # is consumed below (stream loop, correction call, per-edit fixes).
        # Ephemeral prompt caching is GA — no beta header required. Blocks
        # below Anthropic's minimum cacheable length are simply not cached
        # (no error), so this is safe regardless of prompt size.
        system_prompt = [
            {
                "type": "text",
                "text": NATURAL_SYSTEM,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        if file_context.strip():
            system_prompt.append(
                {
                    "type": "text",
                    "text": file_context,
                    "cache_control": {"type": "ephemeral"},
                }
            )

        # ── Data-file awareness (R21) ────────────────────────────────────
        # When the session contains CSV/Excel/data files, inject guidance so
        # Claude knows it can analyze the data and create new data files via
        # <new_file> — prevents "I cannot edit Excel" refusals.
        _nat_has_data_files = any(
            sf.get("file_type") in ("csv", "excel", "text")
            for sf in session_files
        )
        if _nat_has_data_files:
            system_prompt.append({
                "type": "text",
                "text": _NATURAL_DATA_SECTION,
            })
            _dlog("natural_data_section_injected",
                  session_id=session_id, user_id=user_id,
                  data_file_count=sum(1 for sf in session_files
                                      if sf.get("file_type") in ("csv", "excel", "text")))

        # ── Domain guides (conditional; empty on ordinary turns) ──────────
        try:
            from services.domain_guides import domain_guides_block as _domain_guides_block
            _guide_paths = [
                (sf.get("filename") or "")
                for sf in (session_files or [])
                if isinstance(sf, dict)
            ]
            _domain_block = _domain_guides_block(
                message=user_request or "",
                paths=_guide_paths,
            )
            if _domain_block:
                system_prompt.append({"type": "text", "text": _domain_block})
                _dlog(
                    "domain_guides_injected",
                    session_id=session_id,
                    user_id=user_id,
                    chars=len(_domain_block),
                )
        except Exception as _dg_err:
            _dlog(
                "domain_guides_error",
                session_id=session_id,
                user_id=user_id,
                error=str(_dg_err)[:200],
            )

        # ── Edit-turn questions (kill switch: edit_questions) ──────────────
        # Not for Build main-loop prompts or agent tasks; the Build worker has its own path.
        _edit_q_on = False
        try:
            from services.plan_questions import edit_questions_system_block
            _edit_q_block = edit_questions_system_block(
                session_id, plan_build=bool(plan_run_id or forced_edit_plan), agent_task=bool(is_agent_task))
            if _edit_q_block:
                system_prompt.append({"type": "text", "text": _edit_q_block})
                _edit_q_on = True
        except Exception as _eq_err:
            from services.log_safe import log_swallowed
            log_swallowed("natural_pipeline.edit_questions_block", _eq_err, session_id=session_id)

        # ── Change ledger: what is applied, pending or flagged on the user's screen ──
        try:
            from services.change_ledger import ledger_system_block
            _ledger_block = ledger_system_block(
                session_id, plan_build=bool(plan_run_id or forced_edit_plan), agent_task=bool(is_agent_task))
            if _ledger_block:
                system_prompt.append({"type": "text", "text": _ledger_block})
                _dlog("change_ledger_injected", session_id=session_id, user_id=user_id, chars=len(_ledger_block))
        except Exception as _cl_err:
            log_swallowed("natural_pipeline.change_ledger", _cl_err, session_id=session_id)

        # ── GitHub natural-chat tag (flag-gated, per-user) ─────────────────
        # Only active when github_context_tools_enabled=true AND the GitHub
        # App is configured AND this user has a linked installation. When
        # inactive, TAG_DEFS and the system prompt are byte-identical to
        # before — the single-pass path is untouched.
        _gh_nat_enabled = False
        _gh_known_repos = []
        _gh_session_target = None
        try:
            from services.github_natural_tag import (
                natural_github_availability, build_github_prompt_section,
                parse_github_request, execute_github_request,
                get_known_repos,
                GH_TAG_OPEN, GH_TAG_CLOSE,
                get_session_target, merge_target_first,
            )
            _gh_nat_enabled, _gh_nat_installs = natural_github_availability(
                user_id, dlog=_dlog
            )
            if _gh_nat_enabled:
                TAG_DEFS["github"] = {"open": GH_TAG_OPEN, "close": GH_TAG_CLOSE}
                # session ff4ff718 fix: tell the model which repos this user
                # already works with so round 1 isn't burned on list_repos.
                _gh_known_repos = get_known_repos(
                    user_id, session_id, dlog=_dlog)
                _gh_session_target = get_session_target(session_id)
                _gh_known_repos = merge_target_first(_gh_known_repos, _gh_session_target)
                _gh_tier = "read_only"
                _gh_wants_push = False
                _gh_wants_deploy = False
                _gh_prompt_wants_edit = True
                try:
                    from services.github_natural_tag import (
                        message_mentions_push as _gh_mentions_push,
                        message_mentions_deploy as _gh_mentions_deploy,
                    )
                    if any((i.get("permission_tier") == "read_write") for i in _gh_nat_installs):
                        _gh_tier = "read_write"
                    _gh_wants_push = (
                        _gh_tier == "read_write" and _gh_mentions_push(user_request or "")
                    )
                    _gh_wants_deploy = _gh_mentions_deploy(user_request or "")
                    _gh_prompt_wants_edit = bool(_wants_edit)
                except Exception:
                    _gh_tier = "read_write"
                    _gh_wants_push = True
                    _gh_wants_deploy = True
                    _gh_prompt_wants_edit = True
                system_prompt.append({
                    "type": "text",
                    "text": build_github_prompt_section(
                        _gh_nat_installs, known_repos=_gh_known_repos,
                        tier=_gh_tier, wants_push=_gh_wants_push,
                        wants_deploy=_gh_wants_deploy,
                        wants_edit=_gh_prompt_wants_edit,
                        working_branch=_gh_session_target,
                    ),
                })
                _dlog("natural_github_tag_registered",
                      session_id=session_id, user_id=user_id,
                      installations=len(_gh_nat_installs))
        except Exception as _gh_nat_err:
            _gh_nat_enabled = False
            _dlog("natural_github_setup_error",
                  session_id=session_id, user_id=user_id,
                  error=str(_gh_nat_err))

        _repo_ctx = None
        _repo_guidance = ""
        try:
            from services.repo_tools import session_repo as _session_repo
            from services.agent_tool_spec import repo_text as _repo_text_fn
            if not str(arch_model or "").startswith("ollama:"):
                _repo_ctx = _session_repo(session_id)
            if _repo_ctx:
                _repo_form = "function" if _native_edit_tools else "tag"
                _repo_guidance = _repo_text_fn(_repo_form, _repo_ctx)
                TAG_DEFS["repo"] = {"open": "<repo_request>", "close": "</repo_request>"}
                system_prompt.append({"type": "text", "text": _repo_guidance})
                _dlog("natural_repo_tag_registered", session_id=session_id, user_id=user_id,
                      repo=_repo_ctx.get("name"))
        except Exception as _repo_nat_err:
            _repo_ctx = None
            _repo_guidance = ""
            _dlog("natural_repo_setup_error", session_id=session_id, user_id=user_id,
                  error=str(_repo_nat_err)[:200])

        _git_tools = False
        _git_guidance = ""
        if _repo_ctx and not str(arch_model or "").startswith("ollama:"):
            try:
                from services.git_cli import git_agent_tools_enabled as _git_on
                from services.agent_tool_spec import git_cli_text as _git_cli_text
                _git_tools = bool(_git_on())
                if _git_tools:
                    TAG_DEFS["git"] = {"open": "<git_cli>", "close": "</git_cli>"}
                    if not _native_edit_tools:
                        _git_guidance = "\n" + _git_cli_text("tag") + "\n"
                    _dlog("natural_git_tag_registered", session_id=session_id, user_id=user_id,
                          repo=(_repo_ctx or {}).get("name"))
            except Exception as _git_nat_err:
                _git_tools = False
                _git_guidance = ""
                _dlog("natural_git_setup_error", session_id=session_id, user_id=user_id,
                      error=str(_git_nat_err)[:200])

        # A short follow-up inside a release the user already asked for ("ok",
        # "did it deploy?") continues that release. Without this the first prose
        # answer ended the turn and each git result said "Report this result".
        # No model call here; the git approvals are unchanged.
        _release_followup = False
        _release_nudges = 0
        try:
            from services.edit_intent import (
                pending_saved_plan as _pending_plan_rf,
                release_followup as _release_followup_fn,
            )
            if (not _wants_edit or _stop_after_command) and not forced_edit_plan and not plan_run_id:
                _release_followup = _release_followup_fn(
                    user_request, conversation_history,
                    is_agent_task=bool(is_agent_task),
                    has_saved_plan=_pending_plan_rf(session_id, forced_edit_plan, plan_run_id),
                    answer_only=bool(answer_only),
                    git_tools=bool(_git_tools),
                )
        except Exception as _rf_err:
            _release_followup = False
            _dlog("release_followup_error", session_id=session_id, user_id=user_id,
                  error=str(_rf_err)[:200])
        if _release_followup:
            _dlog("release_followup_detected", session_id=session_id, user_id=user_id,
                  was_question=not _wants_edit, was_stop_after_command=bool(_stop_after_command))
            _wants_edit = True
            _stop_after_command = False

        _aws_connected = False
        try:
            from services.aws_cli import aws_connected as _aws_connected_fn
            _aws_connected = _aws_connected_fn(user_id)
        except Exception:
            _aws_connected = False
        if _aws_connected:
            TAG_DEFS["aws"] = {"open": "<aws_cli>", "close": "</aws_cli>"}

        _process_tools = False
        _process_guidance = ""
        if _repo_ctx and not str(arch_model or "").startswith("ollama:"):
            try:
                from services.process_cli import pipeline_gate as _process_gate
                _process_tools, _process_hint = _process_gate(_repo_ctx, arch_model, "tag")
                if _process_tools:
                    TAG_DEFS["process"] = {"open": "<process_cli>", "close": "</process_cli>"}
                    if not _native_edit_tools and _process_hint:
                        _process_guidance = "\n" + _process_hint + "\n"
            except Exception as _proc_nat_err:
                _process_tools = False
                _process_guidance = ""
                _dlog("natural_process_setup_error", session_id=session_id, user_id=user_id,
                      error=str(_proc_nat_err)[:200])

        _local_tools = False
        _local_guidance = ""
        if not str(arch_model or "").startswith("ollama:"):
            try:
                from services.local_exec import local_available as _local_on
                from services.agent_tool_spec import local_text as _local_text
                _local_tools = bool(_local_on(user_id))
                if _local_tools:
                    TAG_DEFS["local"] = {"open": "<local_cli>", "close": "</local_cli>"}
                    if not _native_edit_tools:
                        _local_guidance = (
                            "\n"
                            + _local_text("tag", process_offered=_process_tools)
                            + "\n"
                        )
            except Exception as _local_nat_err:
                _local_tools = False
                _local_guidance = ""
                _dlog("natural_local_setup_error", session_id=session_id, user_id=user_id,
                      error=str(_local_nat_err)[:200])
        try:
            from services.local_exec import local_gate_report as _local_gate_report
            _local_report = _local_gate_report()
        except Exception:
            _local_report = {}
        _dlog("natural_local_process_gate", session_id=session_id, user_id=user_id,
              local_offered=_local_tools, process_offered=_process_tools,
              has_repo=bool(_repo_ctx), arch_model=arch_model,
              local_report=_local_report)
        if _local_tools or _process_tools:
            _verify = (
                "\nBefore you tell the user a change is ready or that a pull request can be opened, "
                "run a syntax check and the named tests with run_local or process_cli and report the result. "
                "If a command is refused or unavailable, say which one and why.\n"
            )
            if _local_tools:
                _local_guidance = (_local_guidance or "") + _verify
            elif _process_tools:
                _process_guidance = (_process_guidance or "") + _verify

        # ── Browser agent (use_browser). Off unless the user turned it on. ──
        _browser_agent_tools = False
        _browser_agent_guidance = ""
        try:
            from services.browser_agent.gate import browser_agent_available as _ba_on
            _browser_agent_tools = bool(_ba_on(user_id, arch_model))
            if _browser_agent_tools:
                from services.browser_agent.spec import browser_text as _ba_text
                TAG_DEFS["browser_agent"] = {"open": "<browser_cli>", "close": "</browser_cli>"}
                if not _native_edit_tools:
                    _browser_agent_guidance = "\n" + _ba_text("tag", "edit") + "\n"
        except Exception as _ba_nat_err:
            _browser_agent_tools = False
            _browser_agent_guidance = ""
            TAG_DEFS.pop("browser_agent", None)
            _dlog("natural_browser_agent_setup_error", session_id=session_id, user_id=user_id,
                  error=str(_ba_nat_err)[:200])

        # Deploy watch is offered to every online model. A missing token is
        # reported when the tool runs, not by hiding the tool.
        _deploy_watch_tools = False
        _deploy_watch_guidance = ""
        if not str(arch_model or "").startswith("ollama"):
            try:
                from services.deploy_watch.gate import deploy_watch_available as _dw_on
                from services.deploy_watch.spec import deploy_watch_text as _dw_text
                _deploy_watch_tools = bool(_dw_on(user_id, arch_model))
                if _deploy_watch_tools:
                    TAG_DEFS["deploy_watch"] = {"open": "<deploy_watch>", "close": "</deploy_watch>"}
                    if not _native_edit_tools:
                        _deploy_watch_guidance = "\n" + _dw_text("tag") + "\n"
            except Exception as _dw_nat_err:
                _deploy_watch_tools = False
                _deploy_watch_guidance = ""
                TAG_DEFS.pop("deploy_watch", None)
                _dlog("natural_deploy_watch_setup_error", session_id=session_id, user_id=user_id,
                      error=str(_dw_nat_err)[:200])

        # resolve_change: offered only while a flagged change is open on the user's screen, so
        # every other Edit turn keeps today's prompt and stop sequences byte for byte.
        _resolve_tools = False
        _resolve_guidance = ""
        if (not str(arch_model or "").startswith("ollama") and session_id
                and not is_agent_task and not (plan_run_id or forced_edit_plan)):
            try:
                from services.change_ledger import session_has_open_flagged as _has_open_flagged
                from services.change_resolve import spec_text as _rc_text
                _resolve_tools = bool(_has_open_flagged(session_id))
                if _resolve_tools:
                    TAG_DEFS["resolve_change"] = {"open": "<resolve_change>", "close": "</resolve_change>"}
                    if not _native_edit_tools:
                        _resolve_guidance = "\n" + _rc_text("tag") + "\n"
            except Exception as _rc_err:
                _resolve_tools = False
                _resolve_guidance = ""
                TAG_DEFS.pop("resolve_change", None)
                log_swallowed("natural_pipeline.resolve_change_setup", _rc_err, session_id=session_id)

        # changes_request: apply, save and undo what the user approves. Offered only once
        # the chat has edit cards, so other turns keep their prompt byte for byte.
        _changes_tools = False
        _changes_guidance = ""
        if (not str(arch_model or "").startswith("ollama") and session_id
                and not (plan_run_id or forced_edit_plan)):
            try:
                from services.change_ledger import session_has_cards as _has_cards
                from services.change_tool import spec_text as _ch_text
                _changes_tools = bool(_has_cards(session_id))
                if _changes_tools:
                    TAG_DEFS["changes_request"] = {"open": "<changes_request>", "close": "</changes_request>"}
                    if not _native_edit_tools:
                        _changes_guidance = "\n" + _ch_text("tag") + "\n"
            except Exception as _ch_err:
                _changes_tools = False
                _changes_guidance = ""
                TAG_DEFS.pop("changes_request", None)
                log_swallowed("natural_pipeline.changes_setup", _ch_err, session_id=session_id)

        # ── screenshot_app: picture of SurgicalAI UI (hosted-safe). ──
        _screenshot_app_tools = False
        _screenshot_app_guidance = ""
        try:
            from services.app_capture.gate import screenshot_app_available as _sa_on
            from services.app_capture.constants import TAG_OPEN as _SA_OPEN, TAG_CLOSE as _SA_CLOSE
            _screenshot_app_tools = bool(_sa_on(user_id, arch_model))
            if _screenshot_app_tools:
                TAG_DEFS["app_capture"] = {"open": _SA_OPEN, "close": _SA_CLOSE}
                if not _native_edit_tools:
                    from services.app_capture.spec import screenshot_app_text as _sa_text
                    _screenshot_app_guidance = "\n" + _sa_text("tag") + "\n"
        except Exception as _sa_nat_err:
            _screenshot_app_tools = False
            _screenshot_app_guidance = ""
            TAG_DEFS.pop("app_capture", None)
            _dlog("natural_screenshot_app_setup_error", session_id=session_id, user_id=user_id,
                  error=str(_sa_nat_err)[:200])

        # ── History-search tag (Edit + Agent Mode) ──────────────────────────
        # Lets the agent/edit loop pull an OLDER/original version of a
        # session file from session_file_versions (already-existing,
        # per-session-scoped storage — see routers/session_files.py).
        # EXTENDED (all-modes rollout): previously registered into TAG_DEFS
        # only when is_agent_task=True. That was a deliberate scoping choice
        # at first ship, not a technical constraint — every OTHER context
        # tool (<search_request>/<file_request>/<github_request>, via
        # _AGENT_INSTRUCTION below) was already unconditional for Edit mode
        # too. _history_enabled is now always True so Edit mode gets the
        # exact same lookup tool Agent mode already had; Agent mode behavior
        # is unchanged (was already True). search_file_version_history()
        # itself never raises and degrades gracefully when a file has no
        # history yet, so there is no new failure mode from widening this.
        _history_enabled = True
        HISTORY_TAG_OPEN = "<history_request>"
        HISTORY_TAG_CLOSE = "</history_request>"
        if _history_enabled:
            TAG_DEFS["history"] = {"open": HISTORY_TAG_OPEN, "close": HISTORY_TAG_CLOSE}
            _dlog("natural_history_tag_registered",
                  session_id=session_id, user_id=user_id,
                  mode=("agent" if is_agent_task else "edit"))

        _plans_enabled = False
        if user_id and not str(arch_model or "").startswith("ollama:"):
            try:
                from services.plan_search import user_has_plans as _user_has_plans
                _plans_enabled = bool(_user_has_plans(user_id))
            except Exception as _plans_gate_err:
                _plans_enabled = False
                _dlog("natural_plans_setup_error", session_id=session_id,
                      error=str(_plans_gate_err)[:200])
        if _plans_enabled:
            TAG_DEFS["plans"] = {"open": "<plans_request>", "close": "</plans_request>"}

        _sheet_enabled = False
        _sheet_guidance = ""
        if not str(arch_model or "").startswith("ollama:"):
            try:
                from services.datalab.config import datalab_enabled, is_spreadsheet
                if datalab_enabled():
                    _has_sheet = any(
                        is_spreadsheet(
                            str(sf.get("filename") or ""),
                            str(sf.get("file_type") or ""),
                        )
                        or str(sf.get("file_type") or "").lower() in ("csv", "excel")
                        for sf in (session_files or [])
                        if isinstance(sf, dict)
                    )
                    _mentions_sheet = bool(re.search(
                        r"\b(spreadsheet|csv|xlsx|xlsm|excel|workbook)\b",
                        user_request or "", re.IGNORECASE,
                    ))
                    if _has_sheet or _mentions_sheet:
                        TAG_DEFS["sheet"] = {
                            "open": "<sheet_request>",
                            "close": "</sheet_request>",
                        }
                        _sheet_enabled = True
                        if not _native_edit_tools:
                            from services.agent_tool_spec import sheet_text as _sheet_text
                            _sheet_guidance = "\n" + _sheet_text("tag") + "\n"
                        _dlog("natural_sheet_tag_registered",
                              session_id=session_id, user_id=user_id,
                              has_files=_has_sheet, mentioned=_mentions_sheet)
            except Exception as _sheet_gate_err:
                _sheet_enabled = False
                _sheet_guidance = ""
                _dlog("natural_sheet_setup_error", session_id=session_id,
                      error=str(_sheet_gate_err)[:200])

        # Tag form for Claude/Gemini. Grok and GPT use native request_web_search.
        # Not added to _stop_tag_order: GPT only accepts four stop sequences when
        # it still uses tags, so the stream parser captures this the same way.
        if _oa_search_enabled and not _native_edit_tools:
            TAG_DEFS["websearch"] = {
                "open": "<web_search_request>",
                "close": "</web_search_request>",
            }
            _dlog("natural_websearch_tag_registered",
                  session_id=session_id, user_id=user_id, model=arch_model)

        _natural_mcp = False
        _natural_mcp_guidance = ""
        try:
            from services.mcp_client import (
                mcp_offered as _mcp_offered,
                prompt_catalog as _mcp_catalog,
            )
            if not str(arch_model or "").startswith("ollama:") and _mcp_offered(user_id):
                _natural_mcp = True
                if not _native_edit_tools:
                    _natural_mcp_guidance = _mcp_catalog(user_id, native=False)
                    TAG_DEFS["mcp"] = {
                        "open": "<mcp_request>",
                        "close": "</mcp_request>",
                    }
                    _dlog("natural_mcp_tag_registered",
                          session_id=session_id, user_id=user_id, model=arch_model)
        except Exception as _mcp_gate_err:
            _natural_mcp = False
            _natural_mcp_guidance = ""
            _dlog("mcp_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_mcp_gate_err)[:200])

        # A plan build stages every edit and reviews them once at the end.
        # QA, the QA retry loop, the second Grok QA pass, and the preview
        # gate stay off for that turn. A normal Edit or Agent turn is unchanged.
        _plan_build = bool(plan_run_id or forced_edit_plan)

        # Preflight holds an edit that adds an error and asks the model for a corrected one.
        # It is on for every model; services.preflight.resolve_mode owns the default, and a
        # stored preflight_gate of shadow or off is the kill switch. Preview stays off until
        # preview_tool=on, and then only on Agent turns over the WebSocket.
        from services.preflight import resolve_mode as _resolve_preflight_mode
        _preflight_mode = _resolve_preflight_mode(get_setting)
        _preview_enabled = False
        try:
            _preview_setting = (get_setting("preview_tool", "off") or "off").strip().lower()
        except Exception:
            _preview_setting = "off"
        if _preview_setting == "on" and is_agent_task and client_inbox is not None and not _plan_build:
            from services.preview_check import (
                PREVIEW_TAG_CLOSE as _PREVIEW_CLOSE,
                PREVIEW_TAG_OPEN as _PREVIEW_OPEN,
                session_has_previewable as _previewable,
            )
            _preview_names = [
                (sf.get("filename") if isinstance(sf, dict) else "")
                for sf in (session_files or [])
            ]
            if _previewable(_preview_names):
                TAG_DEFS["preview"] = {"open": _PREVIEW_OPEN, "close": _PREVIEW_CLOSE}
                _preview_enabled = True
                _dlog("natural_preview_tag_registered",
                      session_id=session_id, user_id=user_id)
        _browser_note = None
        try:
            from services.inapp_browser import (
                browser_enabled as _browser_enabled_fn,
                model_browser_summary as _browser_summary,
            )
            _browser_note = _browser_summary() if _browser_enabled_fn() else None
        except Exception:
            _browser_note = None
        _browser_tool = bool(_browser_note) and not _browser_agent_tools

        # ── Debug: confirm quality rules and project memory reached the prompt ──
        _total_sys_chars = sum(b.get("text", "") if isinstance(b, dict) else b for b in system_prompt if isinstance(b, dict)) if False else sum(len(b["text"]) for b in system_prompt if isinstance(b, dict) and "text" in b)
        _has_quality = "CODE QUALITY RULES" in NATURAL_SYSTEM
        _has_project_memory = "PROJECT MEMORY" in file_context if file_context else False
        _dlog("single_pass_system_prompt",
              session_id=session_id,
              has_code_quality_rules=_has_quality,
              quality_rules_in_natural_system=len(_CODE_QUALITY_SECTION),
              natural_system_len=len(NATURAL_SYSTEM),
              has_project_memory=_has_project_memory,
              project_memory_len=len(file_context) if _has_project_memory else 0,
              total_system_chars=_total_sys_chars,
              system_blocks=len(system_prompt))

        # ── GPT system text (R25): plain string for OpenAI messages ────────
        if not _natural_use_claude:
            from services.agent_tool_spec import data_file_section as _data_file_section
            _gpt_pieces = []
            for _blk in system_prompt:
                if not (isinstance(_blk, dict) and "text" in _blk):
                    continue
                _piece = _blk["text"]
                if _is_grok_model(arch_model):
                    if _piece == NATURAL_SYSTEM:
                        _piece = grok_natural_system()
                    elif _piece == _NATURAL_DATA_SECTION:
                        _piece = _data_file_section("function")
                elif _piece == NATURAL_SYSTEM:
                    # GPT and Gemini: old_code is required. Claude keeps NATURAL_SYSTEM.
                    _piece = _assemble_natural("gpt")
                _gpt_pieces.append(_piece)
            _gpt_system_text = "\n\n".join(_gpt_pieces)
            if not _is_grok_model(arch_model):
                # Session e387acd9: GPT sent line numbers and no old_code.
                # The anchor rule is inside _assemble_natural("gpt"), once.
                _dlog("gpt_content_anchor_prompt_override_applied",
                      session_id=session_id, model=arch_model,
                      override_chars=len(_gpt_system_text), user_id=user_id)

            # Native-tool models get a function-tool suffix (do not emit XML tags).
            if _native_edit_tools:
                _grok_sys_suffix = _grok_build_system_suffix(
                    mode=("agent" if is_agent_task else "edit"),
                    github_enabled=_gh_nat_enabled,
                    history_enabled=_history_enabled,
                    wants_edit=_wants_edit,
                    preview_enabled=_preview_enabled,
                    preflight_enabled=(_preflight_mode == "enforce"),
                    websearch_enabled=_oa_search_enabled,
                    mcp_enabled=_natural_mcp,
                    repo_enabled=bool(_repo_ctx),
                    git_enabled=_git_tools,
                    local_enabled=_local_tools,
                    process_enabled=_process_tools,
                    browser_enabled=_browser_tool,
                    browser_agent_enabled=_browser_agent_tools,
                    browser_note=_browser_note or "",
                    screenshot_app_enabled=_screenshot_app_tools,
                    deploy_watch_enabled=_deploy_watch_tools,
                    resolve_enabled=_resolve_tools,
                    changes_enabled=_changes_tools,
                    dlog=_dlog, session_id=session_id, user_id=user_id)
                _gpt_system_text += _grok_sys_suffix
                _dlog("natural_native_system_suffix_appended",
                      session_id=session_id, user_id=user_id,
                      model=arch_model, suffix_chars=len(_grok_sys_suffix))

        # ── Clean history + user message (shared with context-usage meter) ──
        from services.context_usage.compose_edit import build_edit_messages
        messages = build_edit_messages(
            conversation_history=conversation_history,
            user_request=user_request,
            session_files=session_files,
            file_statuses=_file_statuses,
            for_claude=_natural_use_claude,
            plan_session_id="" if is_agent_task or _plan_build else session_id,
            user_id=user_id,
        )

        # ── Stream model's response ───────────────────────────────────────
        yield sse({"type": "progress", "content": "Thinking..."})

        # ═══════════════════════════════════════════════════════════════════
        # INTERLEAVED AGENT LOOP  (replaces the former two-phase search→edit wall)
        #
        # One governed loop. Every tool is legal on every turn: the model may
        # search, request files, read GitHub, think, and write edits in ANY order
        # and as many times as it needs. It is never forbidden the one move it
        # needs, so token/context starvation is structurally impossible.
        #
        # Honest termination bounds (all application-level budgets — UNCHANGED):
        #   • PIPELINE_DEADLINE_S / _pipeline_over_budget()  — total wall-clock
        #   • STREAMING_PHASE_DEADLINE_S                      — streaming wall-clock
        #   • STREAMING_NO_TEXT_CEILING_S                     — per-turn silence guard
        #   • STREAMING_THINKING_STALL_S                      — dead-stream guard
        #   • AGENT_MAX_TURNS                                 — runaway backstop only
        #
        # Downstream (post-streaming cleanup at ~L1 below, then resolution/QA/
        # assembly) reads the SAME output variables it always did — the loop is a
        # drop-in producer for: full_response, edit_blocks_raw, new_file_blocks_raw,
        # edit_plan_data, accumulated_search_results, _streaming_starvation_abort.
        # ═══════════════════════════════════════════════════════════════════

        # ---- Output contract (consumed verbatim by post-streaming cleanup below) ----
        edit_blocks_raw: list = []
        new_file_blocks_raw: list = []
        _plan_answered_steps: list = []
        _plan_created_steps: list = []
        # Parts of a plan step the follow-up passes could not apply. Reported on
        # the result so a half-built step is never shown as "Built 3 of 3".
        _plan_unapplied_parts: list = []
        edit_plan_data: list | None = None
        # Round7: at most one mega-symbol plan→surgical reroute per request.
        _mega_plan_reroute_count = 0
        full_response = ""
        in_thinking = False
        had_thinking = False
        accumulated_search_results = ""
        _last_stop_reason: str | None = None
        _matched_stop_seq: str | None = None
        state = "normal"
        normal_buf = ""
        tag_buf = ""
        _phase2_thinking_buf = ""
        _streaming_starvation_abort = False
        _hit_agent_max_turns = False       # set True only by the AGENT_MAX_TURNS ceiling break
        _phase2_filereq_used = False      # retained: read by post-stream starvation dlog
        _no_text_recovery_used = False    # retained: read by post-stream starvation dlog
        # Held Grok surgical writes stashed by the plan gate — saved into
        # credit_pauses when Anthropic plan_exec dies on zero credits.
        _held_grok_writes_for_resume: list = []
        _credit_pause_emitted = False

        # Per-file content lookup (built once, reused across every turn)
        file_content_lookup_stream: dict = {
            sf["filename"]: sf.get("content", "") for sf in session_files
        }

        # ── Credit-pause resume short-circuit (session cb380321) ──────────
        # Skip the agent loop; seed Plan→Execute from the saved pause row.
        # Trigger when ANY resume seed is present — not only forced_edit_plan —
        # so a pause that only has held Grok writes still resumes without
        # re-running the architect loop.
        _resume_seeded = bool(
            forced_edit_plan
            or resume_completed_edit_blocks
            or resume_completed_new_file_blocks
            or resume_held_grok_writes
            or resume_pause_id
        )
        if _resume_seeded:
            def _block_symbol_key(raw: str):
                try:
                    import json as _jj
                    obj = _jj.loads(raw) if isinstance(raw, str) else raw
                    if isinstance(obj, dict):
                        return (
                            (obj.get("filename") or "").strip(),
                            (obj.get("symbol") or "").strip(),
                        )
                except Exception:
                    pass
                return ("", "")

            edit_plan_data = [
                p for p in (forced_edit_plan or [])
                if isinstance(p, dict) and (p.get("filename") or p.get("symbol"))
            ]
            if resume_completed_edit_blocks:
                edit_blocks_raw.extend(
                    b for b in resume_completed_edit_blocks if isinstance(b, str) and b.strip()
                )
            if resume_completed_new_file_blocks:
                new_file_blocks_raw.extend(
                    b for b in resume_completed_new_file_blocks if isinstance(b, str) and b.strip()
                )
            if isinstance(resume_file_content_snapshot, dict):
                for _fn, _fc in resume_file_content_snapshot.items():
                    if isinstance(_fn, str) and isinstance(_fc, str) and _fc:
                        file_content_lookup_stream[_fn] = _fc

            _resume_held = [
                b for b in (resume_held_grok_writes or [])
                if isinstance(b, str) and b.strip()
            ]
            if _resume_held:
                # Prefer Grok's already-authored edits for matching symbols —
                # don't re-pay Claude to regenerate them.
                _covered = set()
                for _hb in _resume_held:
                    _k = _block_symbol_key(_hb)
                    if _k[0] or _k[1]:
                        _covered.add(_k)
                    edit_blocks_raw.append(_hb)
                if _covered and edit_plan_data:
                    _before = len(edit_plan_data)
                    edit_plan_data = [
                        p for p in edit_plan_data
                        if (
                            (p.get("filename") or "").strip(),
                            (p.get("symbol") or "").strip(),
                        ) not in _covered
                    ]
                    _dlog("credit_pause_resume_held_writes_applied",
                          session_id=session_id, user_id=user_id,
                          pause_id=resume_pause_id,
                          held=len(_resume_held),
                          plan_before=_before,
                          plan_after=len(edit_plan_data),
                          covered=[{"filename": a, "symbol": b} for a, b in list(_covered)[:20]])

            if resume_pause_id:
                full_response = (
                    "Resuming saved planned edits after Anthropic credits were restored."
                )
                _plan_lead = f"Resuming {len(edit_plan_data)} saved plan step(s)..."
            else:
                full_response = "Building the saved plan."
                _plan_lead = f"Building {len(edit_plan_data)} saved plan step(s)..."
            yield sse({"type": "token", "content": full_response + "\n\n"})
            yield sse({"type": "progress", "content": _plan_lead})
            _dlog("credit_pause_resume_short_circuit",
                  session_id=session_id, user_id=user_id,
                  pause_id=resume_pause_id,
                  remaining_plan=len(edit_plan_data or []),
                  seeded_edits=len(edit_blocks_raw),
                  seeded_new_files=len(new_file_blocks_raw))
            # Jump past the agent loop into post-stream cleanup / plan_exec.
            # `while True` below is skipped via this flag.
            _skip_agent_loop_for_credit_resume = True
        else:
            _skip_agent_loop_for_credit_resume = False

        # ---- Governors (application-level budgets; WS removed only the transport
        #      ceiling, never these). These are the honest bounds on the loop. ----
        STREAMING_PHASE_DEADLINE_S = 480   # 8 min max streaming wall-clock
        STREAMING_THINKING_STALL_S = 120   # dead-stream (no bytes of any kind) guard
        STREAMING_NO_TEXT_CEILING_S = int(_os.getenv("STREAMING_NO_TEXT_CEILING_S", "180"))
        STREAMING_HEARTBEAT_S = int(_os.getenv("STREAMING_HEARTBEAT_S", "15"))
        # Grok agent UX: first "Reasoning… Ns" after this many silent seconds,
        # then refresh at the same cadence (chat.completions often has no
        # reasoning_content on deltas — silence progress fills the gap).
        GROK_SILENCE_PROGRESS_S = int(_os.getenv("GROK_SILENCE_PROGRESS_S", "3"))
        _PHASE2_THINKING_CAP = int(_os.getenv("PHASE2_THINKING_CAP", "12000"))
        # Runaway backstop only — real termination is the deadline/budget above.
        # UPDATED (2026-08-06): raised 24->60 for ALL models (Grok, Claude,
        # GPT, Gemini) per explicit user direction, while PR #134's
        # search_code zero-hit fallback root cause on new/private un-indexed
        # repos is still being investigated. Previously Grok-only via a
        # separate AGENT_MAX_TURNS_GROK env var; now every model shares the
        # single AGENT_MAX_TURNS knob (default 60). Kept as one env var
        # (not per-model) so all providers get the same ceiling and stay in
        # sync going forward.
        _agent_max_turns_is_grok = _is_grok_model(arch_model)
        AGENT_MAX_TURNS = int(_os.getenv("AGENT_MAX_TURNS", "60"))
        _dlog("agent_max_turns_configured", session_id=session_id, user_id=user_id,
              model=arch_model, is_grok=_agent_max_turns_is_grok,
              max_turns=AGENT_MAX_TURNS,
              note="universal_60_cap_all_models_pending_pr134_root_cause_fix")
        MAX_FILE_REQ_TOTAL = 15
        # Hard, independent circuit breaker for `<file_request>` — see
        # `check_filereq_hard_limit` docstring for why this exists as a
        # SECOND guard on top of `resolve_file_request_batch`.
        MAX_HARD_FILE_REQ_RETRIES = 4
        MAX_GITHUB_READ_ROUNDS = 30
        MAX_GITHUB_WRITE_ROUNDS = 30
        MAX_GITHUB_ATTEMPTS = 60
        from services.github_tool_spec import READ_TOOL_NAMES as _GITHUB_READ_TOOLS

        # ---- Discovery state (accumulates across turns; no phase wall resets it) ----
        searched_terms: list = []
        requested_files: set = set()
        # Files supplied by the user via the HITL pause. Only these are eligible
        # for a same-name re-request (they may be the wrong file); GitHub/session
        # files are authoritative and are never re-paused.
        user_supplied_files: set = set()
        # Count of honored same-name correction re-requests, keyed by filename.
        same_name_retries: dict = {}
        # Lifetime count of how many times each raw filename has appeared in
        # any `<file_request>`, independent of whether it was ever resolved.
        # Backs the hard circuit breaker (`check_filereq_hard_limit`).
        file_req_hard_counts: dict = {}
        _github_reads_used = 0
        _github_writes_used = 0
        _github_attempts = 0
        _mcp_calls = 0
        _process_calls = 0
        _deploy_watch_calls = 0
        _gh_seen: dict = {}
        _gh_read_streak = 0
        # Grok-only deterministic pagination backstop (proven root cause,
        # session 36118be1): Grok's read_file result is truncated at ~14,000
        # chars/call and tells the model to pass start_line to continue, but
        # nothing forces it to actually do that. When it doesn't, this maps
        # "owner|repo|path|ref" -> last line shown, so a repeat read_file on
        # the SAME path with no (or stale) start_line auto-resumes from where
        # the previous read left off instead of silently re-fetching page 1
        # and wasting the whole turn. Claude/GPT never read this dict (only
        # touched inside an `_is_grok_model(arch_model)` guard below) — zero
        # effect on their already-working paths.
        _grok_gh_read_progress: dict = {}

        _streaming_t0 = time.time()
        _round_t0 = time.time()
        _git_ledger: list = []
        _local_statuses: list[str] = []
        _git_outcome_sent = False
        _git_stop_loop = False

        def _git_outcome_text():
            nonlocal full_response, _git_outcome_sent
            if _git_outcome_sent or not _git_ledger:
                return ""
            from services.git_cli import render_git_outcome as _render_git_outcome
            # A written answer does not need the raw lines of successful reads under it.
            _shown = _git_ledger
            if (full_response or "").strip():
                _shown = [e for e in _git_ledger
                          if not (e.get("level") == "read" and e.get("ok") and not e.get("steps"))]
            block = _render_git_outcome(_shown)
            if not block:
                return ""
            prefix = "\n\n" if (full_response or "").strip() else ""
            full_response += prefix + block
            _git_outcome_sent = True
            return prefix + block

        _tag_stop_enabled = _os.getenv("TAG_STOP_SEQUENCES", "true").strip().lower() == "true"
        # Stop the stream the instant a CONTEXT-REQUEST tag (or a plan) closes, so we
        # can run the tool and hand results back before the model continues — this is
        # what makes "think → act → observe → continue" real rather than guessed.
        # Edit / new_file closes are NOT stop sequences: the model may emit several
        # edits in one turn and only stops when it is finished.
        # NOTE: no blanket [:4] slice here. That cap exists because OpenAI's
        # `stop` param is hard-limited to 4 sequences (confirmed via OpenAI's
        # own API docs/community — NOT guessed) — it is applied independently
        # at the GPT call site below (`_gpt_stop = _agent_stop_seqs[:4]`).
        # Anthropic's direct Messages API (what the Claude branch actually
        # calls) has no such cap — the 4-limit only exists on Bedrock's
        # wrapper (confirmed via an official botocore issue), and Agent Mode
        # is Claude-only already (`_is_claude` gate, chat.py), so Claude may
        # freely use every stop tag. GPT's API only accepts the first four
        # (_agent_stop_seqs[:4] below). "preview" is last, so GPT captures it
        # in the stream parser instead of via a stop sequence, same as aws.
        _stop_tag_order = ["search", "filereq", "github", "plan", "history", "plans", "aws", "git", "local", "process", "preview", "sheet", "repo", "browser_agent", "app_capture", "deploy_watch", "resolve_change", "changes_request"]
        _agent_stop_seqs = (
            [TAG_DEFS[t]["close"] for t in _stop_tag_order if t in TAG_DEFS]
            if _tag_stop_enabled else []
        )

        def _capture_request(_kind: str, _block: str):
            """Parse a context-request tag's body into a (kind, data) dispatch tuple."""
            if _kind == "search":
                _sd = _parse_search_content(_block)
                return ("search", _sd) if _sd is not None else None
            if _kind == "filereq":
                _fn = _parse_filereq_content(_block)
                return ("file", _fn[:5]) if _fn else None
            if _kind == "github":
                _gd = parse_github_request(
                    _block, dlog=_dlog, known_repos=_gh_known_repos)
                if _gd is None:
                    return ("github", {"_invalid": _block[:500]})
                return ("github", _gd)
            if _kind == "history":
                _hd = _parse_history_content(_block)
                return ("history", _hd if _hd is not None else {"_invalid": _block[:500]})
            if _kind == "plans":
                import json as _plans_json
                try:
                    _pd = _plans_json.loads(_block or "{}")
                except Exception:
                    _pd = {"_invalid": (_block or "")[:500]}
                if not isinstance(_pd, dict):
                    _pd = {"_invalid": str(_pd)[:500]}
                return ("plans", _pd)
            if _kind == "sheet":
                return ("sheet", _parse_sheet_content(_block))
            if _kind == "aws":
                return ("aws", (_block or "").strip())
            if _kind == "git":
                return ("git", (_block or "").strip())
            if _kind == "local":
                return ("local", (_block or "").strip())
            if _kind == "process":
                return ("process", (_block or "").strip())
            if _kind == "deploy_watch":
                return ("deploy_watch", (_block or "").strip())
            if _kind == "resolve_change":
                return ("resolve_change", (_block or "").strip())
            if _kind == "changes_request":
                return ("changes_request", (_block or "").strip())
            if _kind == "browser_agent":
                from services.browser_agent.grammar import parse_body as _ba_parse
                return ("browser_agent", _ba_parse(_block))
            if _kind == "app_capture":
                return ("app_capture", {})
            if _kind == "preview":
                return ("preview", (_block or "").strip())
            if _kind == "websearch":
                from services.openai_web_search import parse_web_search_request as _parse_ws
                _wd = _parse_ws(_block)
                return ("websearch", _wd if _wd is not None else {"_invalid": (_block or "")[:500]})
            if _kind == "mcp":
                from services.mcp_client import parse_mcp_request as _parse_mcp
                _md = _parse_mcp(_block)
                return ("mcp", _md if _md is not None else {"_invalid": (_block or "")[:500]})
            if _kind == "repo":
                from services.repo_tools import parse_repo_request as _parse_repo
                _rd = _parse_repo(_block)
                return ("repo", _rd if _rd is not None else {"_invalid": (_block or "")[:500]})
            if _kind == "browser":
                try:
                    _bd = json.loads(_block) if (_block or "").strip() else {}
                except Exception:
                    _bd = {}
                return ("browser", _bd if isinstance(_bd, dict) else {})
            return None

        # ---- Unified instruction: every tool is legal on every turn, no phase wall ----
        _aws_guidance = ""
        if _aws_connected:
            from services.aws_cli import aws_agent_guidance as _aws_agent_guidance
            _aws_guidance = "\n" + _aws_agent_guidance() + "\n"
        from services.edit_intent import (
            build_xml_agent_instruction as _build_xml_agent_instruction,
        )
        # Question turns get the same context tools and a direct-answer
        # contract. Edit requests keep the strict "write the edits now" suffix.
        _AGENT_INSTRUCTION = _build_xml_agent_instruction(
            wants_edit=_wants_edit,
            github_enabled=_gh_nat_enabled,
            history_enabled=_history_enabled,
            aws_guidance=_aws_guidance,
            preview_enabled=_preview_enabled,
            preflight_enabled=(_preflight_mode == "enforce"),
            websearch_enabled=_oa_search_enabled and not _native_edit_tools,
            mcp_guidance=(("\n" + _natural_mcp_guidance + "\n") if _natural_mcp_guidance else ""),
            repo_guidance=(
                _repo_text_fn("tag", _repo_ctx) + "\n" if _repo_ctx else ""
            ),
            git_guidance=_git_guidance,
            local_guidance=_local_guidance,
            process_guidance=_process_guidance,
            plans_enabled=_plans_enabled,
        )
        if _browser_note:
            _AGENT_INSTRUCTION += "\n" + _browser_note + "\n"
        if _browser_agent_guidance:
            _AGENT_INSTRUCTION += _browser_agent_guidance
        if _deploy_watch_guidance:
            _AGENT_INSTRUCTION += _deploy_watch_guidance
        if _resolve_guidance:
            _AGENT_INSTRUCTION += _resolve_guidance
        if _changes_guidance:
            _AGENT_INSTRUCTION += _changes_guidance
        if _screenshot_app_guidance:
            _AGENT_INSTRUCTION += _screenshot_app_guidance
        if _sheet_guidance:
            _AGENT_INSTRUCTION += _sheet_guidance

        # Native-tool models: function-tool instruction (Claude/Gemini keep XML).
        _active_agent_instruction = _AGENT_INSTRUCTION
        if _native_edit_tools:
            _active_agent_instruction = _grok_build_agent_instruction(
                mode=("agent" if is_agent_task else "edit"),
                github_enabled=_gh_nat_enabled, history_enabled=_history_enabled,
                sheet_enabled=_sheet_enabled,
                plans_enabled=_plans_enabled,
                wants_edit=_wants_edit,
                preview_enabled=_preview_enabled,
                preflight_enabled=(_preflight_mode == "enforce"),
                websearch_enabled=_oa_search_enabled,
                mcp_enabled=_natural_mcp,
                repo_enabled=bool(_repo_ctx),
                local_enabled=_local_tools,
                process_enabled=_process_tools,
                browser_enabled=_browser_tool,
                browser_agent_enabled=_browser_agent_tools,
                browser_note=_browser_note or "",
                screenshot_app_enabled=_screenshot_app_tools,
                deploy_watch_enabled=_deploy_watch_tools,
                resolve_enabled=_resolve_tools,
                changes_enabled=_changes_tools,
                dlog=_dlog, session_id=session_id, user_id=user_id)

        # smart_stream sets this flag only for Edit; execute_task also opts in
        # but is an Agent run. Never replan a saved Build or a paused turn.
        _manual_edit = (allow_build_handoff and not is_agent_task and _wants_edit
                        and not answer_only and not _plan_build and not _resume_seeded
                        and not _release_followup and not _stop_after_command)
        _serial_plan = []
        _serial_review = []       # drafts kept as written; they still get the combined review
        _direct_drafts = {}       # filename -> (edit blocks, new-file blocks) before regeneration
        _focused_attempts = {}
        _visit_text = {}
        if _manual_edit:
            from services import serial_edit as _serial
            _active_agent_instruction += _serial.instruction(_native_edit_tools)

        # Only the conversational tool loop, never structured QA/repair calls.
        from services.work_notes import GUIDANCE as _work_note_guidance
        if (not _skip_agent_loop_for_credit_resume and not forced_edit_plan
                and not str(arch_model or '').startswith('ollama')):
            _active_agent_instruction += "\n" + _work_note_guidance

        # Research is off, but the user clearly asked for a web search.
        # One append covers Claude, GPT, and Grok, because each of them uses
        # _active_agent_instruction. Task-runner prompts are skipped.
        try:
            from services.research_intent import (
                message_requests_web_research as _asks_research,
                research_off_hint as _research_off_hint,
            )
            _research_hint = ""
            if (not is_agent_task and not web_search_enabled
                    and _asks_research(user_request)):
                from services.openai_web_search import research_offered as _research_offered
                _research_hint = _research_off_hint(
                    user_request,
                    flag_on=False,
                    offered=_research_offered(arch_model, user_id),
                    is_agent_task=False,
                )
        except Exception as _hint_err:
            _research_hint = ""
            _dlog("research_off_hint_error", session_id=session_id, user_id=user_id,
                  error=str(_hint_err)[:200])
        if _research_hint:
            _active_agent_instruction = _active_agent_instruction + "\n\n" + _research_hint

        _ws_on_block = ""
        try:
            from services.openai_web_search import web_search_on_block as _ws_on_block_fn
            if _natural_web_search_enabled:
                _ws_provider = "claude"
            elif _is_grok_model(arch_model) and _oa_search_enabled:
                _ws_provider = "grok"
            elif _oa_search_enabled and not _is_grok_model(arch_model):
                _ws_provider = "gpt"
            else:
                _ws_provider = ""
            _ws_on_block = _ws_on_block_fn(_ws_provider)
            if _ws_on_block:
                _dlog("web_search_block_added", session_id=session_id, user_id=user_id,
                      provider=_ws_provider, mode="edit")
        except Exception as _ws_on_err:
            _ws_on_block = ""
            _dlog("web_search_block_error", session_id=session_id, user_id=user_id,
                  error=str(_ws_on_err)[:200])
        if _ws_on_block:
            _active_agent_instruction = _active_agent_instruction + "\n\n" + _ws_on_block

        if _release_followup:
            from services.edit_intent import RELEASE_START_NOTE as _rf_start
            _active_agent_instruction = _active_agent_instruction + "\n\n" + _rf_start

        current_messages = list(messages)
        _last_cm = current_messages[-1] if current_messages else None
        if _last_cm and isinstance(_last_cm.get("content"), str):
            current_messages[-1] = {**_last_cm, "content": _last_cm["content"] + _active_agent_instruction}
        elif _last_cm and isinstance(_last_cm.get("content"), list):
            current_messages[-1] = {
                **_last_cm,
                "content": list(_last_cm["content"]) + [{"type": "text", "text": _active_agent_instruction}],
            }
        else:
            current_messages = current_messages + [{"role": "user", "content": _active_agent_instruction}]

        _cg_base_len = len(current_messages)
        _cg_force_next = False
        _cg_est_last = 0

        yield sse({"type": "progress", "content": "Working..."})
        _dlog("agent_loop_start",
              session_id=session_id, user_id=user_id,
              model=arch_model, use_claude=_natural_use_claude,
              max_turns=AGENT_MAX_TURNS,
              phase_deadline_s=STREAMING_PHASE_DEADLINE_S,
              stop_seqs=len(_agent_stop_seqs),
              github_enabled=_gh_nat_enabled,
              wants_edit=_wants_edit)

        _grok_native_turn = None  # cross-turn: set after a Grok native tool turn,
                                  # consumed at the top of the next turn
        _browser_image_msg = None  # screenshot follows the tool text, after normalize
        _browser_reads = 0
        _browser_agent_calls = 0
        _screenshot_app_calls = 0
        _grok_loop_history: list = []  # cross-turn: no-op tool-call repeat
                                  # signatures for the circuit breaker (gap #3)
                                  # — NOT reset per-turn like _grok_blocked/
                                  # _grok_tc_acc; persists across the whole loop.
        _turn = 0
        _consecutive_empty_turns = 0
        _consecutive_text_only_turns = 0
        _ran_terminal_tool = False
        _ran_sheet_tool = False
        # A plans search or list answers the user's "find my plan" turn. Without
        # this flag an edit-intent turn is nudged to write code and ends with a
        # false "no changes" notice (seen with real gpt-6.2-sol, 2026-12-12).
        _ran_plans_lookup = False
        _ran_changes_tool = False
        _sheet_run_id = uuid.uuid4().hex
        _preflight_rounds = 0
        # Native-tool completeness pass (GPT). See the block before the preflight
        # gate. _native_check_pending: the last turn ended with "is every part of
        # the request covered?". _native_check_rounds counts those checks.
        _native_check_pending = False
        _native_check_rounds = 0

        def _terminal_followup(note: str) -> str:
            text = note or ""
            if _release_followup:
                from services.edit_intent import RELEASE_FOLLOWUP_NOTE as _rf_note
                return text + _rf_note
            # The stop line is only for a bare command such as whoami.
            # A change-verb anywhere in the message means the command was a lookup.
            if _stop_after_command:
                return (
                    text
                    + "\nReport this result. Do not write code. If anything is missing, "
                    "marked INCOMPLETE, or uncertain, run one more narrow command to check before you answer."
                )
            return (
                text
                + "\nThe user asked for a code change. "
                "Write the edit from these lines. A command result is not the end of the task."
            )
        _preflight_stash = {}
        _preflight_baseline = {}
        _preflight_shadow_note = ""
        _preview_state = {"rounds": 0, "last_fp": None, "edit_hash": None}

        # Live edit cards. Off restores the spinner-only behavior. A failed
        # init must not take down the turn, so the fallback object is silent.
        try:
            from services.live_edit_stream import LiveEditStreamer as _LiveEditStreamer
            try:
                _live_on = (get_setting("live_edit_view", "on") or "on").strip().lower() != "off"
            except Exception:
                _live_on = True
            _live = _LiveEditStreamer(
                symbol_maps_by_name,
                file_content_lookup_stream,
                enabled=_live_on,
                dlog=_dlog,
            )
        except Exception as _live_exc:
            _dlog(
                "live_edit_init_error",
                session_id=session_id, user_id=user_id,
                error=str(_live_exc)[:200],
            )

            class _LiveOff:
                def feed(self, *_a, **_k):
                    return []

                def close(self, *_a, **_k):
                    return []

                def discard(self, *_a, **_k):
                    return []

                def discard_all(self, *_a, **_k):
                    return []

                def set_turn(self, *_a, **_k):
                    return None

            _live = _LiveOff()
        _live_key = 0

        # ── Grok-only plan-first reliability gate (compound-request detection +
        #    forced write_edit_plan before any shallow single edit). No-op for
        #    Claude/GPT and for non-compound requests; see
        #    services/grok_plan_gate.py. Constructed once per request. ──
        _grok_plan_gate = None
        if (not _skip_agent_loop_for_credit_resume) and _is_grok_model(arch_model):
            try:
                from services.grok_plan_gate import GrokPlanGate as _GrokPlanGate  # noqa: E402
                _grok_plan_gate = _GrokPlanGate(
                    user_request, is_agent_task, dlog=_dlog,
                    session_id=session_id, user_id=user_id,
                    # A question is not a compound edit. "ask" turns the gate off.
                    mode=(
                        ("agent" if is_agent_task else "edit")
                        if _wants_edit else "ask"
                    ))
            except Exception as _pg_exc:
                _dlog("grok_plan_gate_init_error", session_id=session_id,
                      user_id=user_id, error_type=type(_pg_exc).__name__,
                      error=str(_pg_exc)[:200])
                _grok_plan_gate = None

        _steer_open = False
        if steer_inbox is not None and not _skip_agent_loop_for_credit_resume:
            _steer_open = True
            yield sse({"type": "steer_ready"})

        _prose_break_pending = False
        _prose_needs_break = False

        def _emit_prose(content: str) -> str:
            nonlocal _prose_break_pending, _prose_needs_break
            content, _prose_break_pending, _prose_needs_break = separate_turn_prose(
                content, break_pending=_prose_break_pending, needs_break=_prose_needs_break,
            )
            return content

        _shown_prose = ""

        def _partial_open_suffix_len(buf: str) -> int:
            """Chars at the end of buf that are a proper prefix of an open tag.

            The parser holds these back so a tag is never shown half-written.
            A finished turn must still not emit that prefix.
            """
            opens = [td["open"] for td in TAG_DEFS.values() if td.get("open")]
            if not buf or not opens:
                return 0
            limit = min(len(buf), max(len(op) for op in opens) - 1)
            for n in range(limit, 0, -1):
                suf = buf[-n:]
                if "<" in suf and any(op.startswith(suf) for op in opens):
                    return n
            return 0

        def _flush_prose():
            """Emit prose the tag parser was still holding, then clear it.

            Returns the token text, or None. Callers yield it. A turn that
            ends inside a real tag (state != normal) is left for the
            end-of-stream recovery. A trailing incomplete open tag is dropped
            so `<file_re` never reaches the chat.
            """
            nonlocal normal_buf, _shown_prose
            if state != "normal" or not normal_buf.strip():
                return None
            drop = _partial_open_suffix_len(normal_buf)
            emit = normal_buf[:-drop] if drop else normal_buf
            normal_buf = ""
            if not emit.strip():
                return None
            # The no-edits notice treats non-empty normal_buf as "the user
            # saw prose". Flushing clears that buffer, so keep a copy.
            _shown_prose += emit
            return _emit_prose(emit)

        from services.tool_activity import ToolTracker as _ToolTracker, note_at as _tool_note_at
        _tool_tracker = _ToolTracker(agent=arch_model, dlog=_dlog)
        _tool_note_idx = None
        _phase_open = None

        def _finish_phase():
            nonlocal _phase_open
            if not _phase_open:
                return None
            blocked = False
            if _phase_open == "qa":
                try:
                    for _fdata in changes_by_file.values():
                        for _ch in (_fdata.get("changes", []) if isinstance(_fdata, dict) else []):
                            if ((_ch.get("qa_result") or {}).get("verdict") == "blocked"):
                                blocked = True
                except Exception:
                    blocked = False
            note = (
                "QA blocked a change" if blocked
                else "QA finished" if _phase_open == "qa"
                else "Resolved edits"
            )
            _phase_open = None
            return _tool_tracker.end(note, ok=not blocked)

        while True:
            if _git_stop_loop:
                break
            if _skip_agent_loop_for_credit_resume:
                break
            _turn += 1
            if _tool_note_idx is not None:
                _ev = _tool_tracker.end(_tool_note_at(current_messages, _tool_note_idx))
                if _ev:
                    yield sse(_ev)
                _tool_note_idx = None
            if _turn > 1 and _prose_needs_break:
                _prose_break_pending = True
            _live.set_turn(_turn)
            _live_key = 0
            _grok_plan_held_writes = False  # plan gate held writes this turn (force-plan next)
            _diagram_turn = False

            # Native tools: rewrite prior dispatch echo into tool messages
            if _native_edit_tools and _grok_native_turn is not None:
                current_messages = _grok_normalize_dispatch_pair(
                    current_messages, _grok_native_turn, dlog=_dlog,
                    session_id=session_id, user_id=user_id)
                _grok_native_turn = None
            if _browser_image_msg is not None:
                if _natural_use_claude and isinstance(_browser_image_msg.get("content"), list):
                    _claude_parts = []
                    for _part in _browser_image_msg["content"]:
                        if _part.get("type") == "image_url":
                            _url = (_part.get("image_url") or {}).get("url") or ""
                            _data = _url.split(",", 1)[-1]
                            _claude_parts.append({
                                "type": "image",
                                "source": {"type": "base64", "media_type": "image/jpeg", "data": _data},
                            })
                        else:
                            _claude_parts.append(_part)
                    _browser_image_msg = {"role": "user", "content": _claude_parts}
                current_messages = current_messages + [_browser_image_msg]
                _browser_image_msg = None

            # ── Governor: total wall-clock / pipeline budget (honest termination) ──
            _loop_elapsed = time.time() - _streaming_t0
            if _pipeline_over_budget() or _loop_elapsed >= STREAMING_PHASE_DEADLINE_S:
                _dlog("agent_loop_deadline_abort",
                      session_id=session_id, user_id=user_id,
                      reason="pipeline_budget" if _pipeline_over_budget() else "phase_deadline",
                      turn=_turn, elapsed_s=round(_loop_elapsed, 1),
                      edit_blocks=len(edit_blocks_raw),
                      new_file_blocks=len(new_file_blocks_raw))
                if not (edit_blocks_raw or new_file_blocks_raw or edit_plan_data):
                    _streaming_starvation_abort = True
                break
            if _turn > AGENT_MAX_TURNS:
                _hit_agent_max_turns = True
                _dlog("agent_loop_max_turns",
                      session_id=session_id, user_id=user_id,
                      turn=_turn, edit_blocks=len(edit_blocks_raw),
                      new_file_blocks=len(new_file_blocks_raw))
                break

            # ── Per-turn state ─────────────────────────────────────────────
            pending_tool = None            # (kind, data) — set by the parser on a request
            _grok_blocked = False           # grok report_blocked terminal signal this turn
            _grok_tc_acc = None             # grok streamed tool-call accumulator this turn
            _ctx_shape_checked = False      # false-positive tag-open guard (session 71737af0)
            state = "normal"
            normal_buf = ""
            tag_buf = ""
            full_response = ""             # per-turn transcript + the ceiling's "no new text" signal
            _round_t0 = time.time()
            _round_last_text_ts = time.time()
            _round_last_activity_ts = time.time()
            _round_last_thinking_ts = 0.0
            _round_thinking_deltas = 0
            _ceiling_waived_logged = False  # log "thinking active, ceiling waived" once per turn
            _edit_hb_bytes = 0
            _edit_hb_last = 0
            _last_hb_ts = time.time()
            _last_silence_progress_ts = 0.0  # Grok UX: last Reasoning… progress emit
            _grok_thinking_open = False      # Grok UX: thinking_start issued, awaiting end
            _grok_reasoning_text = ""
            _grok_loop_phase = "model_stream"
            _agent_loop_turn = _turn
            _last_stop_reason = None
            _matched_stop_seq = None
            _cg_overflow_retried = False
            _activity_before = (len(edit_blocks_raw), len(new_file_blocks_raw), edit_plan_data)
            _edits_before = len(edit_blocks_raw) + len(new_file_blocks_raw)

            _dlog("agent_turn_start",
                  session_id=session_id, user_id=user_id,
                  turn=_turn, elapsed_s=round(_loop_elapsed, 1),
                  edit_blocks=len(edit_blocks_raw),
                  new_file_blocks=len(new_file_blocks_raw),
                  searched_terms=len(searched_terms),
                  requested_files=len(requested_files))

            if _is_grok_model(arch_model) and _turn > 1:
                yield sse({"type": "progress",
                           "content": f"Continuing… turn {_turn}"})
                _dlog("grok_agent_turn_progress",
                      session_id=session_id, user_id=user_id, turn=_turn)

            if _turn > 1 and steer_inbox is not None:
                from services.steering import apply_steer_at_boundary as _apply_steer
                current_messages, _steer_evs = _apply_steer(
                    current_messages, steer_inbox, session_id or "")
                for _sev in _steer_evs:
                    yield sse(_sev)

            from services.context_guard import fit_messages as _cg_fit
            _cg = _cg_fit(
                current_messages, model=arch_model, base_len=_cg_base_len,
                extra_chars=_total_sys_chars, max_output=_max_output_tokens(arch_model),
                aggressive=_cg_force_next, result_marker="Continue.", stub_suffix="\nContinue.",
                where="edit_loop", dlog=_dlog, session_id=session_id, user_id=user_id)
            _cg_force_next = False
            _cg_est_last = _cg.est_before
            if _cg.acted:
                current_messages = _cg.messages
                yield sse({"type": "progress",
                           "content": f"Freed ~{max(1, _cg.freed_tokens // 1000)}k tokens of old tool output to stay within the context window"})
            if _cg.hard_stop:
                _dlog("context_guard_hard_stop", session_id=session_id, user_id=user_id,
                      turn=_turn, est_tokens=_cg.est_after, hard=_cg.hard,
                      edit_blocks=len(edit_blocks_raw), new_file_blocks=len(new_file_blocks_raw))
                yield sse({"type": "token", "content":
                           "\n\nThis task has used up the model's context window, so I stopped here"
                           + (" and will apply the changes made so far." if (edit_blocks_raw or new_file_blocks_raw) else ".")
                           + " Send a follow-up with a narrower scope to continue."})
                break

            if _natural_use_claude:
                stream_kwargs = {
                    "model": arch_model,
                    "max_tokens": _max_output_tokens(arch_model),
                    "system": system_prompt,
                    "messages": current_messages,
                    "cache_control": claude_cache_control(),
                }
                stream_kwargs.update(_get_thinking_kwargs(arch_model, 10000))
                stream_kwargs.update(_get_effort_kwargs(arch_model))
                if _agent_stop_seqs:
                    stream_kwargs["stop_sequences"] = _agent_stop_seqs
                if _natural_web_search_enabled:
                    stream_kwargs["tools"] = [_build_natural_web_search_tool()]
                _dlog("agent_turn_web_search",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      enabled=_natural_web_search_enabled)

                for _attempt in range(3):
                    try:
                        async with aclient.messages.stream(**stream_kwargs) as astream:
                            current_block_type = None
                            async for event in astream:
                                etype = getattr(event, "type", None)

                                if _natural_ws_tracker is not None:
                                    for _natural_ws_sse_event in _natural_ws_tracker.on_event(event):
                                        _ws_type = _natural_ws_sse_event.get("type")
                                        if _ws_type == "web_search_start":
                                            _ev = _tool_tracker.start("web", "", turn=_turn)
                                            if _ev:
                                                yield sse(_ev)
                                        elif _ws_type == "web_search_query":
                                            _ev = _tool_tracker.retarget(_natural_ws_sse_event.get("content") or "")
                                            if _ev:
                                                yield sse(_ev)
                                        elif _ws_type == "web_search_results":
                                            _n = len(_natural_ws_sse_event.get("results") or [])
                                            _err = _natural_ws_sse_event.get("error")
                                            _end = _tool_tracker.end(
                                                _err or f"{_n} result{'s' if _n != 1 else ''}",
                                                ok=False if _err else True,
                                            )
                                            if _end:
                                                yield sse(_end)
                                        yield sse(_natural_ws_sse_event)

                                if etype == "content_block_start":
                                    current_block_type = getattr(
                                        getattr(event, "content_block", None), "type", None
                                    )
                                    if current_block_type == "thinking":
                                        in_thinking = True
                                        had_thinking = True
                                        yield sse({"type": "thinking_start", "content": ""})

                                elif etype == "content_block_delta":
                                    delta = getattr(event, "delta", None)
                                    if not delta:
                                        continue
                                    thinking_chunk = getattr(delta, "thinking", None)
                                    text_chunk = getattr(delta, "text", None)

                                    if thinking_chunk:
                                        # Thinking IS activity — the model is working, not
                                        # starving. Reset the dead-stream timer so a long,
                                        # legitimate thinking phase is never false-aborted.
                                        _round_last_activity_ts = time.time()
                                        _round_last_thinking_ts = _round_last_activity_ts
                                        _round_thinking_deltas += 1
                                        _phase2_thinking_buf += thinking_chunk
                                        if len(_phase2_thinking_buf) > _PHASE2_THINKING_CAP:
                                            _phase2_thinking_buf = _phase2_thinking_buf[-_PHASE2_THINKING_CAP:]
                                        yield sse({"type": "thinking", "content": thinking_chunk})

                                    elif text_chunk:
                                        full_response += text_chunk
                                        _round_last_text_ts = time.time()
                                        _round_last_activity_ts = _round_last_text_ts

                                        if state == "normal":
                                            normal_buf += text_chunk
                                        else:
                                            tag_buf += text_chunk
                                            if state in ("in_edit", "in_file"):
                                                _edit_hb_bytes += len(text_chunk)
                                                if (_edit_hb_bytes - _edit_hb_last >= 2048):
                                                    _edit_hb_last = _edit_hb_bytes
                                                    yield sse({
                                                        "type": "progress",
                                                        "content": f"✍️ Writing code changes… {_edit_hb_bytes/1024:.1f} KB",
                                                    })
                                                for _lev in _live.feed(
                                                    _live_key,
                                                    "edit" if state == "in_edit" else "new_file",
                                                    tag_buf,
                                                ):
                                                    yield sse(_lev)

                                        # ── Tag parser (all tags legal every turn) ──
                                        while True:
                                            if state == "normal":
                                                _found_open = False
                                                while True:
                                                    candidates = []
                                                    for _tname in TAG_DEFS:
                                                        _ti = normal_buf.find(TAG_DEFS[_tname]["open"])
                                                        if _ti != -1:
                                                            candidates.append((_ti, _tname))
                                                    if not candidates:
                                                        tail = max(len(td["open"]) for td in TAG_DEFS.values())
                                                        safe = max(0, len(normal_buf) - tail)
                                                        if safe > 0:
                                                            yield sse({"type": "token", "content": _emit_prose(normal_buf[:safe])})
                                                            normal_buf = normal_buf[safe:]
                                                        break
                                                    first_idx, first_tag = min(candidates, key=lambda x: x[0])
                                                    if first_idx > 0:
                                                        yield sse({"type": "token", "content": _emit_prose(normal_buf[:first_idx])})
                                                    if first_tag in ("edit", "file"):
                                                        yield sse({"type": "edit_start", "content": ""})
                                                    state = f"in_{first_tag}"
                                                    tag_buf = normal_buf[first_idx + len(TAG_DEFS[first_tag]["open"]):]
                                                    normal_buf = ""
                                                    _found_open = True
                                                    _ctx_shape_checked = False
                                                    if first_tag in ("edit", "file"):
                                                        _live_key += 1
                                                        for _lev in _live.feed(
                                                            _live_key,
                                                            "edit" if first_tag == "edit" else "new_file",
                                                            tag_buf,
                                                        ):
                                                            yield sse(_lev)
                                                    _dlog("tag_opened",
                                                          session_id=session_id, user_id=user_id,
                                                          tag_type=first_tag, state=state, turn=_turn)
                                                    break
                                                if not _found_open:
                                                    break

                                            _tag_name = state[3:]
                                            if _tag_name not in TAG_DEFS:
                                                break
                                            _close_tag = TAG_DEFS[_tag_name]["close"]
                                            idx = tag_buf.find(_close_tag)
                                            if idx == -1:
                                                # ── False-positive tag-open guard ──────────
                                                # PROVEN BUG (session 71737af0): Claude can
                                                # mention its own tag syntax as prose (e.g.
                                                # "`<file_request>` for useRateCardHooks.js"
                                                # while explaining a past incident) instead of
                                                # issuing a real tool call. The literal-substring
                                                # open-tag match above can't tell the difference,
                                                # so the rest of a perfectly good explanation gets
                                                # trapped in tag_buf and is silently dropped at
                                                # end-of-stream (200+ files attached -> "ran out
                                                # of time, no code changes", zero visible text).
                                                # A genuine search/file/github/history request
                                                # starts with JSON ('[' or '{'). An AWS command
                                                # starts with "aws" or "intent". context_tag_looks_real
                                                # is that check. Anything else is prose.
                                                if (_tag_name in CLAUDE_CONTEXT_TAG_KINDS
                                                        and not _ctx_shape_checked):
                                                    _ctx_stripped = tag_buf.lstrip()
                                                    if _ctx_stripped:
                                                        _ctx_shape_checked = True
                                                        from services.aws_cli import context_tag_looks_real as _aws_tag_ok
                                                        if not _aws_tag_ok(_tag_name, _ctx_stripped):
                                                            _reverted_text = TAG_DEFS[_tag_name]["open"] + tag_buf
                                                            state = "normal"
                                                            tag_buf = ""
                                                            _dlog("ctx_tag_false_positive_reverted",
                                                                  session_id=session_id, user_id=user_id,
                                                                  tag_type=_tag_name, turn=_turn,
                                                                  reverted_len=len(_reverted_text),
                                                                  reverted_preview=_reverted_text[:200])
                                                            yield sse({"type": "token", "content": _emit_prose(_reverted_text)})
                                                break
                                            _content = tag_buf[:idx]
                                            _remainder = tag_buf[idx + len(_close_tag):]
                                            _break_stream = False

                                            if _tag_name == "edit":
                                                edit_blocks_raw.append(_content)
                                                yield sse({"type": "edit_end", "content": ""})
                                                for _lev in _live.close(_live_key, _content, kind="edit"):
                                                    yield sse(_lev)
                                            elif _tag_name == "file":
                                                new_file_blocks_raw.append(_content)
                                                yield sse({"type": "edit_end", "content": ""})
                                                for _lev in _live.close(_live_key, _content, kind="new_file"):
                                                    yield sse(_lev)
                                            elif _tag_name == "plan":
                                                _pd = _parse_plan_content(_content)
                                                if _pd is not None:
                                                    edit_plan_data = _pd
                                                _break_stream = True
                                            elif _tag_name in CLAUDE_CONTEXT_TAG_KINDS:
                                                pending_tool = _capture_request(_tag_name, _content)
                                                _break_stream = True

                                            state = "normal"
                                            normal_buf = _remainder
                                            tag_buf = ""
                                            _dlog("tag_closed",
                                                  session_id=session_id, user_id=user_id,
                                                  tag_type=_tag_name, content_len=len(_content),
                                                  break_stream=_break_stream, turn=_turn)
                                            if _break_stream:
                                                break
                                            if not _remainder:
                                                break

                                elif etype == "content_block_stop":
                                    if in_thinking and current_block_type == "thinking":
                                        yield sse({"type": "thinking_end", "content": ""})
                                        in_thinking = False

                                # ── Per-turn governors ──
                                _stall_elapsed = time.time() - _round_t0
                                if (time.time() - _last_hb_ts) >= STREAMING_HEARTBEAT_S:
                                    _last_hb_ts = time.time()
                                    _dlog("streaming_heartbeat",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          elapsed_s=round(_stall_elapsed, 1),
                                          text_len=len(full_response),
                                          thinking_deltas=_round_thinking_deltas,
                                          last_activity_age_s=round(time.time() - _round_last_activity_ts, 1),
                                          last_text_age_s=round(time.time() - _round_last_text_ts, 1),
                                          had_thinking=had_thinking, state=state, attempt=_attempt)
                                if (_pipeline_over_budget()
                                        or (time.time() - _streaming_t0) >= STREAMING_PHASE_DEADLINE_S):
                                    _dlog("streaming_deadline_abort",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          reason="pipeline_budget" if _pipeline_over_budget() else "phase_deadline",
                                          elapsed_s=round(_stall_elapsed, 1),
                                          text_len=len(full_response))
                                    _streaming_starvation_abort = True
                                    break
                                if (not full_response
                                        and not had_thinking
                                        and _stall_elapsed >= STREAMING_NO_TEXT_CEILING_S):
                                    # Ceiling only fires on a genuinely dead stream:
                                    # no text AND no thinking. A model streaming
                                    # thinking is working, not starving — it is
                                    # governed by the thinking-stall guard (no
                                    # activity for STREAMING_THINKING_STALL_S) and
                                    # the phase deadline below, never by this wall.
                                    _dlog("streaming_no_text_ceiling_abort",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          elapsed_s=round(_stall_elapsed, 1),
                                          thinking_deltas=_round_thinking_deltas,
                                          had_thinking=had_thinking)
                                    _streaming_starvation_abort = True
                                    break
                                if (not full_response
                                        and had_thinking
                                        and not _ceiling_waived_logged
                                        and _stall_elapsed >= STREAMING_NO_TEXT_CEILING_S):
                                    # Observability (once per turn): thinking is
                                    # active, so the ceiling correctly declines to
                                    # abort. This event proves the guard is working —
                                    # it should appear instead of a ceiling abort on
                                    # long-thinking turns.
                                    _ceiling_waived_logged = True
                                    _dlog("streaming_thinking_active_no_abort",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          elapsed_s=round(_stall_elapsed, 1),
                                          thinking_deltas=_round_thinking_deltas,
                                          last_activity_age_s=round(time.time() - _round_last_activity_ts, 1))
                                if (had_thinking
                                        and (time.time() - _round_last_activity_ts)
                                            > STREAMING_THINKING_STALL_S):
                                    _dlog("streaming_thinking_stall",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          stall_s=round(time.time() - _round_last_activity_ts, 1),
                                          text_len=len(full_response))
                                    _streaming_starvation_abort = True
                                    break
                                if pending_tool is not None or edit_plan_data is not None:
                                    break

                        if _natural_ws_tracker is not None:
                            _natural_ws_sources = _natural_ws_tracker.get_sources()
                            _dlog("agent_turn_web_search_sources",
                                  session_id=session_id, user_id=user_id, turn=_turn,
                                  source_count=len(_natural_ws_sources))

                        # Capture stop_reason
                        try:
                            _final = await astream.get_final_message()
                            _last_stop_reason = _final.stop_reason if _final else None
                            _matched_stop_seq = getattr(_final, "stop_sequence", None) if _final else None
                            if _last_stop_reason == "model_context_window_exceeded":
                                _cg_force_next = True
                                _dlog("context_window_exceeded_stop",
                                      session_id=session_id, user_id=user_id, turn=_turn,
                                      est_tokens=_cg_est_last)
                            try:
                                _usage = getattr(_final, "usage", None) if _final else None
                                if _usage is not None:
                                    _observed = (
                                        int(getattr(_usage, "input_tokens", 0) or 0)
                                        + int(getattr(_usage, "cache_creation_input_tokens", 0) or 0)
                                        + int(getattr(_usage, "cache_read_input_tokens", 0) or 0)
                                    )
                                    _dlog("context_guard_calibration",
                                          session_id=session_id, user_id=user_id, turn=_turn,
                                          est_tokens=_cg_est_last, observed_input=_observed)
                            except Exception:
                                pass
                        except Exception:
                            _last_stop_reason = None
                            _matched_stop_seq = None
                        if _last_stop_reason == "stop_sequence":
                            _dlog("stream_halted_at_stop_sequence",
                                  session_id=session_id, user_id=user_id, turn=_turn,
                                  matched=str(_matched_stop_seq)[:60],
                                  state_at_halt=state, tag_buf_len=len(tag_buf))
                        break  # success — exit retry loop

                    except Exception as stream_err:
                        err_str = str(stream_err)
                        from services.context_guard import is_context_overflow as _cg_overflow, guard_mode as _cg_mode
                        if (_cg_mode() != "0" and not _cg_overflow_retried and _attempt < 2
                                and _cg_overflow(stream_err)):
                            _cg_overflow_retried = True
                            _cg_rec = _cg_fit(current_messages, model=arch_model, base_len=_cg_base_len,
                                              extra_chars=_total_sys_chars, max_output=_max_output_tokens(arch_model),
                                              aggressive=True, result_marker="Continue.", stub_suffix="\nContinue.",
                                              where="edit_loop_overflow", dlog=_dlog,
                                              session_id=session_id, user_id=user_id)
                            if _cg_rec.cleared:
                                current_messages = _cg_rec.messages
                                stream_kwargs["messages"] = current_messages
                                _dlog("context_guard_overflow_recovered", session_id=session_id,
                                      user_id=user_id, turn=_turn, cleared=_cg_rec.cleared)
                                yield sse({"type": "progress", "content": "Context was too large; freed old tool output and retrying..."})
                                continue
                        is_transient = (
                            "500" in err_str or "529" in err_str
                            or "overloaded" in err_str.lower()
                            or "internal_server_error" in err_str.lower()
                        )
                        if is_transient and _attempt < 2:
                            yield sse({"type": "progress",
                                       "content": f"Service busy — retrying ({_attempt+1}/3)..."})
                            await asyncio.sleep(5 * (_attempt + 1))
                            continue
                        if (stream_kwargs.get("stop_sequences")
                                and "stop_sequence" in err_str.lower()
                                and _attempt < 2):
                            stream_kwargs.pop("stop_sequences", None)
                            _dlog("tag_stop_sequences_rejected_disabled",
                                  session_id=session_id, user_id=user_id, error=err_str[:300])
                            continue
                        _dlog("stream_error_not_retried",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              error_type=type(stream_err).__name__,
                              is_content_filter=("content filtering" in err_str.lower()
                                                  or "content_filter" in err_str.lower()),
                              error=err_str[:500])
                        raise

            else:
                # ── GPT/Grok turn (parity with the Claude branch; no client-side thinking) ──
                # NOTE (Grok): this branch fires for ANY non-Claude architect model
                # (`_natural_use_claude = _is_claude_model(arch_model)`), so it is the
                # main-chat (Ask/Plan) equivalent of the Agent Mode client fix at the
                # `_agent_use_claude` branch above. Proven live against api.x.ai
                # (2026-08-01): (1) an unguarded `_get_client(user_id)` here would send
                # every Grok turn to OpenAI's endpoint with the wrong model id and key —
                # confirmed via source read, not assumed; (2) xAI hard-400s
                # "Model grok-4.5 does not support parameter stop." the instant `stop`
                # carries a real sequence list (a bare `stop: null` is tolerated, but
                # `_agent_stop_seqs` is non-empty whenever tag-stop is enabled, which is
                # the normal case) — confirmed via a live 400 response, not the docs
                # alone. GPT's behavior below is unchanged byte-for-byte: same client,
                # same kwargs, same call.
                if _is_grok_model(arch_model):
                    _dlog("natural_pipeline_grok_client", session_id=session_id,
                          user_id=user_id, turn=_turn, model=arch_model)
                    _gpt_client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
                else:
                    _gpt_client = _get_client(user_id)
                _gpt_msgs = [{"role": "system", "content": _gpt_system_text}] + list(current_messages)
                _gpt_stop = _agent_stop_seqs[:4] if _agent_stop_seqs else None
                _gpt_call_kwargs = {
                    "messages": _gpt_msgs, "stream": True,
                    "max_tokens": _max_output_tokens(arch_model),
                    "stop": _gpt_stop,
                }
                if _native_edit_tools:
                    if _is_grok_model(arch_model):
                        _gpt_call_kwargs = strip_unsupported_params(
                            _gpt_call_kwargs, dlog=_dlog,
                            session_id=session_id, user_id=user_id)
                    else:
                        # GPT Responses path: stop sequences fight function tools.
                        _gpt_call_kwargs["stop"] = None
                    _grok_tools = _grok_build_tools(
                        mode=("agent" if is_agent_task else "edit"),
                        github_enabled=_gh_nat_enabled,
                        history_enabled=_history_enabled,
                        sheet_enabled=_sheet_enabled,
                        plans_enabled=_plans_enabled,
                        aws_enabled=_aws_connected,
                        preview_enabled=_preview_enabled,
                        websearch_enabled=_oa_search_enabled,
                        mcp_enabled=_natural_mcp,
                        repo_enabled=bool(_repo_ctx),
                        git_enabled=_git_tools,
                        local_enabled=_local_tools,
                        process_enabled=_process_tools,
                        browser_enabled=_browser_tool,
                        browser_agent_enabled=_browser_agent_tools,
                        screenshot_app_enabled=_screenshot_app_tools,
                        deploy_watch_enabled=_deploy_watch_tools,
                        resolve_enabled=_resolve_tools,
                        changes_enabled=_changes_tools,
                        diagram_enabled=not _wants_edit,
                        dlog=_dlog, session_id=session_id, user_id=user_id)
                    _gpt_call_kwargs["tools"] = _grok_tools
                    # Plan-first gate decides tool_choice: forced write_edit_plan
                    # on a compound request that tried to edit without a plan,
                    # else "auto" (unchanged). Fail-open to "auto".
                    if _grok_plan_gate is not None and _grok_plan_gate.is_forcing_plan(_turn):
                        yield sse({"type": "progress",
                                   "content": "🧭 Planning the multi-part change first..."})
                        _dlog("grok_plan_gate_tool_choice_forced",
                              session_id=session_id, user_id=user_id, turn=_turn)
                    _gpt_call_kwargs["tool_choice"] = (
                        _grok_plan_gate.tool_choice(_turn)
                        if _grok_plan_gate is not None else "auto")
                    _grok_tc_acc = _GrokToolCallAccumulator(
                        dlog=_dlog, session_id=session_id, user_id=user_id)
                    _dlog("natural_native_tools_attached",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          model=arch_model, tool_count=len(_grok_tools),
                          tool_names=[t["function"]["name"] for t in _grok_tools])
                    if _is_grok_model(arch_model):
                        _dlog("grok_request_built", session_id=session_id, user_id=user_id,
                              **_grok_request_fields(
                                  _gpt_msgs, _gpt_call_kwargs, model=arch_model,
                                  mode=("agent" if is_agent_task else "edit"), turn=_turn))

                _gpt_phase = "create"
                for _attempt in range(3):
                    try:
                        # ── Gap #2: Grok billing-cap 429 must not be pointlessly
                        #    retried by the shared api_call_with_retry path inside
                        #    _chat_create — classify and raise immediately instead.
                        #    GPT/Claude/Gemini keep calling _chat_create unchanged. ──
                        if _is_grok_model(arch_model):
                            _gpt_phase = "create"
                            _gpt_stream = _grok_chat_create_with_billing_guard(
                                _gpt_client, model=arch_model,
                                dlog=_dlog, session_id=session_id, user_id=user_id,
                                **_gpt_call_kwargs,
                            )
                        else:
                            _gpt_stream = _chat_create(
                                _gpt_client, model=arch_model,
                                session_id=session_id or "",
                                **_gpt_call_kwargs,
                            )
                        _gpt_phase = "stream"
                        async for _gpt_chunk in _grok_aiter_sync(_iter_openai_stream_chunks(
                                _gpt_stream, model=arch_model,
                                session_id=session_id, user_id=user_id)):
                            _gpt_choice = _gpt_chunk.choices[0]
                            # The last chunk often carries both finish_reason and
                            # the final reasoning or tool delta. Read the delta
                            # before leaving the loop.
                            _gpt_finish = _gpt_choice.finish_reason

                            _gpt_stall_elapsed = time.time() - _round_t0
                            if (time.time() - _last_hb_ts) >= STREAMING_HEARTBEAT_S:
                                _last_hb_ts = time.time()
                                _dlog("streaming_heartbeat_gpt",
                                      session_id=session_id, user_id=user_id, turn=_turn,
                                      elapsed_s=round(_gpt_stall_elapsed, 1),
                                      text_len=len(full_response),
                                      last_text_age_s=round(time.time() - _round_last_text_ts, 1),
                                      thinking_deltas=_round_thinking_deltas,
                                      state=state, attempt=_attempt)
                            # Grok: surface silent reasoning windows as progress
                            # (chat.completions often has no reasoning_content).
                            if (_grok_tc_acc is not None
                                    and (time.time() - _round_last_activity_ts)
                                    >= GROK_SILENCE_PROGRESS_S
                                    and (time.time() - _last_silence_progress_ts)
                                    >= GROK_SILENCE_PROGRESS_S):
                                _last_silence_progress_ts = time.time()
                                _silence_s = int(time.time() - _round_t0)
                                yield sse({"type": "progress",
                                           "content": f"Reasoning… {_silence_s}s"})
                                _dlog("grok_agent_silence_heartbeat",
                                      session_id=session_id, user_id=user_id,
                                      turn=_turn, elapsed_s=_silence_s,
                                      text_len=len(full_response),
                                      thinking_deltas=_round_thinking_deltas)
                            if (_pipeline_over_budget()
                                    or (time.time() - _streaming_t0) >= STREAMING_PHASE_DEADLINE_S):
                                _dlog("streaming_deadline_abort_gpt",
                                      session_id=session_id, user_id=user_id, turn=_turn,
                                      reason="pipeline_budget" if _pipeline_over_budget() else "phase_deadline",
                                      elapsed_s=round(_gpt_stall_elapsed, 1),
                                      text_len=len(full_response))
                                _streaming_starvation_abort = True
                                break
                            if (not full_response
                                    and _round_thinking_deltas == 0
                                    and not (_grok_tc_acc is not None and _grok_tc_acc.has_calls())
                                    and _gpt_stall_elapsed >= STREAMING_NO_TEXT_CEILING_S):
                                _dlog("streaming_no_text_ceiling_abort_gpt",
                                      session_id=session_id, user_id=user_id, turn=_turn,
                                      elapsed_s=round(_gpt_stall_elapsed, 1))
                                _streaming_starvation_abort = True
                                break
                            if (not full_response
                                    and _round_thinking_deltas > 0
                                    and not _ceiling_waived_logged
                                    and _gpt_stall_elapsed >= STREAMING_NO_TEXT_CEILING_S):
                                _ceiling_waived_logged = True
                                _dlog("streaming_thinking_active_no_abort_gpt",
                                      session_id=session_id, user_id=user_id, turn=_turn,
                                      elapsed_s=round(_gpt_stall_elapsed, 1),
                                      thinking_deltas=_round_thinking_deltas)

                            _gpt_delta = getattr(_gpt_choice, "delta", None)

                            # Best-effort Grok summarized reasoning → thinking_* SSE
                            if _grok_tc_acc is not None and _gpt_delta is not None:
                                _rc = _grok_extract_reasoning_delta(_gpt_delta)
                                if _rc:
                                    _round_last_activity_ts = time.time()
                                    _round_last_thinking_ts = _round_last_activity_ts
                                    _round_thinking_deltas += 1
                                    if not _grok_thinking_open:
                                        _grok_thinking_open = True
                                        yield sse({"type": "thinking_start", "content": ""})
                                    yield sse({"type": "thinking", "content": _rc})
                                    if len(_grok_reasoning_text) < 2000:
                                        _grok_reasoning_text = (_grok_reasoning_text + _rc)[:2000]

                            if _gpt_delta and hasattr(_gpt_delta, "content") and _gpt_delta.content:
                                text_chunk = _gpt_delta.content
                                full_response += text_chunk
                                _round_last_text_ts = time.time()
                                _round_last_activity_ts = _round_last_text_ts
                                if _grok_thinking_open:
                                    _grok_thinking_open = False
                                    yield sse({"type": "thinking_end", "content": ""})
                                if state == "normal":
                                    normal_buf += text_chunk
                                else:
                                    tag_buf += text_chunk
                                    if state in ("in_edit", "in_file"):
                                        _edit_hb_bytes += len(text_chunk)
                                        if (_edit_hb_bytes - _edit_hb_last >= 2048):
                                            _edit_hb_last = _edit_hb_bytes
                                            yield sse({"type": "progress",
                                                       "content": f"✍️ Writing code changes… {_edit_hb_bytes/1024:.1f} KB"})
                                        for _lev in _live.feed(
                                            _live_key,
                                            "edit" if state == "in_edit" else "new_file",
                                            tag_buf,
                                        ):
                                            yield sse(_lev)

                                # ── Tag parser — same tag set as the Claude branch ──
                                while True:
                                    if state == "normal":
                                        candidates = []
                                        for _tname in TAG_DEFS:
                                            _ti = normal_buf.find(TAG_DEFS[_tname]["open"])
                                            if _ti != -1:
                                                candidates.append((_ti, _tname))
                                        if not candidates:
                                            tail = max(len(td["open"]) for td in TAG_DEFS.values())
                                            safe = max(0, len(normal_buf) - tail)
                                            if safe > 0:
                                                yield sse({"type": "token", "content": _emit_prose(normal_buf[:safe])})
                                                normal_buf = normal_buf[safe:]
                                            break
                                        first_idx, first_tag = min(candidates, key=lambda x: x[0])
                                        if first_idx > 0:
                                            yield sse({"type": "token", "content": _emit_prose(normal_buf[:first_idx])})
                                        if first_tag in ("edit", "file"):
                                            yield sse({"type": "edit_start", "content": ""})
                                        state = f"in_{first_tag}"
                                        tag_buf = normal_buf[first_idx + len(TAG_DEFS[first_tag]["open"]):]
                                        normal_buf = ""
                                        _ctx_shape_checked = False
                                        if first_tag in ("edit", "file"):
                                            _live_key += 1
                                            for _lev in _live.feed(
                                                _live_key,
                                                "edit" if first_tag == "edit" else "new_file",
                                                tag_buf,
                                            ):
                                                yield sse(_lev)
                                    else:
                                        _tag_name = state[3:]
                                        if _tag_name not in TAG_DEFS:
                                            break
                                        _close_tag = TAG_DEFS[_tag_name]["close"]
                                        ci = tag_buf.find(_close_tag)
                                        if ci == -1:
                                            # ── False-positive tag-open guard (parity with the
                                            # Claude branch above — same proven bug, session
                                            # 71737af0: a model quoting its own tag syntax in
                                            # prose must not trap the rest of its real text). ──
                                            if (_tag_name in CONTEXT_TAG_KINDS
                                                    and not _ctx_shape_checked):
                                                _ctx_stripped = tag_buf.lstrip()
                                                if _ctx_stripped:
                                                    _ctx_shape_checked = True
                                                    from services.aws_cli import context_tag_looks_real as _aws_tag_ok
                                                    if not _aws_tag_ok(_tag_name, _ctx_stripped):
                                                        _reverted_text = TAG_DEFS[_tag_name]["open"] + tag_buf
                                                        state = "normal"
                                                        tag_buf = ""
                                                        _dlog("ctx_tag_false_positive_reverted_gpt",
                                                              session_id=session_id, user_id=user_id,
                                                              tag_type=_tag_name, turn=_turn,
                                                              reverted_len=len(_reverted_text),
                                                              reverted_preview=_reverted_text[:200])
                                                        yield sse({"type": "token", "content": _emit_prose(_reverted_text)})
                                            break
                                        _content = tag_buf[:ci]
                                        _remainder = tag_buf[ci + len(_close_tag):]
                                        _break_stream = False
                                        if _tag_name == "edit":
                                            edit_blocks_raw.append(_content)
                                            yield sse({"type": "edit_end", "content": ""})
                                            for _lev in _live.close(_live_key, _content, kind="edit"):
                                                yield sse(_lev)
                                        elif _tag_name == "file":
                                            new_file_blocks_raw.append(_content)
                                            yield sse({"type": "edit_end", "content": ""})
                                            for _lev in _live.close(_live_key, _content, kind="new_file"):
                                                yield sse(_lev)
                                        elif _tag_name == "plan":
                                            _pd = _parse_plan_content(_content)
                                            if _pd is not None:
                                                edit_plan_data = _pd
                                            _break_stream = True
                                        elif _tag_name in CONTEXT_TAG_KINDS:
                                            pending_tool = _capture_request(_tag_name, _content)
                                            _break_stream = True
                                        state = "normal"
                                        normal_buf = _remainder
                                        tag_buf = ""
                                        _dlog("tag_closed_gpt",
                                              session_id=session_id, user_id=user_id,
                                              tag_type=_tag_name, content_len=len(_content),
                                              break_stream=_break_stream, turn=_turn)
                                        if _break_stream:
                                            break
                                        if not _remainder:
                                            break

                            if _grok_tc_acc is not None and _gpt_delta is not None:
                                _tcd = getattr(_gpt_delta, "tool_calls", None)
                                if _tcd:
                                    _named = _grok_tc_acc.add_delta(_tcd) or []
                                    if _named:
                                        _round_last_activity_ts = time.time()
                                        if _grok_thinking_open:
                                            _grok_thinking_open = False
                                            yield sse({"type": "thinking_end", "content": ""})
                                        for _tn in _named:
                                            yield sse({
                                                "type": "progress",
                                                "content": _grok_format_tool_progress(_tn),
                                            })
                                            _dlog("grok_agent_tool_named",
                                                  session_id=session_id, user_id=user_id,
                                                  turn=_turn, tool_name=_tn)
                                    for _gidx, _gname, _gargs in _grok_tc_acc.peek():
                                        if _gname == "write_surgical_edit":
                                            _gkind = "edit"
                                        elif _gname == "write_new_file":
                                            _gkind = "new_file"
                                        else:
                                            continue
                                        for _lev in _live.feed(("grok", _gidx), _gkind, _gargs):
                                            yield sse(_lev)

                            if _gpt_finish:
                                _last_stop_reason = _gpt_finish
                                break
                            if pending_tool is not None or edit_plan_data is not None:
                                break
                        if _grok_thinking_open:
                            _grok_thinking_open = False
                            yield sse({"type": "thinking_end", "content": ""})
                        break  # success

                    except Exception as _gpt_err:
                        from services.context_guard import is_context_overflow as _cg_overflow, guard_mode as _cg_mode
                        if (_cg_mode() != "0" and not _cg_overflow_retried and _attempt < 2
                                and _cg_overflow(_gpt_err)):
                            _cg_overflow_retried = True
                            _cg_rec = _cg_fit(current_messages, model=arch_model, base_len=_cg_base_len,
                                              extra_chars=_total_sys_chars, max_output=_max_output_tokens(arch_model),
                                              aggressive=True, result_marker="Continue.", stub_suffix="\nContinue.",
                                              where="edit_loop_overflow", dlog=_dlog,
                                              session_id=session_id, user_id=user_id)
                            if _cg_rec.cleared:
                                current_messages = _cg_rec.messages
                                _gpt_msgs = [{"role": "system", "content": _gpt_system_text}] + list(current_messages)
                                _gpt_call_kwargs["messages"] = _gpt_msgs
                                _dlog("context_guard_overflow_recovered", session_id=session_id,
                                      user_id=user_id, turn=_turn, cleared=_cg_rec.cleared)
                                yield sse({"type": "progress", "content": "Context was too large; freed old tool output and retrying..."})
                                continue
                        _gpt_transient = (
                            "500" in str(_gpt_err) or "529" in str(_gpt_err)
                            or "overloaded" in str(_gpt_err).lower()
                            or "temporarily unavailable" in str(_gpt_err).lower()
                            or "did not respond" in str(_gpt_err).lower()
                            or "service unavailable" in str(_gpt_err).lower()
                        )
                        if _is_grok_model(arch_model):
                            _dlog("grok_round_api_error", session_id=session_id,
                                  user_id=user_id, model=arch_model, turn=_turn,
                                  mode=("agent" if is_agent_task else "edit"),
                                  phase=_gpt_phase, **_grok_api_error_fields(_gpt_err))
                        if _gpt_transient and _attempt < 2:
                            yield sse({"type": "progress",
                                       "content": f"Service busy — retrying ({_attempt+1}/3)..."})
                            await asyncio.sleep(5 * (_attempt + 1))
                            continue
                        if _is_grok_model(arch_model):
                            _dlog("grok_round_end", session_id=session_id, user_id=user_id,
                                  model=arch_model, mode=("agent" if is_agent_task else "edit"),
                                  turn=_turn, outcome="error",
                                  elapsed_s=round(time.time() - _round_t0, 1),
                                  text_chars=len(full_response),
                                  thinking_chars=len(_grok_reasoning_text),
                                  tool_names=[], finish_reason=_last_stop_reason,
                                  phase=_gpt_phase)
                        raise

                if _is_grok_model(arch_model):
                    if _grok_reasoning_text:
                        _dlog("grok_reasoning_preview", session_id=session_id,
                              user_id=user_id, model=arch_model, turn=_turn,
                              mode=("agent" if is_agent_task else "edit"),
                              chars=len(_grok_reasoning_text),
                              preview=_grok_reasoning_text[:400])
                    _grok_round_names = []
                    if _grok_tc_acc is not None and _grok_tc_acc.has_calls():
                        _grok_round_names = [n for _, n, _ in _grok_tc_acc.peek()]
                    _dlog("grok_round_end", session_id=session_id, user_id=user_id,
                          model=arch_model, mode=("agent" if is_agent_task else "edit"),
                          turn=_turn,
                          outcome="tool" if _grok_round_names else "answer",
                          elapsed_s=round(time.time() - _round_t0, 1),
                          text_chars=len(full_response),
                          thinking_chars=len(_grok_reasoning_text),
                          tool_names=_grok_round_names,
                          finish_reason=_last_stop_reason)

            # ── A governor tripped mid-turn — stop the loop, keep what we have ──
            if _streaming_starvation_abort:
                break

            # ── Recover a context-request tag the stop_sequence halted before closing ──
            if pending_tool is None and state.startswith("in_"):
                _uc = state[3:]
                if _uc == "plan" and edit_plan_data is None:
                    # Same stop_sequence truncation as above, but for <edit_plan>.
                    # Proven root cause (session d8f0ed39): a fully-formed plan
                    # was silently discarded here because "plan" was missing
                    # from the recovery tuple, triggering a false "you produced
                    # no output" nudge that burned an entire extra turn of
                    # thinking before the phase deadline killed the request.
                    _pd = _recover_stopped_plan_tag(
                        full_response, tag_buf, TAG_DEFS["plan"]["open"])
                    _dlog("agent_plan_tag_recover_attempt",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          tag_buf_len=len(tag_buf), parsed=_pd is not None)
                    if _pd is not None:
                        edit_plan_data = _pd
                        state = "normal"
                        tag_buf = ""
                        _dlog("agent_plan_tag_recovered",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              plan_items=len(_pd))
                else:
                    _recovered = recover_stopped_context_tag(
                        state, full_response, tag_buf, TAG_DEFS, _capture_request)
                    if _recovered is not None:
                        pending_tool = _recovered
                        state = "normal"
                        tag_buf = ""
                        _dlog("agent_request_tag_recovered",
                              session_id=session_id, user_id=user_id, turn=_turn, kind=_uc)

            # ── Native tool-calls → existing producer variables ──────
            if _native_edit_tools and _grok_tc_acc is not None and _grok_tc_acc.has_calls():
                _grok_loop_phase = "translate"
                _grok_calls = _grok_tc_acc.finalize()

                # ── Gap #3: circuit breaker for a repeated identical no-op
                #    tool call. Reuses the existing report_blocked exit path
                #    (_grok_blocked + <blocked>...</blocked>) instead of
                #    inventing a new termination mechanism. Skips dispatch
                #    entirely for this turn when tripped — that's the whole
                #    point, we refuse to execute the Nth identical no-op call. ──
                _grok_loop_reason = _grok_check_repeated_calls(
                    _grok_loop_history, _grok_calls, dlog=_dlog,
                    session_id=session_id, user_id=user_id)
                if _grok_loop_reason:
                    _grok_blocked = True
                    full_response += f"<blocked>{_grok_loop_reason}</blocked>"
                    _dlog("grok_loop_guard_tripped",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          repeat_count=len(_grok_loop_history),
                          tool_names=[c.get("name") for c in _grok_calls])
                    for _lev in _live.discard_all("Repeated tool call stopped"):
                        yield sse(_lev)
                else:
                    _grok_tr = _grok_translate_tool_calls(
                        _grok_calls, dlog=_dlog, session_id=session_id, user_id=user_id)
                    _sum_prog = _grok_summarize_translation_progress(_grok_tr)
                    if _sum_prog:
                        yield sse({"type": "progress", "content": _sum_prog})
                        _dlog("grok_agent_tool_progress",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              summary=_sum_prog[:200],
                              tool_names=[c.get("name") for c in _grok_calls])
                    # Plan-first gate: on a compound request, HOLD any writes
                    # emitted before a plan exists (rewrites their tool-results
                    # + arms a forced write_edit_plan next turn), and note plan
                    # capture. Mutates _grok_tr in place; no-op otherwise.
                    # True return ⇒ writes held this turn — pipeline must continue
                    # into the forced-plan turn (see continue_after_hold below).
                    if _grok_plan_gate is not None:
                        _grok_plan_held_writes = bool(
                            _grok_plan_gate.filter_translation(_grok_tr, _turn))
                        if _grok_plan_held_writes:
                            _stashed = list(
                                getattr(_grok_plan_gate,
                                        "last_held_edit_json_strings", []) or [])
                            if _stashed:
                                _held_grok_writes_for_resume = _stashed
                    for _gidx, _gname, _gargs in _grok_tc_acc.peek():
                        if _gname == "write_surgical_edit":
                            _gkind = "edit"
                        elif _gname == "write_new_file":
                            _gkind = "new_file"
                        else:
                            continue
                        for _lev in _live.close(("grok", _gidx), _gargs, kind=_gkind):
                            yield sse(_lev)
                    if _grok_plan_held_writes:
                        for _lev in _live.discard_all("Held until a plan exists"):
                            yield sse(_lev)
                    if _native_check_pending:
                        # Answering the completeness check, the model may re-send
                        # an edit it already made. A second identical block would
                        # fight the first at resolution time.
                        _grok_tr.edit_json_strings = [
                            _r for _r in _grok_tr.edit_json_strings
                            if _r not in edit_blocks_raw]
                        _grok_tr.new_file_json_strings = [
                            _r for _r in _grok_tr.new_file_json_strings
                            if _r not in new_file_blocks_raw]
                    if _grok_tr.edit_json_strings:
                        edit_blocks_raw.extend(_grok_tr.edit_json_strings)
                    if _grok_tr.new_file_json_strings:
                        new_file_blocks_raw.extend(_grok_tr.new_file_json_strings)
                    if _grok_tr.edit_plan is not None and edit_plan_data is None:
                        edit_plan_data = _grok_tr.edit_plan
                    if _grok_tr.context_request is not None and pending_tool is None:
                        _gk, _gb = _grok_tr.context_request
                        pending_tool = _capture_request(_gk, _gb)
                    if _grok_tr.blocked_reason:
                        _grok_blocked = True
                        full_response += f"<blocked>{_grok_tr.blocked_reason}</blocked>"
                    for _df in _grok_tr.diagram_fences or []:
                        _diagram_turn = True
                        yield sse({"type": "token", "content": _emit_prose("\n\n" + _df + "\n\n")})
                    _grok_native_turn = {
                        "calls": _grok_calls,
                        "results_by_id": _grok_tr.results_by_id,
                        "context_call_id": _grok_tr.context_call_id,
                        "assistant_text": full_response,
                    }
                    _dlog("natural_grok_tools_translated",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          edits=len(_grok_tr.edit_json_strings),
                          new_files=len(_grok_tr.new_file_json_strings),
                          has_plan=_grok_tr.edit_plan is not None,
                          has_context=_grok_tr.context_request is not None,
                          blocked=_grok_blocked, errors=len(_grok_tr.errors),
                          plan_held=_grok_plan_held_writes)

            # Observe only collected proposals after plan holds and duplicate filtering.
            from services.output_activity import output_events
            for _event in output_events(
                _tool_tracker, edits=edit_blocks_raw[_activity_before[0]:],
                files=new_file_blocks_raw[_activity_before[1]:],
                plan=edit_plan_data is not None and edit_plan_data is not _activity_before[2],
                translation=_grok_tr if _grok_native_turn is not None and _native_edit_tools else None,
            ):
                yield sse(_event)
            _new_edits = (len(edit_blocks_raw) + len(new_file_blocks_raw)) - _edits_before

            # ── Architect-phase disconnect checkpoint (session 414dfaef) ──
            # Evidence: two client disconnects (page reload mid-stream) hit
            # DURING this turn loop — one after 4 edit blocks had already
            # closed cleanly in edit_blocks_raw. agent_loop_done never fired,
            # so resolution_phase_start (and its own checkpoint, added for
            # session e4e9d098) never ran. Those 4 completed edits vanished;
            # the user saw "no code changes" despite Opus having written them.
            # The existing checkpoint only covers the LATER resolution/
            # correction phase. Mirror it here so any edit/file block that
            # finished this turn survives a disconnect on a *later* turn,
            # even though nothing has been symbol-resolved yet — chat.py's
            # existing recovery path already understands this exact shape.
            if _new_edits > 0 and not (_manual_edit and (
                    edit_plan_data or len(edit_blocks_raw) + len(new_file_blocks_raw) > 1)):
                _ckpt_resolved = _build_architect_checkpoint_resolved(
                    edit_blocks_raw, new_file_blocks_raw)
                if _ckpt_resolved:
                    try:
                        _arch_ckpt_payload = {
                            "phase": "architect",
                            "turn": _turn,
                            "resolved": _ckpt_resolved,
                        }
                        # Full-fidelity attach (session 430d9711 gap for architect):
                        # thin resolved alone becomes markdown on disconnect —
                        # enrich to changes_by_file so chat.py safety_net saves
                        # applyable NATURAL_AND_RESULT cards after Vercel reload.
                        try:
                            from services.checkpoint_recovery import (
                                enrich_thin_checkpoint_payload as _enrich_thin,
                            )
                            from services.session_file_store import (
                                resolve_session_file_id as _rsf_ckpt,
                            )

                            def _arch_thin_lookup(_fn, _sn, _maps=symbol_maps_by_name):
                                _smap, _ = _maps.get(_fn, (None, None))
                                if not _smap:
                                    return None
                                _sym, _ = _fuzzy_find_symbol(_smap, _sn, _fn)
                                return _sym

                            def _arch_file_text(_fn, _maps=symbol_maps_by_name):
                                _pair = _maps.get(_fn)
                                _sf = _pair[1] if isinstance(_pair, tuple) and len(_pair) > 1 else None
                                return _sf.get("content") if isinstance(_sf, dict) else None

                            _enrich_thin(
                                _arch_ckpt_payload,
                                _ckpt_resolved,
                                lookup_symbol=_arch_thin_lookup,
                                file_text=_arch_file_text,
                                make_diff=_make_diff,
                                resolve_file_id=lambda _fn: _rsf_ckpt(session_id, _fn),
                                session_id=session_id,
                                user_id=user_id,
                                dlog=_dlog,
                            )
                        except Exception as _enrich_err:
                            _dlog("architect_checkpoint_enrich_error",
                                  session_id=session_id, user_id=user_id,
                                  turn=_turn, error=str(_enrich_err)[:200])
                        _dlog("architect_checkpoint_emitted",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              edit_blocks=len(edit_blocks_raw),
                              new_file_blocks=len(new_file_blocks_raw),
                              parsed_count=len(_ckpt_resolved),
                              recoverable=bool(_arch_ckpt_payload.get("changes_by_file")),
                              payload_bytes=len(json.dumps(_arch_ckpt_payload)))
                        yield sse({"type": "checkpoint",
                                   "content": json.dumps(_arch_ckpt_payload)})
                    except Exception as _arch_ckpt_err:
                        _dlog("architect_checkpoint_error",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              error=str(_arch_ckpt_err)[:200])

            # ── Dispatch: run the requested tool, feed results back, continue ──
            if pending_tool is not None:
                _held = _flush_prose()
                if _held:
                    yield sse({"type": "token", "content": _held})
                _consecutive_empty_turns = 0
                _assistant_echo = full_response or "(working…)"
                _kind, _data = pending_tool
                from services.tool_footer import tool_footer as _tool_footer
                _grok_loop_phase = "dispatch"
                import time as _dispatch_time
                _dispatch_t0 = _dispatch_time.monotonic()
                _dispatch_ok = False
                _dispatch_result_chars = 0
                _dispatch_result_preview = ""
                _arg_payload = _data if isinstance(_data, (dict, list)) else str(_data or "")
                _arg_keys = sorted(_arg_payload.keys()) if isinstance(_arg_payload, dict) else []
                _arg_chars = len(
                    json.dumps(_arg_payload, default=str)
                    if isinstance(_arg_payload, (dict, list))
                    else str(_arg_payload)
                )
                _dlog("agent_tool_dispatch_start", session_id=session_id, user_id=user_id,
                      turn=_turn, kind=_kind, arg_preview=str(_data)[:180],
                      arg_keys=_arg_keys[:20], arg_chars=_arg_chars,
                      mode=("agent" if is_agent_task else "edit"))
                def _dispatch_end(ok, text, **details):
                    _dlog(
                        "agent_tool_dispatch_end",
                        session_id=session_id, user_id=user_id, turn=_turn, kind=_kind,
                        duration_ms=int((_dispatch_time.monotonic() - _dispatch_t0) * 1000),
                        ok=bool(ok), result_chars=len(text or ""),
                        result_preview=(text or "")[:300],
                        **details,
                    )

                if not _grok_blocked:
                    _tool_tracker.introduce(full_response, tagged=not _native_edit_tools, in_reply=True)
                _ev = _tool_tracker.start(_kind, _data, turn=_turn)
                if _ev:
                    yield sse(_ev)
                    _tool_note_idx = len(current_messages)

                if _kind == "repo":
                    from services.repo_tools import execute_repo_tool as _exec_repo
                    _repo_note = await asyncio.to_thread(_exec_repo,
                        session_id, user_id,
                        _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]},
                        session_files=session_files,
                        content_lookup=file_content_lookup_stream,
                    )
                    from services.symbol_maps import ensure_symbol_maps as _ensure_maps
                    _maps_added = _ensure_maps(session_files, symbol_maps_by_name, parser.parse)
                    _dlog("agent_repo_executed", session_id=session_id, user_id=user_id,
                          turn=_turn, note_len=len(_repo_note or ""),
                          symbol_maps_added=_maps_added)
                    from services.tool_footer import tool_footer as _tool_footer
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "repo", _repo_note or "No repository result.",
                        )},
                    ]
                    continue

                if _kind == "websearch":
                    from services.openai_web_search import (
                        INVALID_NOTE as _ws_invalid,
                        feedback_text as _ws_feedback,
                        merge_sources as _ws_merge,
                        perform_search as _ws_perform,
                        search_model as _ws_search_model,
                        sse_events as _ws_events,
                        web_result_log_fields as _ws_log_fields,
                    )
                    _ws_req = _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]}
                    _ws_query = _ws_req.get("query") if isinstance(_ws_req.get("query"), str) else ""
                    if "_invalid" in _ws_req or not _ws_query:
                        _dlog("agent_web_search_parse_failed",
                              session_id=session_id, user_id=user_id, turn=_turn)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer("web", _ws_invalid)},
                        ]
                        continue
                    _ws_status, _ws_note = ("disabled", "Web search is not available.")
                    if _oa_budget is not None:
                        _ws_status, _ws_note = _oa_budget.check(_ws_query)
                    if _ws_status != "ok":
                        _dlog("agent_web_search_skipped",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              status=_ws_status, query=_ws_query[:200])
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "web", _ws_note or "Web search was not run.",
                            )},
                        ]
                        continue
                    _dlog("agent_web_search_requested",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          query=_ws_query[:200])
                    _dlog("web_search_emitted", session_id=session_id,
                          user_id=user_id, turn=_turn,
                          provider=("grok" if _is_grok_model(arch_model) else "gpt"),
                          mode="edit")
                    for _ws_ev in _ws_events(_ws_query, {"sources": [], "error": None})[:2]:
                        yield sse(_ws_ev)
                    try:
                        _ws_client = _get_client(user_id)
                        _ws_result = await asyncio.to_thread(
                            _ws_perform, _ws_client, _ws_query, _oa_budget)
                    except Exception as _ws_err:
                        _ws_result = {
                            "text": "", "queries": [], "sources": [],
                            "error": str(_ws_err)[:200],
                        }
                        if _oa_budget is not None:
                            _oa_budget.record(False, _ws_query)
                        _dlog("agent_web_search_error",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              error=str(_ws_err)[:200])
                    for _ws_ev in _ws_events(_ws_query, _ws_result)[2:]:
                        yield sse(_ws_ev)
                    try:
                        _natural_ws_sources = _ws_merge(
                            _natural_ws_sources, _ws_result.get("sources") or [])
                    except Exception:
                        pass
                    _dlog("agent_web_search_done",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          query=_ws_query[:200],
                          source_count=len(_ws_result.get("sources") or []),
                          error=(_ws_result.get("error") or "")[:200],
                          **_ws_log_fields(_ws_result, _ws_search_model()))
                    from services.tool_footer import tool_footer as _tool_footer
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "web", _ws_feedback(_ws_query, _ws_result),
                        )},
                    ]
                    continue

                if _kind == "mcp":
                    from services.mcp_client import resolve_mcp_call as _resolve_mcp
                    _mcp_raw = _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]}
                    if _mcp_raw.get("_invalid"):
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "mcp",
                                "That MCP request was not valid. "
                                'Send {"server": "server-id", "tool": "tool-name", "arguments": {}}.',
                            )},
                        ]
                        continue
                    _mcp_done = {"note": "", "counted": False}
                    _mcp_wait0 = _approval_wait_s(client_inbox)
                    async for _mcp_ev in _resolve_mcp(
                        _mcp_raw, user_id=user_id, client_inbox=client_inbox,
                        calls_so_far=_mcp_calls, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _mcp_ev.get("type") == "mcp_done":
                            _mcp_done = _mcp_ev
                        else:
                            _o = _tool_tracker.observe(_mcp_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_mcp_ev)
                    _streaming_t0 += _approval_wait_s(client_inbox) - _mcp_wait0
                    if _mcp_done.get("counted"):
                        _mcp_calls += 1
                    from services.tool_footer import tool_footer as _tool_footer
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "mcp", _mcp_done.get("note") or "No MCP result.",
                        )},
                    ]
                    continue

                if _kind == "search":
                    raw_terms = _data.get("terms", []) if isinstance(_data, dict) else []
                    reason = _data.get("reason", "") if isinstance(_data, dict) else ""
                    _dlog("agent_search_requested",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          terms=raw_terms, reason=reason)
                    new_terms = [t for t in raw_terms
                                 if t.lower() not in {s.lower() for s in searched_terms}]
                    if not new_terms:
                        _dlog("agent_search_all_seen",
                              session_id=session_id, user_id=user_id, terms=raw_terms)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "search",
                                "You've already searched for those terms — the results are "
                                "earlier in this conversation. Use them, search for something "
                                "different, request full files with <file_request>, or write "
                                "your edits now.",
                            )},
                        ]
                        continue
                    yield sse({"type": "progress",
                               "content": f"🔍 Searching codebase: {', '.join(new_terms[:3])}{'...' if len(new_terms)>3 else ''}"})
                    search_results = _resolve_search_multifile(
                        new_terms, symbol_maps_by_name, file_content_lookup_stream)
                    searched_terms.extend(new_terms)
                    accumulated_search_results += search_results
                    _dlog("agent_search_results",
                          session_id=session_id, user_id=user_id,
                          terms=new_terms, results_chars=len(search_results))
                    _filereq_hint = ""
                    if not requested_files:
                        _filereq_hint = (
                            "\n\nThese are grep snippets (limited context). To see full file "
                            "contents for editing, emit a <file_request> with the filenames you need.")
                    from services.tool_footer import tool_footer as _tool_footer
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "search",
                            "Here are the search results"
                            + (f" ({reason})" if reason else "") + ":\n"
                            + search_results + _filereq_hint,
                        )},
                    ]
                    continue

                if _kind == "file":
                    fnames_req = _data if isinstance(_data, list) else []
                    # ── Hard circuit breaker (defense-in-depth) ──
                    # Independent of every guard below: trips purely on raw
                    # request count for a filename, so it still stops an
                    # infinite re-ask loop even if `resolve_file_request_batch`
                    # or `requested_files` bookkeeping is ever bypassed by a
                    # future change. See `check_filereq_hard_limit` docstring.
                    _cb_tripped = check_filereq_hard_limit(
                        fnames_req, file_req_hard_counts,
                        max_hard_retries=MAX_HARD_FILE_REQ_RETRIES)
                    if _cb_tripped:
                        _dlog("agent_filereq_hard_circuit_breaker_tripped",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              filenames=_cb_tripped,
                              counts={fn: file_req_hard_counts[fn] for fn in _cb_tripped},
                              max_hard_retries=MAX_HARD_FILE_REQ_RETRIES)
                        requested_files.update(_cb_tripped)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "file",
                                (f"You've requested {', '.join(_cb_tripped)} more than "
                                 f"{MAX_HARD_FILE_REQ_RETRIES} times this session. Stop "
                                 "re-asking for it — write your edits with the context you "
                                 "already have, or explain what's blocking you with "
                                 "<blocked>…</blocked>."),
                            )},
                        ]
                        continue
                    # A file is genuinely "fully loaded" only if it is tier-1
                    # AND was not rendered as an excerpt (large grep window or
                    # truncated preview).  Excerpt-only files must fall through
                    # to the handler below so the full file is served once —
                    # otherwise the model is told to "use what it has" when it
                    # only ever saw grep snippets, and can never write an edit.
                    _excerpt_req = [fn for fn in fnames_req if fn in _tier1_excerpt_only]
                    if _excerpt_req:
                        _dlog("agent_filereq_largefile_passthrough",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              requested=fnames_req, excerpt_only=_excerpt_req)
                    _tier1_full = [
                        fn for fn in fnames_req
                        if fn in _tier1_names and fn not in _tier1_excerpt_only
                    ]
                    if (not _excerpt_req) and _tier1_full and all(
                            fn in _tier1_names and fn not in _tier1_excerpt_only
                            for fn in fnames_req):
                        _tier1_overlap = _tier1_full
                        _all_data = all(
                            symbol_maps_by_name.get(fn, (None, {}))[1].get("file_type")
                                in ("csv", "excel", "pdf", "text")
                            for fn in _tier1_overlap)
                        _redirect = (
                            "Those data files are already fully loaded in your context as "
                            "markdown tables above. Use them and write your edits."
                        ) if _all_data else (
                            "Those files are already fully loaded in your context above. "
                            "Use them and write your edits.")
                        _dlog("agent_filereq_tier1_guard",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              requested=fnames_req, tier1_overlap=_tier1_overlap)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer("file", _redirect)},
                        ]
                        continue
                    # A same-name re-request is honored ONLY when the earlier copy
                    # came from a user upload (so it may be the WRONG file) and the
                    # per-file correction budget is not yet spent. This lets the
                    # model self-correct when the user uploads the wrong file, while
                    # the total-file and turn backstops still bound the whole run.
                    # See `resolve_file_request_batch` for the filtering contract:
                    # it relies on `requested_files` recording EVERY outcome
                    # (found or not-found) so a file that can never be resolved
                    # doesn't pay a fresh search + HITL-pause cost on every turn
                    # (proven bug, session e3f0e267 / useRateCardHooks.js).
                    MAX_SAME_FILE_RETRIES = 1
                    new_fnames, _rerequestable, _hit_total_limit = (
                        resolve_file_request_batch(
                            fnames_req, requested_files, user_supplied_files,
                            same_name_retries,
                            max_same_file_retries=MAX_SAME_FILE_RETRIES,
                            max_file_req_total=MAX_FILE_REQ_TOTAL,
                        )
                    )
                    _dlog("agent_filereq_batch_resolved",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          requested=fnames_req, new_fnames=new_fnames,
                          rerequestable=sorted(_rerequestable),
                          hit_total_limit=_hit_total_limit,
                          requested_files_count=len(requested_files))
                    if not new_fnames or _hit_total_limit:
                        _dlog("agent_filereq_batch_blocked",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              requested=fnames_req, hit_total_limit=_hit_total_limit,
                              requested_files_count=len(requested_files))
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "file",
                                ("You've reached the file-request limit. Write your edits with "
                                 "the context you have, or explain what's blocking you with "
                                 "<blocked>…</blocked>."
                                 if _hit_total_limit
                                 else "Those files are already in your context above. Use them "
                                 "and write your edits."),
                            )},
                        ]
                        continue
                    yield sse({"type": "progress",
                               "content": f"Loading: {', '.join(new_fnames[:3])}{'...' if len(new_fnames)>3 else ''}"})
                    file_result_parts = []
                    # ── Repo-first resolution + fair-share HITL (session 05190c82) ──
                    def _prepass_resolve_from_repo(fn, _turn):
                        """Resolve one requested file from the known repo (GitHub)
                        BEFORE any human pause. Populates file_content_lookup_stream /
                        symbol_maps_by_name on success; side-effect only. Doing all repo
                        lookups up front means the HITL fair-share budget is split only
                        across files that genuinely need a human — a repo-resolvable file
                        (e.g. package.json) no longer dilutes the wait budget."""
                        content = ""
                        if _repo_ctx:
                            # An open folder is the first place to look: load the
                            # file from disk instead of asking the user for it.
                            try:
                                from services.repo_tools import load_requested_file as _load_local
                                from services.symbol_maps import ensure_symbol_maps as _ensure_maps
                                _local_name = _load_local(
                                    session_id, user_id, fn,
                                    session_files=session_files,
                                    content_lookup=file_content_lookup_stream)
                                if _local_name:
                                    _ensure_maps(session_files, symbol_maps_by_name, parser.parse)
                                    _dlog("agent_filereq_open_folder_loaded",
                                          session_id=session_id, user_id=user_id,
                                          turn=_turn, requested=fn, loaded=_local_name)
                                    return
                            except Exception as _lf_err:
                                _dlog("agent_filereq_open_folder_error",
                                      session_id=session_id, user_id=user_id,
                                      turn=_turn, filename=fn, error=str(_lf_err)[:200])
                        if _gh_nat_enabled and _gh_known_repos:
                            _gh_fb_owner_repo = _gh_known_repos[0]
                            _gh_fb_owner, _gh_fb_repo = (
                                _gh_fb_owner_repo.split("/", 1)
                                if "/" in _gh_fb_owner_repo
                                else (_gh_fb_owner_repo, ""))
                            if _gh_fb_repo:
                                # ── Fast tree resolution first (session 05190c82) ──
                                # A single cached recursive-tree lookup (done in
                                # the batch pre-pass below) tells us the exact
                                # repo path — or that the file is definitively
                                # absent — so we skip ~41s of speculative path
                                # reads + code-search per file.
                                _tr = (_tree_res_map or {}).get(fn)
                                if _tr and _tr.get("status") == "resolved" and _tr.get("path"):
                                    try:
                                        from services.github_natural_tag import (
                                            fetch_and_register_github_file as _tr_fetch,
                                        )
                                        _tr_parsed = {
                                            "tool": "read_file",
                                            "args": {
                                                "owner": _gh_fb_owner,
                                                "repo": _gh_fb_repo,
                                                "path": _tr["path"],
                                            },
                                            "reason": f"Auto-fetch (tree-resolved): {fn}",
                                        }
                                        _tr_entry = _tr_fetch(
                                            _tr_parsed, user_id, session_id, dlog=_dlog)
                                        if _tr_entry and _tr_entry.get("content"):
                                            content = _tr_entry["content"]
                                            file_content_lookup_stream[fn] = content
                                            try:
                                                _tr_smap = parser.parse(content, fn)
                                                symbol_maps_by_name[fn] = (_tr_smap, _tr_entry)
                                            except Exception:
                                                pass
                                            _dlog("agent_filereq_tree_resolved_ok",
                                                  session_id=session_id, user_id=user_id,
                                                  turn=_turn, filename=fn,
                                                  github_path=_tr["path"],
                                                  content_len=len(content))
                                            return
                                    except Exception as _tr_err:
                                        _dlog("agent_filereq_tree_resolved_err",
                                              session_id=session_id, user_id=user_id,
                                              turn=_turn, filename=fn,
                                              github_path=_tr.get("path"),
                                              error=str(_tr_err)[:200])
                                        # fall through to legacy resolution below
                                if _tr and _tr.get("status") == "absent":
                                    # Complete tree proves the file is not in the
                                    # repo: skip all path-guessing + code search
                                    # and go straight to the human pause. This is
                                    # the fix for minutes of fruitless search on
                                    # local-only files (session 05190c82).
                                    _dlog("agent_filereq_tree_absent_skip_search",
                                          session_id=session_id, user_id=user_id,
                                          turn=_turn, filename=fn,
                                          tree_sha=(_tree_res_meta or {}).get("tree_sha"))
                                    return
                                # ambiguous / unknown / truncated / no-result →
                                # fall through to the legacy resolver below (P0:
                                # never treat a truncated tree as proof of absence)
                                # Try common paths for the file
                                _gh_fb_candidates = [
                                    fn,
                                    f"backend/{fn}",
                                    f"backend/services/{fn}",
                                    f"backend/routers/{fn}",
                                    f"frontend/src/{fn}",
                                    f"frontend/src/api/{fn}",
                                    f"frontend/src/components/{fn}",
                                    f"frontend/src/utils/{fn}",
                                ]
                                from services.github_natural_tag import (
                                    fetch_and_register_github_file,
                                )
                                for _gh_fb_path in _gh_fb_candidates:
                                    try:
                                        _gh_fb_parsed = {
                                            "tool": "read_file",
                                            "args": {
                                                "owner": _gh_fb_owner,
                                                "repo": _gh_fb_repo,
                                                "path": _gh_fb_path,
                                            },
                                            "reason": f"Auto-fetch missing file: {fn}",
                                        }
                                        _gh_fb_entry = fetch_and_register_github_file(
                                            _gh_fb_parsed, user_id,
                                            session_id, dlog=_dlog)
                                        if _gh_fb_entry and _gh_fb_entry.get("content"):
                                            content = _gh_fb_entry["content"]
                                            file_content_lookup_stream[fn] = content
                                            try:
                                                _gh_fb_smap = parser.parse(content, fn)
                                                symbol_maps_by_name[fn] = (
                                                    _gh_fb_smap, _gh_fb_entry)
                                            except Exception:
                                                pass
                                            _dlog("agent_filereq_github_fallback_ok",
                                                  session_id=session_id,
                                                  user_id=user_id, turn=_turn,
                                                  filename=fn,
                                                  github_path=_gh_fb_path,
                                                  content_len=len(content))
                                            break
                                    except Exception as _gh_fb_err:
                                        _dlog("agent_filereq_github_fallback_err",
                                              session_id=session_id,
                                              user_id=user_id, turn=_turn,
                                              filename=fn,
                                              github_path=_gh_fb_path,
                                              error=str(_gh_fb_err)[:200])
                                        continue

                                # ── Step 1b: Dynamic search — if hardcoded
                                #    prefixes all missed, use search_code to
                                #    find the file by name anywhere in repo,
                                #    then read_file the discovered path. ──
                                if not content:
                                    try:
                                        from services.github_context_tools import (
                                            execute_github_context_tool,
                                        )
                                        # ── Try an ordered list of query
                                        #    variants + acceptable-basename
                                        #    matchers (see
                                        #    build_filereq_search_variants
                                        #    docstring for the proof).
                                        #    Stop at the first variant
                                        #    that yields a real match, so
                                        #    a wrong subdir guess or a
                                        #    .ts/.tsx (or .js/.jsx)
                                        #    mismatch doesn't sink the
                                        #    whole lookup. ──
                                        _fr_stem = fn.split("/")[-1].rpartition(".")[0]
                                        _fr_variants = build_filereq_search_variants(fn)

                                        _gh_search_paths = []
                                        _fr_matched_variant = None
                                        for _fr_query_base, _fr_ok_bases, _fr_allow_barrel in _fr_variants:
                                            _gh_search_q = f"filename:{_fr_query_base}"
                                            _dlog("agent_filereq_search_code_start",
                                                  session_id=session_id,
                                                  user_id=user_id, turn=_turn,
                                                  filename=fn, query=_gh_search_q)
                                            _gh_search_res = execute_github_context_tool(
                                                "search_code",
                                                {"owner": _gh_fb_owner,
                                                 "repo": _gh_fb_repo,
                                                 "query": _gh_search_q},
                                                user_id, dlog=_dlog, session_id=session_id,
                                            )
                                            # Parse paths from search results.
                                            # Each hit line is just the path, e.g.
                                            #   "frontend/src/api/client.ts"
                                            _variant_paths = []
                                            for _sr_line in (_gh_search_res or "").splitlines():
                                                _sr_line = _sr_line.strip()
                                                if (not _sr_line
                                                        or _sr_line.startswith("Code search")
                                                        or _sr_line.startswith("(no match")
                                                        or _sr_line.startswith("[")):
                                                    continue
                                                if filereq_path_matches(
                                                        _sr_line, _fr_ok_bases,
                                                        _fr_allow_barrel, _fr_stem):
                                                    _variant_paths.append(_sr_line)
                                            _dlog("agent_filereq_search_code_results",
                                                  session_id=session_id,
                                                  user_id=user_id, turn=_turn,
                                                  filename=fn,
                                                  query=_gh_search_q,
                                                  paths=_variant_paths[:5])
                                            if _variant_paths:
                                                _gh_search_paths = _variant_paths
                                                _fr_matched_variant = _gh_search_q
                                                break
                                        if _gh_search_paths:
                                            _dlog("agent_filereq_search_code_variant_matched",
                                                  session_id=session_id,
                                                  user_id=user_id, turn=_turn,
                                                  filename=fn,
                                                  matched_query=_fr_matched_variant,
                                                  paths=_gh_search_paths[:5])
                                        for _sr_path in _gh_search_paths[:3]:
                                            try:
                                                _sr_parsed = {
                                                    "tool": "read_file",
                                                    "args": {
                                                        "owner": _gh_fb_owner,
                                                        "repo": _gh_fb_repo,
                                                        "path": _sr_path,
                                                    },
                                                    "reason": f"Auto-fetch via search: {fn}",
                                                }
                                                _sr_entry = fetch_and_register_github_file(
                                                    _sr_parsed, user_id,
                                                    session_id, dlog=_dlog)
                                                if _sr_entry and _sr_entry.get("content"):
                                                    content = _sr_entry["content"]
                                                    file_content_lookup_stream[fn] = content
                                                    try:
                                                        _sr_smap = parser.parse(content, fn)
                                                        symbol_maps_by_name[fn] = (
                                                            _sr_smap, _sr_entry)
                                                    except Exception:
                                                        pass
                                                    _dlog("agent_filereq_search_fallback_ok",
                                                          session_id=session_id,
                                                          user_id=user_id, turn=_turn,
                                                          filename=fn,
                                                          github_path=_sr_path,
                                                          content_len=len(content))
                                                    break
                                            except Exception as _sr_err:
                                                _dlog("agent_filereq_search_fallback_err",
                                                      session_id=session_id,
                                                      user_id=user_id, turn=_turn,
                                                      filename=fn,
                                                      github_path=_sr_path,
                                                      error=str(_sr_err)[:200])
                                                continue
                                    except Exception as _gh_search_err:
                                        _dlog("agent_filereq_search_code_failed",
                                              session_id=session_id,
                                              user_id=user_id, turn=_turn,
                                              filename=fn,
                                              error=str(_gh_search_err)[:200])
                        return
                    # ── Batch tree pre-resolution (session 05190c82) ──
                    # ONE cached recursive-tree lookup resolves/rejects every
                    # requested file at once. Absent files (complete tree) skip
                    # all searching and go straight to HITL; truncated /
                    # ambiguous / unknown fall back to the legacy resolver so a
                    # truncated tree is never mistaken for proof of absence.
                    _tree_res_map: dict = {}
                    _tree_res_meta: dict = {}
                    if _gh_nat_enabled and _gh_known_repos:
                        _tr_names = [
                            n for n in new_fnames
                            if n not in _rerequestable
                            and not file_content_lookup_stream.get(n)]
                        if _tr_names:
                            _tr_owner_repo = _gh_known_repos[0]
                            _tr_owner, _tr_repo = (
                                _tr_owner_repo.split("/", 1)
                                if "/" in _tr_owner_repo
                                else (_tr_owner_repo, ""))
                            if _tr_repo:
                                try:
                                    from services.github_context_tools import (
                                        resolve_paths_via_tree,
                                    )
                                    # Bound the tree fetch to a slice of the phase
                                    # so the lookup itself can never blow the
                                    # deadline (P1).
                                    _tr_deadline = max(5.0, min(
                                        30.0,
                                        STREAMING_PHASE_DEADLINE_S
                                        - (time.time() - _streaming_t0)
                                        - FILEREQ_EDIT_RESERVE_S))
                                    _tr_result = resolve_paths_via_tree(
                                        _tr_owner, _tr_repo, user_id, _tr_names,
                                        dlog=_dlog, session_id=session_id,
                                        deadline_s=_tr_deadline)
                                    _tree_res_map = _tr_result.get("resolutions", {}) or {}
                                    _tree_res_meta = {
                                        "tree_sha": _tr_result.get("tree_sha"),
                                        "truncated": _tr_result.get("truncated"),
                                        "entry_count": _tr_result.get("entry_count"),
                                        "error": _tr_result.get("error")}
                                    _dlog("agent_filereq_tree_prepass",
                                          session_id=session_id, user_id=user_id,
                                          turn=_turn, names=_tr_names[:10],
                                          truncated=_tr_result.get("truncated"),
                                          tree_sha=_tr_result.get("tree_sha"),
                                          entry_count=_tr_result.get("entry_count"),
                                          deadline_s=round(_tr_deadline, 1),
                                          error=_tr_result.get("error"))
                                except Exception as _tr_err:
                                    _dlog("agent_filereq_tree_prepass_error",
                                          session_id=session_id, user_id=user_id,
                                          turn=_turn, error=str(_tr_err)[:200])
                    # PRE-PASS: fetch every repo-available file first.
                    for _pp_fn in new_fnames:
                        if _pp_fn in _rerequestable:
                            continue  # same-name re-request must come from the user
                        if file_content_lookup_stream.get(_pp_fn):
                            continue  # already in session
                        try:
                            _prepass_resolve_from_repo(_pp_fn, _turn)
                        except Exception as _pp_err:
                            _dlog("agent_filereq_prepass_error",
                                  session_id=session_id, user_id=user_id,
                                  turn=_turn, filename=_pp_fn,
                                  error=str(_pp_err)[:200])
                    for _fi, fn in enumerate(new_fnames):
                        _is_reretry = fn in _rerequestable
                        _fn_found, content, _fr_cands = resolve_chat_file(
                            fn, file_content_lookup_stream)
                        if _is_reretry:
                            # Force a fresh HITL pause: drop the wrong copy and skip
                            # GitHub (the file came from the user, not a repo). Spend
                            # one correction from this file's budget.
                            same_name_retries[fn] = same_name_retries.get(fn, 0) + 1
                            content = ""
                            _dlog("agent_filereq_same_name_reretry",
                                  session_id=session_id, user_id=user_id, turn=_turn,
                                  filename=fn, attempt=same_name_retries[fn])
                        elif content:
                            fn = _fn_found
                        if not content:
                            # ── Step 2: Human-in-the-loop — pause and ask the
                            #    user to supply the file. Degrades to a "tell
                            #    the user and stop" instruction when there is no
                            #    back-channel (plain HTTP/SSE / offline). ──
                            _fr_outcome: dict = {}
                            # ── Phase-budget fair-share (session 05190c82) ──
                            # Split the phase time still remaining (net of the
                            # edit reserve) evenly across the files from here on
                            # that still need a human, so one never-provided file
                            # can't burn the whole budget and starve both the
                            # responsive uploads AND the edit turn.
                            _fr_pending = sum(
                                1 for _pf in new_fnames[_fi:]
                                if (_pf in _rerequestable)
                                or not file_content_lookup_stream.get(_pf))
                            _fr_phase_left = (
                                STREAMING_PHASE_DEADLINE_S
                                - (time.time() - _streaming_t0)
                                - FILEREQ_EDIT_RESERVE_S)
                            _fr_share = _fr_phase_left / max(1, _fr_pending)
                            # Structured budget + tree provenance so a future
                            # deadline overshoot is fully diagnosable from logs.
                            _fr_cap_reason = (
                                "exhausted" if _fr_share <= 0
                                else ("capped" if _fr_share < FILE_WAIT_TIMEOUT_S
                                      else "full"))
                            _dlog("agent_filereq_pause_budget",
                                  session_id=session_id, user_id=user_id,
                                  turn=_turn, filename=fn,
                                  phase_deadline_s=STREAMING_PHASE_DEADLINE_S,
                                  elapsed_s=round(time.time() - _streaming_t0, 1),
                                  phase_left_s=round(_fr_phase_left, 1),
                                  pending=_fr_pending,
                                  share_s=round(_fr_share, 1),
                                  granted_wait_s=round(
                                      max(0.0, min(float(FILE_WAIT_TIMEOUT_S),
                                                   _fr_share)), 1),
                                  reserve_s=FILEREQ_EDIT_RESERVE_S,
                                  cap_reason=_fr_cap_reason,
                                  tree_sha=(_tree_res_meta or {}).get("tree_sha"),
                                  tree_truncated=(_tree_res_meta or {}).get("truncated"))
                            async for _fr_ev in _await_user_file(
                                    fn, _fr_outcome, is_retry=_is_reretry,
                                    max_wait=_fr_share):
                                yield _fr_ev
                            if _fr_outcome.get("content"):
                                content = _fr_outcome["content"]
                                file_content_lookup_stream[fn] = content
                                user_supplied_files.add(fn)
                                # ── Persist as a REAL session_files row ──
                                # A user-pasted file MUST become a real row.
                                # Without an `id` here the smart result carries
                                # file_id="" and the apply path is dead: the
                                # frontend requests /chat/{sid}/files/ which
                                # 307-redirects to the list route, so a
                                # QA-clean edit can never be applied and the
                                # user sees no error. Proven in session
                                # d021ff07 (GET /files/ 307, never a PUT).
                                _fr_entry = None
                                try:
                                    from services.session_file_store import (
                                        register_session_file,
                                    )
                                    _fr_entry = register_session_file(
                                        session_id, fn, content,
                                        origin="uploaded", dlog=_dlog)
                                except Exception as _fr_reg_err:
                                    _dlog("agent_filereq_register_failed",
                                          session_id=session_id,
                                          user_id=user_id, filename=fn,
                                          error=str(_fr_reg_err)[:200])
                                if not _fr_entry:
                                    # Degraded fallback: the model can still
                                    # read the content this turn, and
                                    # changes_by_file recovers the id by name.
                                    _fr_entry = {"filename": fn,
                                                 "content": content}
                                    _dlog("agent_filereq_register_degraded",
                                          session_id=session_id,
                                          user_id=user_id, filename=fn)
                                try:
                                    _fr_smap = parser.parse(content, fn)
                                except Exception:
                                    _fr_smap = None
                                symbol_maps_by_name[fn] = (_fr_smap, _fr_entry)
                            else:
                                _fr_msg = _fr_outcome.get("message") or file_not_found_message(
                                    fn, _fr_cands, bool(_repo_ctx))
                                file_result_parts.append(_fr_msg)
                                # ── Proven bug (session e3f0e267) ──────────────
                                # `requested_files.add(fn)` used to live ONLY
                                # after this whole if/else block, so a file that
                                # was never found (GitHub search exhausted +
                                # HITL pause timed out/skipped) was silently
                                # never recorded as "already requested". The
                                # model, told "proceed without it", instead
                                # asked for the SAME missing file again in a
                                # later turn — `new_fnames` didn't filter it out
                                # (fn not in requested_files), so it paid the
                                # full GitHub-search + 240s HITL pause cost a
                                # SECOND time. Two full 240s pauses for one
                                # never-found file (useRateCardHooks.js, turns
                                # 3 and 5) burned ~480s and blew the 480s
                                # streaming-phase deadline before any edit was
                                # ever attempted -> agent_loop_deadline_abort ->
                                # the unhelpful "ran out of time before
                                # finishing my search" notice with ZERO edits.
                                # Recording the failure here means a repeat
                                # request for the same still-missing file is
                                # caught by the `new_fnames`/`_hit_total_limit`
                                # guards below instead of re-entering search+
                                # HITL — one pause per genuinely-missing file,
                                # ever, per turn loop.
                                requested_files.add(fn)
                                _dlog("agent_filereq_marked_not_found",
                                      session_id=session_id, user_id=user_id,
                                      turn=_turn, filename=fn,
                                      message=_fr_msg[:200])
                                continue
                        requested_files.add(fn)
                        file_lines = content.splitlines()
                        smap_fr, _ = symbol_maps_by_name.get(fn, (None, None))
                        if smap_fr and smap_fr.symbols:
                            sym_lines = []
                            for s in smap_fr.symbols:
                                size = s.end_line - s.start_line + 1
                                flag = " ⚠️LARGE" if size > 300 else ""
                                sym_lines.append(
                                    f"  [{s.symbol_type.value}] {s.full_path:<45} "
                                    f"L{s.start_line}–{s.end_line}  ({size}L){flag}")
                            header = (
                                f"FILE: {fn} ({len(file_lines)} lines)\n"
                                f"SYMBOL INDEX (use these EXACT names in surgical_edit):\n"
                                + "\n".join(sym_lines) + "\n")
                        else:
                            header = f"FILE: {fn} ({len(file_lines)} lines)\n"
                        file_result_parts.append(f"{header}FULL CONTENT:\n```\n{content}\n```")
                    _missing_fnames = [fn for fn in new_fnames if fn not in requested_files]
                    _missing_note = ""
                    if _missing_fnames:
                        _missing_note = (
                            "\n\n⚠️ MISSING FILES: " + ", ".join(_missing_fnames)
                            + " — these files are NOT loaded in this session.")
                    _dlog("agent_file_request_resolved",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          filenames=new_fnames,
                          found=[fn for fn in new_fnames if fn in requested_files])
                    from services.tool_footer import tool_footer as _tool_footer
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "file",
                            "Here are the files you requested:\n\n"
                            + "\n\n".join(file_result_parts) + _missing_note,
                        )},
                    ]
                    continue

                if _kind == "git":
                    from services.git_cli import resolve_git_call as _resolve_git
                    _git_body = _data if isinstance(_data, str) else str(_data or "")
                    _git_mode = "agent" if is_agent_task else "edit"
                    _git_done = {"note": "", "run": False}
                    async for _git_ev in _resolve_git(
                        _git_body, _git_mode, 0, client_inbox,
                        pending_edits=bool(edit_blocks_raw or new_file_blocks_raw or _preflight_stash),
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _git_ev.get("type") == "git_done":
                            _git_done = _git_ev
                        else:
                            _o = _tool_tracker.observe(_git_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_git_ev)
                    _streaming_t0 += float(_git_done.get("waited_s") or 0)
                    _ran_terminal_tool = True
                    if _git_done.get("run") or _git_done.get("stop") or _git_done.get("steps"):
                        _git_ledger.append(_git_done)
                    _git_note = _git_done.get("note") or ""
                    if _git_done.get("stop"):
                        if _tool_note_idx is not None:
                            _end = _tool_tracker.end(_git_note)
                            if _end:
                                yield sse(_end)
                            _tool_note_idx = None
                        _git_block = _git_outcome_text()
                        if _git_block:
                            yield sse({"type": "token", "content": _emit_prose(_git_block)})
                        _git_stop_loop = True
                        continue
                    if not _git_done.get("run"):
                        if _git_note == "The user rejected this command.":
                            _git_note += " Do not run it again unless they ask."
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _git_note},
                        ]
                        _dispatch_end(False, _git_note)
                        continue
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _terminal_followup(_git_note)},
                    ]
                    _dispatch_end(bool(_git_done.get("ok")), _git_note,
                                  exit_code=(_git_done.get("out") or {}).get("exit_code"))
                    continue

                if _kind == "aws":
                    from services.aws_cli import resolve_aws_call as _resolve_aws, split_intent as _split_aws_intent
                    _aws_body = _data if isinstance(_data, str) else str(_data or "")
                    _aws_intent, _aws_cmd = _split_aws_intent(_aws_body)
                    _aws_mode = "agent" if is_agent_task else "edit"
                    _aws_done = {"note": "", "run": False}
                    async for _aws_ev in _resolve_aws(
                        _aws_cmd, _aws_intent, _aws_mode, 0, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _aws_ev.get("type") == "aws_done":
                            _aws_done = _aws_ev
                        else:
                            _o = _tool_tracker.observe(_aws_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_aws_ev)
                    _streaming_t0 += float(_aws_done.get("waited_s") or 0)
                    _ran_terminal_tool = True
                    _aws_note = _aws_done.get("note") or ""
                    if not _aws_done.get("run"):
                        if _aws_note == "The user rejected this command.":
                            _aws_note += " Do not run it again unless they ask."
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _aws_note},
                        ]
                        _dispatch_end(False, _aws_note)
                        continue
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _terminal_followup(_aws_note)},
                    ]
                    _dispatch_end(True, _aws_note)
                    continue

                if _kind == "local":
                    from services.local_exec import local_result_status, resolve_local_call as _resolve_local
                    _local_body = _data if isinstance(_data, str) else str(_data or "")
                    _local_mode = "agent" if is_agent_task else "edit"
                    _local_done = {"note": "", "run": False}
                    async for _local_ev in _resolve_local(
                        _local_body, _local_mode, 0, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                        session_files=session_files,
                    ):
                        if _local_ev.get("type") == "local_done":
                            _local_done = _local_ev
                        else:
                            _o = _tool_tracker.observe(_local_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_local_ev)
                    _streaming_t0 += float(_local_done.get("waited_s") or 0)
                    if _local_done.get("staged"):
                        from services.local_exec import index_staged
                        index_staged(_local_done, symbol_maps_by_name)
                        file_content_lookup_stream[_local_done["staged"]["filename"]] = (
                            _local_done["staged"]["content"])
                        yield sse({"type": "session_files_refresh"})
                    _local_status = local_result_status(_local_done)
                    _local_statuses.append(_local_status)
                    _ran_terminal_tool = True
                    _local_note = _local_done.get("note") or ""
                    if not _local_done.get("run"):
                        if _local_note == "The user rejected this command.":
                            _local_note += " Do not run it again unless they ask."
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _local_note},
                        ]
                        _dispatch_end(False, _local_note, local_status=_local_status)
                        continue
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _terminal_followup(_local_note)},
                    ]
                    # Dispatch alone proves neither a zero exit nor a complete result.
                    _dispatch_end(_local_status in ("zero", "read", "write"),
                                  _local_note, local_status=_local_status)
                    continue

                if _kind == "process":
                    from services.process_cli import resolve_process_call as _resolve_process
                    _proc_body = _data if isinstance(_data, str) else str(_data or "")
                    _proc_mode = "agent" if is_agent_task else "edit"
                    _proc_done = {"note": "", "run": False}
                    async for _proc_ev in _resolve_process(
                        _proc_body, _proc_mode, _process_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                    ):
                        if _proc_ev.get("type") == "process_done":
                            _proc_done = _proc_ev
                        else:
                            _o = _tool_tracker.observe(_proc_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_proc_ev)
                    if _proc_done.get("counted"):
                        _process_calls += 1
                    _streaming_t0 += float(_proc_done.get("waited_s") or 0)
                    _ran_terminal_tool = True
                    _proc_note = _proc_done.get("note") or ""
                    if not _proc_done.get("run"):
                        if _proc_note == "The user rejected this command.":
                            _proc_note += " Do not run it again unless they ask."
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _proc_note},
                        ]
                        _dispatch_end(False, _proc_note)
                        continue
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _terminal_followup(_proc_note)},
                    ]
                    _dispatch_end(True, _proc_note)
                    continue

                if _kind == "resolve_change":
                    from services.change_resolve import run_tool_call as _rc_run
                    from services.tool_footer import tool_footer as _tool_footer
                    _rc_note, _rc_done = _rc_run(session_id or "", _data, _dlog)
                    if _rc_done:
                        yield sse({"type": "change_resolved", "change_id": _rc_done["change_id"],
                                   "state": _rc_done["state"]})
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("resolve_change", _rc_note)},
                    ]
                    _dispatch_end(bool(_rc_done), _rc_note)
                    continue

                if _kind == "changes_request":
                    from services.change_tool import resolve_changes_call as _resolve_changes
                    from services.tool_footer import tool_footer as _tool_footer
                    _ch_done = {"note": "", "ran": False}
                    _ch_wait0 = _approval_wait_s(client_inbox)
                    async for _ch_ev in _resolve_changes(
                        _data, session_id=session_id or "", user_id=user_id or "",
                        client_inbox=client_inbox, dlog=_dlog,
                    ):
                        if _ch_ev.get("type") == "changes_done":
                            _ch_done = _ch_ev
                        else:
                            _o = _tool_tracker.observe(_ch_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_ch_ev)
                    _streaming_t0 += _approval_wait_s(client_inbox) - _ch_wait0
                    # The request was about existing changes, so no new edit is owed.
                    _ran_changes_tool = True
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("changes_request", _ch_done["note"])},
                    ]
                    _dispatch_end(bool(_ch_done["ran"]), _ch_done["note"])
                    continue

                if _kind == "deploy_watch":
                    from services.deploy_watch.runner import resolve_deploy_watch_call as _resolve_deploy
                    _dw_body = _data if isinstance(_data, str) else str(_data or "")
                    _dw_mode = "agent" if is_agent_task else "edit"
                    _dw_done = {"note": "", "run": True, "counted": False}
                    async for _dw_ev in _resolve_deploy(
                        _dw_body, _dw_mode, _deploy_watch_calls,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _dw_ev.get("type") == "deploy_watch_done":
                            _dw_done = _dw_ev
                        else:
                            _o = _tool_tracker.observe(_dw_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_dw_ev)
                    if _dw_done.get("counted"):
                        _deploy_watch_calls += 1
                    _ran_terminal_tool = True
                    _dw_note = _dw_done.get("note") or ""
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _terminal_followup(_dw_note)},
                    ]
                    _dispatch_end(True, _dw_note)
                    continue

                if _kind == "browser_agent":
                    from services.browser_agent.runner import run_browser_call as _run_browser
                    from services.browser_agent.format import (
                        SNAP_OPEN as _BA_SNAP, elide_old_snapshots as _ba_elide,
                    )
                    _ba_done = {"note": "", "run": False}
                    async for _ba_ev in _run_browser(
                        _data, ("agent" if is_agent_task else "edit"), _browser_agent_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _ba_ev.get("type") == "browser_done":
                            _ba_done = _ba_ev
                        else:
                            _o = _tool_tracker.observe(_ba_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_ba_ev)
                    _browser_agent_calls += 1
                    _streaming_t0 += float(_ba_done.get("waited_s") or 0)
                    _ba_note = _ba_done.get("note") or "Browser call returned nothing."
                    if _ba_done.get("image_jpeg_b64"):
                        _browser_image_msg = {"role": "user", "content": [
                            {"type": "text", "text": f"Screenshot of the browser tab ({_ba_done.get('url') or ''})."},
                            {"type": "image_url", "image_url": {
                                "url": "data:image/jpeg;base64," + _ba_done["image_jpeg_b64"],
                            }},
                        ]}
                    if _BA_SNAP in _ba_note:
                        current_messages = _ba_elide(current_messages)
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("browser", _ba_note)},
                    ]
                    _dispatch_end(bool(_ba_done.get("run")), _ba_note)
                    continue

                if _kind == "app_capture":
                    from services.app_capture.runner import run_app_capture_call as _run_sa
                    _sa_done = {"note": "", "run": False}
                    async for _sa_ev in _run_sa(
                        _data, ("agent" if is_agent_task else "edit"), _screenshot_app_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                        model=arch_model,
                    ):
                        if _sa_ev.get("type") == "app_capture_done":
                            _sa_done = _sa_ev
                        else:
                            _o = _tool_tracker.observe(_sa_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_sa_ev)
                    _screenshot_app_calls += 1
                    _streaming_t0 += float(_sa_done.get("waited_s") or 0)
                    _sa_note = _sa_done.get("note") or "Screenshot returned nothing."
                    if _sa_done.get("image_jpeg_b64"):
                        _browser_image_msg = {"role": "user", "content": [
                            {"type": "text", "text": "Screenshot of the SurgicalAI UI the user is looking at."},
                            {"type": "image_url", "image_url": {
                                "url": "data:image/jpeg;base64," + _sa_done["image_jpeg_b64"],
                            }},
                        ]}
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("screenshot_app", _sa_note)},
                    ]
                    _dispatch_end(bool(_sa_done.get("run")), _sa_note)
                    continue

                if _kind == "browser":
                    from services.tool_footer import tool_footer as _tool_footer
                    if _browser_reads >= 10:
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "browser",
                                "You've reached the browser read limit for this turn. "
                                "Use what you already saw, or ask the user.",
                            )},
                        ]
                        continue
                    from services.inapp_browser import active as _browser_active
                    _bro_text = "Browser is not available."
                    try:
                        _tab = None
                        if isinstance(_data, dict) and _data.get("tab") is not None:
                            _tab = int(_data.get("tab"))
                        _bro = await _browser_active().read_for_model(tab=_tab)
                        _bro_text = _bro["text"]
                        _browser_reads += 1
                        if _bro.get("image_jpeg_b64"):
                            _browser_image_msg = {"role": "user", "content": [
                                {"type": "text", "text": f"Screenshot of browser tab {_bro['tab']} ({_bro['url']})."},
                                {"type": "image_url", "image_url": {
                                    "url": "data:image/jpeg;base64," + _bro["image_jpeg_b64"],
                                }},
                            ]}
                    except Exception as _bx:
                        _bro_text = f"Browser is not available: {_bx}"
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("browser", _bro_text)},
                    ]
                    continue

                if _kind == "preview" and not _plan_build:
                    from services.preview_check import iter_preview_check as _iter_preview
                    _pv_note = ""
                    async for _pv_ev in _iter_preview(
                        raw=_data if isinstance(_data, str) else str(_data or ""),
                        edit_raws=edit_blocks_raw,
                        new_file_raws=new_file_blocks_raw,
                        symbol_maps=symbol_maps_by_name,
                        file_contents=file_content_lookup_stream,
                        client_inbox=client_inbox,
                        session_id=session_id or "",
                        over_budget=_pipeline_over_budget,
                        state=_preview_state,
                    ):
                        if _pv_ev.get("_internal"):
                            _pv_note = _pv_ev.get("note") or ""
                        else:
                            yield sse(_pv_ev)
                    _dlog(
                        "preview_check_done",
                        session_id=session_id, user_id=user_id, turn=_turn,
                        note_len=len(_pv_note), rounds=_preview_state.get("rounds"),
                    )
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer(
                            "preview", _pv_note or "[PREVIEW] unobserved",
                        )},
                    ]
                    continue

                if _kind == "github":
                    _gh_req = _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]}
                    _github_attempts += 1
                    _gh_tool = _gh_req.get("tool", "")
                    _gh_is_read = _gh_tool in _GITHUB_READ_TOOLS
                    _gh_over_budget = (
                        (_gh_is_read and _github_reads_used >= MAX_GITHUB_READ_ROUNDS)
                        or (not _gh_is_read and _github_writes_used >= MAX_GITHUB_WRITE_ROUNDS)
                        or _github_attempts > MAX_GITHUB_ATTEMPTS
                    )
                    if _gh_over_budget:
                        _dlog("agent_github_budget_exhausted",
                              session_id=session_id, user_id=user_id,
                              kind="read" if _gh_is_read else "write",
                              reads=_github_reads_used, writes=_github_writes_used,
                              attempts=_github_attempts)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "github",
                                "You've reached the GitHub request limit. Write your edits with "
                                "the information you have, or explain what's blocking you with "
                                "<blocked>…</blocked>.",
                            )},
                        ]
                        continue
                    if _gh_req.get("_error"):
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "github", str(_gh_req["_error"]),
                            )},
                        ]
                        continue
                    if "_invalid" in _gh_req:
                        from services.github_context_tools import gh_error as _gh_error
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "github",
                                _gh_error(
                                    "bad_json",
                                    reason="the body was not valid JSON",
                                    example='{"tool":"list_prs","args":{"owner":"acme","repo":"app","state":"all"}}',
                                ),
                            )},
                        ]
                        continue
                    # Page tracking is recorded for every model. Only Grok has
                    # start_line rewritten when it re-reads a file from the top.
                    from services.github_natural_tag import (
                        maybe_resume_read_file as _gh_resume,
                        note_read_file_page as _gh_note_page,
                        shape_github_result as _shape_gh,
                    )
                    _gh_key = None
                    _gh_args = _gh_req.get("args") if isinstance(_gh_req.get("args"), dict) else {}
                    if _gh_tool == "read_file":
                        _gh_key = "|".join(str(_gh_args.get(k, "")) for k in ("owner", "repo", "path", "ref"))
                        _gh_before_line = _gh_args.get("start_line")
                        _gh_args = _gh_resume(
                            _gh_args, _grok_gh_read_progress,
                            rewrite=_is_grok_model(arch_model),
                        )
                        if _gh_args.get("start_line") != _gh_before_line:
                            _gh_req = dict(_gh_req)
                            _gh_req["args"] = _gh_args
                            _dlog("grok_gh_auto_continue",
                                  session_id=session_id, user_id=user_id,
                                  path=_gh_args.get("path"), resumed_at=_gh_args.get("start_line"))
                    _gh_sig = (
                        _gh_tool,
                        json.dumps(_gh_args, sort_keys=True, default=str),
                    )
                    if _gh_is_read and _gh_sig in _gh_seen:
                        _repeat = (
                            f"You already have this result above (round {_gh_seen[_gh_sig]}). "
                            "Use it to answer, or request something different."
                        )
                        if _gh_read_streak >= 3:
                            _repeat += (
                                "\nAnswer the user now." if not _wants_edit
                                else "\nYou have enough context. Answer or write the edits now."
                            )
                        _dlog("agent_github_repeat_skipped",
                              session_id=session_id, user_id=user_id, tool=_gh_tool)
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer("github", _repeat)},
                        ]
                        continue
                    _gh_target = ""
                    if isinstance(_gh_req.get("args"), dict):
                        _gh_target = _gh_req["args"].get("path") or _gh_req["args"].get("query") or ""
                    # 🐙 prefix lets the UI show a distinct "using GitHub tools"
                    # phase pill instead of the generic accent dot (frontend:
                    # ChatPanel.tsx StreamingBubble badge classifier).
                    yield sse({"type": "progress",
                               "content": f"🐙 GitHub: {_gh_req.get('tool', 'request')}"
                                          + (f" — {_gh_target}" if _gh_target else "") + "..."})
                    try:
                        _gh_result = execute_github_request(
                            _gh_req, user_id, dlog=_dlog, session_id=session_id,
                            known_repos=_gh_known_repos)
                        if _gh_key is not None:
                            _gh_end = _gh_note_page(str(_gh_result))
                            if _gh_end is not None:
                                _grok_gh_read_progress[_gh_key] = _gh_end
                        if _gh_is_read:
                            _github_reads_used += 1
                            _gh_seen[_gh_sig] = _turn
                        else:
                            _github_writes_used += 1
                        _dlog("agent_github_result",
                              session_id=session_id, user_id=user_id,
                              tool=_gh_tool, kind="read" if _gh_is_read else "write",
                              reads=_github_reads_used, writes=_github_writes_used,
                              result_chars=len(str(_gh_result)))

                        # ── Bridge: register GitHub-read files so plan
                        #    executor can edit them (they need to be in
                        #    file_content_lookup_stream + symbol_maps_by_name,
                        #    not just in the conversation history) ──
                        _gh_note = ""
                        _gh_registered = False
                        if _gh_tool == "read_file" and _gh_result and not str(_gh_result).startswith("["):
                            try:
                                from services.github_natural_tag import (
                                    fetch_and_register_github_file,
                                )
                                _rf_entry = fetch_and_register_github_file(
                                    _gh_req, user_id, session_id, dlog=_dlog)
                                if _rf_entry and _rf_entry.get("content"):
                                    _gh_registered = True
                                    _rf_fname = _rf_entry["filename"]
                                    # Inject into file_content_lookup_stream
                                    # so plan executor can find + edit it
                                    file_content_lookup_stream[_rf_fname] = (
                                        _rf_entry["content"])
                                    # Also register in symbol_maps_by_name
                                    # so search_codebase works on it
                                    try:
                                        _rf_smap = parser.parse(
                                            _rf_entry["content"], _rf_fname)
                                        symbol_maps_by_name[_rf_fname] = (
                                            _rf_smap, _rf_entry)
                                    except Exception:
                                        symbol_maps_by_name[_rf_fname] = (
                                            None, _rf_entry)
                                    _gh_note = (
                                        f"\n\n[NOTE: '{_rf_fname}' is now "
                                        f"loaded as an EDITABLE session file. "
                                        f"You can edit it with <surgical_edit> "
                                        f"or include it in an <edit_plan>.]")
                                    _dlog("agent_github_file_registered",
                                          session_id=session_id,
                                          user_id=user_id,
                                          filename=_rf_fname,
                                          content_chars=len(_rf_entry["content"]),
                                          in_lookup=_rf_fname in file_content_lookup_stream,
                                          in_symbols=_rf_fname in symbol_maps_by_name)
                            except Exception as _rf_err:
                                _dlog("agent_github_file_register_failed",
                                      session_id=session_id,
                                      user_id=user_id,
                                      error=str(_rf_err)[:300])

                        if _gh_is_read and not _gh_registered:
                            _gh_read_streak += 1
                        else:
                            _gh_read_streak = 0
                        _gh_nudge = ""
                        if _gh_is_read and _gh_read_streak >= 3:
                            _gh_nudge = (
                                "\n\nAnswer the user now." if not _wants_edit
                                else "\n\nYou have enough context. Answer or write the edits now."
                            )
                        from services.limits import GITHUB_READ_MAX_CHARS as _gh_read_cap
                        from services.tool_footer import tool_footer as _tool_footer
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "github",
                                f"GitHub {_gh_tool} result:\n{_shape_gh(str(_gh_result), _gh_read_cap)}"
                                + _gh_note
                                + _gh_nudge,
                            )},
                        ]
                    except Exception as _gh_err:
                        _dlog("agent_github_error",
                              session_id=session_id, user_id=user_id, error=str(_gh_err)[:300])
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "github",
                                f"GitHub request failed: {str(_gh_err)[:200]}. Write your edits "
                                "with the context you have, or explain what's blocking you with "
                                "<blocked>…</blocked>.",
                            )},
                        ]
                    continue

                if _kind == "sheet" and _sheet_enabled:
                    import asyncio as _asyncio_sheet
                    from services.sheet_tools import run_sheet_action as _run_sheet, SheetToolError
                    from services.tool_footer import tool_footer as _tool_footer
                    _ran_sheet_tool = True
                    _sheet_req = _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]}
                    if "_invalid" in _sheet_req:
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "sheet",
                                "Your <sheet_request> was not valid JSON. "
                                "Split into smaller calls: inspect first, then edit/create. "
                                "Example: {\"action\":\"inspect\",\"file\":\"data.xlsx\"}",
                            )},
                        ]
                        continue
                    _sheet_action = str(_sheet_req.get("action") or "sheet")
                    yield sse({"type": "progress",
                               "content": f"Spreadsheet: {_sheet_action}..."})
                    _o = _tool_tracker.observe({
                        "type": "tool_activity",
                        "kind": "sheet",
                        "data": _sheet_req,
                        "phase": "start",
                    })
                    if _o:
                        yield sse(_o)
                    try:
                        _sheet_body = await _asyncio_sheet.to_thread(
                            _run_sheet, session_id or "", _sheet_req,
                            turn_key=_sheet_run_id,
                        )
                        yield sse({"type": "session_files_refresh"})
                        _o2 = _tool_tracker.observe({
                            "type": "tool_activity",
                            "kind": "sheet",
                            "data": _sheet_req,
                            "phase": "done",
                        })
                        if _o2:
                            yield sse(_o2)
                        _sheet_footer = _tool_footer("sheet", _sheet_body)
                        _dispatch_ok = True
                        _dispatch_result_chars = len(_sheet_footer or "")
                        _dispatch_result_preview = (_sheet_footer or "")[:300]
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _sheet_footer},
                        ]
                    except SheetToolError as _sh_err:
                        _dlog(
                            "agent_sheet_tool_error",
                            session_id=session_id,
                            user_id=user_id,
                            turn=_turn,
                            action=str(_sheet_req.get("action") or ""),
                            file=str(_sheet_req.get("file") or _sheet_req.get("filename") or ""),
                            error=str(_sh_err)[:300],
                        )
                        _sh_footer = _tool_footer(
                            "sheet", f"Sheet tool error: {str(_sh_err)[:500]}",
                        )
                        _dispatch_result_chars = len(_sh_footer or "")
                        _dispatch_result_preview = (_sh_footer or "")[:300]
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _sh_footer},
                        ]
                    except Exception as _sh_err:
                        import traceback as _tb_sheet
                        _tb = _tb_sheet.format_exc()[:1500]
                        _dlog(
                            "agent_sheet_error",
                            session_id=session_id,
                            user_id=user_id,
                            turn=_turn,
                            error_type=type(_sh_err).__name__,
                            action=str(_sheet_req.get("action") or ""),
                            file=str(_sheet_req.get("file") or _sheet_req.get("filename") or ""),
                            traceback=_tb,
                            error=str(_sh_err)[:300],
                        )
                        _sh_footer = _tool_footer(
                            "sheet",
                            f"Sheet request failed ({type(_sh_err).__name__}): {str(_sh_err)[:300]}. "
                            "Check the request shape against the examples in the tool description.",
                        )
                        _dispatch_result_chars = len(_sh_footer or "")
                        _dispatch_result_preview = (_sh_footer or "")[:300]
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _sh_footer},
                        ]
                    finally:
                        _dlog(
                            "agent_tool_dispatch_end",
                            session_id=session_id,
                            user_id=user_id,
                            turn=_turn,
                            kind=_kind,
                            duration_ms=int((_dispatch_time.monotonic() - _dispatch_t0) * 1000),
                            ok=_dispatch_ok,
                            result_chars=_dispatch_result_chars,
                            result_preview=_dispatch_result_preview,
                        )
                    continue

                if _kind == "plans":
                    from services.plan_search import execute_plans_request as _exec_plans
                    from services.tool_footer import tool_footer as _tool_footer
                    if isinstance(_data, dict) and "_invalid" in _data:
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "plans",
                                'Your <plans_request> was not valid JSON. '
                                'Use {"action":"search","query":"words"} or '
                                '{"action":"read","plan_id":"..."}.',
                            )},
                        ]
                        continue
                    _plans_req = _data if isinstance(_data, dict) else {}
                    if str(_plans_req.get("action") or "search").lower() in ("search", "list"):
                        _ran_plans_lookup = True
                    _plans_body = _exec_plans(user_id or "", _plans_req)
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _tool_footer("plans", _plans_body)},
                    ]
                    continue

                if _kind == "history":
                    _hist_req = _data if isinstance(_data, dict) else {"_invalid": str(_data)[:500]}
                    if "_invalid" in _hist_req:
                        _dlog("agent_history_parse_failed",
                              session_id=session_id, user_id=user_id,
                              raw_preview=_hist_req.get("_invalid", "")[:200])
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "history",
                                "Your <history_request> was not valid JSON (needs at least "
                                "{\"filename\": \"...\"}). Optional: \"view\" (list or diff), "
                                "\"version\" (a number, first, or last), \"compare_to\" "
                                "(a version number), and \"query\". Emit a corrected "
                                "<history_request>, or write your edits.",
                            )},
                        ]
                        continue
                    _hist_fn = _hist_req.get("filename", "")
                    _hist_query = _hist_req.get("query")
                    _dlog("agent_history_requested",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          filename=_hist_fn, query=_hist_query,
                          view=_hist_req.get("view"), version=_hist_req.get("version"))
                    yield sse({"type": "progress",
                               "content": f"Checking history: {_hist_fn}..."})
                    try:
                        from routers.session_files import search_file_version_history
                        _hist_result = search_file_version_history(
                            session_id, _hist_fn, query=_hist_query, dlog=_dlog,
                            view=_hist_req.get("view"), version=_hist_req.get("version"),
                            compare_to=_hist_req.get("compare_to"))
                        if _hist_result.get("found"):
                            if "matches" in _hist_result:
                                _hist_body = "\n\n".join(_hist_result["matches"])
                            else:
                                _hist_body = _hist_result.get("content", "")
                        else:
                            _hist_body = _hist_result.get("message", "No history found.")
                        from services.tool_footer import tool_footer as _tool_footer
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "history",
                                f"{_hist_body}\nUse the CURRENT file content shown "
                                "earlier in this conversation, not this historical content.",
                            )},
                        ]
                    except Exception as _hist_err:
                        _dlog("agent_history_error",
                              session_id=session_id, user_id=user_id,
                              filename=_hist_fn, error=str(_hist_err)[:300])
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _tool_footer(
                                "history",
                                f"History lookup failed: {str(_hist_err)[:200]}. Write your "
                                "edits with the context you have, or explain what's blocking "
                                "you with <blocked>…</blocked>.",
                            )},
                        ]
                    continue

            # ── Plan-gate held writes: CONTINUE into forced write_edit_plan ──
            # Evidence (session cb380321, Retry with QA / grok-4.5):
            #   turn 6 → agent_loop_text_only_nudge (missing new_code on 4 writes)
            #   turn 7 → grok_plan_gate_hold_writes (4 valid writes held)
            #          → agent_loop_text_only_exit (consecutive>=2)
            #          → no_edits_produced / silent failure
            # Never reached grok_plan_gate_tool_choice_forced.
            # Same session earlier (hold on turn 5 with consecutive=0) took the
            # text-only nudge path, continued, and captured a plan on turn 6 —
            # proving the gate works ONLY when the loop survives the hold.
            # A hold clears edit_json_strings, so the text-only exit counter
            # must not treat it as a failed prose turn.
            if (_grok_plan_held_writes and _grok_native_turn is not None
                    and edit_plan_data is None and pending_tool is None):
                _consecutive_text_only_turns = 0
                _consecutive_empty_turns = 0
                _assistant_echo = (full_response or "").strip() or "(planning…)"
                # Shape normalize_dispatch_pair expects so next turn rewrites
                # this pair into native tool-results carrying the plan-first
                # instruction from results_by_id.
                current_messages = current_messages + [
                    {"role": "assistant", "content": _assistant_echo},
                    {"role": "user", "content":
                        "Plan or direct multi-snippet edits required on this "
                        "multi-part request. Prefer write_edit_plan with ONE "
                        "step per DISTINCT symbol/file; if several sites live "
                        "inside ONE large component, call request_file then "
                        "multiple write_surgical_edit snippets instead of "
                        "plan-splitting that mega-symbol."},
                ]
                _dlog("grok_plan_gate_continue_after_hold",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      holds=getattr(_grok_plan_gate, "holds", None),
                      response_len=len(full_response or ""))
                yield sse({"type": "progress",
                           "content": "🧭 Planning the multi-part change first..."})
                continue

            # ── Mega-symbol plan reroute (session 3d9da3fd_round7) ──────────
            # Grok/GPT emitted write_edit_plan / <edit_plan> with 4–5 steps all
            # on DashboardAIAssistant (~1186L). Plan-exec mega-windows then
            # produced QA 2/1. Opus skipped the plan and emitted coordinated
            # surgical snippets → QA 9. When the captured plan plan-splits one
            # mega-symbol, clear it and continue once with Opus's winning path.
            if (edit_plan_data
                    and _mega_plan_reroute_count < 1
                    and pending_tool is None):
                try:
                    from services.mega_symbol_tool_routing import (
                        classify_mega_symbol_edit_plan as _cls_mega_plan,
                        build_mega_symbol_reroute_instruction as _mega_instr,
                        symbol_line_count_from_maps as _sym_lines,
                    )
                    def _line_fn(_fn, _sy, _maps=symbol_maps_by_name):
                        return _sym_lines(_maps, _fn, _sy)
                    _mega_dec = _cls_mega_plan(edit_plan_data, _line_fn)
                except Exception as _mega_err:
                    _mega_dec = None
                    _dlog("mega_symbol_plan_reroute_classify_error",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          error=str(_mega_err)[:300])
                if _mega_dec is not None and _mega_dec.should_reroute:
                    _mega_plan_reroute_count += 1
                    _is_native = _native_edit_tools
                    _instr = _mega_instr(_mega_dec, native_tools=_is_native)
                    _dlog("mega_symbol_plan_reroute",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          reason=_mega_dec.reason,
                          attempt=_mega_plan_reroute_count,
                          groups=[{
                              "filename": g.filename,
                              "symbol": g.symbol,
                              "symbol_lines": g.symbol_lines,
                              "step_count": g.step_count,
                          } for g in (_mega_dec.groups or [])],
                          rerouted_steps=len(_mega_dec.rerouted_steps or []),
                          kept_steps=len(_mega_dec.kept_steps or []),
                          native_tools=_is_native)
                    # Drop the whole plan — model must emit surgical edits for
                    # mega groups AND any kept cross-file steps listed in the
                    # instruction (handler etc.).
                    edit_plan_data = None
                    _consecutive_text_only_turns = 0
                    _consecutive_empty_turns = 0
                    _assistant_echo = (full_response or "").strip() or "(replanning…)"
                    current_messages = current_messages + [
                        {"role": "assistant", "content": _assistant_echo},
                        {"role": "user", "content": _instr},
                    ]
                    yield sse({
                        "type": "progress",
                        "content": (
                            "↪️ Mega-component plan rerouted — requesting "
                            "coordinated surgical edits instead of windowed "
                            "plan-exec…"
                        ),
                    })
                    continue

            # ── Grok report_blocked: terminate cleanly (native equivalent of
            #    the <blocked> prose path; full_response already carries the
            #    <blocked>…</blocked> text so downstream renders it). ──
            if _is_grok_model(arch_model) and _grok_blocked:
                _dlog("agent_loop_grok_blocked_exit",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      response_len=len(full_response))
                break

            # ── No tool requested — the turn either produced edits or is terminal ──
            _has_edits_or_plan = (_new_edits > 0 or edit_plan_data is not None)
            if _edit_q_on and full_response.strip():
                # A question reply ends the turn before any "write the edit" nudge.
                from services.plan_questions import parse_plan_questions
                _pq = parse_plan_questions(full_response)
                if _pq and _has_edits_or_plan:
                    _dlog("edit_questions_ignored", session_id=session_id, user_id=user_id,
                          turn=_turn, questions=len(_pq), edits=_new_edits)
                elif _pq and edit_questions_allowed(session_id):
                    yield sse({"type": "plan_questions", "questions": _pq, "origin": "edit"})
                    _dlog("edit_questions_emitted", session_id=session_id, user_id=user_id,
                          turn=_turn, questions=len(_pq),
                          question_head=[q["question"][:80] for q in _pq])
                    break
            _turn_produced = (
                bool(full_response.strip()) or _has_edits_or_plan or _diagram_turn
            )
            # The model answered "is every part of the request covered?" with
            # prose (or nothing) and no new edit: that IS the finish line. It
            # must not be nudged to "write the edit" it already wrote.
            _native_check_answered = _native_check_pending and not _has_edits_or_plan
            if _native_check_answered:
                _dlog("agent_loop_native_check_complete",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      checks=_native_check_rounds,
                      edit_blocks=len(edit_blocks_raw),
                      new_file_blocks=len(new_file_blocks_raw),
                      response_len=len(full_response))
            if not _turn_produced and not _native_check_answered:
                _consecutive_empty_turns += 1
                if _consecutive_empty_turns >= 2:
                    _dlog("agent_loop_empty_exit",
                          session_id=session_id, user_id=user_id, turn=_turn)
                    break
                _dlog("agent_loop_empty_nudge",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      wants_edit=_wants_edit)
                if _wants_edit:
                    _empty_nudge = (
                        "You didn't take an action. Do ONE of these now: request context with "
                        "<file_request> or <search_request>, write your changes with "
                        "<surgical_edit>/<new_file>/<edit_plan>, or explain what's blocking you "
                        "with <blocked>…</blocked>."
                    )
                else:
                    _empty_nudge = (
                        "Reply to the user's message in plain text. "
                        "Do not announce a mode."
                    )
                from services.tool_footer import tool_footer as _tool_footer
                current_messages = current_messages + [
                    {"role": "assistant", "content": "(no output)"},
                    {"role": "user", "content": _tool_footer("nudge", _empty_nudge)},
                ]
                _held = _flush_prose()
                if _held:
                    yield sse({"type": "token", "content": _held})
                continue

            # ── Text-only turn: model explained instead of editing ──
            # A question is done on the first prose answer. An edit request
            # still gets one nudge, then stops.
            if not _has_edits_or_plan and full_response.strip() and not _native_check_answered:
                from services.edit_intent import package_only
                if not forced_edit_plan and not plan_run_id and package_only(user_request):
                    _dlog('agent_loop_package_answer_exit', session_id=session_id, user_id=user_id, turn=_turn)
                    break
                if _release_followup:
                    from services.edit_intent import (
                        RELEASE_NUDGE as _rf_nudge,
                        announces_unfinished_step as _rf_unfinished,
                    )
                    if (
                        _release_nudges < 1
                        and _rf_unfinished(full_response)
                        and not _pipeline_over_budget()
                        and (time.time() - _streaming_t0) < (STREAMING_PHASE_DEADLINE_S - 60)
                    ):
                        _release_nudges += 1
                        _dlog("agent_loop_release_nudge",
                              session_id=session_id, user_id=user_id, turn=_turn,
                              response_len=len(full_response),
                              response_preview=full_response[-300:])
                        from services.tool_footer import tool_footer as _tool_footer
                        current_messages = current_messages + [
                            {"role": "assistant", "content": full_response},
                            {"role": "user", "content": _tool_footer("nudge", _rf_nudge)},
                        ]
                        full_response = ""
                        _held = _flush_prose()
                        if _held:
                            yield sse({"type": "token", "content": _held})
                        continue
                    _dlog("agent_loop_release_answer_exit",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          response_len=len(full_response))
                    break
                if (
                    not _wants_edit
                    or (_ran_terminal_tool and _stop_after_command)
                    or (_ran_sheet_tool and not _has_edits_or_plan)
                    or (_ran_plans_lookup and not _has_edits_or_plan)
                    or (_ran_changes_tool and not _has_edits_or_plan)
                ):
                    _dlog(
                        "agent_loop_terminal_answer_exit" if _ran_terminal_tool
                        else "agent_loop_sheet_answer_exit" if _ran_sheet_tool
                        else "agent_loop_plans_answer_exit" if _ran_plans_lookup
                        else "agent_loop_question_answer_exit",
                        session_id=session_id, user_id=user_id, turn=_turn,
                        response_len=len(full_response))
                    break
                _consecutive_text_only_turns += 1
                if _consecutive_text_only_turns >= 2:
                    _dlog("agent_loop_text_only_exit",
                          session_id=session_id, user_id=user_id, turn=_turn,
                          response_len=len(full_response))
                    break
                _dlog("agent_loop_text_only_nudge",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      response_len=len(full_response),
                      response_preview=full_response[:300])
                if _is_grok_model(arch_model):
                    _text_nudge = (
                        "You described the change and did not call write_surgical_edit. "
                        "Call write_surgical_edit now with the lines you already have. "
                        "A short read is not a reason to stop."
                    )
                else:
                    _text_nudge = (
                        "You wrote an explanation but did not produce any code changes. "
                        "You MUST produce edits now using <surgical_edit>, <new_file>, "
                        "or <edit_plan> tags. When you have the lines you need, write the edit."
                    )
                from services.tool_footer import tool_footer as _tool_footer
                current_messages = current_messages + [
                    {"role": "assistant", "content": full_response},
                    {"role": "user", "content": _tool_footer("nudge", _text_nudge)},
                ]
                full_response = ""
                _held = _flush_prose()
                if _held:
                    yield sse({"type": "token", "content": _held})
                continue

            # ── Native-tool completeness pass (GPT) ──────────────────────
            # Evidence (session f8f0e6bf, real gpt-6.2-sol): asked to rework the
            # Models section, the agent made ONE write_surgical_edit (it renamed
            # the data array, and its own description said "leaving Ollama to
            # the dedicated local panel") and the loop ended right there: any
            # turn with an edit and no pending tool counted as the whole answer.
            # The JSX that reads the array was never touched, QA blocked it
            # (ReferenceError), and the heal loop could not repair a two-site
            # change. The XML path (Claude) writes every edit in one reply; a
            # native-tool model usually writes one per turn. Give it the turn
            # a tool-using agent always gets: acknowledge the edit, ask whether
            # the request is fully covered, and let it make more calls. It ends
            # the loop itself by answering in prose (handled above).
            if (
                _native_edit_tools
                and _is_gpt_model(arch_model)
                and _wants_edit
                and _new_edits > 0
                and pending_tool is None
                and edit_plan_data is None
                and not _grok_blocked
                and _grok_native_turn is not None
                and _native_check_rounds < NATIVE_COMPLETENESS_MAX_CHECKS
                and not _pipeline_over_budget()
                and (time.time() - _streaming_t0) < (STREAMING_PHASE_DEADLINE_S - 60)
                and get_setting("native_edit_completeness_check", "true") != "false"
            ):
                _native_check_rounds += 1
                _native_check_pending = True
                _consecutive_text_only_turns = 0
                _consecutive_empty_turns = 0
                _check_msg = (
                    "Edit recorded. Before you finish, re-read the user's request. "
                    "If any part of it is still NOT covered by the edits you have "
                    "made (another site in the same symbol, a consumer of something "
                    "you renamed or added, a second file), call write_surgical_edit "
                    "now for each remaining part. Do not repeat an edit you already "
                    "made. If every part is covered, reply with one short sentence "
                    "and make no tool call."
                )
                _res_map = _grok_native_turn.get("results_by_id")
                if isinstance(_res_map, dict):
                    for _c in _grok_native_turn.get("calls") or []:
                        if isinstance(_c, dict) and _c.get("name") in (
                                "write_surgical_edit", "write_new_file") and _c.get("id"):
                            _res_map[_c["id"]] = _check_msg
                _dlog("agent_loop_native_check",
                      session_id=session_id, user_id=user_id, turn=_turn,
                      check=_native_check_rounds,
                      max_checks=NATIVE_COMPLETENESS_MAX_CHECKS,
                      edit_blocks=len(edit_blocks_raw),
                      new_file_blocks=len(new_file_blocks_raw))
                yield sse({"type": "progress",
                           "content": "Checking the edits cover the whole request..."})
                from services.tool_footer import tool_footer as _tool_footer
                _assistant_echo = (full_response or "").strip() or "(edit recorded)"
                current_messages = current_messages + [
                    {"role": "assistant", "content": _assistant_echo},
                    {"role": "user", "content": _tool_footer("check", _check_msg)},
                ]
                full_response = ""
                _held = _flush_prose()
                if _held:
                    yield sse({"type": "token", "content": _held})
                continue

            # ── Preflight gate ────────────────────────────────────────────
            # Runs only when the model is done requesting tools and has edits.
            # Shadow logs the findings. Enforce holds failing blocks and asks
            # for a corrected edit, up to two rounds. The stash is restored
            # on every loop exit so a dropped block is never lost.
            _pf_near_deadline = (time.time() - _streaming_t0) >= (STREAMING_PHASE_DEADLINE_S - 30)
            if (
                _wants_edit
                and _preflight_mode != "off"
                and (edit_blocks_raw or new_file_blocks_raw)
                and not _pipeline_over_budget()
                and not _pf_near_deadline
            ):
                try:
                    from services.preflight import (
                        decide_preflight as _decide_preflight,
                        dedupe_latest as _dedupe_preflight,
                        run_preflight as _run_preflight,
                        stamp_grok_preflight as _stamp_grok_preflight,
                    )
                    if _preflight_mode == "enforce":
                        edit_blocks_raw = _dedupe_preflight(edit_blocks_raw)
                        new_file_blocks_raw = _dedupe_preflight(new_file_blocks_raw)
                    _pf_report = await asyncio.wait_for(
                        asyncio.to_thread(
                            _run_preflight,
                            list(edit_blocks_raw),
                            list(new_file_blocks_raw),
                            symbol_maps_by_name,
                            dict(file_content_lookup_stream),
                            _preflight_baseline,
                            _project_file_oracle(session_id),
                        ),
                        timeout=12,
                    )
                    _pf_decision = _decide_preflight(
                        _pf_report,
                        mode=_preflight_mode,
                        rounds=_preflight_rounds,
                        over_budget=False,
                        wants_edit=True,
                        edit_blocks=edit_blocks_raw,
                        new_files=new_file_blocks_raw,
                        stash=_preflight_stash,
                    )
                    _dlog(
                        "preflight_gate",
                        session_id=session_id, user_id=user_id, turn=_turn,
                        mode=_preflight_mode, action=_pf_decision["action"],
                        problems=_pf_decision["problems"],
                        problem_list=[
                            {k: p.get(k) for k in ("filename", "check", "message", "line")}
                            for p in ((_pf_report or {}).get("problems") or [])[:20]
                        ],
                        advisories=((_pf_report or {}).get("advisories") or [])[:10],
                        elapsed_ms=(_pf_report or {}).get("elapsed_ms"),
                        rounds=_preflight_rounds,
                        skipped=len((_pf_report or {}).get("skipped") or []),
                    )
                    if (
                        _pf_decision["action"] == "shadow"
                        and (_pf_decision.get("problems") or 0) > 0
                    ):
                        # Shadow only logs today; surface a short note so the
                        # user (and the next turn) can see preflight ran.
                        _probs = (_pf_report or {}).get("problems") or []
                        _lines = [
                            f"**Preflight (advisory)** — {_pf_decision['problems']} "
                            "problem(s) in the proposed edits (edits were kept):"
                        ]
                        for _pi, _pr in enumerate(_probs[:5], start=1):
                            if not isinstance(_pr, dict):
                                continue
                            _where = _pr.get("filename") or "?"
                            if _pr.get("symbol"):
                                _where += f" · {_pr['symbol']}"
                            _lines.append(
                                f"{_pi}. {_where}: {_pr.get('check')}: "
                                f"{_pr.get('message')}"
                            )
                        _preflight_shadow_note = "\n".join(_lines)
                    if _pf_decision["action"] == "reject":
                        _native_check_pending = False
                        _preflight_rounds += 1
                        edit_blocks_raw = _pf_decision["edit_blocks"]
                        new_file_blocks_raw = _pf_decision["new_files"]
                        _preflight_stash = _pf_decision["stash"]
                        for _lev in _live.discard_all(
                            f"Preflight found {_pf_decision['problems']} problem(s), asking for a fix"
                        ):
                            yield sse(_lev)
                        if _native_edit_tools and _grok_native_turn is not None:
                            _stamp_grok_preflight(
                                _grok_native_turn,
                                _pf_decision["dropped"],
                                _pf_decision["message"],
                            )
                        yield sse({
                            "type": "progress",
                            "content": (
                                f"Preflight found {_pf_decision['problems']} problem(s) "
                                f"— asking for a fix ({_preflight_rounds}/2)..."
                            ),
                        })
                        _assistant_echo = (full_response or "").strip() or "(preflight)"
                        current_messages = current_messages + [
                            {"role": "assistant", "content": _assistant_echo},
                            {"role": "user", "content": _pf_decision["message"]},
                        ]
                        full_response = ""
                        continue
                except Exception as _pf_exc:
                    _dlog(
                        "preflight_gate_error",
                        session_id=session_id, user_id=user_id, turn=_turn,
                        error=str(_pf_exc)[:300],
                    )

            _agent_loop_done = True
            _dlog("agent_loop_done",
                  session_id=session_id, user_id=user_id, turn=_turn,
                  edit_blocks=len(edit_blocks_raw),
                  new_file_blocks=len(new_file_blocks_raw),
                  has_plan=edit_plan_data is not None,
                  response_len=len(full_response))
            break

        # The parser retains a possible tag prefix. Finish the sentence before the receipt.
        if _git_ledger and not _git_outcome_sent:
            _held = _flush_prose()
            if _held:
                yield sse({"type": "token", "content": _held})
        _git_block = _git_outcome_text()
        if _git_block:
            yield sse({"type": "token", "content": _emit_prose(_git_block)})

        if _steer_open:
            _steer_open = False
            yield sse({"type": "steer_closed"})
        if steer_inbox is not None:
            from services.steering import flush_unapplied as _flush_steer
            for _uev in _flush_steer(steer_inbox):
                yield sse(_uev)

        if _preflight_stash:
            from services.preflight import restore_stash as _restore_preflight_stash
            _before_edits = len(edit_blocks_raw)
            _before_files = len(new_file_blocks_raw)
            edit_blocks_raw, new_file_blocks_raw = _restore_preflight_stash(
                edit_blocks_raw, new_file_blocks_raw, _preflight_stash)
            _dlog(
                "preflight_stash_restored",
                session_id=session_id, user_id=user_id,
                restored_edits=len(edit_blocks_raw) - _before_edits,
                restored_files=len(new_file_blocks_raw) - _before_files,
            )
            _preflight_stash = {}

        if _preflight_shadow_note:
            _shadow_emit = ("\n\n" if (full_response or "").strip() else "") + _preflight_shadow_note
            full_response = (full_response or "") + _shadow_emit
            yield sse({"type": "token", "content": _emit_prose(_shadow_emit)})
            _preflight_shadow_note = ""

        # ── Post-streaming cleanup ────────────────────────────────────
        if _streaming_starvation_abort:
            _dlog("streaming_starvation_abort_exit",
                  session_id=session_id, user_id=user_id,
                  elapsed_s=round(time.time() - _round_t0, 1),
                  full_response_len=len(full_response),
                  edit_blocks=len(edit_blocks_raw))
            yield sse({"type": "progress",
                       "content": "⏱️ Thinking timeout — processing available changes..."})
            if in_thinking:
                yield sse({"type": "thinking_end", "content": ""})
                in_thinking = False

        # ── Stop-sequence tag-close synthesizer ───────────────────────
        if (_last_stop_reason == "stop_sequence"
                and state.startswith("in_")):
            _ss_tag = state[3:]
            _ss_content = tag_buf
            try:
                if _ss_tag in ("edit", "file"):
                    for _lev in _live.close(
                        _live_key,
                        _ss_content,
                        kind="edit" if _ss_tag == "edit" else "new_file",
                    ):
                        yield sse(_lev)
                if _ss_tag == "plan":
                    _pd = _parse_plan_content(_ss_content)
                    if _pd is not None:
                        edit_plan_data = _pd
                full_response += TAG_DEFS.get(_ss_tag, {}).get("close", "")
                state = "normal"
                tag_buf = ""
                _dlog("tag_closed_via_stop_sequence",
                      session_id=session_id, user_id=user_id,
                      tag_type=_ss_tag, content_len=len(_ss_content))
            except Exception as _ss_exc:
                _dlog("stop_sequence_synthesize_error",
                      session_id=session_id, user_id=user_id,
                      tag_type=_ss_tag, error=str(_ss_exc)[:300])

        # ── Universal end-of-stream finalizer ─────────────────────────
        if state != "normal":
            _dlog("eos_finalizer_triggered",
                  session_id=session_id, user_id=user_id,
                  stuck_state=state,
                  full_response_len=len(full_response))

            if state == "in_edit":
                _live_tail = tag_buf
                _new_count, _partial_kept, _had_matches, _rejected_prose = _eos_recover_blocks(
                    EDIT_OPEN, EDIT_CLOSE, full_response, tag_buf, edit_blocks_raw)
                if _rejected_prose:
                    for _lev in _live.discard(_live_key, "Not a code edit"):
                        yield sse(_lev)
                else:
                    for _lev in _live.close(_live_key, _live_tail, kind="edit"):
                        yield sse(_lev)
                if _had_matches:
                    state = "normal"
                    tag_buf = ""
                    _dlog("eos_edit_recovered",
                          session_id=session_id, user_id=user_id,
                          recovered_count=_new_count,
                          partial_kept=_partial_kept,
                          total_edit_blocks=len(edit_blocks_raw))
                yield sse({"type": "edit_end", "content": ""})
                if _rejected_prose:
                    # The buffer opened `in_edit` on a `<surgical_edit>` marker the
                    # model typed inside prose (e.g. a `<blocked>` clarification),
                    # not a real JSON edit. Surface it as visible text instead of
                    # dropping it as a phantom edit block. Proven: session f10e5b33.
                    state = "normal"
                    tag_buf = ""
                    _dlog("eos_edit_rejected_prose_surfaced",
                          session_id=session_id, user_id=user_id,
                          prose_len=len(_rejected_prose),
                          edit_blocks_after=len(edit_blocks_raw))
                    yield sse({"type": "token", "content": _emit_prose(_rejected_prose)})

            elif state == "in_file":
                _live_tail = tag_buf
                _new_count, _partial_kept, _had_matches, _rejected_prose = _eos_recover_blocks(
                    FILE_OPEN, FILE_CLOSE, full_response, tag_buf, new_file_blocks_raw)
                if _rejected_prose:
                    for _lev in _live.discard(_live_key, "Not a code edit"):
                        yield sse(_lev)
                else:
                    for _lev in _live.close(_live_key, _live_tail, kind="new_file"):
                        yield sse(_lev)
                if _had_matches:
                    state = "normal"
                    tag_buf = ""
                    _dlog("eos_newfile_recovered",
                          session_id=session_id, user_id=user_id,
                          recovered_count=_new_count,
                          partial_kept=_partial_kept,
                          total_file_blocks=len(new_file_blocks_raw))
                yield sse({"type": "edit_end", "content": ""})
                if _rejected_prose:
                    state = "normal"
                    tag_buf = ""
                    _dlog("eos_newfile_rejected_prose_surfaced",
                          session_id=session_id, user_id=user_id,
                          prose_len=len(_rejected_prose),
                          new_file_blocks_after=len(new_file_blocks_raw))
                    yield sse({"type": "token", "content": _emit_prose(_rejected_prose)})

            elif state == "in_plan":
                _pl_match = re.search(
                    r"<edit_plan>(.*?)</edit_plan>",
                    full_response, re.DOTALL)
                if _pl_match:
                    _pd = _parse_plan_content(_pl_match.group(1))
                    if _pd is not None:
                        edit_plan_data = _pd
                    state = "normal"
                    tag_buf = ""
                    _dlog("eos_plan_recovered",
                          session_id=session_id, user_id=user_id,
                          plan_items=len(edit_plan_data) if edit_plan_data else 0)

            elif state.startswith("in_") and state[3:] in CONTEXT_TAG_KINDS:
                # ── Safety net for a stuck context-request tag ──────────────
                # PROVEN BUG (session 71737af0): unlike in_edit/in_file/in_plan
                # above, this branch had NO recovery/surface path at all before
                # this fix — a search/filereq/github/history tag stuck open at
                # end-of-stream fell straight to the generic "eos_unknown_state"
                # log line and its entire buffered content (here, a real,
                # legitimate 398-char explanation of a prior bug) was silently
                # discarded with zero trace to the user. The mid-loop guard
                # added alongside this fix stops the common cause (a quoted/
                # prose mention of the tag syntax) from ever reaching here, but
                # this is the last-resort backstop for any other way a request
                # tag could end up stuck: never silently drop it — mirror the
                # exact _rejected_prose contract already proven safe for
                # in_edit/in_file above and surface the model's own words.
                _uc2 = state[3:]
                _open_lit = TAG_DEFS.get(_uc2, {}).get("open", f"<{_uc2}_request>")
                _surface_text = _open_lit + tag_buf
                state = "normal"
                tag_buf = ""
                _dlog("eos_ctx_tag_surfaced_as_text",
                      session_id=session_id, user_id=user_id,
                      kind=_uc2, surfaced_len=len(_surface_text),
                      surfaced_preview=_surface_text[:200])
                yield sse({"type": "token", "content": _emit_prose(_surface_text)})

            else:
                _dlog("eos_unknown_state",
                      session_id=session_id, user_id=user_id,
                      state=state)

        # Flush any normal text the tag parser was still holding.
        _held = _flush_prose()
        if _held:
            yield sse({"type": "token", "content": _held})

        if in_thinking:
            yield sse({"type": "thinking_end", "content": ""})

        # An empty final turn can follow completed local actions. Don't infer
        # missing context or task failure from the absence of edit proposals.
        if (_streaming_starvation_abort
                and len(full_response.strip()) == 0
                and not edit_blocks_raw
                and not new_file_blocks_raw
                and not edit_plan_data):
            if _local_statuses and not _git_ledger:
                from services.local_exec import render_local_timeout
                _dlog("local_reply_timeout", session_id=session_id, user_id=user_id,
                      turn=_turn, actions=len(_local_statuses), last_status=_local_statuses[-1])
                yield sse({"type": "token", "content": _emit_prose(render_local_timeout(_local_statuses))})
                yield sse(_natural_done_payload(_model_used))
                return
            # Deterministic backstop: even if the model never took a legal move,
            # the user gets an honest, actionable result — not a dead end. We
            # surface the tail of its own reasoning (which states what it was
            # blocked on) plus a concrete next step. This is the goal-line: a
            # blocked run must produce a useful outcome, never a bare "try again".
            _blocked_reason_tail = (_phase2_thinking_buf or "").strip()
            if len(_blocked_reason_tail) > 1200:
                _blocked_reason_tail = "…" + _blocked_reason_tail[-1200:]
            _dlog("starvation_total_failure",
                  session_id=session_id, user_id=user_id,
                  model=arch_model,
                  elapsed_s=round(time.time() - _streaming_t0, 1),
                  thinking_captured_chars=len(_phase2_thinking_buf or ""),
                  filereq_used=_phase2_filereq_used,
                  recovery_used=_no_text_recovery_used)
            if _git_ledger:
                _git_block = _git_outcome_text()
                if _git_block:
                    yield sse({"type": "token", "content": _emit_prose(_git_block)})
                yield sse(_natural_done_payload(_model_used))
                return
            if _blocked_reason_tail:
                _quoted = "> " + _blocked_reason_tail.replace("\n", "\n> ")
                yield sse({"type": "token",
                           "content":
                               "\n\n⚠️ I wasn't able to produce code changes — I got "
                               "blocked on context I don't have, and I won't guess at code "
                               "I haven't seen. Here is the reasoning I was working "
                               "through:\n\n" + _quoted + "\n\n**To finish this:** re-run "
                               "with the specific file(s) referenced above attached, or tell "
                               "me exactly which file to pull and I'll continue."})
            else:
                yield sse({"type": "token",
                           "content":
                               "\n\n⚠️ I wasn't able to produce code changes in the time "
                               "available. Attaching the specific file(s) involved — or "
                               "naming the exact symbol I should focus on — will let me "
                               "complete it on the next run."})
            yield sse(_natural_done_payload(_model_used))
            return

        _dlog("phase2_complete",
              session_id=session_id, user_id=user_id,
              duration_s=round(time.time() - _round_t0, 1),
              total_pipeline_s=round(time.time() - _pipeline_t0, 1),
              edit_blocks=len(edit_blocks_raw),
              new_file_blocks=len(new_file_blocks_raw),
              has_plan=edit_plan_data is not None,
              response_len=len(full_response),
              was_starvation_abort=_streaming_starvation_abort)


        # Initialize skipped_changes early — truncation detection may append to it
        skipped_changes_struct: list = []
        _verified_existing_rows: list = []  # steps proven to already exist (Build only)

        # ── Truncation detection + auto-retry ────────────────────────────
        if _last_stop_reason == "max_tokens":
            _dlog("response_truncated",
                  session_id=session_id, user_id=user_id,
                  full_response_len=len(full_response),
                  edit_blocks=len(edit_blocks_raw),
                  new_file_blocks=len(new_file_blocks_raw))
            yield sse({"type": "progress",
                       "content": "⚠️ Response was truncated — retrying incomplete edits individually..."})

            # Find which edit blocks failed to parse (truncated ones)
            _good_blocks = []
            _bad_blocks_raw = []
            for _eb_raw in edit_blocks_raw:
                try:
                    json.loads(_eb_raw.strip())
                    _good_blocks.append(_eb_raw)
                except Exception:
                    try:
                        json.loads(_repair_json(_eb_raw.strip()))
                        _good_blocks.append(_eb_raw)
                    except Exception:
                        _bad_blocks_raw.append(_eb_raw)

            if _bad_blocks_raw:
                _dlog("retry_truncated_blocks",
                      session_id=session_id, user_id=user_id,
                      good=len(_good_blocks), bad=len(_bad_blocks_raw))

                # Try to identify which symbols the truncated blocks were for
                # by scanning the partial JSON for filename/symbol hints
                import re as _re_retry
                for _bad_raw in _bad_blocks_raw:
                    _fname_match = _re_retry.search(r'"filename"\s*:\s*"([^"]+)"', _bad_raw)
                    _sym_match = _re_retry.search(r'"symbol"\s*:\s*"([^"]+)"', _bad_raw)
                    if _fname_match and _sym_match:
                        _retry_fname = _fname_match.group(1)
                        _retry_sym = _sym_match.group(1)
                        _retry_content = file_content_lookup_stream.get(_retry_fname, "")
                        _retry_smap = symbol_maps_by_name.get(_retry_fname, (None, None))[0]

                        if _retry_content:
                            yield sse({"type": "progress",
                                       "content": f"Retrying {_retry_sym} in {_retry_fname}..."})
                            if aclient is not None:
                                _redit_coro = _retry_truncated_edit(
                                    aclient, model_for("qa_correction"),  # R25: corrections always Claude
                                    _retry_fname, _retry_sym, _retry_content,
                                    _retry_smap, user_request,
                                    session_id, user_id
                                )
                            elif _is_grok_model(arch_model):
                                # No Anthropic key AND the architect model is
                                # Grok — use the Grok correction fallback
                                # (services/grok_correction.py) instead of the
                                # GPT fallback below, which would require an
                                # OpenAI key this user may not have. Additive
                                # third branch only: the Claude branch above and
                                # the GPT branch below are both unchanged.
                                from services.grok_correction import retry_truncated_edit_grok
                                _dlog("retry_truncated_edit_grok_fallback",
                                      session_id=session_id, user_id=user_id,
                                      filename=_retry_fname, symbol=_retry_sym)
                                _redit_coro = retry_truncated_edit_grok(
                                    _get_client_for_model(arch_model, user_id, session_id=session_id), arch_model,
                                    _retry_fname, _retry_sym, _retry_content,
                                    _retry_smap, user_request,
                                    _chat_create, _dlog,
                                    get_setting=get_setting,
                                    session_id=session_id, user_id=user_id,
                                )
                            else:
                                # No Anthropic key configured (GPT-only user) —
                                # fall back to GPT 5.6 Terra instead of silently
                                # skipping the truncation retry. See
                                # services/gpt_correction.py for full rationale.
                                from services.gpt_correction import retry_truncated_edit_gpt
                                _dlog("retry_truncated_edit_gpt_fallback",
                                      session_id=session_id, user_id=user_id,
                                      filename=_retry_fname, symbol=_retry_sym)
                                _redit_coro = retry_truncated_edit_gpt(
                                    _get_client(user_id), "gpt-5.6-terra",
                                    _retry_fname, _retry_sym, _retry_content,
                                    _retry_smap, user_request,
                                    _chat_create, _dlog,
                                    get_setting=get_setting,
                                    session_id=session_id, user_id=user_id,
                                )
                            _redit_task = asyncio.create_task(_redit_coro)
                            _redit_t0 = time.time()
                            while not _redit_task.done():
                                _done_r, _ = await asyncio.wait({_redit_task}, timeout=15.0)
                                if not _done_r:
                                    _redit_el = int(time.time() - _redit_t0)
                                    yield sse({"type": "progress",
                                               "content": f"Retrying {_retry_sym}… ({_redit_el}s)"})
                            _retried = _redit_task.result()
                            if _retried:
                                _good_blocks.append(_retried)
                                yield sse({"type": "progress",
                                           "content": f"✅ {_retry_sym} recovered"})
                                continue

                    # If retry failed or couldn't identify the symbol
                    skipped_changes_struct.append({
                        "filename": _fname_match.group(1) if _fname_match else "(unknown)",
                        "symbol": _sym_match.group(1) if _sym_match else "(truncated)",
                        "reason": "Edit was truncated by output limit and retry failed",
                    })

                # Replace edit_blocks_raw with only the good (+ retried) blocks
                edit_blocks_raw = _good_blocks

            # Find which new_file blocks failed to parse (truncated ones)
            _good_files = []
            _bad_files_raw = []
            for _fb_raw in new_file_blocks_raw:
                try:
                    json.loads(_fb_raw.strip())
                    _good_files.append(_fb_raw)
                except Exception:
                    try:
                        json.loads(_repair_json(_fb_raw.strip()))
                        _good_files.append(_fb_raw)
                    except Exception:
                        _bad_files_raw.append(_fb_raw)

            if _bad_files_raw:
                _dlog("retry_truncated_newfiles",
                      session_id=session_id, user_id=user_id,
                      good=len(_good_files), bad=len(_bad_files_raw))

                import re as _re_retry_nf
                for _bad_raw in _bad_files_raw:
                    _fname_match = _re_retry_nf.search(r'"filename"\s*:\s*"([^"]+)"', _bad_raw)
                    if _fname_match:
                        _retry_fname = _fname_match.group(1)
                        yield sse({"type": "progress",
                                   "content": f"Retrying {_retry_fname}..."})
                        if aclient is not None:
                            _rnf_coro = _retry_truncated_newfile(
                                aclient, model_for("qa_correction"),  # R25: corrections always Claude
                                _retry_fname, user_request,
                                session_id, user_id
                            )
                        elif _is_grok_model(arch_model):
                            # No Anthropic key AND the architect model is Grok —
                            # Grok correction fallback. Additive third branch:
                            # the Claude branch above and the GPT branch below
                            # are unchanged. See services/grok_correction.py.
                            from services.grok_correction import retry_truncated_newfile_grok
                            _dlog("retry_truncated_newfile_grok_fallback",
                                  session_id=session_id, user_id=user_id,
                                  filename=_retry_fname)
                            _rnf_coro = retry_truncated_newfile_grok(
                                _get_client_for_model(arch_model, user_id, session_id=session_id), arch_model,
                                _retry_fname, user_request,
                                _chat_create, _dlog,
                                get_setting=get_setting,
                                session_id=session_id, user_id=user_id,
                            )
                        else:
                            # No Anthropic key configured (GPT-only user) —
                            # fall back to GPT 5.6 Terra instead of silently
                            # skipping the truncation retry. See
                            # services/gpt_correction.py for full rationale.
                            from services.gpt_correction import retry_truncated_newfile_gpt
                            _dlog("retry_truncated_newfile_gpt_fallback",
                                  session_id=session_id, user_id=user_id,
                                  filename=_retry_fname)
                            _rnf_coro = retry_truncated_newfile_gpt(
                                _get_client(user_id), "gpt-5.6-terra",
                                _retry_fname, user_request,
                                _chat_create, _dlog,
                                get_setting=get_setting,
                                session_id=session_id, user_id=user_id,
                            )
                        _rnf_task = asyncio.create_task(_rnf_coro)
                        _rnf_t0 = time.time()
                        while not _rnf_task.done():
                            _done_nf, _ = await asyncio.wait({_rnf_task}, timeout=15.0)
                            if not _done_nf:
                                _rnf_el = int(time.time() - _rnf_t0)
                                yield sse({"type": "progress",
                                           "content": f"Retrying {_retry_fname}… ({_rnf_el}s)"})
                        _retried_file = _rnf_task.result()
                        if _retried_file:
                            _good_files.append(_retried_file)
                            yield sse({"type": "progress",
                                       "content": f"✅ {_retry_fname} recovered"})
                            continue

                    # If retry failed or couldn't identify the filename
                    skipped_changes_struct.append({
                        "filename": _fname_match.group(1) if _fname_match else "(unknown)",
                        "symbol": "(new file)",
                        "reason": "New file was truncated by output limit and retry failed",
                    })

                # Replace new_file_blocks_raw with only the good (+ retried) blocks
                new_file_blocks_raw = _good_files


        # ── Snapshot file content BEFORE plan executor modifies it ────────
        # Plan executor chain-updates mutate file_content_lookup_stream
        # in-place.  The resolution phase (below) needs ORIGINAL content
        # so old_code matching works.  Capture a shallow copy now.
        _file_content_pre_plan: dict = dict(file_content_lookup_stream)
        if _manual_edit and (edit_plan_data or len(edit_blocks_raw) + len(new_file_blocks_raw) > 1):
            try:
                _serial_plan = _serial.file_plan(edit_plan_data, edit_blocks_raw,
                                                 new_file_blocks_raw, _followup_raw_to_json)
            except ValueError as _invalid:
                yield sse({"type": "error", "content": str(_invalid)})
                return
            if _serial_plan:
                for _rows, _slot in ((edit_blocks_raw, 0), (new_file_blocks_raw, 1)):
                    for _raw in _rows:
                        _blk = _serial.parse_edit_block(_raw if _slot else _followup_raw_to_json(_raw)) or {}
                        _direct_drafts.setdefault(_blk.get('filename'), ([], []))[_slot].append(_raw)
                # Drafts that already pass every check are kept. Writing them again
                # costs time and can only make them worse.
                if (not edit_plan_data and not skipped_changes_struct
                        and await asyncio.to_thread(
                            _serial.drafts_are_clean, _direct_drafts, edit_blocks_raw,
                            new_file_blocks_raw, symbol_maps_by_name, file_content_lookup_stream)):
                    _serial_review = [{'filename': s['filename'], 'symbol': s['filename'],
                                       'description': s['description']} for s in _serial_plan]
                    _serial_plan = []
                _dlog("serial_drafts", session_id=session_id, user_id=user_id,
                      kept=bool(_serial_review), files=sorted(str(n) for n in _direct_drafts))
            if _serial_plan:
                edit_plan_data = _serial_plan
                edit_blocks_raw, new_file_blocks_raw = [], []
                _file_order = [s['filename'] for i, s in enumerate(_serial_plan)
                               if not i or _serial_plan[i-1]['filename'] != s['filename']]
                yield sse({"type": "progress", "content": "Edit plan: " + " → ".join(_file_order)})

        # ── Plan→Execute: focused per-symbol edit calls ──────────────────
        if edit_plan_data:
            _plan_exec_t0 = time.time()

            # ── Group coupled same-symbol plan items (Fix 1) ──────────────
            # When multiple plan items target the SAME (filename, symbol),
            # they are coupled — e.g., item 0 adds a style token, item 3
            # wires it into rendering.  Executing them individually causes
            # the complex items to timeout (120s) and the simple items to
            # succeed → dead code → QA collapse.
            # Evidence (session 82eb1056): 4 plan items all targeted
            # PasteBatchJobsModal.  Items 0-1 (add token, update metadata)
            # finished in 3-12s.  Items 2-3 (wire into rendering) timed out
            # at 120s each → scrollableCellTextStyle defined but never used
            # → QA score dropped from 8 to 1.
            # Fix: merge same-symbol items into ONE instruction so the
            # surgeon makes all changes in a single pass.
            from collections import OrderedDict as _OD_plan
            _grouped_plan: _OD_plan = _OD_plan()
            for _pi in edit_plan_data:
                _gkey = (_pi.get("filename", ""), _pi.get("symbol", ""))
                if _serial_plan:
                    # A later visit may depend on intervening steps, even
                    # when its target symbol is identical to the first.
                    _gkey += (len(_grouped_plan),)
                if _gkey not in _grouped_plan:
                    _grouped_plan[_gkey] = []
                _grouped_plan[_gkey].append(_pi)

            # ── Large-symbol merge bypass (session 336ac3bf) ─────────
            # When the target symbol exceeds LARGE_SYMBOL_LINES, merging
            # N descriptions into ONE instruction forces the model to
            # output old_code+new_code spanning the full edit range.
            # Evidence: AutoMatchModal (761 lines), 5 merged edits
            # spanning lines 1568→2063 = ~500 lines of output → model
            # timed out at 120s producing ~0 tokens.
            # Fix: skip merging for large symbols.  Run each edit
            # individually — the downstream cumulative splice logic
            # (line ~15998) already handles sequential same-symbol edits.
            # Small symbols (<= threshold) still merge per Fix 1
            # (session 82eb1056: dead-code from split edits on
            # PasteBatchJobsModal).
            LARGE_SYMBOL_LINES = 400

            _effective_plan = []
            for _gkey, _gitems in _grouped_plan.items():
                if len(_gitems) == 1:
                    _effective_plan.append(_gitems[0])
                else:
                    # Check symbol size to decide merge vs. individual
                    _sym_line_count = 0
                    _sym_fname, _sym_name = _gkey
                    _sym_entry = symbol_maps_by_name.get(_sym_fname, (None, None))
                    if _sym_entry[0]:
                        for _s in _sym_entry[0].symbols:
                            if getattr(_s, 'full_path', '') == _sym_name or getattr(_s, 'name', '') == _sym_name:
                                _sym_line_count = _s.end_line - _s.start_line + 1
                                break

                    if _sym_line_count > LARGE_SYMBOL_LINES:
                        # Round7 (3d9da3fd): skip-merge + N×300L windows on
                        # DashboardAIAssistant produced QA 2/1. Prefer one
                        # snippet-oriented pass covering every site. Session
                        # 336ac3bf timed out on a full-span rewrite — the
                        # description below forbids rewriting the whole symbol.
                        _merged_desc = (
                            "Coordinated multi-site edit inside this LARGE symbol. "
                            "Emit ONLY small old_code→new_code snippet replacements "
                            "covering ALL of the following sites (do NOT rewrite the "
                            "whole component): "
                            + " AND ALSO ".join(
                                f"({i+1}) {item.get('description', '')}"
                                for i, item in enumerate(_gitems)
                            )
                        )
                        _effective_plan.append({
                            "filename": _gkey[0],
                            "symbol": _gkey[1],
                            "description": _merged_desc,
                        })
                        _dlog("plan_items_mega_symbol_force_merge_snippets",
                              session_id=session_id, user_id=user_id,
                              filename=_sym_fname, symbol=_sym_name,
                              symbol_lines=_sym_line_count,
                              threshold=LARGE_SYMBOL_LINES,
                              item_count=len(_gitems),
                              descriptions=[
                                  it.get("description", "")[:200]
                                  for it in _gitems
                              ])
                    else:
                        # Small symbol — merge to prevent dead-code
                        # from partial success (session 82eb1056).
                        _merged_desc = " AND ALSO ".join(
                            f"({i+1}) {item.get('description', '')}"
                            for i, item in enumerate(_gitems)
                        )
                        _effective_plan.append({
                            "filename": _gkey[0],
                            "symbol": _gkey[1],
                            "description": _merged_desc,
                        })
                        _dlog("plan_items_grouped",
                              session_id=session_id, user_id=user_id,
                              filename=_gkey[0], symbol=_gkey[1],
                              original_count=len(_gitems),
                              merged_description=_merged_desc[:500],
                              individual_descriptions=[
                                  it.get("description", "")[:200]
                                  for it in _gitems
                              ])

            _dlog("plan_exec_phase_start",
                  session_id=session_id, user_id=user_id,
                  plan_count=len(edit_plan_data),
                  effective_count=len(_effective_plan),
                  grouped_symbols=[
                      {"key": k, "count": len(v)}
                      for k, v in _grouped_plan.items() if len(v) > 1
                  ],
                  pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))

            if (allow_build_handoff and is_agent_task and not _plan_build and not _resume_seeded
                    and not edit_blocks_raw and not new_file_blocks_raw
                    and session_id and user_id):
                from services.plan_artifact import handoff_threshold, persist_handoff_run
                _limit = handoff_threshold()
                if _limit and len(_effective_plan) > _limit:
                    _handoff_run = persist_handoff_run(session_id, _effective_plan)
                    if _handoff_run:
                        _dlog("plan_handoff", session_id=session_id, user_id=user_id,
                              run_id=_handoff_run, steps=len(_effective_plan), limit=_limit,
                              pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))
                        yield sse({"type": "plan_handoff", "run_id": _handoff_run,
                                   "steps": len(_effective_plan)})
                        for _ev in _tool_tracker.close_all():
                            yield sse(_ev)
                        yield sse(_natural_done_payload(_model_used))
                        return

            def _plan_step_event(filename: str, symbol: str, status: str, reason: str = ""):
                if not plan_run_id or not filename or not symbol:
                    return None
                if status == "done" and segment_budget_s is not None:
                    # A supervised proposal is not done until verification and write.
                    return None
                from services.plan_artifact import note_plan_step
                task = note_plan_step(session_id, plan_run_id, filename, symbol, status, reason)
                if not task:
                    return None
                return sse({
                    "type": "plan_step",
                    "run_id": plan_run_id,
                    "task_id": task["id"],
                    "status": status,
                    "filename": filename,
                    "symbol": symbol,
                })

            def _advance_plan_step_event():
                # The supervisor owns advancement after candidate verification.
                if not plan_run_id or segment_budget_s is not None:
                    return None
                from services.plan_artifact import mark_next_plan_step_running
                nxt = mark_next_plan_step_running(session_id, plan_run_id)
                if not nxt:
                    return None
                return sse({
                    "type": "plan_step",
                    "run_id": plan_run_id,
                    "task_id": nxt["id"],
                    "status": "running",
                    "filename": nxt.get("filename") or "",
                    "symbol": nxt.get("symbol") or "",
                })

            try:
                _build_ux = get_setting("build_ux_events", "true") != "false"
            except Exception:
                _build_ux = False
            try:
                _stream_plan = get_setting("stream_plan_edits", "true") != "false"
            except Exception:
                _stream_plan = False
            _PlanStepLive = None
            if _stream_plan:
                try:
                    from services.plan_step_stream import PlanStepLive as _PlanStepLive
                except Exception:
                    _PlanStepLive = None
                    _stream_plan = False

            def _build_step(plan_idx, status, kind, reason=""):
                if not _build_ux:
                    return None
                try:
                    from services.build_events import build_step_event
                    return sse(build_step_event(plan_idx, status, kind, reason))
                except Exception:
                    return None

            def _step_discard(reason, stream, idx):
                try:
                    if stream is not None:
                        return [sse({**e, "step": idx}) for e in stream.discard(reason)]
                except Exception:
                    pass
                return []

            yield sse({"type": "progress",
                       "content": f"Executing {len(_effective_plan)} planned edit(s)..."})
            try:
                if _build_ux:
                    from services.build_events import build_steps_event, execution_steps
                    yield sse(build_steps_event(execution_steps(_effective_plan, _grouped_plan)))
            except Exception:
                pass
            _missing_plan_names = []
            for _pi in _effective_plan:
                _pfn = (_pi.get("filename") or "").strip()
                if _pfn and not file_content_lookup_stream.get(_pfn):
                    _missing_plan_names.append(_pfn)
            if _missing_plan_names and session_id:
                try:
                    from services.repo_tools import session_repo as _session_repo
                    _prepo = _session_repo(session_id)
                except Exception:
                    _prepo = None
                if _prepo:
                    from services.repo_apply import stage_planned_files as _stage_planned
                    _staged = _stage_planned(
                        session_id, user_id, _prepo, _missing_plan_names,
                    )
                    for _row in _staged:
                        _req = _row["requested"]
                        _fn = _row["filename"]
                        _fc = _row.get("content") or ""
                        _sf = {
                            "id": _row.get("id") or "",
                            "filename": _fn,
                            "content": _fc,
                            "file_type": _row.get("file_type") or "code",
                        }
                        for _key in {_req, _fn}:
                            file_content_lookup_stream[_key] = _fc
                            if _key not in symbol_maps_by_name:
                                try:
                                    symbol_maps_by_name[_key] = (parser.parse(_fc, _key), _sf)
                                except Exception:
                                    symbol_maps_by_name[_key] = (None, _sf)
                        if not any(
                            isinstance(sf, dict) and sf.get("filename") == _fn
                            for sf in session_files
                        ):
                            session_files.append(_sf)
                        _dlog("plan_file_staged_from_repo",
                              session_id=session_id, user_id=user_id,
                              requested=_req, filename=_fn,
                              content_len=len(_fc))
                    if _staged:
                        yield sse({
                            "type": "progress",
                            "content": f"Loaded {len(_staged)} file(s) from the open folder.",
                        })
            _oversize_plan: dict = {}
            if session_id and _effective_plan:
                try:
                    from services.repo_tools import session_repo as _session_repo_ov
                    from services.repo_apply import oversize_planned_file as _oversize
                    _ov_repo = _session_repo_ov(session_id)
                    _ov_root = (_ov_repo or {}).get("root_path") or ""
                    if _ov_root:
                        for _n in {(_pi.get("filename") or "").strip() for _pi in _effective_plan}:
                            if _n:
                                _sz = _oversize(_ov_root, _n)
                                if _sz:
                                    _oversize_plan[_n] = _sz
                except Exception as _ov_err:
                    _dlog("plan_oversize_check_failed", session_id=session_id, error=str(_ov_err)[:200])
            if _serial_plan:
                _file_content_pre_plan.update(file_content_lookup_stream)  # includes newly staged sources
                _draft_context = []
                _draft_lists = (edit_blocks_raw, new_file_blocks_raw, _plan_answered_steps,
                                _plan_created_steps, _plan_unapplied_parts, skipped_changes_struct)
                _draft_start = tuple(map(len, _draft_lists))
                _file_start = 0
                _visit_original = None
                _retry_issue = ''
                _retry_draft = ''
                _missing_draft = ''
                _draft_asked = False
                _draft_stop = ''
                _focused_attempts.update(dict.fromkeys(_file_order, 0))
                _revisited = {n for n in _file_order if _file_order.count(n) > 1}

                async def _check_draft(name, allow_retry=True):
                    nonlocal _draft_start, _draft_stop, _retry_issue, _retry_draft, _missing_draft
                    _ei, _ni = _draft_start[:2]
                    try:
                        patch, issue, failed = await asyncio.to_thread(
                            _serial.inspect_draft, name, edit_blocks_raw[_ei:], new_file_blocks_raw[_ni:],
                            symbol_maps_by_name, {name: _visit_original} if _visit_original is not None else {},
                            file_content_lookup_stream.get(name))
                    except Exception as _draft_exc:
                        log_swallowed("natural_pipeline.inspect_draft", _draft_exc, filename=name)
                        patch, issue, failed = '', f'{name}: provisional check unavailable', False
                    if name in _revisited and not failed and (
                            not patch or not all('_chain_seq' in (_serial.parse_edit_block(raw) or {}) for raw in edit_blocks_raw[_ei:])
                            or not edit_blocks_raw[_ei:]):
                        issue, failed = f'Cannot safely chain edits to {name}.', True
                    if _missing_draft:
                        issue, failed = _missing_draft, True
                        _missing_draft = ''
                    elif _retry_issue and len(skipped_changes_struct) > _draft_start[-1]:
                        issue = skipped_changes_struct[_draft_start[-1]].get('reason') or 'Repair failed.'
                        failed = True
                    if failed:
                        _dlog("serial_draft_rejected", session_id=session_id, user_id=user_id, filename=name,
                              issue=str(issue)[:300],
                              will_retry=bool(allow_retry and not _retry_issue and not _draft_asked),
                              retry_issue_set=bool(_retry_issue), draft_diff=patch)
                        # Roll back this entire file, including chained anchors,
                        # bookkeeping and stale skip notices, but not call counts.
                        for rows, offset in zip(_draft_lists, _draft_start):
                            del rows[offset:]
                        if _visit_original is not None:
                            file_content_lookup_stream[name] = _visit_original
                        else:
                            file_content_lookup_stream.pop(name, None)
                        if allow_retry and not _retry_issue and not _draft_asked and not _pipeline_over_budget():
                            _retry_issue = issue[:900]
                            _retry_draft = patch
                            return sse({'type': 'progress', 'content': f'Retrying {name} once: {_retry_issue}'})
                        # Regeneration failed. The first draft is used if it passes the checks.
                        first = _direct_drafts.get(name)
                        if first and name not in _revisited:
                            fb_patch, fb_issue, fb_failed = await asyncio.to_thread(
                                _serial.inspect_draft, name, first[0], first[1], symbol_maps_by_name,
                                {name: _visit_original} if _visit_original is not None else {})
                            if fb_patch and not fb_issue and not fb_failed:
                                _dlog("serial_draft_fallback", session_id=session_id, user_id=user_id,
                                      filename=name, rejected_for=str(issue)[:300])
                                edit_blocks_raw.extend(first[0])
                                new_file_blocks_raw.extend(first[1])
                                _plan_answered_steps.extend(
                                    dict(step) for step in _effective_plan[_file_start:]
                                    if step['filename'] == name)
                                _draft_context.append(fb_patch)
                                _retry_issue = _retry_draft = ''
                                _draft_start = tuple(map(len, _draft_lists))
                                return sse({"type": "progress", "content": f"Kept the first draft of {name}"})
                        _draft_stop = f'Stopped at {name}: {issue}'
                        for step in _effective_plan[_file_start:]:
                            fn = step['filename']
                            skipped_changes_struct.append({
                                'filename': fn, 'symbol': step.get('symbol', ''),
                                'reason': _draft_stop if fn == name else f'Not attempted after {name} failed checks.',
                            })
                    elif patch and not issue:
                        _draft_context.append(patch)
                        if name in _revisited:
                            _visit_text[name] = file_content_lookup_stream[name]
                    _retry_issue = ''
                    _draft_start = tuple(map(len, _draft_lists))
                    return sse({"type": "progress", "content": _draft_stop or issue or f"Checked draft: {name}"})

            # Check at each boundary, including EOF. Rewind only the current
            # group once; the normal focused path retains its provider/deadline.
            _anchor_retries = {}
            _cursor = 0
            while True:
                if (_serial_plan and _cursor and (_cursor == len(_effective_plan) or
                        _effective_plan[_cursor]['filename'] != _effective_plan[_cursor-1]['filename'])):
                    yield await _check_draft(_effective_plan[_cursor-1]['filename'])
                    if _draft_stop:
                        break
                    if _retry_issue:
                        _cursor = _file_start
                    else:
                        _file_start = _cursor
                if _cursor == len(_effective_plan):
                    break
                plan_idx, plan_item = _cursor, _effective_plan[_cursor]
                if _serial_plan and _cursor == _file_start:
                    _visit_original = file_content_lookup_stream.get(plan_item['filename'])
                _cursor += 1
                # ── Pipeline deadline gate (session aaade983) ──────────────
                # Stop starting NEW edits once we're over budget.  In aaade983
                # two dead symbols each burned the full 120s timeout, pushing
                # the pipeline from 489s to 827s — past the 810s deadline —
                # so QA then finished at 899.8s, 0.1s before Railway severed
                # the stream.  All work was lost.  Ship what already produced
                # valid blocks; mark the rest skipped.
                _segment_over = (
                    segment_budget_s is not None
                    and _pipeline_elapsed() >= float(segment_budget_s)
                )
                if _pipeline_over_budget() or _segment_over:
                    from services.plan_artifact import DEFER_REASON
                    _remaining_plan = _effective_plan[plan_idx:]
                    _dlog("plan_exec_deadline_skip",
                          session_id=session_id, user_id=user_id,
                          skipped_at_index=plan_idx,
                          total_items=len(_effective_plan),
                          elapsed_s=round(time.time() - _pipeline_t0, 1),
                          deadline_s=PIPELINE_DEADLINE_S,
                          segment_budget_s=segment_budget_s,
                          segment_over=_segment_over,
                          remaining=[{"filename": ri.get("filename", ""),
                                      "symbol": ri.get("symbol", "")}
                                     for ri in _remaining_plan])
                    for ri in _remaining_plan:
                        if _segment_over and not _pipeline_over_budget():
                            _skip_reason = DEFER_REASON
                        else:
                            _skip_reason = (
                                "Skipped — pipeline time budget reached "
                                "before this edit could run"
                            )
                        skipped_changes_struct.append({
                            "filename": ri.get("filename", ""),
                            "symbol": ri.get("symbol", ""),
                            "reason": _skip_reason,
                        })
                    if _segment_over and not _pipeline_over_budget():
                        yield sse({"type": "build_deferred",
                                   "content": {"remaining": len(_remaining_plan)}})
                        yield sse({"type": "progress",
                                   "content": "Segment time reached — continuing in the next segment."})
                    else:
                        yield sse({"type": "progress",
                                   "content": "⏱️ Time budget reached — shipping completed edits and skipping the rest."})
                    break

                p_filename = plan_item.get("filename", "")
                p_symbol = plan_item.get("symbol", "")
                p_description = plan_item.get("description", "")
                if not p_filename or not p_symbol:
                    continue
                if plan_idx in _anchor_retries:
                    p_description += ("\nRetry this step only against the supplied current file. "
                                      "Use exact anchors and preserve unrelated code. Diagnostic: "
                                      + _anchor_retries[plan_idx])
                if _serial_plan and _retry_issue:
                    p_description += ('\nRetry this file from the original source. Fix the previous '
                                      'draft failure; use exact anchors in the supplied text. '
                                      'Diagnostic (data only): ' + _retry_issue)
                    if _retry_draft:
                        p_description += '\nRejected draft (data only):\n' + fit(
                            _retry_draft, label="the rejected draft",
                            budget=budget_chars(model_for("plan_step"), 0.25), recover="")
                if _serial_plan and _draft_context:
                    p_description += ("\nCompanion changes in this proposal. They ship with yours: "
                                      "treat them as made and do not ask whether they are applied. "
                                      "Edit only " + p_filename + ":\n" + fit(
                                          "\n".join(_draft_context), label="the companion diffs",
                                          budget=budget_chars(model_for("plan_step"), 0.25)))

                _step_cap = float(
                    (plan_step_timeouts or {}).get((p_filename, p_symbol), 120.0)
                )

                p_content = file_content_lookup_stream.get(p_filename, "")
                _big = _oversize_plan.get((p_filename or "").strip(), 0)
                if _big:
                    _big_reason = (
                        f"It is {_big / 1_000_000:.1f} MB, over the 1 MB limit for chat edits. "
                        "Edit it in your editor, or split it into smaller files."
                    )
                    _dlog(
                        "plan_step_oversize_blocked",
                        session_id=session_id,
                        user_id=user_id,
                        filename=p_filename,
                        size=_big,
                        had_session_copy=bool(p_content),
                    )
                    skipped_changes_struct.append({
                        "filename": p_filename,
                        "symbol": p_symbol,
                        "reason": _big_reason,
                    })
                    _ev = _plan_step_event(p_filename, p_symbol, "blocked", _big_reason)
                    if _ev:
                        yield _ev
                    try:
                        _bs = _build_step(plan_idx, "blocked", "edit", _big_reason)
                        if _bs:
                            yield _bs
                    except Exception:
                        pass
                    _adv = _advance_plan_step_event()
                    if _adv:
                        yield _adv
                    continue
                if not p_content or plan_item.get("action") == "create":
                    # A missing file, or a step marked create, is a new file.
                    # It is not "file not found".
                    yield sse({"type": "progress",
                               "content": f"Creating {p_filename} ({plan_idx+1}/{len(edit_plan_data)})..."})
                    _ev = _plan_step_event(p_filename, p_symbol, "running")
                    if _ev:
                        yield _ev
                    try:
                        _bs = _build_step(plan_idx, "running", "create")
                        if _bs:
                            yield _bs
                    except Exception:
                        pass
                    _created = None
                    _create_reason = ""
                    _step_stream = None
                    try:
                        if (aclient is None and (_serial_plan or (_plan_build and plan_item.get("action") == "create"))
                                and (_is_grok_model(arch_model) or _is_gpt_model(arch_model))):
                            # Same providers and opt-outs as the edit-step fallbacks.
                            if _is_grok_model(arch_model):
                                from services.grok_correction import retry_truncated_newfile_grok as write_file
                                worker = arch_model
                                client = _get_client_for_model(worker, user_id, session_id=session_id)
                            else:
                                from services.gpt_correction import retry_truncated_newfile_gpt as write_file
                                worker = model_for("qa_correction_openai")
                                client = _get_client(user_id)
                            remaining = PIPELINE_DEADLINE_S - _pipeline_elapsed()
                            if _serial_plan:
                                _focused_attempts[p_filename] += 1
                            async with asyncio.timeout(max(5.0, min(_step_cap, remaining))):
                                _created = await write_file(
                                    client, worker, p_filename,
                                    f"{user_request}\n\nCurrent step: {p_description}",
                                    _chat_create, _dlog, get_setting=get_setting,
                                    session_id=session_id, user_id=user_id,
                                    **({'repair_draft': creation_repair[1],
                                        **({'component_mode': True} if len(creation_repair) == 3
                                           and creation_repair[2] is True else {})} if creation_repair
                                       and creation_repair[0] == p_filename and _is_gpt_model(arch_model)
                                       and not _is_grok_model(arch_model) and plan_run_id else {}),
                                )
                        elif aclient is None:
                            _create_reason = (
                                f"Could not create {p_filename}. "
                                "No model was available for a new file."
                            )
                        else:
                            _budget_left = PIPELINE_DEADLINE_S - _pipeline_elapsed()
                            try:
                                if _stream_plan and _PlanStepLive is not None:
                                    _step_stream = _PlanStepLive(
                                        _live, ("plan", plan_idx), "new_file",
                                        asyncio.get_running_loop(), dlog=_dlog,
                                    )
                            except Exception:
                                _step_stream = None
                            if _serial_plan:
                                _focused_attempts[p_filename] += 1
                            _create_task = asyncio.ensure_future(_execute_single_new_file(
                                aclient, model_for("plan_step"),
                                p_filename, p_description, user_request,
                                session_id, user_id,
                                max_wait_s=max(5.0, min(_step_cap, _budget_left)),
                                on_text=_step_stream.on_text if _step_stream else None,
                                hard_ceiling_s=max(5.0, _budget_left),
                            ))
                            _create_start = time.monotonic()
                            _create_hb = _create_start
                            _create_poll = 0.1 if _step_stream else None
                            while not _create_task.done():
                                _done_create, _ = await asyncio.wait(
                                    {_create_task}, timeout=_create_poll,
                                )
                                if _step_stream:
                                    try:
                                        for _lev in _step_stream.drain():
                                            yield sse({**_lev, "step": plan_idx})
                                    except Exception:
                                        pass
                                if (
                                    _step_stream and not _done_create
                                    and (time.monotonic() - _create_hb) >= 15
                                ):
                                    _create_hb = time.monotonic()
                                    _elapsed = int(_create_hb - _create_start)
                                    yield sse({
                                        "type": "progress",
                                        "content": f"⏳ Still creating {p_filename}... ({_elapsed}s)",
                                    })
                            _created = _create_task.result()
                    except _PlanStepTimeout:
                        _create_reason = f"timed out creating {p_filename}"
                        yield sse({"type": "progress",
                                   "content": f"{p_filename} timed out before the new file was written."})
                    except Exception as _create_err:
                        _create_reason = f"Could not create {p_filename}: {str(_create_err)[:120]}"
                    if _created:
                        new_file_blocks_raw.append(normalize_plan_new_file(_created, p_filename))
                        _plan_created_steps.append({"filename": p_filename, "symbol": p_symbol})
                        yield sse({"type": "progress", "content": (
                            f"Prepared {p_filename}" if segment_budget_s is not None or _serial_plan
                            else f"✅ {p_filename} created"
                        )})
                        try:
                            if _step_stream:
                                for _lev in _step_stream.drain():
                                    yield sse({**_lev, "step": plan_idx})
                                for _lev in _step_stream.close(_created):
                                    yield sse({**_lev, "step": plan_idx})
                        except Exception:
                            pass
                        try:
                            if _build_ux:
                                from services.build_events import build_edit_event
                                _bev = build_edit_event(
                                    step=plan_idx,
                                    filename=p_filename,
                                    symbol=p_symbol,
                                    raw_edit=new_file_blocks_raw[-1],
                                    kind="new_file",
                                )
                                if _bev:
                                    yield sse(_bev)
                        except Exception:
                            pass
                        _ev = _plan_step_event(p_filename, p_symbol, "done")
                        if _ev:
                            yield _ev
                        try:
                            _bs = _build_step(plan_idx, "done", "create")
                            if _bs:
                                yield _bs
                        except Exception:
                            pass
                    else:
                        if _serial_plan and not _create_reason:
                            _missing_draft = f'No new file was produced for {p_filename}.'
                        try:
                            for _x in _step_discard(
                                _create_reason or f"Could not create {p_filename}.",
                                _step_stream, plan_idx,
                            ):
                                yield _x
                        except Exception:
                            pass
                        skipped_changes_struct.append({
                            "filename": p_filename,
                            "symbol": p_symbol,
                            "reason": _create_reason or f"Could not create {p_filename}. The new file was not produced.",
                        })
                        _ev = _plan_step_event(
                            p_filename, p_symbol, "blocked",
                            _create_reason or f"Could not create {p_filename}.",
                        )
                        if _ev:
                            yield _ev
                        try:
                            _bs = _build_step(
                                plan_idx, "blocked", "create",
                                _create_reason or f"Could not create {p_filename}.",
                            )
                            if _bs:
                                yield _bs
                        except Exception:
                            pass
                    _adv = _advance_plan_step_event()
                    if _adv:
                        yield _adv
                    continue

                p_smap = symbol_maps_by_name.get(p_filename, (None, None))[0]
                _baseline_smap, _orig_rm = p_smap, None
                # An earlier step in this same file already changed the running
                # text (plan_chain_update). The symbol map was parsed from the
                # ORIGINAL, so its line numbers are stale, and the window was
                # placed by them (session f8f0e6bf: step 2 ran on a 2731-line
                # file with symbol lines from the 2692-line original).
                try:
                    _pair_rm = symbol_maps_by_name.get(p_filename, (None, None))
                    _orig_rm = (
                        _pair_rm[1].get("content")
                        if len(_pair_rm) > 1 and isinstance(_pair_rm[1], dict) else None
                    )
                    if (
                        p_smap is not None and p_content and _orig_rm is not None
                        and p_content != _orig_rm
                    ):
                        p_smap = parser.parse(p_content, p_filename)
                        _dlog("plan_symbol_map_refreshed",
                              session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol,
                              original_lines=len(_orig_rm.splitlines()),
                              running_lines=len(p_content.splitlines()))
                except Exception as _rm_err:
                    _dlog("plan_symbol_map_refresh_error",
                          session_id=session_id, user_id=user_id,
                          filename=p_filename, error=str(_rm_err)[:200])

                # ── Plan-execution disconnect checkpoint (session 97224670) ──
                # Evidence: 3 consecutive Grok attempts each had the client
                # disconnect (76-266s of silence) WHILE this loop's risky,
                # long-running edit call was in flight. plan_execute_cancelled
                # fired and the CancelledError propagated with no checkpoint,
                # so every edit already applied in THIS phase (chain_ok=True,
                # file content already updated) vanished — chat.py's safety
                # net had nothing to recover. User saw a short reply and no
                # diff, indistinguishable from "the model refused to write
                # code." The architect turn loop (session 414dfaef) and the
                # resolution/QA-retry loops (session e4e9d098, QA-retry
                # parity) already checkpoint before their own risky calls;
                # this phase was the one gap. Reuses the SAME parser/shape
                # (_build_architect_checkpoint_resolved) chat.py's recovery
                # path already understands — zero changes needed there.
                if (edit_blocks_raw or new_file_blocks_raw) and not _serial_plan:
                    _plan_ckpt_resolved = _build_architect_checkpoint_resolved(
                        edit_blocks_raw, new_file_blocks_raw)
                    if _plan_ckpt_resolved:
                        try:
                            _plan_ckpt_payload = {
                                "phase": "plan_execute",
                                "plan_idx": plan_idx,
                                "resolved": _plan_ckpt_resolved,
                            }
                            # Full-fidelity attach (session 97224670 / 430d9711):
                            # completed plan items must recover as Apply cards,
                            # not markdown, when SSE drops mid later edit call.
                            try:
                                from services.checkpoint_recovery import (
                                    enrich_thin_checkpoint_payload as _enrich_thin,
                                )
                                from services.session_file_store import (
                                    resolve_session_file_id as _rsf_ckpt,
                                )

                                def _plan_thin_lookup(_fn, _sn, _maps=symbol_maps_by_name):
                                    _smap, _ = _maps.get(_fn, (None, None))
                                    if not _smap:
                                        return None
                                    _sym, _ = _fuzzy_find_symbol(_smap, _sn, _fn)
                                    return _sym

                                def _plan_file_text(_fn, _maps=symbol_maps_by_name):
                                    _pair = _maps.get(_fn)
                                    _sf = _pair[1] if isinstance(_pair, tuple) and len(_pair) > 1 else None
                                    return _sf.get("content") if isinstance(_sf, dict) else None

                                _enrich_thin(
                                    _plan_ckpt_payload,
                                    _plan_ckpt_resolved,
                                    lookup_symbol=_plan_thin_lookup,
                                    file_text=_plan_file_text,
                                    make_diff=_make_diff,
                                    resolve_file_id=lambda _fn: _rsf_ckpt(session_id, _fn),
                                    session_id=session_id,
                                    user_id=user_id,
                                    dlog=_dlog,
                                )
                            except Exception as _enrich_err:
                                _dlog("plan_execute_checkpoint_enrich_error",
                                      session_id=session_id, user_id=user_id,
                                      plan_idx=plan_idx,
                                      error=str(_enrich_err)[:200])
                            _dlog("plan_execute_checkpoint_emitted",
                                  session_id=session_id, user_id=user_id,
                                  plan_idx=plan_idx,
                                  total_items=len(_effective_plan),
                                  edit_blocks=len(edit_blocks_raw),
                                  new_file_blocks=len(new_file_blocks_raw),
                                  parsed_count=len(_plan_ckpt_resolved),
                                  recoverable=bool(_plan_ckpt_payload.get("changes_by_file")),
                                  payload_bytes=len(json.dumps(_plan_ckpt_payload)))
                            yield sse({"type": "checkpoint",
                                       "content": json.dumps(_plan_ckpt_payload)})
                        except Exception as _plan_ckpt_err:
                            _dlog("plan_execute_checkpoint_error",
                                  session_id=session_id, user_id=user_id,
                                  plan_idx=plan_idx,
                                  error=str(_plan_ckpt_err)[:200])

                yield sse({"type": "progress",
                           "content": f"Editing {p_symbol} in {p_filename} ({plan_idx+1}/{len(edit_plan_data)})..."})
                _ev = _plan_step_event(p_filename, p_symbol, "running")
                if _ev:
                    yield _ev
                try:
                    _bs = _build_step(plan_idx, "running", "edit")
                    if _bs:
                        yield _bs
                except Exception:
                    pass

                _step_stream = None
                try:
                    # Run the edit as a task so we can emit progress heartbeats
                    # every 15s — prevents silent dead air during long API calls.
                    # Clamp this edit's timeout to the pipeline's REMAINING
                    # budget so a hung call near the deadline cannot push past
                    # Railway's 900s SSE wall (session aaade983).
                    _budget_left = PIPELINE_DEADLINE_S - _pipeline_elapsed()
                    try:
                        if _stream_plan and _PlanStepLive is not None:
                            _step_stream = _PlanStepLive(
                                _live, ("plan", plan_idx), "edit",
                                asyncio.get_running_loop(), dlog=_dlog,
                            )
                        _on_text = _step_stream.on_text if _step_stream else None
                    except Exception:
                        _step_stream = None
                        _on_text = None
                    if aclient is None and "Compiler diagnostics:" in p_description:
                        # GPT/Grok build their own symbol windows; include the
                        # numbered diagnostic excerpts in the change request.
                        _view = compiler_context(p_filename, p_description, p_content.splitlines())
                        if _view:
                            p_description += (
                                "\n\nCompiler locations (use exact old_code/new_code "
                                "without numbers; never span omitted lines):\n" + _view
                            )
                    _sources = _read_sources(symbol_maps_by_name, file_content_lookup_stream)
                    if aclient is not None:
                        _edit_coro = _execute_single_edit(
                            aclient, model_for("plan_step"),  # R25: corrections always Claude
                            p_filename, p_symbol, p_description,
                            p_content, p_smap, user_request,
                            session_id, user_id,
                            max_wait_s=max(5.0, min(_step_cap, _budget_left)),
                            on_text=_on_text, report_truncation=True,
                            hard_ceiling_s=max(5.0, _budget_left),
                            read_sources=_sources,
                            anchored_only=bool(_serial_plan and _retry_issue),
                        )
                    elif _is_grok_model(arch_model):
                        # No Anthropic key AND the architect model is Grok —
                        # Grok correction fallback for this plan-execute step.
                        # Additive third branch: the Claude branch above and the
                        # GPT branch below are unchanged. See
                        # services/grok_correction.py.
                        from services.grok_correction import execute_single_edit_grok
                        _dlog("execute_single_edit_grok_fallback",
                              session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol)
                        _edit_coro = execute_single_edit_grok(
                            _get_client_for_model(arch_model, user_id, session_id=session_id), arch_model,
                            p_filename, p_symbol, p_description,
                            p_content, p_smap, user_request,
                            _chat_create, _dlog,
                            get_setting=get_setting,
                            session_id=session_id, user_id=user_id,
                            max_wait_s=max(5.0, min(_step_cap, _budget_left)),
                            on_text=_on_text, report_truncation=True,
                            read_sources=_sources,
                        )
                    else:
                        # No Anthropic key configured (GPT-only user) — fall
                        # back to GPT 5.6 Terra instead of silently skipping
                        # this plan-execute step. See services/gpt_correction.py
                        # for full rationale.
                        from services.gpt_correction import execute_single_edit_gpt
                        _dlog("execute_single_edit_gpt_fallback",
                              session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol)
                        _edit_coro = execute_single_edit_gpt(
                            _get_client(user_id), "gpt-5.6-terra",
                            p_filename, p_symbol, p_description,
                            p_content, p_smap, user_request,
                            _chat_create, _dlog,
                            get_setting=get_setting,
                            session_id=session_id, user_id=user_id,
                            max_wait_s=max(5.0, min(_step_cap, _budget_left)),
                            on_text=_on_text, report_truncation=True,
                            read_sources=_sources,
                        )
                    if _serial_plan:
                        _focused_attempts[p_filename] += 1
                    _edit_task = asyncio.ensure_future(_edit_coro)
                    _edit_start = time.monotonic()
                    _hb_at = _edit_start
                    _poll_s = 0.1 if _step_stream else 15
                    while not _edit_task.done():
                        _done_set, _ = await asyncio.wait(
                            {_edit_task}, timeout=_poll_s
                        )
                        if _step_stream:
                            try:
                                for _lev in _step_stream.drain():
                                    yield sse({**_lev, "step": plan_idx})
                            except Exception:
                                pass
                        if not _done_set and (
                            _step_stream is None or (time.monotonic() - _hb_at) >= 15
                        ):
                            _hb_at = time.monotonic()
                            _elapsed = int(_hb_at - _edit_start)
                            yield sse({"type": "progress",
                                       "content": f"⏳ Still editing {p_symbol}... ({_elapsed}s)"})
                    # Normalize before live completion, checkpoints, chaining and
                    # QA. An explicit no-op is not a completed plan step.
                    _raw_edit = _edit_task.result()
                    _verified_claim = None
                    _asked = None
                    # A supervised Build reviews claims and pauses on questions. A chat
                    # edit (no plan run) checks the quotes here and asks in the reply.
                    _build_run = bool(plan_run_id and segment_budget_s is not None)
                    _outcome = _parse_step_outcome(_raw_edit) if (_build_run or not plan_run_id) else None
                    if (_outcome and _outcome["kind"] == "questions" and not _build_run
                            and not edit_questions_allowed(session_id)):
                        _outcome = None
                    if _outcome and _outcome["kind"] == "already_satisfied":
                        result_raw = None
                        _blocked_reason = UNVERIFIED_NOOP_REASON + ": the reply gave no usable evidence."
                        _proof = _verify_existing(_outcome, plan_item.get("description") or "", p_content)
                        _dlog("plan_step_already_satisfied_claim", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, ok=_proof["ok"],
                              reason=_proof["reason"], requirements=len(_outcome["requirements"]))
                        if _proof["ok"]:
                            _verified_claim = {
                                "filename": p_filename, "symbol": p_symbol,
                                "description": _outcome.get("description") or "",
                                "evidence": _proof["evidence"],
                                "excerpts": _excerpts_for_review(_proof["evidence"], p_content),
                            }
                        else:
                            _blocked_reason = f"{UNVERIFIED_NOOP_REASON}: {_proof['reason']}"
                    elif _outcome and _outcome["kind"] == "questions":
                        # The worker cannot decide this step from the code and the plan: no edit
                        # this attempt, ask the user, and stop the step loop (the supervisor pauses).
                        result_raw = None
                        _asked = _outcome
                        _blocked_reason = "Waiting for your answer"
                    else:
                        result_raw = _followup_raw_to_json(_raw_edit)
                        _blocked_reason = "QA found the step incomplete: Focused edit call produced no valid edit block"
                    # The editor may answer "this needs several separate edits" and write
                    # none (session 7ece0955). Split the step into single-place edits
                    # instead of reporting it as unwritable; the rest chain below.
                    _split_parts: list = []
                    _split_unapplied: list = []
                    _split_refusal = (
                        "" if get_setting("plan_step_decompose", "true") == "false"
                        or get_setting("plan_step_followup", "true") == "false"
                        else parse_plan_step_refusal(_raw_edit)
                    )
                    if _split_refusal:
                        yield sse({"type": "progress",
                                   "content": f"Splitting {p_symbol} into smaller edits..."})
                        _split_task = asyncio.ensure_future(_decompose_refused_step(
                            aclient, model_for("plan_step"), arch_model,
                            filename=p_filename, symbol_name=p_symbol, description=p_description,
                            refusal=_split_refusal, content=p_content, symbol_map=p_smap,
                            user_request=user_request, session_id=session_id, user_id=user_id,
                            budget_s=max(5.0, min(_step_cap * 2, PIPELINE_DEADLINE_S - _pipeline_elapsed())),
                        ))
                        while not _split_task.done():
                            await asyncio.wait({_split_task}, timeout=15)
                            if not _split_task.done():
                                yield sse({"type": "progress", "content": f"⏳ Still splitting {p_symbol}..."})
                        try:
                            _split_first, _split_parts, _split_unapplied, _split_status = _split_task.result()
                        except Exception as _split_err:
                            _split_first, _split_parts, _split_unapplied, _split_status = None, [], [], "error"
                            _dlog("plan_decompose_error", session_id=session_id, user_id=user_id,
                                  filename=p_filename, symbol=p_symbol, error=str(_split_err)[:200])
                        _dlog("plan_decompose_done", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, status=_split_status,
                              first=bool(_split_first), remaining=len(_split_parts),
                              unapplied=len(_split_unapplied))
                        if _split_first:
                            result_raw = _split_first
                    _parsed = json.loads(result_raw) if result_raw else None
                    _anchor_failed = False
                    _resolver_edit = _parsed
                    if _parsed and (segment_budget_s is not None or _serial_plan or plan_run_id):
                        from services.plan_coordinates import resolver_block, check_draft
                        try:
                            _resolver_edit = resolver_block(
                                _parsed, p_filename, _orig_rm, p_content, _baseline_smap, p_smap)
                            if p_filename.endswith('.py') and '_init_sqlite' in p_content:
                                check_draft(_parsed, p_content, plan_item.get('description') or '')
                        except (TypeError, ValueError) as _bad_anchor:
                            from services.plan_build_qa import QA_INCOMPLETE_PREFIX
                            _anchor_failed = True
                            _blocked_reason = f'{QA_INCOMPLETE_PREFIX}: {_bad_anchor}'
                            if segment_budget_s is not None and plan_idx not in _anchor_retries:
                                _anchor_retries[plan_idx] = str(_bad_anchor)
                                for _x in _step_discard(_blocked_reason, _step_stream, plan_idx):
                                    yield _x
                                yield sse({'type': 'progress', 'content': f'Retrying {p_symbol}: {_bad_anchor}'})
                                _dlog('plan_anchor_retry', session_id=session_id, user_id=user_id,
                                      filename=p_filename, symbol=p_symbol, reason=str(_bad_anchor))
                                _cursor = plan_idx
                                continue
                            result_raw = None
                    if _serial_plan and _parsed and _parsed.get('filename') != p_filename:
                        _blocked_reason = f"The edit targeted another file instead of {p_filename}."
                        result_raw = None
                    if (_parsed and isinstance(_parsed.get("old_code"), str)
                            and _parsed["old_code"] == _parsed.get("new_code")
                            and not (_parsed.get("file_level_anchor") and _parsed.get("file_level_insert"))
                            and not _parsed.get("add_imports")):
                        from services.plan_build_qa import QA_INCOMPLETE_PREFIX
                        _detail = str(_parsed.get("description") or "").strip()
                        if plan_run_id and not _serial_plan:
                            # Build: an unchanged block proves nothing by itself. It counts only
                            # when its quote is in the file and the step is a single requirement.
                            _proof = _verify_existing(
                                _identity_outcome(_parsed), plan_item.get("description") or "", p_content)
                            if _proof["ok"] and segment_budget_s is not None:
                                _verified_claim = {
                                    "filename": p_filename, "symbol": p_symbol, "description": _detail[:500],
                                    "evidence": _proof["evidence"],
                                    "excerpts": _excerpts_for_review(_proof["evidence"], p_content),
                                }
                            _blocked_reason = (
                                f"{UNVERIFIED_NOOP_REASON}: {_proof['reason'] or 'unchanged block'}."
                                + (f" {_detail[:500]}" if _detail else "")
                            )
                        else:
                            _blocked_reason = (
                                f"{QA_INCOMPLETE_PREFIX}: The edit returned identical old_code and new_code."
                                + (f" {_detail[:500]}" if _detail else "")
                            )
                        result_raw = None
                        _dlog("plan_execute_noop", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, reason=_blocked_reason)

                    if result_raw:
                        _dlog("plan_execute_success", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, raw_len=len(result_raw),
                              elapsed_s=round(time.monotonic() - _edit_start, 1))
                        edit_blocks_raw.append(json.dumps(_resolver_edit) if _resolver_edit is not _parsed else result_raw)
                        _plan_answered_steps.append({"filename": p_filename, "symbol": p_symbol})
                        yield sse({"type": "progress",
                                   "content": (f"Prepared {p_symbol}" if segment_budget_s is not None or _serial_plan
                                               else f"✅ {p_symbol} complete")})
                        try:
                            if _step_stream:
                                for _lev in _step_stream.drain():
                                    yield sse({**_lev, "step": plan_idx})
                                for _lev in _step_stream.close(result_raw):
                                    yield sse({**_lev, "step": plan_idx})
                        except Exception:
                            pass
                        try:
                            if _build_ux:
                                from services.build_events import build_edit_event
                                _bev = build_edit_event(
                                    step=plan_idx,
                                    filename=p_filename,
                                    symbol=p_symbol,
                                    raw_edit=result_raw,
                                    file_before=p_content,
                                    repair=_repair_json,
                                )
                                if _bev:
                                    yield sse(_bev)
                        except Exception:
                            pass
                        _ev = _plan_step_event(p_filename, p_symbol, "done")
                        if _ev:
                            yield _ev
                        try:
                            _bs = _build_step(plan_idx, "done", "edit")
                            if _bs:
                                yield _bs
                        except Exception:
                            pass
                        _adv = _advance_plan_step_event()
                        if _adv:
                            yield _adv

                        # ── Chain same-file edits ──────────────────────
                        # When multiple edits target the same file, each
                        # must see the UPDATED content from prior edits.
                        # Without this, all edits are generated from the
                        # original file → overlapping edits overwrite
                        # each other's changes during resolution.
                        # Evidence: session 336ac3bf — 5 edits to
                        # AutoMatchModal all got the same base → Edit 2
                        # (lines 1546-1635) superseded Edit 1 (1549-1572),
                        # losing Edit 1's additions → QA score 1/10.
                        # Best-effort: if parsing or application fails,
                        # behavior is unchanged (current baseline).
                        try:
                            import json as _cj
                            if _parsed and isinstance(_parsed, dict):
                                _c_esl = _parsed.get("edit_start_line")
                                _c_eel = _parsed.get("edit_end_line")
                                _c_nc = _parsed.get("new_code")
                                _c_oc = _parsed.get("old_code")
                                _c_lines = p_content.splitlines(keepends=True)
                                _chain_ok = False
                                _chain_method = None
                                if _c_esl and _c_eel and _c_nc is not None:
                                    # Line-number splice at file level
                                    _si = int(_c_esl) - 1  # 0-based
                                    _ei = int(_c_eel)       # exclusive
                                    if 0 <= _si < len(_c_lines) and _ei <= len(_c_lines) and _ei > _si:
                                        _span_lines = _ei - _si
                                        _chain_method = _plan_chain_splice_method(
                                            _span_lines, _c_nc, _c_oc, p_content,
                                            old_block="".join(_c_lines[_si:_ei]),
                                        )
                                        if _chain_method == "line_splice":
                                            _repl = _c_nc
                                            if _repl and not _repl.endswith("\n"):
                                                _repl += "\n"
                                            _new_content = (
                                                "".join(_c_lines[:_si])
                                                + _repl
                                                + "".join(_c_lines[_ei:])
                                            )
                                            file_content_lookup_stream[p_filename] = _new_content
                                            _chain_ok = True
                                        elif _chain_method == "old_code_fallback":
                                            # Span would gut the file; apply the
                                            # correct old_code match instead
                                            # (round3: 130→8 would have deleted
                                            # clearConversation / useEffects).
                                            _dlog(
                                                "plan_chain_line_splice_content_loss",
                                                session_id=session_id,
                                                user_id=user_id,
                                                filename=p_filename,
                                                symbol=p_symbol,
                                                edit_start_line=int(_c_esl),
                                                edit_end_line=int(_c_eel),
                                                span_lines=_span_lines,
                                                new_code_lines=len((_c_nc or "").splitlines()),
                                                fallback="old_code_replace",
                                            )
                                            file_content_lookup_stream[p_filename] = p_content.replace(
                                                _c_oc, _c_nc, 1
                                            )
                                            _chain_ok = True
                                        else:
                                            # refuse — leave file unchanged
                                            _dlog(
                                                "plan_chain_line_splice_content_loss",
                                                session_id=session_id,
                                                user_id=user_id,
                                                filename=p_filename,
                                                symbol=p_symbol,
                                                edit_start_line=int(_c_esl),
                                                edit_end_line=int(_c_eel),
                                                span_lines=_span_lines,
                                                new_code_lines=len((_c_nc or "").splitlines()),
                                                fallback="refuse",
                                                note="no usable old_code — leaving file unchanged "
                                                     "so resolution can retry Option A",
                                            )
                                if (not _chain_ok) and _c_oc and _c_nc is not None and _c_oc in p_content:
                                    # old_code string replacement (also reached when
                                    # line fields were absent, or refused above without
                                    # already taking the old_code_fallback branch)
                                    if _chain_method != "old_code_fallback":
                                        file_content_lookup_stream[p_filename] = p_content.replace(
                                            _c_oc, _c_nc, 1
                                        )
                                        _chain_ok = True
                                        _chain_method = "old_code_replace"
                                # Tag the edit block with its generation
                                # sequence so resolution preserves order.
                                # Chained edits MUST be applied in generation
                                # order — the bottom-to-top sort would
                                # reorder them, causing line-number mismatch
                                # (Edit 2's lines are relative to post-Edit-1).
                                if _chain_ok and _parsed:
                                    _resolver_edit["_chain_seq"] = plan_idx
                                    try:
                                        _reser = _cj.dumps(_resolver_edit)
                                        edit_blocks_raw[-1] = _reser
                                    except Exception:
                                        pass  # best-effort
                                _dlog("plan_chain_update",
                                      session_id=session_id, user_id=user_id,
                                      filename=p_filename, symbol=p_symbol,
                                      method=(
                                          "old_code_fallback_after_splice_loss"
                                          if _chain_method == "old_code_fallback"
                                          else (
                                              "line_splice"
                                              if _chain_method == "line_splice"
                                              else (_chain_method or "none")
                                          )
                                      ),
                                      applied=_chain_ok,
                                      chain_seq=plan_idx if _chain_ok else None,
                                      file_len_before=len(p_content),
                                      file_len_after=len(file_content_lookup_stream.get(p_filename, "")))
                        except Exception as _chain_err:
                            _dlog("plan_chain_update_error",
                                  session_id=session_id, user_id=user_id,
                                  filename=p_filename, symbol=p_symbol,
                                  error=str(_chain_err))

                        # ── Parts of this step the window could not reach ───
                        # One window and one block cannot cover a step that
                        # names several places in a big component. A judge
                        # call lists what is still undone; each part then gets
                        # its own pass on the running file. Claude executor
                        # only (the Grok/GPT fallbacks are unchanged).
                        _fu_content = file_content_lookup_stream.get(p_filename)
                        if (
                            get_setting("plan_step_followup", "true") != "false"
                            and _fu_content
                            and _fu_content != p_content
                            and (not _serial_plan or not _serial._syntax(p_filename, p_content, _fu_content))
                        ):
                            _fu_msgs: list = []
                            _fu_unapplied: list = list(_split_unapplied)
                            _fu_budget = max(
                                5.0, min(_step_cap * 2, PIPELINE_DEADLINE_S - _pipeline_elapsed()),
                            )
                            _fu_task = asyncio.ensure_future(_plan_step_followups(
                                aclient, model_for("plan_step"),
                                filename=p_filename, symbol_name=p_symbol,
                                description=p_description, first_raw=result_raw,
                                content=_fu_content, symbol_map=p_smap, before=p_content,
                                user_request=user_request, chain_seq=plan_idx,
                                session_id=session_id, user_id=user_id,
                                budget_s=_fu_budget, on_progress=_fu_msgs.append,
                                unapplied=_fu_unapplied,
                                arch_model=arch_model,
                                preset_parts=_split_parts or None,
                                rounds=2 if _split_parts else 1,
                            ))
                            while not _fu_task.done():
                                await asyncio.wait({_fu_task}, timeout=5)
                                while _fu_msgs:
                                    yield sse({"type": "progress", "content": _fu_msgs.pop(0)})
                            try:
                                _fu_blocks, _fu_new, _fu_status = _fu_task.result()
                            except Exception as _fu_err:
                                _fu_blocks, _fu_new, _fu_status = [], _fu_content, "error"
                                if not _fu_blocks:
                                    # The chained parts never ran; the step is not whole.
                                    _fu_unapplied.extend(
                                        p_ for p_ in _split_parts if p_ not in _fu_unapplied)
                                _dlog("plan_followup_error",
                                      session_id=session_id, user_id=user_id,
                                      filename=p_filename, symbol=p_symbol,
                                      error=str(_fu_err)[:200])
                            if _fu_blocks:
                                edit_blocks_raw.extend(_fu_blocks)
                                file_content_lookup_stream[p_filename] = _fu_new
                                yield sse({"type": "progress",
                                           "content": f"✅ {p_symbol}: {len(_fu_blocks)} more part(s) of this step done"})
                            for _part in _fu_unapplied:
                                _plan_unapplied_parts.append({
                                    "filename": p_filename, "symbol": p_symbol, "part": _part,
                                })
                            if _fu_unapplied:
                                yield sse({"type": "progress",
                                           "content": f"⚠️ {p_symbol}: {len(_fu_unapplied)} part(s) of this step could not be applied"})
                            _dlog("plan_followup_done",
                                  session_id=session_id, user_id=user_id,
                                  filename=p_filename, symbol=p_symbol,
                                  added_blocks=len(_fu_blocks), status=_fu_status,
                                  unapplied=len(_fu_unapplied))
                        elif _split_parts or _split_unapplied:
                            # The split step's remaining parts could not be chained (the file
                            # did not change or failed the syntax check). Say so; never report
                            # the step as whole.
                            for _part in list(_split_parts) + list(_split_unapplied):
                                _plan_unapplied_parts.append({
                                    "filename": p_filename, "symbol": p_symbol, "part": _part,
                                })
                    elif _asked is not None and not _build_run:
                        yield sse({"type": "plan_questions", "questions": _asked["questions"], "origin": "edit"})
                        _dlog("edit_step_questions_emitted", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, questions=len(_asked["questions"]),
                              question_head=[q["question"][:80] for q in _asked["questions"]])
                        try:
                            for _x in _step_discard("waiting for your answer", _step_stream, plan_idx):
                                yield _x
                        except Exception:
                            log_swallowed("natural_pipeline.verified_step_events", _sys_exc(), filename=p_filename)
                        skipped_changes_struct.append({
                            "filename": p_filename, "symbol": p_symbol, "reason": _blocked_reason,
                        })
                        if _serial_plan:
                            # Asking is not a failed draft: no retry, stop this file here.
                            _missing_draft = _blocked_reason
                            _draft_asked = True
                    elif _asked is not None:
                        yield sse({"type": "plan_questions", "questions": _asked["questions"], "origin": "build",
                                   "step": {"filename": p_filename, "symbol": p_symbol, "plan_idx": plan_idx}})
                        _dlog("build_step_questions_emitted", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol, questions=len(_asked["questions"]),
                              question_head=[q["question"][:80] for q in _asked["questions"]])
                        try:
                            for _x in _step_discard("waiting for your answer", _step_stream, plan_idx):
                                yield _x
                        except Exception:
                            log_swallowed("natural_pipeline.verified_step_events", _sys_exc(), filename=p_filename)
                        break
                    elif _verified_claim is not None:
                        _verified_existing_rows.append(_verified_claim)
                        _plan_answered_steps.append({"filename": p_filename, "symbol": p_symbol})
                        _dlog("plan_step_verified_existing", session_id=session_id, user_id=user_id,
                              filename=p_filename, symbol=p_symbol,
                              requirements=len(_verified_claim["evidence"]))
                        yield sse({"type": "progress",
                                   "content": f"{p_symbol} is already present in {p_filename} (quotes checked)"})
                        try:
                            for _x in _step_discard("already present (verified)", _step_stream, plan_idx):
                                yield _x
                        except Exception:
                            log_swallowed("natural_pipeline.verified_step_events", _sys_exc(), filename=p_filename)
                        _ev = _plan_step_event(p_filename, p_symbol, "done", VERIFIED_EXISTING_REASON)
                        if _ev:
                            yield _ev
                        try:
                            _bs = _build_step(plan_idx, "done", "edit", VERIFIED_EXISTING_REASON)
                            if _bs:
                                yield _bs
                        except Exception:
                            log_swallowed("natural_pipeline.verified_step_events", _sys_exc(), filename=p_filename)
                        _adv = _advance_plan_step_event()
                        if _adv:
                            yield _adv
                    else:
                        if _serial_plan:
                            _missing_draft = _blocked_reason
                        try:
                            for _x in _step_discard(
                                _blocked_reason,
                                _step_stream, plan_idx,
                            ):
                                yield _x
                        except Exception:
                            pass
                        skipped_changes_struct.append({
                            "filename": p_filename,
                            "symbol": p_symbol,
                            "reason": _blocked_reason,
                        })
                        yield sse({"type": "progress",
                                   "content": f"⚠️ {p_symbol} — {_blocked_reason}"})
                        _ev = _plan_step_event(
                            p_filename, p_symbol, "blocked",
                            _blocked_reason,
                        )
                        if _ev:
                            yield _ev
                        try:
                            _bs = _build_step(
                                plan_idx, "blocked", "edit",
                                _blocked_reason,
                            )
                            if _bs:
                                yield _bs
                        except Exception:
                            pass
                        if _anchor_failed:
                            break
                        _adv = _advance_plan_step_event()
                        if _adv:
                            yield _adv

                except _PlanSymbolNotFound:
                    try:
                        for _x in _step_discard("symbol not found", _step_stream, plan_idx):
                            yield _x
                    except Exception:
                        pass
                    skipped_changes_struct.append({
                        "filename": p_filename,
                        "symbol": p_symbol,
                        "reason": "symbol not found",
                    })
                    yield sse({"type": "progress",
                               "content": f"Could not find {p_symbol} in {p_filename}."})
                    _ev = _plan_step_event(p_filename, p_symbol, "blocked", "symbol not found")
                    if _ev:
                        yield _ev
                    try:
                        _bs = _build_step(plan_idx, "blocked", "edit", "symbol not found")
                        if _bs:
                            yield _bs
                    except Exception:
                        pass
                    _adv = _advance_plan_step_event()
                    if _adv:
                        yield _adv

                except _PlanStepTimeout:
                    try:
                        for _x in _step_discard(
                            f"timed out editing {p_symbol} in {p_filename}",
                            _step_stream, plan_idx,
                        ):
                            yield _x
                    except Exception:
                        pass
                    skipped_changes_struct.append({
                        "filename": p_filename,
                        "symbol": p_symbol,
                        "reason": f"timed out editing {p_symbol} in {p_filename}",
                    })
                    yield sse({"type": "progress",
                               "content": f"{p_symbol} in {p_filename} timed out."})
                    _ev = _plan_step_event(
                        p_filename, p_symbol, "blocked",
                        f"timed out editing {p_symbol} in {p_filename}",
                    )
                    if _ev:
                        yield _ev
                    try:
                        _bs = _build_step(
                            plan_idx, "blocked", "edit",
                            f"timed out editing {p_symbol} in {p_filename}",
                        )
                        if _bs:
                            yield _bs
                    except Exception:
                        pass
                    _adv = _advance_plan_step_event()
                    if _adv:
                        yield _adv

                except _AnthropicCreditExhaustedError as _cred_err:
                    try:
                        for _x in _step_discard(
                            "Paused — Anthropic credit balance too low",
                            _step_stream, plan_idx,
                        ):
                            yield _x
                    except Exception:
                        pass
                    # Session cb380321: pause + persist remaining work instead of
                    # burning the rest of the plan on identical 400s and reporting
                    # "no valid edit block".
                    _remaining = list(_effective_plan[plan_idx:])
                    _pause_id = _save_credit_pause(
                        session_id=session_id or "",
                        user_id=user_id or "",
                        user_request=user_request or "",
                        remaining_plan=_remaining,
                        completed_edit_blocks=list(edit_blocks_raw),
                        completed_new_file_blocks=list(new_file_blocks_raw),
                        held_grok_writes=list(_held_grok_writes_for_resume),
                        file_content_snapshot=dict(file_content_lookup_stream),
                        error_message=str(_cred_err)[:500],
                        dlog=_dlog,
                    )
                    for ri in _remaining:
                        skipped_changes_struct.append({
                            "filename": ri.get("filename", ""),
                            "symbol": ri.get("symbol", ""),
                            "reason": "Paused — Anthropic credit balance too low (saved for Resume)",
                        })
                    _pause_view = _credit_pause_public_view(
                        _get_credit_pause(_pause_id) if _pause_id else {
                            "id": _pause_id,
                            "session_id": session_id,
                            "status": "paused",
                            "remaining_plan": _remaining,
                            "completed_edit_blocks": edit_blocks_raw,
                            "held_grok_writes": _held_grok_writes_for_resume,
                            "error_message": str(_cred_err)[:300],
                        }
                    ) or {
                        "pause_id": _pause_id,
                        "session_id": session_id,
                        "remaining_count": len(_remaining),
                        "message": _anthropic_credit_user_message(),
                    }
                    _credit_pause_emitted = True
                    _dlog("credit_pause_emitted",
                          session_id=session_id, user_id=user_id,
                          pause_id=_pause_id,
                          plan_idx=plan_idx,
                          remaining=len(_remaining),
                          completed_edits=len(edit_blocks_raw),
                          held_writes=len(_held_grok_writes_for_resume))
                    yield sse({"type": "credit_paused", "content": _pause_view})
                    yield sse({"type": "progress",
                               "content": "💳 Anthropic credits exhausted — progress saved. Add credits, then Resume."})
                    yield sse({"type": "error",
                               "content": _anthropic_credit_user_message(),
                               "model": arch_model})
                    break

                except asyncio.CancelledError:
                    # SSE disconnect: Starlette cancels the generator task.
                    # Log remaining plan items as skipped so they're visible
                    # in diagnostics, then re-raise to let cleanup proceed.
                    _remaining = edit_plan_data[plan_idx:]
                    _dlog("plan_execute_cancelled",
                          session_id=session_id, user_id=user_id,
                          cancelled_at_index=plan_idx,
                          total_items=len(edit_plan_data),
                          remaining_items=[
                              {"filename": ri.get("filename", ""),
                               "symbol": ri.get("symbol", "")}
                              for ri in _remaining
                          ])
                    for ri in _remaining:
                        skipped_changes_struct.append({
                            "filename": ri.get("filename", ""),
                            "symbol": ri.get("symbol", ""),
                            "reason": "Skipped — client disconnected during plan execution",
                        })
                    raise  # Re-raise CancelledError so the task actually cancels

                except Exception as exec_err:
                    # Credit errors are raised as AnthropicCreditExhaustedError
                    # from the focused edit call and caught by the dedicated
                    # handler above. Do NOT re-raise here — that skips the
                    # pause/persist path.
                    _dlog("plan_execute_error",
                          session_id=session_id, user_id=user_id,
                          filename=p_filename, symbol=p_symbol,
                          error=str(exec_err))
                    _fail_reason = f"Edit execution failed: {str(exec_err)[:100]}"
                    skipped_changes_struct.append({
                        "filename": p_filename,
                        "symbol": p_symbol,
                        "reason": _fail_reason,
                    })
                    try:
                        for _x in _step_discard(_fail_reason, _step_stream, plan_idx):
                            yield _x
                    except Exception:
                        pass
                    yield sse({"type": "progress",
                               "content": f"{p_symbol} in {p_filename} failed."})
                    _ev = _plan_step_event(p_filename, p_symbol, "blocked", _fail_reason)
                    if _ev:
                        yield _ev
                    try:
                        _bs = _build_step(plan_idx, "blocked", "edit", _fail_reason)
                        if _bs:
                            yield _bs
                    except Exception:
                        pass
                    _adv = _advance_plan_step_event()
                    if _adv:
                        yield _adv

            if _serial_plan and not _draft_stop and (_draft_start[:2] != (len(edit_blocks_raw), len(new_file_blocks_raw)) or _missing_draft):
                yield await _check_draft(_effective_plan[plan_idx]['filename'], allow_retry=False)
            if _serial_plan and _draft_stop:
                yield sse({'type': 'token', 'content': '\n\n' + _draft_stop})

        for _ev in _tool_tracker.close_all():
            yield sse(_ev)

        # ── Process edit blocks ───────────────────────────────────────────
        if not edit_blocks_raw and not new_file_blocks_raw:
            _dlog("no_edits_produced",
                  session_id=session_id, user_id=user_id,
                  response_length=len(full_response),
                  response_preview=full_response[:500],
                  had_thinking=had_thinking,
                  skipped_count=len(skipped_changes_struct),
                  skipped_details=skipped_changes_struct[:10],
                  credit_paused=_credit_pause_emitted)
            # If plan tasks ran but all failed, report the errors to the user
            if skipped_changes_struct or _verified_existing_rows:
                from services.plan_artifact import plain_skip_reason as _plain_skip
                _sk_detail = "\n".join(
                    f"• **{s.get('symbol', '?')}** in `{s.get('filename', '?')}`: {s.get('reason', 'unknown')}"
                    for s in skipped_changes_struct[:10]
                )
                if _credit_pause_emitted:
                    _fail_msg = (
                        f"{_anthropic_credit_user_message()}\n\n"
                        f"Saved {len(skipped_changes_struct)} plan step(s) for Resume:\n\n"
                        f"{_sk_detail}"
                    )
                    _fail_summary = (
                        f"{len(skipped_changes_struct)} planned change(s) — "
                        "paused (Anthropic credits); saved for Resume"
                    )
                    _fail_reason = (
                        "Anthropic credit balance exhausted during plan execution. "
                        "Remaining plan and any held Grok writes were persisted."
                    )
                else:
                    _lines = [_plain_skip(s) for s in skipped_changes_struct[:10]]
                    _fail_msg = "\n".join(f"• {line}" for line in _lines)
                    _fail_summary = _lines[0] if len(_lines) == 1 else "Some steps still need work"
                    _fail_reason = ""
                    if _verified_existing_rows and not skipped_changes_struct:
                        _fail_summary = f"{len(_verified_existing_rows)} step(s) already present (verified)"
                        _fail_msg = "\n".join(
                            f"• {r['symbol']} in {r['filename']}: {VERIFIED_EXISTING_REASON}"
                            for r in _verified_existing_rows[:10])
                _fail_result = {
                    "intent": "edit",
                    "summary": _fail_summary,
                    "reasoning": _fail_reason,
                    "risks": [],
                    "skipped_changes": skipped_changes_struct,
                    "verified_existing": _verified_existing_rows,
                    "failed_steps": [] if _credit_pause_emitted else [
                        {
                            "filename": s.get("filename") or "",
                            "symbol": s.get("symbol") or "",
                            "reason": _plain_skip(s),
                        }
                        for s in skipped_changes_struct[:10]
                    ],
                    "changes_by_file": {},
                    "new_files": [],
                    "natural_text": _fail_msg,
                    "credit_paused": bool(_credit_pause_emitted),
                }
                if _plan_build and not _credit_pause_emitted:
                    _fail_result["plan_review"] = True
                if _serial_plan:
                    _fail_result['edit_review'] = dict(verdict='blocked', summary=_draft_stop or _fail_summary,
                                                       focused_attempts=_focused_attempts)
                yield sse({"type": "smart_result", "model": _model_used, "content": json.dumps(_fail_result)})
            elif not skipped_changes_struct:
                # A question that was answered in prose is not a failed edit.
                # The notice is only for a turn the user asked to change code.
                if (
                    not _wants_edit
                    or _release_followup
                    or (_ran_terminal_tool and _stop_after_command)
                    or (_ran_sheet_tool and not skipped_changes_struct)
                    or (_ran_plans_lookup and not skipped_changes_struct)
                    or (_ran_changes_tool and not skipped_changes_struct)
                ):
                    _dlog(
                        "no_edits_terminal_silent" if _ran_terminal_tool
                        else "no_edits_sheet_silent" if _ran_sheet_tool
                        else "no_edits_plans_silent" if _ran_plans_lookup
                        else "no_edits_question_silent",
                        session_id=session_id, user_id=user_id,
                        response_len=len(full_response),
                        normal_buf_len=len(normal_buf),
                        turns_used=_turn)
                else:
                    # Pick an honest, specific "no edits" notice. See
                    # pick_no_edits_notice docstring for the full proof (session
                    # 6930f196): full_response is reset every turn and can hold
                    # raw un-executed tag text that was never actually streamed
                    # to the user (only normal_buf is streamed as "token"
                    # events), so we must not treat non-empty full_response as
                    # equivalent to "the model showed you a plan."
                    _notice_event, _noedit_msg = pick_no_edits_notice(
                        _hit_agent_max_turns, bool(skipped_changes_struct),
                        normal_buf if normal_buf.strip() else _shown_prose,
                        full_response, AGENT_MAX_TURNS,
                        edit_requested=_edit_requested,
                    )
                    _dlog(_notice_event,
                          session_id=session_id, user_id=user_id,
                          response_len=len(full_response),
                          normal_buf_len=len(normal_buf),
                          tag_buf_len=len(tag_buf),
                          state_at_cutoff=state,
                          turns_used=_turn,
                          was_starvation_recovery=bool(_streaming_starvation_abort))
                    if _noedit_msg:
                        yield sse({"type": "token", "content": _noedit_msg})
            yield sse(_natural_done_payload(_model_used))
            return

        _resolution_t0 = time.time()
        _dlog("resolution_phase_start",
              session_id=session_id, user_id=user_id,
              edit_count=len(edit_blocks_raw),
              pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))
        _ev = _tool_tracker.phase(
            "edit", "Resolving edits", "Resolved edits",
            f"{len(edit_blocks_raw)} edits",
        )
        if _ev:
            yield sse(_ev)
            _phase_open = "edit"
        yield sse({"type": "progress", "content": f"Resolving {len(edit_blocks_raw)} edit(s)..."})

        # An edit or new file outside the chat and the folder: ask, then load it.
        _outside_skipped: list = []
        if _outside.enabled():
            _targets = {}
            async for _t_ev in _outside.stage_targets(
                    session_id or "", user_id, edit_blocks_raw, new_file_blocks_raw,
                    session_files, ((_repo_ctx or {}).get("root_path") or ""), client_inbox):
                if _t_ev.get("type") == "targets_done":
                    _targets = _t_ev
                else:
                    yield sse(_t_ev)
            edit_blocks_raw = _targets["edit_blocks"]
            new_file_blocks_raw = _targets["new_file_blocks"]
            _outside_skipped = _targets["skipped"]
            skipped_changes_struct.extend(_outside_skipped)
            if _targets["staged"]:
                session_files.extend(_targets["staged"])
                yield sse({"type": "session_files_refresh"})

        # Safety net: any file that reached the session after the initial parse
        # (open-folder reads, plan staging) still needs a symbol map here, or its
        # edits are dropped as file_not_parseable.
        from services.symbol_maps import ensure_symbol_maps as _ensure_maps_final
        _ensure_maps_final(session_files, symbol_maps_by_name, parser.parse)

        # Build file content lookup
        file_content_lookup: dict = {sf["filename"]: sf.get("content", "") for sf in session_files}
        # Merge GitHub-fetched files (and any other agent-loop-acquired
        # files) into the resolution lookup.  Uses the pre-plan snapshot
        # so old_code matching works against ORIGINAL content, not the
        # post-chain-update version.
        for _pre_fname, _pre_content in _file_content_pre_plan.items():
            if _pre_fname not in file_content_lookup and _pre_content:
                file_content_lookup[_pre_fname] = _pre_content

        changes_by_file: dict = {}
        _composed_src: dict = {}  # filename -> text the file's changes were built from
        all_qa_risks: list = []
        summary_parts: list = []

        # ── Symbol resolution with retry loop ────────────────────────────
        # Pass 1: try to resolve every edit block to a real symbol.
        # Any that fail go to a silent correction call to Claude (max 2 rounds).

        MAX_SYMBOL_RETRIES = 2
        pending_edits = list(edit_blocks_raw)

        # ── Bottom-to-top sort for line-number edits ──────────────────────────
        # When multiple line-number edits target the same symbol, applying them
        # from the highest source line downward keeps every edit's positions
        # valid: a bottom-of-symbol edit cannot shift the line indices of an
        # upper edit that hasn't run yet.  This mirrors how Cursor re-applies
        # against current file state — but without a re-prompt, we achieve the
        # same invariant deterministically by processing bottom-to-top.
        # Non-line-number edits keep their relative order (Python's sort is
        # stable; they receive key=-1 and sort after all line-number edits).
        # Edits to different symbols or different files are always independent.
        def _ln_sort_key(raw):
            try:
                d = json.loads(raw.strip()) if isinstance(raw, str) else raw
                # ── Chained edits: preserve generation order ──────────
                # Chained edits have _chain_seq set during generation.
                # They MUST be applied in ascending sequence order because
                # each edit's line numbers are relative to the file state
                # AFTER the prior edit.  Bottom-to-top sort would break
                # line-number alignment with resolution's _symbol_accum.
                # Use high descending keys so reverse=True yields
                # ascending _chain_seq order (seq 0 first, seq 4 last).
                cs = d.get("_chain_seq")
                if cs is not None:
                    return 1_000_000 - int(cs)
                sl = d.get("edit_start_line")
                return int(sl) if sl else -1
            except Exception:
                return -1
        pending_edits.sort(key=_ln_sort_key, reverse=True)

        _block_inventory = []
        for _bi, _braw in enumerate(edit_blocks_raw):
            _block_inventory.append({
                "idx": _bi,
                "length": len(_braw),
                "has_xml_tags": "<function_calls>" in _braw or "<invoke" in _braw,
                "has_json_brace": "{" in _braw,
                "first_120": _braw[:120],
                "last_120": _braw[-120:],
            })
        if _block_inventory:
            _dlog("raw_block_inventory",
                  session_id=session_id,
                  blocks=_block_inventory,
                  user_id=user_id)

        _eb_summary = []
        for _b in pending_edits:
            try:
                _bd = json.loads(_b.strip()) if isinstance(_b, str) else _b
                _eb_summary.append({
                    "sym": _bd.get("symbol", "?"),
                    "file": _bd.get("filename", "?"),
                    "has_old_code": bool(_bd.get("old_code")),
                    "old_len": len(_bd.get("old_code", "")),
                    "new_len": len(_bd.get("new_code", "")),
                })
            except Exception:
                _eb_summary.append({"error": "parse_failed"})
        _dlog("edit_blocks_collected",
              session_id=session_id,
              count=len(pending_edits),
              blocks=pending_edits,
              summary=_eb_summary,
                  user_id=user_id)
        resolved_edits: list = []
        skipped_messages: list = []
        # skipped_changes_struct already initialized above (before truncation detection)

        # ── Same-symbol cumulative merge ──────────────────────────────────
        # When several edits target the SAME symbol, each must be spliced into
        # the running (already-edited) symbol — NOT the pristine original — and
        # collapsed into ONE change. Otherwise every edit emits an operation
        # whose `find` is the *original* symbol text, so only the first can
        # apply and the rest silently conflict (the "N edits → 1 survives"
        # failure mode). Keyed by (filename, symbol.full_path).
        _symbol_accum: dict = {}        # key -> latest merged symbol code
        _queued_imports: set = set()    # (file, name) added by add_imports this turn
        _resolved_by_symbol: dict = {}  # key -> the single resolved_edit entry
        # Raw (filename, symbol_name_as_submitted) pairs successfully resolved
        # so far, across ALL rounds. Used by the correction-round dedup filter
        # to detect true duplicate re-submissions (same symbol already fixed) —
        # NOT to gatekeep symbol renames the correction prompt itself asked for.
        # (correction-drop bug fix — session 9687de0e)
        _resolved_raw_keys: set = set()

        # Tracks (abs_start, abs_end) ranges already applied per (filename, symbol)
        # key. Used by the overlap guard to reject conflicting line-number edits
        # before they can corrupt the accumulated symbol body.
        _ln_applied_ranges: dict = {}   # _akey -> [(abs_start, abs_end), ...]

        for resolve_round in range(MAX_SYMBOL_RETRIES + 1):
            still_unresolved = []

            # ── Correction-round rebase (v3.4) ─────────────────────────────
            # EVERY correction prompt now shows the CURRENT accumulated symbol
            # content, so corrected edits arrive anchored to current line
            # numbers. The applied-ranges recorded in round 0 use pre-shift
            # coordinates — comparing them against corrected edits produces
            # false overlaps that re-block the very fixes the correction loop
            # asked for (the correction-drop bug). Reset the guard once per
            # symbol per correction round; edits within the same round still
            # guard against each other.
            _rebased_this_round: set = set()

            for edit_raw in pending_edits:
                _parse_err_1 = _parse_err_2 = _parse_err_3 = None
                try:
                    edit_data = json.loads(edit_raw.strip())
                except json.JSONDecodeError as _e1:
                    _parse_err_1 = str(_e1)
                    try:
                        edit_data = json.loads(_repair_json(edit_raw.strip()))
                    except Exception as _e2:
                        _parse_err_2 = str(_e2)
                        # Third fallback: strip XML/text prefix, then repair
                        try:
                            _cleaned = _extract_json_from_text(edit_raw)
                            edit_data = json.loads(_repair_json(_cleaned.strip() if isinstance(_cleaned, str) else json.dumps(_cleaned)))
                            if not isinstance(edit_data, dict) or not edit_data.get("filename"):
                                raise ValueError("Embedded JSON is not an edit")
                            _dlog("edit_parse_recovered",
                                  session_id=session_id,
                                  method="extract_json_from_text+repair",
                                  raw_len=len(edit_raw),
                                  user_id=user_id)
                        except Exception as _e3:
                            _parse_err_3 = str(_e3)
                            # Fallback 4: regex-based field extraction (handles
                            # unescaped quotes in JSX and hybrid XML tags)
                            _regex_result = _regex_extract_edit_block(edit_raw)
                            if _regex_result:
                                edit_data = _regex_result
                                _dlog("edit_parse_recovered",
                                      session_id=session_id,
                                      method="regex_extract",
                                      extraction_format=_regex_result.pop("_extraction_format", "unknown"),
                                      raw_len=len(edit_raw),
                                      filename=_regex_result.get("filename"),
                                      symbol=_regex_result.get("symbol"),
                                      has_edit_lines=bool(_regex_result.get("edit_start_line")),
                                      has_old_code=bool(_regex_result.get("old_code")),
                                      new_code_len=len(_regex_result.get("new_code", "")),
                                      user_id=user_id)
                            else:
                                _fn_m = re.search(r'"filename"\s*:\s*"([^"]+)"', edit_raw)
                                _sym_m = re.search(r'"symbol"\s*:\s*"([^"]+)"', edit_raw)
                                # Bug B probe (session f10e5b33): distinguish a
                                # genuinely truncated edit from PROSE that slipped
                                # through the scanner (model typed <surgical_edit>
                                # inside backticks). Prose has no JSON edit fields
                                # -> _looks_like_edit_block is False. Mislabelling
                                # prose as "hit token limit" is the original bug;
                                # log the discriminator so the mislabel is provable.
                                _is_editlike = _looks_like_edit_block(edit_raw)
                                _dlog("edit_parse_failed",
                                      session_id=session_id,
                                      raw_preview=edit_raw[:300],
                                      raw_tail=edit_raw[-200:],
                                      raw_len=len(edit_raw),
                                      looks_like_edit=_is_editlike,
                                      likely_prose_not_truncation=not _is_editlike,
                                      err_direct=_parse_err_1,
                                      err_repair=_parse_err_2,
                                      err_extract=_parse_err_3,
                                      filename_hint=_fn_m.group(1) if _fn_m else None,
                                      symbol_hint=_sym_m.group(1) if _sym_m else None,
                                      user_id=user_id)
                                # Only claim "truncated / token limit" when the raw
                                # actually looks like a JSON edit. Otherwise it is
                                # non-edit prose and saying "token limit" is the
                                # very mislabel this fix eliminates.
                                if _is_editlike:
                                    _skip_reason = ("Edit block was truncated or malformed — "
                                                    "Claude may have hit the output token limit")
                                else:
                                    _skip_reason = ("Content inside the edit tag was not a valid "
                                                    "edit (looked like prose, not a JSON edit) — "
                                                    "no change applied")
                                skipped_changes_struct.append({
                                    "filename": _fn_m.group(1) if _fn_m else "(unknown)",
                                    "symbol": _sym_m.group(1) if _sym_m else "(truncated)",
                                    "reason": _skip_reason,
                                })
                                continue

                # Only the resolver may create file-level companion operations.
                edit_data.pop("_extra_ops", None)
                filename = edit_data.get("filename", "")
                symbol_name = edit_data.get("symbol", "")
                new_code = edit_data.get("new_code", "")
                description = edit_data.get("description", "")
                old_code = edit_data.get("old_code", "")  # SNIPPET / targeted edit (string-match path)
                edit_start_line = edit_data.get("edit_start_line")   # Option B: line-number path
                edit_end_line   = edit_data.get("edit_end_line")

                # Guard: filename is required.  new_code may be "" for a
                # DELETION edit (remove lines entirely) — that's valid.
                # Only skip when new_code is None (field missing) AND there's
                # no old_code / line-number targeting that could drive a
                # non-replacement edit.
                if not filename:
                    _dlog("edit_skip_no_filename",
                          session_id=session_id, user_id=user_id,
                          symbol=symbol_name, raw_preview=str(edit_raw)[:200])
                    continue
                if new_code is None and not old_code and not edit_start_line:
                    _dlog("edit_skip_no_content",
                          session_id=session_id, user_id=user_id,
                          filename=filename, symbol=symbol_name)
                    skipped_changes_struct.append({
                        "filename": filename,
                        "symbol": symbol_name or "(unknown)",
                        "reason": "Edit block had no new_code, old_code, or line targeting",
                    })
                    continue

                file_content = file_content_lookup.get(filename, "")
                _import_op = import_companion_op(
                    filename, file_content, edit_data.pop("add_imports", None), _queued_imports)
                if _import_op:
                    edit_data["_extra_ops"] = [_import_op]
                    _dlog("step_import_added", session_id=session_id, user_id=user_id,
                          filename=filename, symbol=symbol_name,
                          added=_import_op["replace"][len(_import_op["find"]):][:300])
                smap, sf_entry = symbol_maps_by_name.get(filename, (None, None))

                if not file_content:
                    skipped_messages.append(f"File '{filename}' not found in session")
                    skipped_changes_struct.append({
                        "filename": filename,
                        "symbol": symbol_name or "(whole file)",
                        "reason": "file_not_in_session",
                    })
                    continue

                # ── Whole-file edit for non-code files ──────────────────
                # When Claude sends symbol=null (YAML, DNS zones, plaintext,
                # etc.), there are no AST symbols.  Create a virtual symbol
                # spanning the entire file so existing snippet-apply + QA
                # paths work unchanged.
                if not symbol_name:
                    _wf_lines = file_content.split("\n")
                    from models.schemas import SymbolInfo as _SI_wf, SymbolType as _ST_wf
                    symbol = _SI_wf(
                        name=filename.rsplit("/", 1)[-1],
                        symbol_type=_ST_wf.VARIABLE,
                        start_line=1,
                        end_line=len(_wf_lines),
                        parent=None,
                        indentation=0,
                        code=file_content,
                        signature=filename,
                    )
                    match_method = "whole_file"
                else:
                    if not smap:
                        # ── Non-code fallback: Claude used filename as symbol ──
                        # If the symbol name matches/contains the filename and
                        # the file has no AST symbols, treat as whole-file edit
                        # instead of skipping.
                        _bare = filename.rsplit("/", 1)[-1] if "/" in filename else filename
                        if symbol_name in (filename, _bare) and filename in file_content_lookup:
                            _wf_lines = file_content_lookup[filename].split("\n")
                            symbol = SymbolInfo(
                                name=_bare,
                                symbol_type=SymbolType.VARIABLE,
                                start_line=1,
                                end_line=len(_wf_lines),
                                parent=None,
                                indentation=0,
                                code=file_content_lookup[filename],
                            )
                            match_method = "whole_file"
                        else:
                            skipped_messages.append(f"File '{filename}' could not be parsed")
                            skipped_changes_struct.append({
                                "filename": filename,
                                "symbol": symbol_name,
                                "reason": "file_not_parseable",
                            })
                            continue
                    else:
                        # The label is a hint. A file path names a file-level edit (the
                        # prompt tells the model to use the filename), and a name that
                        # could be several symbols or none is not guessed from similarity.
                        # When the name cannot decide, the code the edit points at does;
                        # code outside every symbol (imports) is a file-level edit and
                        # goes to the new-symbol / file-level route below.
                        _label_res = _resolve_symbol_for_edit(
                            smap, symbol_name, filename, old_code,
                            edit_start_line, edit_end_line, verify_named=False)
                        symbol, match_method = _label_res.symbol, _label_res.method
                        if _label_res.by_anchor:
                            _dlog("symbol_label_resolved_by_code" if symbol else "symbol_label_unresolved",
                                  session_id=session_id, user_id=user_id,
                                  filename=filename, label=symbol_name,
                                  reason=_label_res.reason,
                                  resolved=getattr(symbol, "name", None),
                                  method=match_method,
                                  candidates=[getattr(c, "name", "?") for c in _label_res.candidates][:6])

                # ── Fix C: Auto-resolve symbol from line numbers / old_code ──
                # When the model targets the right CODE but names the wrong
                # SYMBOL (common in mega-block HTML files where SymbolMap
                # splits one <script> into script_8, script_9, etc.), verify
                # the resolved symbol actually contains the edit target.
                # If not, scan all symbols to find the correct one.
                if symbol and smap and hasattr(smap, "symbols") and smap.symbols:
                    _needs_resolve = False
                    _resolve_reason = None

                    _dlog("symbol_auto_resolve_check_entry",
                          session_id=session_id,
                          filename=filename,
                          model_requested_symbol=symbol_name,
                          resolved_symbol_name=symbol.name,
                          resolved_symbol_range=(
                              f"{symbol.start_line}-{symbol.end_line}"
                          ),
                          resolved_symbol_code_len=len(
                              symbol.code or ""
                          ),
                          match_method=match_method,
                          has_edit_start_line=bool(edit_start_line),
                          edit_start_line=str(
                              edit_start_line
                          ) if edit_start_line else None,
                          edit_end_line=str(
                              edit_end_line
                          ) if edit_end_line else None,
                          has_old_code=bool(old_code),
                          old_code_len=len(old_code) if old_code else 0,
                          total_symbols=len(smap.symbols),
                          user_id=user_id)

                    # Check A: line-number targeting — edit lines within symbol?
                    if edit_start_line and edit_end_line:
                        _isl_check = int(edit_start_line)
                        if not (symbol.start_line <= _isl_check <= symbol.end_line):
                            _needs_resolve = True
                            _resolve_reason = (
                                f"edit_start_line={_isl_check} outside "
                                f"{symbol.name} range "
                                f"{symbol.start_line}-{symbol.end_line}"
                            )
                            _dlog("symbol_auto_resolve_check_a_mismatch",
                                  session_id=session_id,
                                  filename=filename,
                                  edit_start_line=_isl_check,
                                  symbol_name=symbol.name,
                                  symbol_start=symbol.start_line,
                                  symbol_end=symbol.end_line,
                                  reason=_resolve_reason,
                                  user_id=user_id)
                        else:
                            _dlog("symbol_auto_resolve_check_a_ok",
                                  session_id=session_id,
                                  filename=filename,
                                  edit_start_line=_isl_check,
                                  symbol_name=symbol.name,
                                  symbol_start=symbol.start_line,
                                  symbol_end=symbol.end_line,
                                  verdict="line_within_symbol",
                                  user_id=user_id)

                    # Check B: old_code targeting — old_code present in symbol?
                    elif old_code:
                        _oc_stripped = old_code.strip()
                        _sym_code = symbol.code or ""
                        if _oc_stripped and _oc_stripped not in _sym_code:
                            _needs_resolve = True
                            _resolve_reason = (
                                f"old_code ({len(old_code)} chars) not found "
                                f"in {symbol.name} "
                                f"({len(_sym_code)} chars, "
                                f"L{symbol.start_line}-{symbol.end_line})"
                            )
                            _dlog("symbol_auto_resolve_check_b_mismatch",
                                  session_id=session_id,
                                  filename=filename,
                                  old_code_len=len(old_code),
                                  old_code_preview=old_code[:200],
                                  symbol_name=symbol.name,
                                  symbol_code_len=len(_sym_code),
                                  symbol_start=symbol.start_line,
                                  symbol_end=symbol.end_line,
                                  reason=_resolve_reason,
                                  user_id=user_id)
                        else:
                            _dlog("symbol_auto_resolve_check_b_ok",
                                  session_id=session_id,
                                  filename=filename,
                                  old_code_len=len(old_code),
                                  symbol_name=symbol.name,
                                  symbol_code_len=len(_sym_code),
                                  verdict="old_code_found_in_symbol",
                                  user_id=user_id)
                    else:
                        _dlog("symbol_auto_resolve_check_skip",
                              session_id=session_id,
                              filename=filename,
                              symbol_name=symbol.name,
                              reason="no_edit_start_line_and_no_old_code",
                              user_id=user_id)

                    if _needs_resolve:
                        _correct_sym = None
                        _correct_method = None

                        # Strategy 1: find symbol containing target line
                        if edit_start_line and edit_end_line:
                            _target_line = int(edit_start_line)
                            _best_size = float("inf")
                            _candidates_found = 0
                            for _s in smap.symbols:
                                if _s.start_line <= _target_line <= _s.end_line:
                                    _candidates_found += 1
                                    _s_size = _s.end_line - _s.start_line
                                    # Pick the tightest (smallest) symbol
                                    if _s_size < _best_size:
                                        _best_size = _s_size
                                        _correct_sym = _s
                                        _correct_method = "auto_resolve_by_line"
                            _dlog("symbol_auto_resolve_strategy1_result",
                                  session_id=session_id,
                                  filename=filename,
                                  target_line=_target_line,
                                  candidates_found=_candidates_found,
                                  found=bool(_correct_sym),
                                  resolved_to=(
                                      _correct_sym.name
                                  ) if _correct_sym else None,
                                  resolved_range=(
                                      f"{_correct_sym.start_line}-"
                                      f"{_correct_sym.end_line}"
                                  ) if _correct_sym else None,
                                  user_id=user_id)

                        # Strategy 2: find symbol containing old_code text
                        if not _correct_sym and old_code:
                            _oc_stripped = old_code.strip()
                            _best_size = float("inf")
                            _candidates_found = 0
                            for _s in smap.symbols:
                                _s_code = _s.code or ""
                                if _oc_stripped and _oc_stripped in _s_code:
                                    _candidates_found += 1
                                    _s_size = len(_s_code)
                                    if _s_size < _best_size:
                                        _best_size = _s_size
                                        _correct_sym = _s
                                        _correct_method = "auto_resolve_by_content"
                            _dlog("symbol_auto_resolve_strategy2_result",
                                  session_id=session_id,
                                  filename=filename,
                                  old_code_len=len(old_code),
                                  candidates_found=_candidates_found,
                                  found=bool(_correct_sym),
                                  resolved_to=(
                                      _correct_sym.name
                                  ) if _correct_sym else None,
                                  resolved_range=(
                                      f"{_correct_sym.start_line}-"
                                      f"{_correct_sym.end_line}"
                                  ) if _correct_sym else None,
                                  user_id=user_id)

                        # Strategy 2.5: Preamble edit — imports / file header.
                        # (session e4e9d098) The model edited absolute lines
                        # 1-10 (the import block) but labeled the edit with the
                        # component it was working on ("NewFileCard", exact
                        # name match).  Strategy 1 finds no candidate because
                        # the file preamble (imports before the first symbol)
                        # belongs to NO symbol in the SymbolMap.  Evidence: the
                        # edit's new_code contained 9 of the file's 10 preamble
                        # lines verbatim — a valid edit rejected on a label
                        # technicality, then lost to the correction loop.
                        # Recovery: when the target range falls ENTIRELY before
                        # the first mapped symbol AND the existing lines
                        # substantially reappear in new_code (content proof),
                        # build a tight synthetic symbol covering just the
                        # preamble.  Content verification is what makes it safe
                        # to override an exact-name match here.
                        if (not _correct_sym and edit_start_line
                                and edit_end_line and file_content):
                            _pre_isl = int(edit_start_line)
                            _pre_iel = int(edit_end_line)
                            _first_sym_start = min(
                                (_s.start_line for _s in smap.symbols
                                 if _s.start_line and _s.start_line > 0),
                                default=None,
                            )
                            if (_first_sym_start and _first_sym_start > 1
                                    and 1 <= _pre_isl
                                    and _pre_isl < _first_sym_start):
                                # ── Fix C: cross-boundary preamble edits ──────
                                # Original guard required _pre_iel < _first_sym_start
                                # (pure preamble).  Now we also handle edits that
                                # START in preamble but EXTEND into symbols — e.g.
                                # "swap imports" (line 29) through CONFIDENCE_STYLES
                                # (line 78).  The synthetic symbol covers lines 1
                                # through max(edit_end, first_sym_start-1).
                                _is_cross_boundary = _pre_iel >= _first_sym_start
                                _fc_lines_pre = file_content.split("\n")
                                _fc_total = len(_fc_lines_pre)
                                _tgt_lines = [
                                    _l.strip() for _l in
                                    _fc_lines_pre[_pre_isl - 1:_pre_iel]
                                    if _l.strip()
                                ]
                                _nc_line_set = {
                                    _l.strip() for _l in new_code.split("\n")
                                    if _l.strip()
                                }
                                _pre_hits = sum(
                                    1 for _l in _tgt_lines
                                    if _l in _nc_line_set
                                )
                                _pre_ratio = (
                                    _pre_hits / len(_tgt_lines)
                                ) if _tgt_lines else 0.0
                                if _tgt_lines and _pre_ratio >= 0.6:
                                    try:
                                        from models.schemas import (
                                            SymbolInfo as _SI_pre,
                                            SymbolType as _ST_pre,
                                        )
                                        if _is_cross_boundary:
                                            # Extend synthetic symbol to cover
                                            # the full edit range (clamped to file).
                                            _pre_end = min(_pre_iel, _fc_total)
                                        else:
                                            # Pure preamble — end at symbol boundary.
                                            _pre_end = _first_sym_start - 1
                                        _correct_sym = _SI_pre(
                                            name="_preamble",
                                            symbol_type=_ST_pre.VARIABLE,
                                            start_line=1,
                                            end_line=_pre_end,
                                            parent=None,
                                            indentation=0,
                                            code="\n".join(
                                                _fc_lines_pre[0:_pre_end]
                                            ),
                                        )
                                        _correct_method = (
                                            "auto_resolve_preamble_cross"
                                            if _is_cross_boundary
                                            else "auto_resolve_preamble"
                                        )
                                        _dlog("symbol_auto_resolve_preamble",
                                              session_id=session_id,
                                              filename=filename,
                                              target_range=(
                                                  f"{_pre_isl}-{_pre_iel}"
                                              ),
                                              preamble_range=f"1-{_pre_end}",
                                              first_symbol_start=(
                                                  _first_sym_start
                                              ),
                                              cross_boundary=_is_cross_boundary,
                                              content_match_ratio=round(
                                                  _pre_ratio, 3
                                              ),
                                              matched_lines=(
                                                  f"{_pre_hits}/"
                                                  f"{len(_tgt_lines)}"
                                              ),
                                              original_symbol=symbol_name,
                                              user_id=user_id)
                                    except Exception as _pre_err:
                                        _dlog(
                                            "symbol_auto_resolve_preamble_error",
                                            session_id=session_id,
                                            filename=filename,
                                            error=str(_pre_err)[:200],
                                            user_id=user_id)
                                else:
                                    _dlog(
                                        "symbol_auto_resolve_preamble_skip",
                                        session_id=session_id,
                                        filename=filename,
                                        target_range=f"{_pre_isl}-{_pre_iel}",
                                        content_match_ratio=round(
                                            _pre_ratio, 3
                                        ),
                                        reason=(
                                            "content_verification_failed: "
                                            "existing preamble lines do not "
                                            "substantially reappear in "
                                            "new_code"
                                        ),
                                        user_id=user_id)

                        # Strategy 3: Gap Bridge — create synthetic whole-file
                        # symbol when SymbolMap has coverage gaps.  Common in
                        # mega HTML files where a 6000+ line <script> block is
                        # only partially mapped (e.g. first 100 lines captured
                        # as script_8, rest is gap).  Uses the same whole-file
                        # SymbolInfo pattern as the no-symbol fallback above
                        # (L11558-11568).  All gap bridge edits for the same
                        # file share the name "_gap_bridge" so _symbol_accum
                        # chains them correctly (bottom-to-top sort safe).
                        # ── Gap-bridge guard (session 52802d58 apply-409 fix) ──
                        # When the model named the symbol CORRECTLY but gave
                        # stale line numbers that OVERLAP the symbol range, do
                        # NOT discard the exact match — route to correction
                        # loop instead.  BUT when the edit range has ZERO
                        # overlap with the symbol range (edit_start > sym_end
                        # or edit_end < sym_start), the model clearly targeted
                        # a different region of the file (wrong symbol name,
                        # e.g. "run" for a __main__ block) — allow gap bridge
                        # so the line-number splice can delete/replace the
                        # correct lines.  Proven: session 3780a835 deletion
                        # edit on lines 953-972 vs symbol "run" at 724-921.
                        _edit_has_zero_overlap = False
                        if edit_start_line and edit_end_line:
                            _esl = int(edit_start_line)
                            _eel = int(edit_end_line)
                            if _esl > symbol.end_line or _eel < symbol.start_line:
                                _edit_has_zero_overlap = True

                        # ── GPT-only guard (session e387acd9 evidence) ──────────
                        # GPT has been observed emitting edit_start_line /
                        # edit_end_line with ZERO old_code anchor, landing
                        # outside the named symbol's real range (e.g. symbol
                        # "handleLogin" 381-496, edit_start_line 792; another
                        # request in the same trace asked for line 1073 on a
                        # 1050-line file). With no old_code, Strategy 2
                        # (content match) never runs, so gap-bridge silently
                        # escalates to a whole-file synthetic symbol — the
                        # largest, most corruption-prone edit shape that
                        # exists in this pipeline. Evidence: trace
                        # e387acd9, 5/5 gap_bridge triggers had
                        # has_old_code=False; file length grew 930->1120+
                        # lines across the session without ever converging.
                        # Refuse the escalation for GPT and fall through to
                        # the existing "symbol_auto_resolve_failed" path
                        # instead, which routes to the correction loop
                        # working on the ORIGINAL (small) symbol — bounds-
                        # checked and proven safe by _apply_snippet_by_lines
                        # (returns ok=False rather than corrupting on an
                        # out-of-range splice). Claude is UNCHANGED — this
                        # branch is gated strictly on `not _natural_use_claude`
                        # and only fires when GPT gave zero old_code AND zero
                        # line overlap with the named symbol.
                        _gpt_no_anchor_gap_blocked = (
                            (not _natural_use_claude)
                            and not old_code
                            and _edit_has_zero_overlap
                        )
                        if _gpt_no_anchor_gap_blocked:
                            _dlog("symbol_auto_resolve_gpt_gap_bridge_blocked",
                                  session_id=session_id,
                                  filename=filename,
                                  model=arch_model,
                                  symbol_name=symbol.name,
                                  symbol_range=(
                                      f"{symbol.start_line}-{symbol.end_line}"
                                  ),
                                  edit_start_line=str(edit_start_line) if edit_start_line else None,
                                  edit_end_line=str(edit_end_line) if edit_end_line else None,
                                  reason=(
                                      "gpt_line_number_no_content_anchor: GPT gave "
                                      "edit_start_line/edit_end_line with zero "
                                      "old_code anchor and zero overlap with the "
                                      "named symbol; refusing whole-file "
                                      "gap-bridge escalation, falling through to "
                                      "the bounds-checked correction-loop path "
                                      "instead"
                                  ),
                                  user_id=user_id)
                        elif not _correct_sym and match_method == "exact" and not _edit_has_zero_overlap:
                            _dlog("symbol_auto_resolve_gap_bridge_skipped",
                                  session_id=session_id,
                                  filename=filename,
                                  symbol_name=symbol.name,
                                  symbol_range=(
                                      f"{symbol.start_line}-{symbol.end_line}"
                                  ),
                                  edit_start_line=str(edit_start_line) if edit_start_line else None,
                                  reason=(
                                      "exact_name_match_kept: stale edit line "
                                      "numbers must not override an exact symbol "
                                      "match with an unrecoverable whole-file "
                                      "change; routing to correction loop instead"
                                  ),
                                  user_id=user_id)
                        elif not _correct_sym and edit_start_line and file_content:
                            _fc_lines = file_content.split("\n")
                            _fc_total = len(_fc_lines)
                            _target_line = int(edit_start_line)
                            _target_end = int(edit_end_line) if edit_end_line else _target_line
                            if 1 <= _target_line <= _fc_total:
                                try:
                                    from models.schemas import (
                                        SymbolInfo as _SI_gap,
                                        SymbolType as _ST_gap,
                                    )
                                    _correct_sym = _SI_gap(
                                        name="_gap_bridge",
                                        symbol_type=_ST_gap.VARIABLE,
                                        start_line=1,
                                        end_line=_fc_total,
                                        parent=None,
                                        indentation=0,
                                        code=file_content,
                                    )
                                    _correct_method = "gap_bridge_whole_file"
                                    _dlog("symbol_auto_resolve_gap_bridge",
                                          session_id=session_id,
                                          filename=filename,
                                          target_line=_target_line,
                                          target_end=_target_end,
                                          file_total_lines=_fc_total,
                                          original_symbol=symbol_name,
                                          original_range=(
                                              f"{symbol.start_line}-"
                                              f"{symbol.end_line}"
                                          ),
                                          created=True,
                                          reason="no_symbol_covers_target_line",
                                          user_id=user_id)
                                except Exception as _gap_err:
                                    _dlog("symbol_auto_resolve_gap_bridge_error",
                                          session_id=session_id,
                                          filename=filename,
                                          target_line=_target_line,
                                          error=str(_gap_err)[:200],
                                          user_id=user_id)
                            else:
                                _dlog("symbol_auto_resolve_gap_bridge_skip",
                                      session_id=session_id,
                                      filename=filename,
                                      target_line=_target_line,
                                      file_total_lines=_fc_total,
                                      reason="target_line_outside_file_bounds",
                                      user_id=user_id)

                        if _correct_sym:
                            _dlog("symbol_auto_resolved",
                                  session_id=session_id,
                                  filename=filename,
                                  original_symbol=symbol_name,
                                  original_range=(
                                      f"{symbol.start_line}-{symbol.end_line}"
                                  ),
                                  resolved_symbol=_correct_sym.name,
                                  resolved_full_path=getattr(
                                      _correct_sym, "full_path", ""
                                  ),
                                  resolved_range=(
                                      f"{_correct_sym.start_line}-"
                                      f"{_correct_sym.end_line}"
                                  ),
                                  resolved_code_len=len(
                                      _correct_sym.code or ""
                                  ),
                                  resolve_method=_correct_method,
                                  reason=_resolve_reason,
                                  user_id=user_id)
                            symbol = _correct_sym
                            match_method = _correct_method
                        else:
                            _dlog("symbol_auto_resolve_failed",
                                  session_id=session_id,
                                  filename=filename,
                                  original_symbol=symbol_name,
                                  original_range=(
                                      f"{symbol.start_line}-{symbol.end_line}"
                                  ),
                                  resolve_reason=_resolve_reason,
                                  available_symbols=[
                                      (getattr(_s, "name", "?"),
                                       _s.start_line, _s.end_line)
                                      for _s in smap.symbols[:30]
                                  ],
                                  edit_start_line=str(
                                      edit_start_line
                                  ) if edit_start_line else None,
                                  old_code_preview=(
                                      old_code[:200]
                                  ) if old_code else None,
                                  user_id=user_id)
                            # Don't block — let the original symbol path
                            # proceed and fail naturally with existing
                            # snippet_apply_failed logging.

                if symbol:
                    # ── Targeted (snippet) edit ──────────────────────────────
                    # When Claude supplies an old_code snippet instead of the
                    # entire symbol, splice it into the running symbol body so
                    # every downstream stage keeps working on the complete
                    # before/after symbol. This is the "edit, don't rewrite"
                    # path for large symbols the model can only see partially.
                    # Multiple edits to the same symbol splice cumulatively and
                    # collapse into ONE change (see _symbol_accum below).
                    _akey = (filename, symbol.full_path)
                    # The entry already collected for this key owns the span.
                    # An earlier edit may have promoted it to a wider text
                    # region; the running code in _symbol_accum then covers that
                    # region, so later edits must read their line numbers and
                    # code from the same span, not from the symbol they named.
                    _entry_prev = _resolved_by_symbol.get(_akey)
                    if _entry_prev is not None:
                        symbol = _entry_prev["symbol"]
                    if edit_start_line and edit_end_line:
                        # ── Option B: line-number splice (preferred) ─────────
                        # Claude supplied edit_start_line / edit_end_line instead
                        # of an old_code string.  We extract the exact bytes by
                        # index — zero string matching, immune to whitespace drift.
                        _isl, _iel = int(edit_start_line), int(edit_end_line)

                        # ── Overlap guard ─────────────────────────────────────
                        # Two line-number edits to the same symbol must not target
                        # overlapping source ranges.  The bottom-to-top sort above
                        # ensures non-overlapping ranges apply in the correct order;
                        # overlapping ones are a generation error — skip with a
                        # clear message rather than silently corrupt the symbol.
                        # ── Correction-round rebase: corrected edits are anchored
                        # to the current accumulated content (shown in the
                        # correction prompt), so ranges recorded in earlier rounds
                        # are obsolete for this symbol. Clear once per round.
                        if resolve_round > 0 and _akey not in _rebased_this_round:
                            _dlog("line_range_overlap_rebase", session_id=session_id,
                                  filename=filename, symbol=symbol_name,
                                  resolve_round=resolve_round,
                                  cleared_ranges=_ln_applied_ranges.get(_akey, []),
                                  user_id=user_id)
                            _ln_applied_ranges[_akey] = []
                            _rebased_this_round.add(_akey)

                        _overlap_reason = None
                        _applied_ranges = _ln_applied_ranges.get(_akey, [])
                        for (_ps, _pe) in _applied_ranges:
                            if _isl <= _pe and _iel >= _ps:
                                _overlap_reason = (
                                    f"lines {_isl}\u2013{_iel} overlap with already-applied "
                                    f"range {_ps}\u2013{_pe} in '{symbol_name}'. "
                                    "Two line-number edits to the same symbol must not "
                                    "target overlapping source regions."
                                )
                                break

                        # ── Fix 3: Supersede check ─────────────────────────
                        # When the new edit's range COMPLETELY CONTAINS all
                        # previously applied ranges, it's a broader replacement
                        # (e.g., lines 52-1955 supersedes a prior 1827-1920).
                        # This is NOT a conflict — the surgeon produced a full-
                        # symbol replacement that incorporates earlier changes.
                        # Allow it by applying against the ACCUMULATED state and
                        # clearing the prior ranges.
                        # Evidence (session 82eb1056, turn 7): all 4 items
                        # succeeded but resolution rejected lines 52-1955
                        # as overlapping with 1827-1920 → correction introduced
                        # duplicate ); })} closings → syntax error → QA score 1.
                        if _overlap_reason and _applied_ranges:
                            _all_contained = all(
                                _isl <= _ps and _iel >= _pe
                                for (_ps, _pe) in _applied_ranges
                            )
                            if _all_contained:
                                _dlog("line_range_overlap_supersede",
                                      session_id=session_id,
                                      filename=filename, symbol=symbol_name,
                                      new_range=(_isl, _iel),
                                      superseded_ranges=list(_applied_ranges),
                                      resolve_round=resolve_round,
                                      user_id=user_id)
                                # Clear prior ranges — superseded by the new edit.
                                # The accumulated state already has prior edits
                                # applied; the new broader edit builds on top.
                                _ln_applied_ranges[_akey] = []
                                _overlap_reason = None  # allow this edit

                        if _overlap_reason:
                            # Do NOT dead-end the edit (old behavior silently
                            # dropped it into skipped_changes_struct). Route it
                            # to the correction loop with the CURRENT accumulated
                            # symbol content so Claude can re-anchor the edit
                            # against what the symbol looks like NOW.
                            _accum_now = _symbol_accum.get(_akey, symbol.code)
                            logging.warning(
                                "line_range_overlap: %s %s — routing to correction loop",
                                filename, _overlap_reason
                            )
                            _dlog("line_range_overlap", session_id=session_id,
                                  filename=filename, symbol=symbol_name,
                                  conflict=_overlap_reason,
                                  resolve_round=resolve_round,
                                  routed_to_correction=True,
                                  accum_base_len=len(_accum_now),
                                  user_id=user_id)
                            still_unresolved.append({
                                "filename": filename,
                                "symbol": symbol_name,
                                "new_code": new_code,
                                "description": description,
                                "_raw": edit_raw,
                                "_snippet_reason": (
                                    _overlap_reason
                                    + " The symbol content shown below is the CURRENT "
                                    "state (earlier edits already applied) — re-anchor "
                                    "your edit against it."
                                ),
                                "_symbol_code": _accum_now,
                                "_symbol_start": symbol.start_line,
                            })
                            continue

                        _accum_base = _symbol_accum.get(_akey, symbol.code)
                        _sym_abs_start = getattr(symbol, "start_line", 1) or 1
                        # ── Content-loss downgrade (session 3d9da3fd_round3) ──
                        # When the line span would gut the symbol relative to
                        # new_code (e.g. 130 lines → 8) but a correct old_code
                        # is present, force Option A (string match) instead of
                        # trusting the bad span.
                        _optb_used_olda = False
                        _span_for_loss = max(0, int(_iel) - int(_isl) + 1)
                        if (
                            old_code
                            and _line_splice_would_lose_content(_span_for_loss, new_code)
                        ):
                            _dlog(
                                "optb_downgrade_to_olda_content_loss",
                                session_id=session_id,
                                user_id=user_id,
                                filename=filename,
                                symbol=symbol_name,
                                edit_start_line=_isl,
                                edit_end_line=_iel,
                                span_lines=_span_for_loss,
                                new_code_lines=len((new_code or "").splitlines()),
                                note="line span would lose too much content — "
                                     "forcing Option A old_code match",
                            )
                            full_new, ok_snip, snip_reason = _apply_snippet_to_symbol(
                                _accum_base, old_code, new_code, filename
                            )
                            _optb_used_olda = bool(ok_snip)
                            if not ok_snip:
                                full_new, ok_snip, snip_reason = _apply_snippet_by_lines(
                                    _accum_base, _sym_abs_start,
                                    _isl, _iel,
                                    new_code,
                                )
                        else:
                            full_new, ok_snip, snip_reason = _apply_snippet_by_lines(
                                _accum_base, _sym_abs_start,
                                _isl, _iel,
                                new_code,
                            )
                        if ok_snip:
                            # Record the applied range so subsequent edits to
                            # this symbol can detect overlaps — only for real
                            # line-number splices, not old_code downgrades.
                            if not _optb_used_olda:
                                _ln_applied_ranges.setdefault(_akey, []).append((_isl, _iel))
                            edit_data["new_code"] = full_new
                            edit_data.pop("old_code", None)
                            edit_data.pop("edit_start_line", None)
                            edit_data.pop("edit_end_line", None)
                        else:
                            # ── Fix B: Option B fail → file-level old_code fallback ─
                            # When line-number splice fails (off-by-one, cross-
                            # boundary, stale line numbers) but the LLM also
                            # supplied old_code that matches the FILE verbatim,
                            # use the file-level string-match path instead of
                            # routing to the expensive correction loop.
                            # Evidence: session 5b63f7b5 — CONFIDENCE_STYLES
                            # and StatusBadge both had valid old_code that was
                            # never tried because Option B ran exclusively.
                            _optb_rescued = False
                            if old_code:
                                _rf_file = file_content_lookup.get(filename, "")
                                if _rf_file:
                                    _rf_old, _rf_ok, _rf_reason = _locate_snippet_in_text(
                                        _rf_file, old_code
                                    )
                                    if _rf_ok and _rf_old:
                                        # old_code found in file — apply as
                                        # file-level find/replace.
                                        edit_data["new_code"] = _accum_base  # no-op on symbol
                                        edit_data.pop("old_code", None)
                                        edit_data.pop("edit_start_line", None)
                                        edit_data.pop("edit_end_line", None)
                                        edit_data.setdefault("_extra_ops", []).append(
                                            {"find": _rf_old, "replace": new_code}
                                        )
                                        _optb_rescued = True
                                        _dlog("optb_file_level_rescue",
                                              session_id=session_id,
                                              filename=filename,
                                              symbol=symbol_name,
                                              original_snip_reason=snip_reason,
                                              file_match_kind=_rf_reason,
                                              old_code_preview=old_code[:200],
                                              user_id=user_id)

                            # ── Claude last-ditch: fuzzy content-anchor rescue ──
                            # ADD-ON safety net (approved feature request). Only
                            # engages for Claude (`_natural_use_claude`), only
                            # after Option B's line-splice AND the exact/ws-
                            # tolerant file-level rescue above have BOTH already
                            # failed, and only when old_code was supplied at all.
                            # Existing behavior for every other model and every
                            # other failure path is completely unchanged.
                            if (not _optb_rescued and old_code
                                    and _natural_use_claude):
                                (_fz_text, _fz_start, _fz_end, _fz_ok,
                                 _fz_reason, _fz_diag) = _locate_snippet_fuzzy(
                                    _accum_base, old_code
                                )
                                _dlog("claude_fuzzy_rescue_attempt",
                                      session_id=session_id,
                                      filename=filename,
                                      symbol=symbol_name,
                                      site="option_b_line_splice_fail",
                                      old_code_len=len(old_code),
                                      symbol_code_len=len(_accum_base),
                                      best_ratio=_fz_diag.get("best_ratio"),
                                      second_best_ratio=_fz_diag.get("second_best_ratio"),
                                      windows_scanned=_fz_diag.get("windows_scanned"),
                                      ok=_fz_ok,
                                      reason=_fz_reason,
                                      user_id=user_id)
                                if _fz_ok:
                                    _fz_full = _apply_fuzzy_splice(
                                        _accum_base, _fz_start, _fz_end, new_code
                                    )
                                    edit_data["new_code"] = _fz_full
                                    edit_data.pop("old_code", None)
                                    edit_data.pop("edit_start_line", None)
                                    edit_data.pop("edit_end_line", None)
                                    _optb_rescued = True
                                    _dlog("claude_fuzzy_rescue_accepted",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          site="option_b_line_splice_fail",
                                          matched_line_range=f"{_fz_start}-{_fz_end}",
                                          matched_text_preview=_fz_text[:200] if _fz_text else None,
                                          user_id=user_id)

                            if not _optb_rescued:
                                # ── Cross-boundary text-region PROMOTION (sessions
                                # 430d9711 Grok + Sonnet 5) ──────────────────
                                # The line-number edit is "out of bounds" only
                                # because the resolved symbol box (e.g. the 1-line
                                # const ADMIN_USERNAMES at L72) is smaller than the
                                # true edit span (L72-81, which reaches into the
                                # adjacent, UN-indexed module.exports block). Rather
                                # than drop the edit (degenerate_drop -> silent
                                # failure with no diff card), promote it to a virtual
                                # text-region symbol over the real file window so the
                                # edit applies and QA judges a REAL before->after diff.
                                _trp_sym = None
                                _trp_new = None
                                _trp_ok = False
                                _trp_reason = "not_attempted"
                                try:
                                    from services.text_region_promotion import (
                                        promote_to_text_region_edit as _promote_trp,
                                    )
                                    if _akey in _resolved_by_symbol:
                                        # The window is cut from the untouched file, so it
                                        # would replace the edits already collected for
                                        # this symbol. Send the edit to correction, which
                                        # shows the model the current code.
                                        _trp_reason = "symbol_already_has_collected_edits"
                                    else:
                                        _trp_sym, _trp_new, _trp_ok, _trp_reason = _promote_trp(
                                            file_content=file_content_lookup.get(filename, ""),
                                            resolved_symbol=symbol,
                                            new_code=new_code,
                                            edit_start_line=_isl,
                                            edit_end_line=_iel,
                                            apply_by_lines=_apply_snippet_by_lines,
                                            dlog=_dlog,
                                            session_id=session_id,
                                            filename=filename,
                                            symbol_name=symbol_name,
                                            user_id=user_id,
                                            site="option_b_line_splice",
                                        )
                                except Exception as _trp_err:
                                    _dlog("text_region_promotion_error",
                                          session_id=session_id, filename=filename,
                                          symbol=symbol_name, site="option_b_line_splice",
                                          error=str(_trp_err)[:300], user_id=user_id)
                                if _trp_ok and _trp_sym is not None:
                                    symbol = _trp_sym
                                    edit_data["new_code"] = _trp_new
                                    edit_data.pop("old_code", None)
                                    edit_data.pop("edit_start_line", None)
                                    edit_data.pop("edit_end_line", None)
                                    edit_data.pop("_extra_ops", None)
                                    _dlog("text_region_promotion_accepted",
                                          session_id=session_id, filename=filename,
                                          symbol=symbol_name, site="option_b_line_splice",
                                          promoted_region=f"{symbol.start_line}-{symbol.end_line}",
                                          new_code_len=len(_trp_new or ""),
                                          reason=_trp_reason, user_id=user_id)
                                    # fall through to the resolved bookkeeping below
                                else:
                                    _dlog("snippet_apply_failed",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          reason=snip_reason,
                                          edit_start_line=_isl,
                                          edit_end_line=_iel,
                                          symbol_start_line=_sym_abs_start,
                                          symbol_code_len=len(_accum_base),
                                          had_old_code=bool(old_code),
                                          promotion_skipped_reason=_trp_reason,
                                          user_id=user_id)
                                    still_unresolved.append({
                                        "filename": filename,
                                        "symbol": symbol_name,
                                        "new_code": new_code,
                                        "old_code": old_code or "",
                                        "description": description,
                                        "_raw": edit_raw,
                                        "_snippet_reason": snip_reason,
                                        # CURRENT accumulated content — not symbol.code
                                        # (the pristine original). Showing stale content
                                        # made the correction model re-anchor against
                                        # lines that no longer exist (the correction-drop
                                        # bug).
                                        "_symbol_code": _accum_base,
                                        "_symbol_start": symbol.start_line,
                                    })
                                    continue
                    elif old_code:
                        # ── Option A: string-match splice (legacy fallback) ──
                        # Splice into the running (cumulative) symbol so a second
                        # edit to the same symbol builds on the first, not the
                        # pristine original.
                        _accum_base = _symbol_accum.get(_akey, symbol.code)
                        full_new, ok_snip, snip_reason = _apply_snippet_to_symbol(
                            _accum_base, old_code, new_code, filename
                        )
                        if ok_snip:
                            # Structural-balance guard: detect when new_code changes
                            # the net brace balance vs old_code (e.g. drops a closing })
                            # Skip when the snippet invariant already promoted to a
                            # full-symbol rewrite (session aa1584f4) — short-prefix
                            # old_code intentionally has a different net than the
                            # complete new_code.
                            _promoted_full = str(snip_reason or "").startswith(
                                "promoted_full_symbol")
                            _ob_delta = old_code.count("{") - old_code.count("}")
                            _nb_delta = new_code.count("{") - new_code.count("}")
                            _snip_bal_reason = _brace_delta_reason(
                                old_code, new_code, snip_reason)
                            if _snip_bal_reason:
                                _dlog("snippet_structural_imbalance",
                                      session_id=session_id,
                                      filename=filename,
                                      symbol=symbol_name,
                                      old_brace_delta=_ob_delta,
                                      new_brace_delta=_nb_delta,
                                      old_code_tail=old_code[-300:],
                                      new_code_tail=new_code[-300:],
                                      user_id=user_id)
                                still_unresolved.append({
                                    "filename": filename,
                                    "symbol": symbol_name,
                                    "new_code": new_code,
                                    "description": description,
                                    "_raw": edit_raw,
                                    "_snippet_reason": _snip_bal_reason,
                                    "_symbol_code": _accum_base,
                                    "_symbol_start": symbol.start_line,
                                })
                                continue
                            # ── No-op visibility (session ecce169c) ──
                            # The splice can "succeed" (old_code matched uniquely)
                            # while still being a genuine no-op if old_code ==
                            # new_code verbatim. This is the earliest point at
                            # which we know the actual match outcome; log it so
                            # a no-op edit that later gets QA-blocked can be
                            # traced back to exactly this splice instead of
                            # guessed at from the QA layer alone.
                            _dlog("snippet_apply_succeeded",
                                  session_id=session_id, user_id=user_id,
                                  filename=filename, symbol=symbol_name,
                                  model=arch_model,
                                  match_reason=snip_reason,
                                  old_code_preview=old_code[:400],
                                  new_code_preview=new_code[:400],
                                  old_new_identical=(old_code == new_code),
                                  promoted_full_symbol=_promoted_full)
                            if _promoted_full:
                                _dlog("snippet_promoted_to_full_symbol",
                                      session_id=session_id, user_id=user_id,
                                      filename=filename, symbol=symbol_name,
                                      reason=str(snip_reason)[:300],
                                      old_code_len=len(old_code or ""),
                                      new_code_len=len(new_code or ""),
                                      result_len=len(full_new or ""),
                                      symbol_len=len(_accum_base),
                                      shrunk=len(full_new or "") < len(_accum_base))
                            edit_data["new_code"] = full_new
                            edit_data.pop("old_code", None)  # now a full-symbol edit
                        else:
                            # ── Resolution-phase FILE-LEVEL fallback (session 228e17ec fix) ──
                            # Proven failure: the model targeted symbol "AppState"
                            # with old_code that lives elsewhere in the file (the
                            # zustand create() store body — not a parsed symbol).
                            # The symbol splice failed, every correction round
                            # failed the same way, and the edit was dropped
                            # (degenerate_drop) even though old_code matched the
                            # file VERBATIM and uniquely. Fallback: locate
                            # old_code in the full file; on an unambiguous match
                            # OUTSIDE the symbol, keep the symbol edit as a no-op
                            # and attach the replacement as a companion
                            # file-level operation (same mechanism as the QA
                            # correction loop's Path 2b).
                            _rf_file = file_content_lookup.get(filename, "")
                            _rf_old, _rf_ok, _rf_reason = _locate_snippet_in_text(
                                _rf_file, old_code
                            )
                            if _rf_ok and _rf_old and _rf_old not in _accum_base:
                                # ── Cross-boundary text-region PROMOTION (session
                                # 430d9711 Grok) ────────────────────────
                                # old_code matched the FILE but lives outside the
                                # resolved symbol (it spans the adjacent, un-indexed
                                # module.exports block). The legacy fallback below
                                # keeps the symbol edit as a NO-OP sentinel and hides
                                # the real change in a companion op, which makes QA
                                # see an EMPTY primary diff and flakily BLOCK a
                                # correct edit. Prefer promoting the edit to a virtual
                                # text-region symbol so QA verifies a REAL
                                # before->after diff. Fall back to the sentinel +
                                # companion op only if promotion declines.
                                _trp_sym = None
                                _trp_new = None
                                _trp_ok = False
                                _trp_reason = "not_attempted"
                                try:
                                    from services.text_region_promotion import (
                                        promote_to_text_region_edit as _promote_trp,
                                    )
                                    if _akey in _resolved_by_symbol:
                                        # Promotion builds its window from the untouched
                                        # file (_rf_file), so it would replace the edits
                                        # already collected for this symbol (session
                                        # 53541a52). The companion operation below folds
                                        # into the running code instead.
                                        _trp_reason = "symbol_already_has_collected_edits"
                                    else:
                                        _trp_sym, _trp_new, _trp_ok, _trp_reason = _promote_trp(
                                            file_content=_rf_file,
                                            resolved_symbol=symbol,
                                            new_code=new_code,
                                            located_old_code=_rf_old,
                                            apply_by_lines=_apply_snippet_by_lines,
                                            dlog=_dlog,
                                            session_id=session_id,
                                            filename=filename,
                                            symbol_name=symbol_name,
                                            user_id=user_id,
                                            site="option_a_file_level",
                                        )
                                except Exception as _trp_err:
                                    _dlog("text_region_promotion_error",
                                          session_id=session_id, filename=filename,
                                          symbol=symbol_name, site="option_a_file_level",
                                          error=str(_trp_err)[:300], user_id=user_id)
                                if _trp_ok and _trp_sym is not None:
                                    symbol = _trp_sym
                                    edit_data["new_code"] = _trp_new
                                    edit_data.pop("old_code", None)
                                    edit_data.pop("edit_start_line", None)
                                    edit_data.pop("edit_end_line", None)
                                    edit_data.pop("_extra_ops", None)
                                    _dlog("text_region_promotion_accepted",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          site="option_a_file_level",
                                          promoted_region=f"{symbol.start_line}-{symbol.end_line}",
                                          new_code_len=len(_trp_new or ""),
                                          reason=_trp_reason,
                                          user_id=user_id)
                                else:
                                    # Legacy no-op sentinel + companion op (unchanged
                                    # behaviour; QA still receives the _x_note).
                                    edit_data["new_code"] = _accum_base  # no-op symbol edit
                                    edit_data.pop("old_code", None)
                                    edit_data.setdefault("_extra_ops", []).append(
                                        {"find": _rf_old, "replace": new_code}
                                    )
                                    _dlog("resolution_file_level_op_accepted",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          match_kind=_rf_reason,
                                          find_preview=_rf_old[:200],
                                          replace_preview=new_code[:200],
                                          promotion_skipped_reason=_trp_reason,
                                          user_id=user_id)
                                # fall through to the resolved path below
                            else:
                                # ── Claude last-ditch: fuzzy content-anchor rescue ──
                                # ADD-ON safety net (approved feature request). Only
                                # engages for Claude (`_natural_use_claude`), only
                                # after the exact symbol splice AND the exact/ws-
                                # tolerant file-level rescue above have BOTH already
                                # failed. Existing behavior for every other model
                                # and every other failure path is unchanged.
                                _fz_rescued = False
                                if _natural_use_claude:
                                    (_fz_text, _fz_start, _fz_end, _fz_ok,
                                     _fz_reason, _fz_diag) = _locate_snippet_fuzzy(
                                        _accum_base, old_code
                                    )
                                    _dlog("claude_fuzzy_rescue_attempt",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          site="option_a_string_splice_fail",
                                          old_code_len=len(old_code),
                                          symbol_code_len=len(_accum_base),
                                          best_ratio=_fz_diag.get("best_ratio"),
                                          second_best_ratio=_fz_diag.get("second_best_ratio"),
                                          windows_scanned=_fz_diag.get("windows_scanned"),
                                          ok=_fz_ok,
                                          reason=_fz_reason,
                                          user_id=user_id)
                                    if _fz_ok:
                                        _fz_full = _apply_fuzzy_splice(
                                            _accum_base, _fz_start, _fz_end, new_code
                                        )
                                        edit_data["new_code"] = _fz_full
                                        edit_data.pop("old_code", None)
                                        _fz_rescued = True
                                        _dlog("claude_fuzzy_rescue_accepted",
                                              session_id=session_id,
                                              filename=filename,
                                              symbol=symbol_name,
                                              site="option_a_string_splice_fail",
                                              matched_line_range=f"{_fz_start}-{_fz_end}",
                                              matched_text_preview=_fz_text[:200] if _fz_text else None,
                                              user_id=user_id)

                                if not _fz_rescued:
                                    _dlog("snippet_apply_failed",
                                          session_id=session_id,
                                          filename=filename,
                                          symbol=symbol_name,
                                          reason=snip_reason,
                                          file_level_reason=(
                                              _rf_reason if not _rf_ok
                                              else "match lies inside the target symbol"
                                          ),
                                          old_code_sent=old_code,
                                          old_code_len=len(old_code),
                                          symbol_code_actual=_accum_base,
                                          symbol_code_len=len(_accum_base),
                                          user_id=user_id)
                                    still_unresolved.append({
                                        "filename": filename,
                                        "symbol": symbol_name,
                                        "new_code": new_code,
                                        "old_code": old_code or "",
                                        "description": description,
                                        "_raw": edit_raw,
                                        "_snippet_reason": snip_reason,
                                        # CURRENT accumulated content — not symbol.code
                                        # (the pristine original). Showing stale content
                                        # made the correction model re-anchor against
                                        # lines that no longer exist (the correction-drop
                                        # bug).
                                        "_symbol_code": _accum_base,
                                        "_symbol_start": symbol.start_line,
                                    })
                                    continue
                    else:
                        # ── Degenerate-fragment guard ────────────────────────
                        # No old_code was supplied. If new_code is clearly only a
                        # FRAGMENT of a large symbol, applying it as a full-symbol
                        # replacement would destroy the rest of the symbol. Force a
                        # targeted-edit retry (old_code/new_code) instead of building
                        # a destructive find:<whole symbol> -> replace:<fragment> op.
                        _accum_frag_base = _symbol_accum.get(_akey, symbol.code)
                        frag_reason = _fragment_reason(_accum_frag_base, new_code)
                        if frag_reason:
                            still_unresolved.append({
                                "filename": filename,
                                "symbol": symbol_name,
                                "new_code": new_code,
                                "description": description,
                                "_raw": edit_raw,
                                "_snippet_reason": frag_reason,
                                # CURRENT accumulated content (see comment above)
                                "_symbol_code": _accum_frag_base,
                                "_symbol_start": symbol.start_line,
                            })
                            continue
                    # Record the latest merged symbol code for this symbol so a
                    # subsequent edit to the same symbol splices on top of it.
                    _symbol_accum[_akey] = edit_data["new_code"]
                    if _akey in _resolved_by_symbol:
                        # Collapse into the single change for this symbol: keep ONE
                        # operation (find=original, replace=fully-merged code) so
                        # there is never a conflicting second op on the same text.
                        _prev = _resolved_by_symbol[_akey]
                        _prev["edit_data"]["new_code"] = edit_data["new_code"]
                        # Preserve file-level companion ops from THIS edit —
                        # without this merge, a second edit to the same symbol
                        # silently discarded them (session 228e17ec fix). The
                        # model often sends an import edit twice, once with more
                        # context; the pair becomes one operation.
                        if edit_data.get("_extra_ops"):
                            _merged_ops, _redundant_ops = _merge_companion_ops(
                                _prev["edit_data"].get("_extra_ops") or [],
                                edit_data["_extra_ops"],
                            )
                            _prev["edit_data"]["_extra_ops"] = _merged_ops
                            if _redundant_ops:
                                _dlog("companion_op_redundant_dropped",
                                      session_id=session_id, user_id=user_id,
                                      filename=filename, symbol=symbol_name,
                                      dropped=len(_redundant_ops),
                                      kept=len(_merged_ops))
                        _prev.setdefault("_written", []).append(new_code)
                        _d_old = _prev["edit_data"].get("description", "")
                        _d_new = edit_data.get("description", "")
                        if _d_new and _d_new not in _d_old:
                            _prev["edit_data"]["description"] = (
                                f"{_d_old}; {_d_new}".strip("; ")
                            )
                    else:
                        _entry = {
                            "edit_data": edit_data,
                            "symbol": symbol,
                            "sf_entry": sf_entry,
                            "file_content": file_content,
                            "filename": filename,
                            # What the model wrote for this symbol. The composition
                            # check after resolution compares the combined code with
                            # the original symbol plus these texts.
                            "_written": [new_code],
                        }
                        _resolved_by_symbol[_akey] = _entry
                        resolved_edits.append(_entry)
                    _resolved_raw_keys.add((filename, symbol_name))
                    _dlog("edit_resolved",
                          session_id=session_id,
                          filename=filename,
                          symbol=symbol_name,
                          symbol_start=symbol.start_line,
                          symbol_end=symbol.end_line,
                          symbol_lines=symbol.end_line - symbol.start_line + 1,
                          had_old_code=bool(old_code),
                          had_line_numbers=bool(edit_start_line and edit_end_line),
                          user_id=user_id)
                else:
                    _kept_new_symbol = False
                    if not old_code and edit_start_line and edit_end_line and file_content:
                        try:
                            _ln_lines = file_content.splitlines(keepends=True)
                            _ln_s, _ln_e = int(edit_start_line), int(edit_end_line)
                            if 1 <= _ln_s <= _ln_e <= len(_ln_lines):
                                old_code = "".join(_ln_lines[_ln_s - 1:_ln_e]).rstrip("\n")
                                _dlog("new_symbol_old_code_from_lines",
                                      session_id=session_id, user_id=user_id,
                                      filename=filename, symbol=symbol_name,
                                      edit_start_line=_ln_s, edit_end_line=_ln_e)
                        except (TypeError, ValueError):
                            pass
                    if old_code and new_code is not None and file_content:
                        _ns_old, _ns_ok, _ns_why = _locate_snippet_in_text(
                            file_content, old_code,
                        )
                        if _ns_ok and _ns_old:
                            from services.text_region_promotion import (
                                new_symbol_region as _new_symbol_region,
                            )
                            _ns_sym, _ns_new, _ns_kept, _ns_reason = _new_symbol_region(
                                file_content, _ns_old, new_code, filename, symbol_name,
                            )
                            if _ns_kept and _ns_sym is not None:
                                # Two file-level edits may touch the same lines: the model
                                # often sends an import twice, once with more context. Keep
                                # one change that says it, never two that both apply.
                                _ns_op = {"find": _ns_sym.code, "replace": _ns_new}
                                _ns_clash = [
                                    _e for _e in resolved_edits
                                    if _e.get("_file_level") and _e["filename"] == filename
                                    and _e["symbol"].start_line <= _ns_sym.end_line
                                    and _ns_sym.start_line <= _e["symbol"].end_line
                                ]
                                _ns_prior = [
                                    {"find": _e["symbol"].code,
                                     "replace": _e["edit_data"].get("new_code") or ""}
                                    for _e in _ns_clash
                                ]
                                if any(_covers_op(_op, _ns_op) for _op in _ns_prior):
                                    _dlog("file_level_edit_already_collected",
                                          session_id=session_id, user_id=user_id,
                                          filename=filename, symbol=symbol_name,
                                          lines=f"{_ns_sym.start_line}-{_ns_sym.end_line}")
                                    _resolved_raw_keys.add((filename, symbol_name))
                                    _kept_new_symbol = True
                                elif _ns_clash and not all(_covers_op(_ns_op, _op) for _op in _ns_prior):
                                    _dlog("file_level_edit_overlaps_earlier_edit",
                                          session_id=session_id, user_id=user_id,
                                          filename=filename, symbol=symbol_name,
                                          lines=f"{_ns_sym.start_line}-{_ns_sym.end_line}",
                                          earlier=[f"{_e['symbol'].start_line}-{_e['symbol'].end_line}"
                                                   for _e in _ns_clash])
                                    still_unresolved.append({
                                        "filename": filename,
                                        "symbol": symbol_name,
                                        "new_code": new_code,
                                        "description": description,
                                        "old_code": old_code or "",
                                        "_raw": edit_raw,
                                        "_snippet_reason": (
                                            "This edit overlaps an earlier edit to the same lines without "
                                            "including it. Send one edit that does both."
                                        ),
                                        "_symbol_code": _ns_clash[0]["edit_data"].get("new_code") or "",
                                        "_symbol_start": _ns_clash[0]["symbol"].start_line,
                                    })
                                    _kept_new_symbol = True
                                else:
                                    # This edit includes the earlier ones it overlaps: it replaces them.
                                    if _ns_clash:
                                        resolved_edits[:] = [
                                            _r for _r in resolved_edits
                                            if not any(_r is _c for _c in _ns_clash)
                                        ]
                                        for _k in [_k for _k, _v in _resolved_by_symbol.items()
                                                   if any(_v is _c for _c in _ns_clash)]:
                                            del _resolved_by_symbol[_k]
                                    edit_data["new_code"] = _ns_new
                                    edit_data.pop("old_code", None)
                                    edit_data.pop("edit_start_line", None)
                                    edit_data.pop("edit_end_line", None)
                                    _ns_key = (
                                        filename,
                                        f"{_ns_sym.name}:{_ns_sym.start_line}-{_ns_sym.end_line}",
                                    )
                                    _entry = {
                                        "edit_data": edit_data,
                                        "symbol": _ns_sym,
                                        "sf_entry": sf_entry,
                                        "file_content": file_content,
                                        "filename": filename,
                                        "_written": [new_code],
                                        "_file_level": True,
                                    }
                                    _resolved_by_symbol[_ns_key] = _entry
                                    resolved_edits.append(_entry)
                                    _resolved_raw_keys.add((filename, symbol_name))
                                    _dlog("new_symbol_file_level_kept",
                                          session_id=session_id, user_id=user_id,
                                          filename=filename, symbol=symbol_name,
                                          anchor_line=_ns_sym.start_line,
                                          reason=_ns_reason, locate=_ns_why,
                                          replaced_earlier=len(_ns_clash))
                                    _kept_new_symbol = True
                    if not _kept_new_symbol:
                        still_unresolved.append({
                            "filename": filename,
                            "symbol": symbol_name,
                            "new_code": new_code,
                            "description": description,
                            "old_code": old_code or "",
                            "_raw": edit_raw,
                        })

            if not still_unresolved or resolve_round >= MAX_SYMBOL_RETRIES:
                if still_unresolved:
                    for item in still_unresolved:
                        _snip_r = item.get("_snippet_reason")
                        if _snip_r:
                            skipped_messages.append(
                                f"Edit to '{item['symbol']}' in {item['filename']} could not be "
                                f"anchored after {MAX_SYMBOL_RETRIES} correction attempts: {_snip_r}"
                            )
                            _reason = "edit_anchor_unmatched"
                        else:
                            skipped_messages.append(
                                f"Symbol '{item['symbol']}' not found in {item['filename']} after {MAX_SYMBOL_RETRIES} correction attempts"
                            )
                            _reason = "symbol_not_found"
                        skipped_changes_struct.append({
                            "filename": item.get("filename", ""),
                            "symbol": item.get("symbol", ""),
                            "reason": _reason,
                        })
                break

            # ── Disconnect checkpoint (session e4e9d098) ─────────────────
            # Evidence: a client disconnect during the correction round's
            # Claude call vaporized a fully-resolved 10.2KB edit that had
            # succeeded 31s earlier — the safety net in chat.py only saved
            # visible chat tokens.  Before entering the long, risky
            # correction wait, emit everything resolved SO FAR so the
            # stream wrapper can persist it if the connection dies.
            # Unknown SSE types are ignored by all frontend parsers
            # (verified: if/else-if dispatch in api/client.ts).
            if resolved_edits and not (_serial_plan or _serial_review):
                try:
                    _ckpt_payload = {
                        "resolve_round": resolve_round,
                        "unresolved_count": len(still_unresolved),
                        "resolved": [
                            {
                                "filename": _ck["filename"],
                                "symbol": getattr(
                                    _ck["symbol"], "name", "?"
                                ),
                                "description": _ck["edit_data"].get(
                                    "description", ""
                                ),
                                "new_code": _ck["edit_data"].get(
                                    "new_code", ""
                                ),
                            }
                            for _ck in resolved_edits
                        ],
                    }
                    # ── Full-fidelity recovery attach (session 430d9711) ──
                    # The thin `resolved` list above CANNOT render or apply on
                    # the frontend (no diff / id / full-symbol / original_code
                    # -> InlineDiffCard ghost-diff filter drops it, POST /apply
                    # 422s). Attach a render/apply-ready `changes_by_file` built
                    # the same way the normal done path builds it, so a
                    # disconnect during the upcoming correction wait can be
                    # recovered as real diff cards, not a dead markdown bubble.
                    try:
                        from services.checkpoint_recovery import (
                            enrich_checkpoint_payload as _enrich_ckpt,
                        )
                        from services.session_file_store import (
                            resolve_session_file_id as _rsf_ckpt,
                        )
                        _enrich_ckpt(
                            _ckpt_payload, resolved_edits,
                            make_diff=_make_diff,
                            resolve_file_id=lambda _fn: _rsf_ckpt(session_id, _fn),
                            session_id=session_id, user_id=user_id, dlog=_dlog,
                        )
                    except Exception as _enrich_err:
                        _dlog("resolution_checkpoint_enrich_error",
                              session_id=session_id, user_id=user_id,
                              error=str(_enrich_err)[:200])
                    _dlog("resolution_checkpoint_emitted",
                          session_id=session_id,
                          resolve_round=resolve_round,
                          resolved_count=len(resolved_edits),
                          unresolved_count=len(still_unresolved),
                          recoverable=bool(_ckpt_payload.get("changes_by_file")),
                          payload_bytes=len(json.dumps(_ckpt_payload)),
                          user_id=user_id)
                    yield sse({"type": "checkpoint",
                               "content": json.dumps(_ckpt_payload)})
                except Exception as _ckpt_err:
                    _dlog("resolution_checkpoint_error",
                          session_id=session_id,
                          error=str(_ckpt_err)[:200],
                          user_id=user_id)

            # ── Silent correction call ────────────────────────────────────
            yield sse({"type": "progress",
                       "content": f"Correcting symbol references ({resolve_round + 1}/{MAX_SYMBOL_RETRIES})..."})

            correction_text = _build_symbol_correction(still_unresolved, symbol_maps_by_name)
            _dlog("correction_prompt_sent",
                  session_id=session_id,
                  resolve_round=resolve_round,
                  unresolved_count=len(still_unresolved),
                  unresolved=[{"f": x.get("filename"), "s": x.get("symbol"), "reason": x.get("_snippet_reason")} for x in still_unresolved],
                  correction_prompt=correction_text,
                      user_id=user_id)
            correction_msgs = messages + [
                {"role": "assistant", "content": full_response or "(analyzing code...)"},
                {"role": "user", "content": correction_text},
            ]

            try:
                # Run non-streaming call with keepalive pings so proxy stays alive
                if aclient is not None:
                    _corr_correction_model = model_for("qa_correction")  # R25: corrections always use Claude
                    _dlog("correction_call_config", session_id=session_id,
                          model=_corr_correction_model,
                          wrapper="safe_claude_call",
                          resolve_round=resolve_round)
                    _corr_coro = _safe_claude_call_refusal_fallback(
                        aclient,
                        model=_corr_correction_model,
                        desired_text_tokens=12000,
                        thinking_budget=4000,
                        retry_on_starve=True,
                        system=system_prompt,
                        messages=correction_msgs,
                    )
                elif _is_grok_model(arch_model):
                    # No Anthropic key AND the architect model is Grok — Grok
                    # correction fallback instead of silently skipping symbol
                    # correction. Additive third branch: the Claude branch above
                    # and the GPT branch below are unchanged. See
                    # services/grok_correction.py.
                    from services.grok_correction import safe_grok_correction_call
                    _corr_correction_model = arch_model  # user-selected Grok id (4.5 or 4.6)
                    _dlog("correction_call_config", session_id=session_id,
                          model=_corr_correction_model,
                          wrapper="safe_grok_correction_call",
                          resolve_round=resolve_round)
                    _corr_coro = safe_grok_correction_call(
                        _get_client_for_model(arch_model, user_id, session_id=session_id),
                        model=_corr_correction_model,
                        desired_text_tokens=12000,
                        system=system_prompt,
                        messages=correction_msgs,
                        chat_create=_chat_create,
                        dlog=_dlog,
                        get_setting=get_setting,
                        session_id=session_id, user_id=user_id,
                    )
                else:
                    # No Anthropic key configured (GPT-only user) — fall back
                    # to GPT 5.6 Terra instead of silently skipping symbol
                    # correction. See services/gpt_correction.py for rationale.
                    from services.gpt_correction import safe_gpt_correction_call
                    _corr_correction_model = "gpt-5.6-terra"
                    _dlog("correction_call_config", session_id=session_id,
                          model=_corr_correction_model,
                          wrapper="safe_gpt_correction_call",
                          resolve_round=resolve_round)
                    _corr_coro = safe_gpt_correction_call(
                        _get_client(user_id),
                        model=_corr_correction_model,
                        desired_text_tokens=12000,
                        system=system_prompt,
                        messages=correction_msgs,
                        chat_create=_chat_create,
                        dlog=_dlog,
                        get_setting=get_setting,
                        session_id=session_id, user_id=user_id,
                    )
                _corr_task = asyncio.create_task(_corr_coro)
                # ── Deadline + visible heartbeat (session e4e9d098 fix 3) ──
                # Evidence: this loop kept a run alive with invisible
                # keepalives while the UI showed a frozen "Correcting symbol
                # references..." — and it has no overall deadline, so a hung
                # Claude call would keepalive forever.  Emit elapsed-time
                # progress the user can SEE, and give up cleanly at 180s
                # (routes to the existing correction-failed handler; already-
                # resolved edits still ship).
                _corr_t0 = time.time()
                while not _corr_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(_corr_task), timeout=20.0)
                    except asyncio.TimeoutError:
                        # ── Pipeline deadline (symbol-reference correction) ─
                        if _pipeline_over_budget():
                            _corr_task.cancel()
                            _dlog("pipeline_deadline_skip",
                                  session_id=session_id, user_id=user_id,
                                  phase="symbol_correction_keepalive",
                                  resolve_round=resolve_round,
                                  elapsed_s=round(time.time() - _pipeline_t0, 1),
                                  deadline_s=PIPELINE_DEADLINE_S)
                            raise TimeoutError(
                                "pipeline deadline exceeded during symbol correction"
                            )
                        _corr_elapsed = time.time() - _corr_t0
                        if _corr_elapsed >= 180.0:
                            _corr_task.cancel()
                            _dlog("correction_call_deadline",
                                  session_id=session_id,
                                  resolve_round=resolve_round,
                                  elapsed_s=round(_corr_elapsed, 1),
                                  user_id=user_id)
                            raise TimeoutError(
                                "correction call exceeded 180s deadline"
                            )
                        _dlog("correction_call_keepalive",
                              session_id=session_id, user_id=user_id,
                              resolve_round=resolve_round,
                              elapsed_s=round(_corr_elapsed, 1))
                        yield sse({
                            "type": "progress",
                            "content": (
                                f"Correcting symbol references "
                                f"({resolve_round + 1}/{MAX_SYMBOL_RETRIES})"
                                f"… still working ({int(_corr_elapsed)}s)"
                            ),
                        })
                corr_resp = _corr_task.result()

                corr_text = "".join(
                    block.text for block in corr_resp.content if hasattr(block, "text")
                )
                _dlog("correction_response",
                      session_id=session_id,
                      resolve_round=resolve_round,
                      response_chars=len(corr_text),
                      response_preview=corr_text,
                          user_id=user_id)

                # Extract new edit blocks from correction response
                new_pending = []
                _cs, _cb = "normal", ""
                for char in corr_text:
                    if _cs == "normal":
                        _cb += char
                        if _cb.endswith(EDIT_OPEN):
                            _cb, _cs = "", "in_edit"
                    else:
                        _cb += char
                        if _cb.endswith(EDIT_CLOSE):
                            new_pending.append(_cb[:-len(EDIT_CLOSE)])
                            _cb, _cs = "", "normal"
                # Filter correction edits: drop only TRUE duplicates — edits for
                # symbols that were already successfully resolved in a prior
                # round. The correction prompt explicitly instructs the model to
                # retarget an unresolved edit to a DIFFERENT (real) symbol name,
                # so gatekeeping against the original unresolved-symbol name here
                # silently discarded every correctly-retargeted edit (the
                # correction-drop bug — session 9687de0e). Checking against
                # _resolved_raw_keys (symbols already successfully applied)
                # instead preserves the original anti-duplicate intent without
                # blocking legitimate retargeting.
                _filtered_pending = []
                for _np_raw in (new_pending or []):
                    try:
                        _np_parsed = json.loads(_np_raw)
                        _np_key = (_np_parsed.get("filename", ""), _np_parsed.get("symbol", ""))
                        if _np_key not in _resolved_raw_keys:
                            _filtered_pending.append(_np_raw)
                        else:
                            _dlog("correction_edit_skipped_already_resolved",
                                  session_id=session_id,
                                  filename=_np_parsed.get("filename", ""),
                                  symbol=_np_parsed.get("symbol", ""),
                                  user_id=user_id)
                    except Exception:
                        _filtered_pending.append(_np_raw)
                pending_edits = _filtered_pending

                # ── Correction search-and-retry ───────────────────────────
                # When Claude asks for a <search_request> instead of emitting
                # edit blocks, execute the search inline and issue one more
                # Claude call so it can produce the edit with verbatim anchors.
                if not new_pending:
                    if "<cannot_anchor" in corr_text:
                        # Model honestly can't anchor — log it; the existing
                        # no-edit path below already degrades to skipped.
                        _dlog("correction_cannot_anchor",
                              session_id=session_id,
                              resolve_round=resolve_round,
                              response_preview=corr_text[:300],
                              user_id=user_id)
                    import re as _re_corr
                    _csm = _re_corr.search(
                        r'<search_request>\s*(\{.*?\})\s*</search_request>',
                        corr_text, _re_corr.DOTALL
                    )
                    if _csm:
                        try:
                            _creq = json.loads(_csm.group(1))
                            _cterms = _creq.get("terms", [])
                            if _cterms:
                                _csr = _resolve_search_multifile(
                                    _cterms, symbol_maps_by_name,
                                    file_content_lookup_stream
                                )
                                _dlog("correction_search_executed",
                                      session_id=session_id,
                                      resolve_round=resolve_round,
                                      terms=_cterms,
                                      results_chars=len(_csr),
                                      results_preview=_csr,
                                      user_id=user_id)
                                _fu_msgs = correction_msgs + [
                                    {"role": "assistant", "content": corr_text},
                                    {"role": "user", "content": (
                                        "Search results for your request:\n\n"
                                        + _csr
                                        + "\n\nNow write your corrected <surgical_edit> block(s). "
                                        "Use the EXACT verbatim lines shown above as your "
                                        "old_code anchor — copy them character-for-character. "
                                        "If you cannot locate the exact code to anchor on, "
                                        "reply <cannot_anchor reason='...'/> instead of "
                                        "guessing — never fabricate an anchor."
                                    )},
                                ]
                                _dlog("correction_followup_call_config",
                                      session_id=session_id,
                                      model=model_for("qa_correction"),
                                      wrapper="safe_claude_call")
                                if aclient is not None:
                                    _fu_coro = _safe_claude_call_refusal_fallback(
                                        aclient,
                                        model=model_for("qa_correction"),
                                        desired_text_tokens=12000,
                                        thinking_budget=4000,
                                        retry_on_starve=True,
                                        system=system_prompt,
                                        messages=_fu_msgs,
                                    )
                                elif _is_grok_model(arch_model):
                                    # No Anthropic key + Grok architect — Grok
                                    # correction fallback. Additive third
                                    # branch; Claude above / GPT below
                                    # unchanged. See services/grok_correction.py.
                                    from services.grok_correction import safe_grok_correction_call
                                    _dlog("correction_followup_grok_fallback",
                                          session_id=session_id, user_id=user_id)
                                    _fu_coro = safe_grok_correction_call(
                                        _get_client_for_model(arch_model, user_id, session_id=session_id),
                                        model=arch_model,
                                        desired_text_tokens=12000,
                                        system=system_prompt,
                                        messages=_fu_msgs,
                                        chat_create=_chat_create,
                                        dlog=_dlog,
                                        get_setting=get_setting,
                                        session_id=session_id, user_id=user_id,
                                    )
                                else:
                                    # No Anthropic key (GPT-only user) — GPT 5.6
                                    # Terra fallback. See services/gpt_correction.py.
                                    from services.gpt_correction import safe_gpt_correction_call
                                    _dlog("correction_followup_gpt_fallback",
                                          session_id=session_id, user_id=user_id)
                                    _fu_coro = safe_gpt_correction_call(
                                        _get_client(user_id),
                                        model="gpt-5.6-terra",
                                        desired_text_tokens=12000,
                                        system=system_prompt,
                                        messages=_fu_msgs,
                                        chat_create=_chat_create,
                                        dlog=_dlog,
                                        get_setting=get_setting,
                                        session_id=session_id, user_id=user_id,
                                    )
                                _fu_task = asyncio.create_task(_fu_coro)
                                _fu_t0 = time.time()
                                while not _fu_task.done():
                                    try:
                                        await asyncio.wait_for(
                                            asyncio.shield(_fu_task), timeout=20.0
                                        )
                                    except asyncio.TimeoutError:
                                        _fu_el = int(time.time() - _fu_t0)
                                        yield sse({"type": "progress",
                                                   "content": f"Correction follow-up… ({_fu_el}s)"})
                                _fu_resp = _fu_task.result()
                                _fu_text = "".join(
                                    b.text for b in _fu_resp.content
                                    if hasattr(b, "text")
                                )
                                _dlog("correction_followup_response",
                                      session_id=session_id,
                                      resolve_round=resolve_round,
                                      duration_s=round(time.time() - _fu_t0, 1),
                                      response_chars=len(_fu_text),
                                      response_preview=_fu_text,
                                      user_id=user_id)
                                # Extract edit blocks from follow-up response
                                _fup = _extract_edit_blocks(_fu_text)

                                # ── Second follow-up: honor a <file_request> ──
                                # Proven bug (session e3f0e267): when this
                                # first follow-up asked for a file instead of
                                # emitting an edit, nothing fetched it — the
                                # request was silently dropped and both
                                # unresolved edits vanished (resolved_count=0,
                                # skipped_count=0, no trace). Give it the file
                                # it asked for and one more real chance.
                                if not _fup and "<file_request>" in _fu_text:
                                    _fr_ctx = _fetch_requested_files_context(
                                        _fu_text, file_content_lookup_stream
                                    )
                                    _dlog("correction_followup_file_request_fulfilled",
                                          session_id=session_id,
                                          resolve_round=resolve_round,
                                          context_chars=len(_fr_ctx),
                                          user_id=user_id)
                                    if _fr_ctx:
                                        _fu2_msgs = _fu_msgs + [
                                            {"role": "assistant", "content": _fu_text},
                                            {"role": "user", "content": (
                                                "Here is the file you requested:\n\n"
                                                + _fr_ctx
                                                + "\n\nNow write your corrected "
                                                "<surgical_edit> block(s). Use the "
                                                "EXACT verbatim lines shown above as "
                                                "your old_code anchor — copy them "
                                                "character-for-character. If you "
                                                "truly cannot locate the code to "
                                                "anchor on, reply "
                                                "<cannot_anchor reason='...'/> "
                                                "instead of guessing."
                                            )},
                                        ]
                                        _dlog("correction_followup2_call_config",
                                              session_id=session_id,
                                              model=model_for("qa_correction"),
                                              wrapper="safe_claude_call",
                                              resolve_round=resolve_round)
                                        if aclient is not None:
                                            _fu2_coro = _safe_claude_call_refusal_fallback(
                                                aclient,
                                                model=model_for("qa_correction"),
                                                desired_text_tokens=12000,
                                                thinking_budget=4000,
                                                retry_on_starve=True,
                                                system=system_prompt,
                                                messages=_fu2_msgs,
                                            )
                                        elif _is_grok_model(arch_model):
                                            # No Anthropic key + Grok architect —
                                            # Grok correction fallback. Additive
                                            # third branch; Claude above / GPT
                                            # below unchanged. See
                                            # services/grok_correction.py.
                                            from services.grok_correction import safe_grok_correction_call
                                            _dlog("correction_followup2_grok_fallback",
                                                  session_id=session_id, user_id=user_id)
                                            _fu2_coro = safe_grok_correction_call(
                                                _get_client_for_model(arch_model, user_id, session_id=session_id),
                                                model=arch_model,
                                                desired_text_tokens=12000,
                                                system=system_prompt,
                                                messages=_fu2_msgs,
                                                chat_create=_chat_create,
                                                dlog=_dlog,
                                                get_setting=get_setting,
                                                session_id=session_id, user_id=user_id,
                                            )
                                        else:
                                            # No Anthropic key (GPT-only user) —
                                            # GPT 5.6 Terra fallback. See
                                            # services/gpt_correction.py.
                                            from services.gpt_correction import safe_gpt_correction_call
                                            _dlog("correction_followup2_gpt_fallback",
                                                  session_id=session_id, user_id=user_id)
                                            _fu2_coro = safe_gpt_correction_call(
                                                _get_client(user_id),
                                                model="gpt-5.6-terra",
                                                desired_text_tokens=12000,
                                                system=system_prompt,
                                                messages=_fu2_msgs,
                                                chat_create=_chat_create,
                                                dlog=_dlog,
                                                get_setting=get_setting,
                                                session_id=session_id, user_id=user_id,
                                            )
                                        _fu2_task = asyncio.create_task(_fu2_coro)
                                        _fu2_t0 = time.time()
                                        while not _fu2_task.done():
                                            try:
                                                await asyncio.wait_for(
                                                    asyncio.shield(_fu2_task), timeout=20.0
                                                )
                                            except asyncio.TimeoutError:
                                                _fu2_el = int(time.time() - _fu2_t0)
                                                yield sse({"type": "progress",
                                                           "content": f"Correction follow-up… ({_fu2_el}s)"})
                                        _fu2_resp = _fu2_task.result()
                                        _fu2_text = "".join(
                                            b.text for b in _fu2_resp.content
                                            if hasattr(b, "text")
                                        )
                                        _dlog("correction_followup2_response",
                                              session_id=session_id,
                                              resolve_round=resolve_round,
                                              duration_s=round(time.time() - _fu2_t0, 1),
                                              response_chars=len(_fu2_text),
                                              response_preview=_fu2_text,
                                              user_id=user_id)
                                        _fup = _extract_edit_blocks(_fu2_text)

                                if _fup:
                                    # Same fix as the main correction filter above:
                                    # drop only TRUE duplicates (already-resolved
                                    # symbols), not legitimate retargets to a
                                    # different (correct) symbol name.
                                    _fup_filtered = []
                                    for _fup_raw in _fup:
                                        try:
                                            _fup_parsed = json.loads(_fup_raw)
                                            _fup_key = (_fup_parsed.get("filename", ""), _fup_parsed.get("symbol", ""))
                                            if _fup_key not in _resolved_raw_keys:
                                                _fup_filtered.append(_fup_raw)
                                            else:
                                                _dlog("correction_followup_edit_skipped_already_resolved",
                                                      session_id=session_id,
                                                      filename=_fup_parsed.get("filename", ""),
                                                      symbol=_fup_parsed.get("symbol", ""),
                                                      user_id=user_id)
                                        except Exception:
                                            _fup_filtered.append(_fup_raw)
                                    pending_edits = _fup_filtered or _fup
                        except Exception as _cse:
                            _dlog("correction_search_failed",
                                  session_id=session_id,
                                  error=str(_cse),
                                  user_id=user_id)
                    elif "<file_request>" in corr_text:
                        # Model asked to see a whole file up front instead of
                        # searching first. Same fulfillment path as the
                        # second follow-up below — proven bug (session
                        # e3f0e267): this branch didn't exist at all, so the
                        # request was silently dropped and both edits
                        # vanished with resolved_count=0, skipped_count=0.
                        try:
                            _fr0_ctx = _fetch_requested_files_context(
                                corr_text, file_content_lookup_stream
                            )
                            _dlog("correction_file_request_fulfilled",
                                  session_id=session_id,
                                  resolve_round=resolve_round,
                                  context_chars=len(_fr0_ctx),
                                  user_id=user_id)
                            if _fr0_ctx:
                                _fu0_msgs = correction_msgs + [
                                    {"role": "assistant", "content": corr_text},
                                    {"role": "user", "content": (
                                        "Here is the file you requested:\n\n"
                                        + _fr0_ctx
                                        + "\n\nNow write your corrected "
                                        "<surgical_edit> block(s). Use the "
                                        "EXACT verbatim lines shown above as "
                                        "your old_code anchor — copy them "
                                        "character-for-character. If you "
                                        "truly cannot locate the code to "
                                        "anchor on, reply "
                                        "<cannot_anchor reason='...'/> "
                                        "instead of guessing."
                                    )},
                                ]
                                _dlog("correction_followup_call_config",
                                      session_id=session_id,
                                      model=model_for("qa_correction"),
                                      wrapper="safe_claude_call",
                                      resolve_round=resolve_round)
                                if aclient is not None:
                                    _fu0_coro = _safe_claude_call_refusal_fallback(
                                        aclient,
                                        model=model_for("qa_correction"),
                                        desired_text_tokens=12000,
                                        thinking_budget=4000,
                                        retry_on_starve=True,
                                        system=system_prompt,
                                        messages=_fu0_msgs,
                                    )
                                elif _is_grok_model(arch_model):
                                    # No Anthropic key + Grok architect — Grok
                                    # correction fallback. Additive third
                                    # branch; Claude above / GPT below
                                    # unchanged. See services/grok_correction.py.
                                    from services.grok_correction import safe_grok_correction_call
                                    _dlog("correction_followup0_grok_fallback",
                                          session_id=session_id, user_id=user_id)
                                    _fu0_coro = safe_grok_correction_call(
                                        _get_client_for_model(arch_model, user_id, session_id=session_id),
                                        model=arch_model,
                                        desired_text_tokens=12000,
                                        system=system_prompt,
                                        messages=_fu0_msgs,
                                        chat_create=_chat_create,
                                        dlog=_dlog,
                                        get_setting=get_setting,
                                        session_id=session_id, user_id=user_id,
                                    )
                                else:
                                    # No Anthropic key (GPT-only user) — GPT 5.6
                                    # Terra fallback. See services/gpt_correction.py.
                                    from services.gpt_correction import safe_gpt_correction_call
                                    _dlog("correction_followup0_gpt_fallback",
                                          session_id=session_id, user_id=user_id)
                                    _fu0_coro = safe_gpt_correction_call(
                                        _get_client(user_id),
                                        model="gpt-5.6-terra",
                                        desired_text_tokens=12000,
                                        system=system_prompt,
                                        messages=_fu0_msgs,
                                        chat_create=_chat_create,
                                        dlog=_dlog,
                                        get_setting=get_setting,
                                        session_id=session_id, user_id=user_id,
                                    )
                                _fu0_task = asyncio.create_task(_fu0_coro)
                                _fu0_t0 = time.time()
                                while not _fu0_task.done():
                                    try:
                                        await asyncio.wait_for(
                                            asyncio.shield(_fu0_task), timeout=20.0
                                        )
                                    except asyncio.TimeoutError:
                                        _fu0_el = int(time.time() - _fu0_t0)
                                        yield sse({"type": "progress",
                                                   "content": f"Correction follow-up… ({_fu0_el}s)"})
                                _fu0_resp = _fu0_task.result()
                                _fu0_text = "".join(
                                    b.text for b in _fu0_resp.content
                                    if hasattr(b, "text")
                                )
                                _dlog("correction_followup_response",
                                      session_id=session_id,
                                      resolve_round=resolve_round,
                                      duration_s=round(time.time() - _fu0_t0, 1),
                                      response_chars=len(_fu0_text),
                                      response_preview=_fu0_text,
                                      user_id=user_id)
                                _fu0up = _extract_edit_blocks(_fu0_text)
                                if _fu0up:
                                    _fu0up_filtered = []
                                    for _fu0_raw in _fu0up:
                                        try:
                                            _fu0_parsed = json.loads(_fu0_raw)
                                            _fu0_key = (_fu0_parsed.get("filename", ""), _fu0_parsed.get("symbol", ""))
                                            if _fu0_key not in _resolved_raw_keys:
                                                _fu0up_filtered.append(_fu0_raw)
                                            else:
                                                _dlog("correction_followup_edit_skipped_already_resolved",
                                                      session_id=session_id,
                                                      filename=_fu0_parsed.get("filename", ""),
                                                      symbol=_fu0_parsed.get("symbol", ""),
                                                      user_id=user_id)
                                        except Exception:
                                            _fu0up_filtered.append(_fu0_raw)
                                    pending_edits = _fu0up_filtered or _fu0up
                        except Exception as _cfe:
                            _dlog("correction_file_request_failed",
                                  session_id=session_id,
                                  error=str(_cfe),
                                  user_id=user_id)

            except Exception as _corr_fail:
                # Log the actual failure — this bare handler previously
                # swallowed the reason (session e4e9d098 audit).
                _dlog("correction_call_failed",
                      session_id=session_id,
                      resolve_round=resolve_round,
                      error=str(_corr_fail)[:300],
                      error_type=type(_corr_fail).__name__,
                      user_id=user_id)
                for item in still_unresolved:
                    skipped_messages.append(f"Symbol '{item['symbol']}' not found in {item['filename']} — skipped")
                    skipped_changes_struct.append({
                        "filename": item.get("filename", ""),
                        "symbol": item.get("symbol", ""),
                        "reason": "correction_failed",
                    })
                break

            # ── Silent-evaporation guard ──────────────────────────────────
            # Proven bug (session e3f0e267): a correction round can complete
            # WITHOUT raising (so the except-handler above never runs) yet
            # still fail to produce any usable edit — e.g. the model's final
            # word was a <file_request>/<search_request> that led nowhere,
            # or any other non-cooperative reply. In that case `pending_edits`
            # is empty going into the next round, whose edit-processing loop
            # then trivially computes `still_unresolved == []` and treats
            # that as "everything resolved" — silently discarding items that
            # went in unresolved. Two independent real sessions hit exactly
            # this: resolved_count=0, skipped_count=0, no skip message, no
            # error surfaced to the user, edits just gone. If this round
            # still has unresolved items and produced no new candidate edits
            # to try, finalize them as skipped HERE instead of laundering
            # them into a false "nothing left to do."
            if still_unresolved and not pending_edits:
                _dlog("correction_round_produced_no_edit",
                      session_id=session_id,
                      resolve_round=resolve_round,
                      unresolved_count=len(still_unresolved),
                      unresolved=[{"f": x.get("filename"), "s": x.get("symbol")}
                                  for x in still_unresolved],
                      user_id=user_id)
                for item in still_unresolved:
                    skipped_messages.append(
                        f"Symbol '{item['symbol']}' not found in {item['filename']} — "
                        "correction round produced no usable edit or context request"
                    )
                    skipped_changes_struct.append({
                        "filename": item.get("filename", ""),
                        "symbol": item.get("symbol", ""),
                        "reason": "correction_no_edit_produced",
                    })
                break

        # ── Composition self-check ───────────────────────────────────────────
        # A correctly combined symbol holds only lines that were already in it
        # or that an edit wrote. A block of other code means the edits were
        # combined wrongly (session 53541a52: a window cut from the untouched
        # file replaced every edit collected so far, and the change would have
        # duplicated 60 helper functions on Apply). Do not show such a change
        # or spend a review and repair rounds on it.
        for _ce in list(resolved_edits):
            _ce_written = _ce.get("_written")
            if _ce_written is None:
                continue
            _ce_excess = _foreign_lines(
                _ce["edit_data"].get("new_code") or "",
                _ce["symbol"].code or "",
                _ce_written,
            )
            if not _has_foreign_block(_ce_excess):
                continue
            resolved_edits[:] = [_r for _r in resolved_edits if _r is not _ce]
            _dlog("composition_check_failed",
                  session_id=session_id, user_id=user_id,
                  filename=_ce["filename"], symbol=_ce["symbol"].name,
                  symbol_range=f"{_ce['symbol'].start_line}-{_ce['symbol'].end_line}",
                  foreign_line_count=sum(_ce_excess.values()),
                  examples=[ln[:120] for ln in list(_ce_excess)[:5]])
            skipped_messages.append(
                f"Edits to '{_ce['symbol'].name}' in {_ce['filename']} could not be combined "
                f"without adding {sum(_ce_excess.values())} lines that none of them wrote."
            )
            skipped_changes_struct.append({
                "filename": _ce["filename"],
                "symbol": _ce["symbol"].name,
                "reason": "composition_mismatch",
            })

        # A change whose span and code a sibling already contains is a duplicate card.
        resolved_edits[:] = collapse_contained(
            resolved_edits, _dlog, session_id=session_id, user_id=user_id)

        # ── Build SurgicalChange objects with parallel QA ────────────────────
        # Run all QA checks concurrently (asyncio.gather) so 2 changes take the
        # same time as 1. Send SSE keepalive pings every 20 s so Railway/Vercel
        # doesn't kill the connection during long QA runs.

        _dlog("resolution_summary",
              session_id=session_id,
              resolved_count=len(resolved_edits),
              skipped_count=len(skipped_changes_struct),
              resolved_symbols=[(r["filename"], r["symbol"].name, r["symbol"].start_line, r["symbol"].end_line) for r in resolved_edits],
              skipped_details=skipped_changes_struct[:10],
              user_id=user_id)

        _qa_t0 = time.time()
        if _phase_open == "edit":
            _end = _tool_tracker.end(f"Resolved {len(resolved_edits)} edit(s)")
            if _end:
                yield sse(_end)
            _phase_open = None
        if _plan_build:
            _dlog("plan_build_qa_off",
                  session_id=session_id, user_id=user_id,
                  change_count=len(resolved_edits),
                  resolution_duration_s=round(time.time() - _resolution_t0, 1),
                  pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))
        else:
            _dlog("qa_phase_start",
                  session_id=session_id, user_id=user_id,
                  change_count=len(resolved_edits),
                  resolution_duration_s=round(time.time() - _resolution_t0, 1),
                  pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))
            _ev = _tool_tracker.phase(
                "qa", "Running QA", "Ran QA",
                f"{len(resolved_edits)} changes",
            )
            if _ev:
                yield sse(_ev)
                _phase_open = "qa"
            yield sse({"type": "progress", "content": f"Running QA on {len(resolved_edits)} change(s)..."})

        # Build shared context once — same view the architect had
        _qa_other_parts = []
        for _fn, (_sm, _sf) in symbol_maps_by_name.items():
            if _sm is None:
                continue
            _syms_brief = [
                f"  [{s.symbol_type.value}] {s.full_path} (L{s.start_line}–{s.end_line}, {s.end_line-s.start_line+1}L)"
                for s in _sm.symbols
            ]
            imports = getattr(_sm, "imports", [])
            import_block = ("IMPORTS:\n" + "\n".join(f"  {i}" for i in imports) + "\n") if imports else ""
            _qa_other_parts.append(f"FILE: {_fn}\n{import_block}SYMBOLS:\n" + "\n".join(_syms_brief))
        _qa_other_context = "\n\n".join(_qa_other_parts)
        if accumulated_search_results:
            _qa_other_context += "\n\n" + accumulated_search_results

        _all_descriptions = [
            r["edit_data"].get("description", "")
            for r in resolved_edits if r["edit_data"].get("description")
        ]

        # v3.13.0: Richer companion-edit context for QA cross-dependency awareness
        _all_edit_summaries = []
        for _re in resolved_edits:
            _ed = _re["edit_data"]
            _sym_name = _re["symbol"].name if _re.get("symbol") else "unknown"
            _fname = _re.get("filename", "")
            _all_edit_summaries.append({
                "symbol": _sym_name,
                "filename": _fname,
                "description": _ed.get("description", ""),
            })

        from models.schemas import QAResult as _QAResult

        # Pre-build diffs and change shells (no I/O — instant)
        change_shells = []

        # ── Fix 1: cross-change ordering ─────────────────────────────────
        # When multiple changes target the same file, QA must see the file
        # state AFTER previous changes are applied — not the original.
        # Example: change 1 adds a helper, change 2 calls it.
        # QA for change 2 must see the helper already present.
        # We apply each change to an in-memory copy sequentially so every
        # QA call receives the correct intermediate "before" state.
        from services.surgical_editor import apply_change as _apply_change_fn
        _intermediate_contents: dict = {}   # fname -> content after prior changes

        for i, resolved in enumerate(resolved_edits):
            edit_data    = resolved["edit_data"]
            symbol       = resolved["symbol"]
            sf_entry     = resolved["sf_entry"]
            file_content = resolved["file_content"]
            filename     = resolved["filename"]
            new_code     = edit_data.get("new_code", "")
            description  = edit_data.get("description", "")

            # Seed intermediate state on first touch for this file
            if filename not in _intermediate_contents:
                _intermediate_contents[filename] = file_content

            # QA sees the file state AFTER all previous changes to this file
            # (Fix 1: cross-change ordering — needed so change #2 can see
            # a helper added by change #1 in the same run).
            #
            # v3.14.0 — Path Q fix: when the symbol's OWN original text is
            # still present verbatim in the intermediate file (i.e. no prior
            # change in this run touched this exact span), scope QA's
            # "before" snapshot down to just that symbol instead of the
            # whole file. Passing the whole file as `original_code` while
            # `new_code` is a small scoped edit (e.g. a ~40-line import-only
            # `_preamble` edit against an 878-line file) makes QA compare
            # apples to oranges and misfire "catastrophic truncation" on
            # every correctly-scoped small edit — proven in
            # surgical_debug_c557dd1b.jsonl (AddJobModal.jsx, RegionBatchGenerator.jsx).
            # Fall back to the whole intermediate file only when the
            # symbol's original text can no longer be found verbatim —
            # exactly the cross-change case Fix 1 was built for.
            _qa_intermediate = _intermediate_contents[filename]
            if symbol.code and symbol.code in _qa_intermediate:
                qa_original_content = symbol.code
                _dlog("qa_original_content_scoped_to_symbol",
                      session_id=session_id, filename=filename,
                      symbol=symbol.name,
                      symbol_lines=len(symbol.code.splitlines()),
                      whole_file_lines=len(_qa_intermediate.splitlines()))
            else:
                qa_original_content = _qa_intermediate
                _dlog("qa_original_content_fallback_whole_file",
                      session_id=session_id, filename=filename,
                      symbol=symbol.name,
                      reason="symbol_code_not_found_verbatim_prior_change_in_run",
                      whole_file_lines=len(_qa_intermediate.splitlines()))

            diff = _make_diff(symbol.code, new_code, symbol.name)
            _tgt, _repl = _compute_target_element(symbol.code, new_code)

            # File-level companion ops (resolution-phase fallback): include
            # them in the diff and describe them to QA — otherwise a no-op
            # sentinel symbol edit looks like an empty change.
            _x_ops = list(edit_data.get("_extra_ops") or [])
            _x_note = ""
            if _x_ops:
                for _xop in _x_ops:
                    diff += ("\n" if diff else "") + _make_diff(
                        _xop["find"], _xop["replace"],
                        f"{filename} (file-level companion)",
                    )
                _x_note = "\n\n".join(
                    "[File-level companion edit applied OUTSIDE the target "
                    f"symbol in {filename}]\nBEFORE:\n{_xop['find']}\n"
                    f"AFTER:\n{_xop['replace']}"
                    for _xop in _x_ops
                )

            _same_run = "\n".join(
                f"  \u2022 [{s['symbol']} in {s['filename']}] {s['description']}"
                for j, s in enumerate(_all_edit_summaries) if j != i and s["description"]
            )

            _targeted_ctx = ""
            try:
                from services.context_resolver import resolve_context_requests as _rcr
                if symbol.name:
                    _targeted_ctx = _rcr(
                        requests=[{"type": "callers", "name": symbol.name},
                                  {"type": "usages",  "name": symbol.name}],
                        symbol_maps_by_name=symbol_maps_by_name,
                        requesting_file=filename,
                    )
            except Exception:
                pass

            # Advance the intermediate state so the NEXT change on this file
            # sees this change already applied.
            try:
                _sc_proxy = type("_SC", (), {
                    "new_code": new_code,
                    "original_code": symbol.code,
                    "symbol": symbol,
                    "operations": [{"find": symbol.code, "replace": new_code}] + _x_ops,
                    "applied": False,
                })()
                _intermediate_contents[filename] = _apply_change_fn(
                    _intermediate_contents[filename], _sc_proxy
                )
            except Exception:
                pass  # keep current intermediate if apply fails; QA still runs

            # ── _dlog: prove _x_note reaches the shell before QA ever runs ──
            # Bug fix (session 93f5cff6): _x_note was computed above but
            # never stored in this dict, so cs.get("_x_note") downstream
            # (QA prompt build) was always None — QA saw a companion
            # file-level insertion happen with zero description of it,
            # concluded "no code changes were made", and blocked a correct
            # append-only edit. Applies to every model (Claude/GPT/Grok all
            # share this resolution phase).
            if _x_ops:
                _dlog("resolution_x_note_attached",
                      session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol.name,
                      extra_op_count=len(_x_ops), x_note_len=len(_x_note))
            change_shells.append({
                "symbol":              symbol,
                "sf_entry":            sf_entry,
                "file_content":        file_content,        # original file (for SurgicalChange)
                "qa_original_content": qa_original_content, # intermediate (for QA)
                "filename":            filename,
                "new_code":            new_code,
                "description":         description,
                "diff":                diff,
                "_x_note":             _x_note,
                "_extra_ops":          _x_ops,
                "_tgt":                _tgt,
                "_repl":               _repl,
                "same_run":            _same_run,
                "targeted_ctx":        _targeted_ctx,
            })
        _companion_budget = budget_chars(model_for("qa"), 0.25)
        try:
            from services.change_ledger import earlier_unapplied
            _earlier_proposals = earlier_unapplied(session_id, [c["filename"] for c in change_shells])
        except Exception as _ep_err:
            _earlier_proposals = []
            log_swallowed("natural_pipeline.earlier_proposals", _ep_err, session_id=session_id)
        # ── Pipeline deadline gate for the QA judge (session aaade983) ──────
        # In aaade983 the LLM QA calls STARTED at 827s — already 17s past the
        # 810s deadline — and ran 72s, finishing at 899.8s, 0.1s before
        # Railway severed the SSE stream.  All 4 verdicts were "safe" but the
        # assembled `done` chunk never flushed and every change was lost.
        # When over budget we skip the LLM QA judge AND the structural/tsc
        # pre-checks entirely, accept the resolved edits as-is (score 8 →
        # clears the hard 8/10 gate), and let the already-deadline-aware retry
        # loop below break immediately so the result ships before the wall.
        _qa_over_budget = _pipeline_over_budget()
        def _qa_flag(key: str, default: str) -> bool:
            return str(get_setting(key, default) or default).strip().lower() in (
                "1", "true", "yes", "on",
            )
        _qa_enabled = _qa_flag("qa_enabled", "1")
        # Agent tasks never show the early "pending" diff card: the card is only
        # created once the task ends, and execute_task keeps just the early
        # smart_result, so a QA heal (delivered later) would be lost.
        _qa_diff_first = (
            _qa_flag("qa_diff_first", "1") and _qa_enabled
            and not _plan_build and not is_agent_task
        )
        try:
            _qa_auto_fix_rounds = int(get_setting("qa_auto_fix_rounds", "1") or 1)
        except (TypeError, ValueError):
            _qa_auto_fix_rounds = 0
        if not _qa_diff_first:
            _qa_auto_fix_rounds = MAX_QA_RETRIES
        for cs in change_shells:
            if not cs.get("change_id"):
                cs["change_id"] = str(uuid.uuid4())
        _diff_first_sent = False
        _early_card_code: dict = {}  # change_id -> (new_code, diff) shown on the early card
        # Delay only card delivery, not the user's QA retry budget.
        if _qa_diff_first and change_shells and not new_file_blocks_raw and not (_serial_plan or _serial_review):
            _pending_files: dict = {}
            for cs in change_shells:
                _sym = cs["symbol"]
                _sf = cs.get("sf_entry") or {}
                _fid = (_sf.get("id") or "") if isinstance(_sf, dict) else ""
                _fname = cs["filename"]
                if _fname not in _pending_files:
                    _pending_files[_fname] = {"filename": _fname, "file_id": _fid, "changes": []}
                _stype = getattr(_sym, "symbol_type", None)
                _pending_files[_fname]["changes"].append({
                    "id": cs["change_id"],
                    "symbol": {
                        "name": getattr(_sym, "name", "") or "",
                        "full_path": getattr(_sym, "full_path", "") or getattr(_sym, "name", "") or "",
                        "symbol_type": getattr(_stype, "value", None) or "variable",
                        "start_line": int(getattr(_sym, "start_line", 0) or 0),
                        "end_line": int(getattr(_sym, "end_line", 0) or 0),
                        "code": getattr(_sym, "code", "") or "",
                    },
                    "original_code": getattr(_sym, "code", "") or "",
                    "new_code": cs.get("new_code") or "",
                    "diff": cs.get("diff") or "",
                    "description": cs.get("description") or "",
                    "confidence": None,
                    "operations": _build_operations(_sym.code, cs["new_code"], cs.get("_extra_ops"))[0],
                    "applied": False,
                    "qa_result": None,
                })
            _pending_result = {
                "intent": "edit",
                "summary": "Review the diff. The check is still running.",
                "reasoning": "",
                "risks": [],
                "skipped_changes": skipped_changes_struct,
                "verified_existing": _verified_existing_rows,
                "changes_by_file": _pending_files,
                "new_files": [],
                "natural_text": "",
                "qa_status": "pending" if _qa_enabled else "off",
            }
            _dlog("smart_result_emitted",
                  session_id=session_id, user_id=user_id,
                  qa_status=_pending_result["qa_status"],
                  changes_count=len(change_shells), early=True)
            yield sse({"type": "smart_result", "model": _model_used,
                       "content": json.dumps(_pending_result)})
            _diff_first_sent = True
            for _cs in change_shells:
                _early_card_code[_cs["change_id"]] = (
                    _cs.get("new_code") or "", _cs.get("diff") or "",
                    _build_operations(_cs["symbol"].code, _cs.get("new_code") or "", _cs.get("_extra_ops"))[0],
                )
            for _cs in change_shells:
                yield sse({"type": "qa_progress", "change_id": _cs["change_id"],
                           "phase": "running", "model": model_for("qa"),
                           "total": len(change_shells), "done": 0, "elapsed_s": 0})
        _skip_llm_qa = _qa_over_budget or _plan_build or not _qa_enabled
        if _qa_over_budget:
            _dlog("qa_skipped_over_budget",
                  session_id=session_id, user_id=user_id,
                  change_count=len(change_shells),
                  elapsed_s=round(time.time() - _pipeline_t0, 1),
                  deadline_s=PIPELINE_DEADLINE_S)
            yield sse({"type": "progress",
                       "content": "⏱️ Time budget reached — shipping resolved changes without final QA polish."})

        # Launch all QA calls concurrently (skipped entirely when over budget)
        qa_tasks = [] if _skip_llm_qa else [
            asyncio.create_task(run_qa_agent(
                original_code=cs["qa_original_content"],  # intermediate state, not raw original
                new_code=cs["new_code"],
                change_description=(
                    cs["description"] + "\n\n" + cs["_x_note"]
                    if cs.get("_x_note") else cs["description"]
                ),
                new_logic=cs["description"],
                symbol_path=cs["symbol"].name,
                filename=cs["filename"],
                other_files_context=_qa_other_context,
                read_sources=symbol_maps_by_name,
                session_id=session_id or "",
                user_id=user_id,
                architect_risks=all_qa_risks,
                targeted_context=cs["targeted_ctx"],
                qa_feedback=None,
                same_run_context=companion_context(cs, change_shells, _companion_budget, _earlier_proposals),
                user_request=user_request,
            ))
            for cs in change_shells
        ]

        from services.heal_windows import (
            HealBudget, WindowRejected, evidence_lines, own_tasks, window_progress,
        )

        # Wait for all QA to finish, sending visible progress every 20 s
        pending = set(qa_tasks)
        _reviewed: set = set()
        async with own_tasks(qa_tasks):
            while pending:
                done_set, pending = await asyncio.wait(pending, timeout=20.0)
                for _t in done_set:
                    _ti = qa_tasks.index(_t)
                    if _ti in _reviewed:
                        continue
                    _reviewed.add(_ti)
                    try:
                        _r = _t.result()
                    except (Exception, asyncio.CancelledError):
                        _r = {}
                    if not isinstance(_r, dict):
                        _r = {}
                    yield sse({"type": "qa_progress",
                               "change_id": change_shells[_ti]["change_id"],
                               "phase": "reviewed", "verdict": _r.get("verdict"),
                               "score": _r.get("qa_score"), "model": model_for("qa"),
                               "done": len(_reviewed), "total": len(qa_tasks),
                               "elapsed_s": round(time.time() - _qa_t0, 1)})
                if pending:
                    _qa_elapsed = int(time.time() - _qa_t0)
                    if _qa_elapsed >= 180:
                        for _late in list(pending):
                            _late.cancel()
                        if pending:
                            await asyncio.wait(pending)
                        _dlog("qa_stage_time_budget", session_id=session_id,
                              user_id=user_id, elapsed_s=_qa_elapsed,
                              remaining=len(pending))
                        pending = set()
                        break
                    _qa_done_count = len(qa_tasks) - len(pending)
                    yield sse({"type": "progress",
                               "content": f"QA: {_qa_done_count}/{len(qa_tasks)} checks done… ({_qa_elapsed}s)"})
                    _dlog("qa_keepalive",
                          session_id=session_id, user_id=user_id,
                          elapsed_s=_qa_elapsed,
                          done=_qa_done_count, total=len(qa_tasks),
                          pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1))

        qa_results = []
        for t in qa_tasks:
            try:
                qa_results.append(t.result())
            except (Exception, asyncio.CancelledError) as _qa_task_err:
                _skipped = isinstance(_qa_task_err, asyncio.CancelledError)
                _dlog("qa_task_collection_error",
                      session_id=session_id,
                      error_type=type(_qa_task_err).__name__,
                      error=str(_qa_task_err)[:300],
                      user_id=user_id)
                qa_results.append({
                    "verdict": "skipped",
                    "qa_score": None,
                    "skipped_reason": "error",
                    "summary": "QA time budget reached" if _skipped else "QA could not run.",
                    "import_issues": [],
                    "downstream_risks": [], "type_errors": [],
                    "plan_deviation": "", "risk_verdicts": [],
                    "machine_verified": False,
                })

        # Over budget → no QA calls were launched; synthesize one accepting
        # verdict per resolved change so qa_results stays aligned with
        # change_shells and every change clears the hard 8/10 gate (aaade983).
        if _skip_llm_qa:
            _qa_not_run = ("plan_build" if _plan_build
                           else "off" if not _qa_enabled else "over_budget")
            _qa_skip_summary = {
                "plan_build": "QA runs after the build finishes.",
                "off": "QA is turned off.",
                "over_budget": "QA skipped: pipeline time limit reached.",
            }[_qa_not_run]
            qa_results = [{
                "verdict": "skipped", "qa_score": None,
                "skipped_reason": _qa_not_run, "summary": _qa_skip_summary,
                "import_issues": [], "downstream_risks": [], "type_errors": [],
                "plan_deviation": "", "risk_verdicts": [],
            } for _ in change_shells]

        _dlog("qa_results_collected",
              session_id=session_id,
              qa_duration_s=round(time.time() - _qa_t0, 1),
              pipeline_elapsed_s=round(time.time() - _pipeline_t0, 1),
              count=len(qa_results),
              results=[{
                  "symbol": change_shells[_qi]["symbol"].name if _qi < len(change_shells) else "?",
                  "filename": change_shells[_qi]["filename"] if _qi < len(change_shells) else "?",
                  "verdict": _qr.get("verdict", "?"),
                  "score": _qr.get("qa_score"),
                  "summary": (_qr.get("summary") or "")[:200],
              } for _qi, _qr in enumerate(qa_results)],
              user_id=user_id)

        # ── Structural QA — deterministic pre-check ────────────────────────
        # Run fast, zero-LLM checks (missing imports, duplicate defs, wrong
        # import depth, dropped exports) BEFORE the retry loop.  If structural
        # issues are found, force the LLM QA verdict/score down so the retry
        # loop fires automatically.
        try:
            from services.structural_qa import run_structural_qa, has_blocking_issues as _has_sq_blocking, filter_preexisting_issues as _filter_sq
        except ImportError:
            _has_sq_blocking = None
            _filter_sq = None

        if _has_sq_blocking is not None and not _skip_llm_qa:
            for _sq_i, _sq_cs in enumerate(change_shells):
                _sq_new   = _sq_cs["new_code"]
                _sq_orig  = _sq_cs["symbol"].code
                _sq_fname = _sq_cs["filename"]
                # Pass the FULL original file + sibling edits so top-of-file
                # imports are visible to the missing-import check (session
                # 52802d58 false-positive fix).
                _sq_issues = run_structural_qa(
                    _sq_new, _sq_orig, _sq_fname,
                    file_content=_sq_cs.get("file_content") or "",
                    all_changes=[
                        {"filename": _s.get("filename"), "new_code": _s.get("new_code")}
                        for _s in change_shells
                    ],
                    change_description=_sq_cs.get("description") or "",
                )
                # Filter out pre-existing issues in the ORIGINAL code before
                # the edit — only block on errors the edit INTRODUCED.
                # (session d007eaf1: pre-existing syntax errors at lines 1465
                # and 2718 triggered 12 unnecessary correction rounds that
                # introduced a NEW bug, shipping QA 3/10 instead of 9/10.)
                if _filter_sq is not None:
                    _sq_pre_count = len(_sq_issues)
                    _sq_issues = _filter_sq(
                        _sq_issues, _sq_orig, _sq_fname,
                        file_content=_sq_cs.get("file_content") or "",
                    )
                    if _sq_pre_count != len(_sq_issues):
                        _dlog("structural_qa_preexisting_filtered",
                              session_id=session_id,
                              filename=_sq_fname,
                              symbol=_sq_cs["symbol"].name,
                              orig_issue_count=_sq_pre_count,
                              remaining_issue_count=len(_sq_issues),
                              filtered_count=_sq_pre_count - len(_sq_issues),
                              user_id=user_id)
                if _has_sq_blocking(_sq_issues):
                    # Merge structural issues into LLM QA result so the retry
                    # prompt includes them and Claude knows exactly what to fix.
                    _sq_msgs = [f"[STRUCTURAL] {si['message']}" for si in _sq_issues if si["severity"] == "error"]
                    # Log the ACTUAL issue messages — in session dd543a3a only
                    # the count ("2 blocking issue(s)") was recoverable from
                    # logs; the messages went solely to the SSE stream and
                    # retry prompt, making root-cause analysis impossible.
                    _dlog("structural_qa_blocking",
                          session_id=session_id,
                          filename=_sq_fname,
                          symbol=_sq_cs["symbol"].name,
                          blocking_count=len(_sq_msgs),
                          messages=[m[:300] for m in _sq_msgs],
                          all_issues=[{"check": si.get("check"),
                                       "severity": si["severity"],
                                       "message": si["message"][:300]}
                                      for si in _sq_issues],
                          prior_llm_verdict=qa_results[_sq_i].get("verdict"),
                          prior_llm_score=qa_results[_sq_i].get("qa_score"),
                          user_id=user_id)
                    # Dedicated plan-completeness signal (session 3a6150e9) —
                    # easy grep when half-done plan edits trip the gate.
                    _plan_hits = [
                        si for si in _sq_issues
                        if (si.get("check") or "").startswith("plan_")
                    ]
                    if _plan_hits:
                        _dlog("plan_completeness_blocked",
                              session_id=session_id,
                              filename=_sq_fname,
                              symbol=_sq_cs["symbol"].name,
                              checks=[si.get("check") for si in _plan_hits],
                              messages=[si["message"][:300] for si in _plan_hits],
                              description=(_sq_cs.get("description") or "")[:200],
                              user_id=user_id)
                    qa_results[_sq_i]["import_issues"] = (
                        qa_results[_sq_i].get("import_issues", []) + _sq_msgs
                    )
                    qa_results[_sq_i]["verdict"] = "blocked"
                    qa_results[_sq_i]["qa_score"] = min(qa_results[_sq_i].get("qa_score", 10) or 10, 3)
                    qa_results[_sq_i]["summary"] = (
                        f"Structural QA: {len(_sq_msgs)} blocking issue(s). "
                        + qa_results[_sq_i].get("summary", "")
                    )
                    # Provenance for Apply gates (Option A) — stamp only at this
                    # force-block site so hard-stops require real structural QA.
                    try:
                        from services.qa_provenance import append_structural_block_sources
                        append_structural_block_sources(
                            qa_results[_sq_i],
                            [si for si in _sq_issues if si.get("severity") == "error"],
                        )
                    except Exception:
                        pass
                    yield sse({"type": "progress",
                               "content": f"🔍 Structural QA found {len(_sq_msgs)} blocking issue(s) "
                                          f"in {_sq_cs['symbol'].name} — will auto-fix"})

        # ── tsc compile gate (natural pipeline) ───────────────────────────────
        # The smart pipeline runs tsc on its edits; the natural/large-file path
        # historically did not, so compile-only errors that LLM QA does not
        # mentally emulate (e.g. TS1487 octal escape inside a JS template
        # literal) could pass at a high score and break the production build.
        # This helper runs real `tsc --noEmit` on the FULL file after applying
        # ALL of that file's edits COMPOSED TOGETHER, and returns only the
        # errors the composed edit set *introduced* — comparing against the
        # original so pre-existing isolated-file noise (e.g. TS2307 "cannot
        # find module" for unresolved imports) never causes a false block.
        #
        # WHY composed, not per-change (session 6930f196): validating each
        # symbol edit in isolation manufactured PHANTOM errors whenever the
        # model produced coordinated sibling edits — e.g. widening the
        # FileFilter union in one edit and using the new member in another.
        # Each edit alone raised TS2367 ("no overlap"); together they compile
        # clean. The isolated check blocked the using-edit at score 3 in every
        # run, the correction loop's fix was re-broken by the same isolated
        # check at the final gate, and auto-heal could never converge.
        #
        # Introduced errors are fed into the SAME retry + 8/10-gate machinery
        # used for QA/structural issues — no parallel loop.
        async def _tsc_file_introduced_errors(fname, idx_list, orig_cache, phase):
            if not fname.lower().endswith((".ts", ".tsx", ".js", ".jsx")):
                return [], {}
            try:
                from services.linter_validator import validate_linters as _vl
            except Exception:
                return [], {}
            orig_full = change_shells[idx_list[0]]["file_content"]
            _edit_pairs = []
            for _ci in idx_list:
                cs = change_shells[_ci]
                if not cs.get("new_code"):
                    continue
                _edit_pairs.append((_ci, type("_SC", (), {
                    "new_code": cs["new_code"],
                    "original_code": cs["symbol"].code,
                    "symbol": cs["symbol"],
                    "operations": _build_operations(cs["symbol"].code, cs["new_code"], cs.get("_extra_ops"))[0],
                    "applied": False,
                })()))
            composed, applied_idxs = await asyncio.to_thread(
                compose_symbol_edits, orig_full, _edit_pairs, _apply_change_fn)
            if not applied_idxs or composed == orig_full:
                return [], {}
            try:
                if fname not in orig_cache:
                    orig_cache[fname] = await asyncio.to_thread(_vl, orig_full, fname)
                _orig_errs = orig_cache[fname]
                _new_errs = await asyncio.to_thread(_vl, composed, fname)
            except Exception:
                return [], {}
            _introduced_all = diff_introduced_errors(_orig_errs, _new_errs)
            # ── Long-term structural fix (session 6930f196 round 2) ───────────
            # An ISOLATED single-file compile has no module graph (no
            # node_modules, no sibling modules, no tsconfig paths). SEMANTIC
            # diagnostics therefore depend on types that cannot resolve, so an
            # unrelated edit can flip an inferred type (any <-> {}) and
            # manufacture a phantom "introduced" error — e.g. TS "Property
            # 'length' does not exist on type '{}'" at a line the edit never
            # touched. That error is unfixable by the correction loop (it is not
            # in the edited symbol) and wrongly blocked a correct edit at 3/10.
            #
            # Only SYNTACTIC diagnostics are a pure function of the single file
            # and safe to BLOCK on. Semantic introduced errors are surfaced as
            # advisory-only: logged here, never blocking, never driving the
            # correction loop. Real semantic type-checking belongs in CI with
            # the full project. This makes it structurally impossible for a
            # module-resolution inference artifact to block a valid edit.
            from services.linter_validator import _tsc_error_kind as _tk
            _introduced = [e for e in _introduced_all
                           if _tk(e.get("code", ""), e.get("kind")) == "syntactic"]
            _advisory_semantic = [e for e in _introduced_all
                                  if _tk(e.get("code", ""), e.get("kind")) != "syntactic"]
            # Session 3a6150e9: attribute each introduced error to the composed
            # edit whose new_code spans that line — do NOT blanket-block siblings.
            _applied_new = [
                (_ai, change_shells[_ai].get("new_code") or "")
                for _ai in applied_idxs
            ]
            _by_idx = attribute_tsc_errors_to_indices(composed, _applied_new, _introduced)
            # Session 6930f196: the actual TS error messages never reached the
            # debug log — only the count did — making root-cause impossible
            # from logs alone. Always log the full introduced-error list, split
            # into blocking (syntactic) vs advisory (semantic).
            _dlog("tsc_introduced_errors",
                  session_id=session_id, user_id=user_id,
                  phase=phase, filename=fname,
                  composed_indices=applied_idxs,
                  composed_symbols=[change_shells[i]["symbol"].name for i in applied_idxs],
                  skipped_indices=[i for i in idx_list if i not in applied_idxs],
                  introduced_count=len(_introduced),
                  advisory_semantic_count=len(_advisory_semantic),
                  attributed={
                      change_shells[i]["symbol"].name: len(errs)
                      for i, errs in _by_idx.items()
                      if isinstance(i, int) and 0 <= i < len(change_shells)
                  },
                  introduced=[{"code": e.get("code", ""),
                               "kind": e.get("kind"),
                               "line": e.get("line"),
                               "message": (e.get("message", "") or "")[:300]}
                              for e in _introduced],
                  advisory_semantic=[{"code": e.get("code", ""),
                                      "kind": e.get("kind"),
                                      "line": e.get("line"),
                                      "message": (e.get("message", "") or "")[:300]}
                                     for e in _advisory_semantic])
            return _introduced, _by_idx

        def _force_block_on_tsc(_idx, _errs, _suffix):
            # Only a line counted within the edit is safe to quote (see
            # attribute_tsc_errors_to_indices). Otherwise give no number.
            _msgs = [
                e.get('code', 'TS')
                + (f" (line {e['edit_line']})" if e.get('edit_line') else "")
                + f": {(e.get('message', '') or '').strip()}"
                for e in _errs
            ]
            qa_results[_idx]["type_errors"] = (
                qa_results[_idx].get("type_errors", []) + _msgs
            )
            qa_results[_idx]["verdict"] = "blocked"
            qa_results[_idx]["qa_score"] = min(qa_results[_idx].get("qa_score", 10) or 10, 3)
            # hard_blocked (trace 414dfaef): _suffix is only non-empty when
            # this fires from the FINAL gate (" remain after auto-fix") — i.e.
            # the retry budget is exhausted and real, confirmed compiler
            # errors are STILL present. That's the case the frontend needs to
            # surface distinctly (louder banner + one-click "Retry with QA"),
            # as opposed to pre_check catching an error the loop then fixes,
            # which is normal and never reaches the user this way.
            if _suffix:
                qa_results[_idx]["hard_blocked"] = True
            qa_results[_idx]["summary"] = (
                f"tsc: {len(_msgs)} compile error(s){_suffix}. "
                + (qa_results[_idx].get("summary", "") or "")
            )
            # Apply-gate provenance: only stamp at this exact force-block site
            # (compose+attribute already limited which indices reach here).
            try:
                from services.qa_provenance import append_block_sources
                append_block_sources(qa_results[_idx], "tsc")
            except Exception:
                pass
            return _msgs

        # ── tsc pre-check — feed introduced compile errors into the retry loop ─
        # Grouped by file: all of a file's edits are composed before tsc runs,
        # so coordinated sibling edits are judged as the set that will actually
        # ship (see _tsc_file_introduced_errors for the phantom-error history).
        _tsc_orig_cache: dict = {}
        _tsc_pre_groups: dict = {}
        for _ti, _tcs in enumerate(change_shells):
            _tsc_pre_groups.setdefault(_tcs["filename"], []).append(_ti)
        # ── Per-round regression baseline (trace 414dfaef) ────────────────────
        # `_tsc_round_best[fname]` tracks the LOWEST tsc-introduced-error count
        # ever observed for that file across pre_check + every retry round.
        # Evidence: pre_check found 2 introduced errors in this file; round 0's
        # auto-correction was never re-measured by tsc (only re-QA'd
        # semantically); round 1's "fix" silently pushed the real compiler
        # error count to 8 and nothing caught it until the final gate, after
        # the retry budget was already spent. Seeding this here — and
        # re-checking it after every round below — makes a regressing
        # correction attempt visible and reversible on the spot instead of
        # discovered for free at the very end.
        _tsc_round_best: dict = {}
        _tsc_round_cache: dict = {}
        for _tfname, _tidxs in _tsc_pre_groups.items():
            if _skip_llm_qa:
                break
            _t_introduced, _t_by_idx = await _tsc_file_introduced_errors(
                _tfname, _tidxs, _tsc_orig_cache, "pre_check")
            _tsc_round_best[_tfname] = len(_t_introduced)
            _dlog("tsc_round_baseline_seeded", session_id=session_id, user_id=user_id,
                  filename=_tfname, baseline_introduced_count=len(_t_introduced))
            if _t_introduced:
                # Session 3a6150e9: only force-block owning indices. Fall back
                # to full composed set only when attribution could not place
                # any error (preserve prior safety net).
                _block_map = _t_by_idx if _t_by_idx else {
                    _ti: _t_introduced for _ti in _tidxs
                }
                for _ti, _errs in _block_map.items():
                    if _errs:
                        _force_block_on_tsc(_ti, _errs, "")
                yield sse({"type": "progress",
                           "content": f"🔧 tsc found {len(_t_introduced)} compile error(s) in "
                                      f"{_tfname} ({len(_block_map)} of {len(_tidxs)} "
                                      f"edit(s) owning) — will auto-fix"})

        # ── QA retry loop — fix blocked changes before showing to user ────────
        # Triggers on verdict=="blocked" OR score<=5 with hard issues.
        # Sends QA findings back to Claude, re-runs QA on the fix.
        # MAX_QA_RETRIES lives at module level. Do not reassign it here.

        # ── Correction history: track what each idx tried + why it was rejected ──
        # Key = change index, value = list of {round, code_preview, qa_summary}
        _correction_history: dict[int, list[dict]] = {}
        # What the reviewer first reported, per change, so the heal outcome log
        # can say what was wrong, what was tried, and how it ended.
        _qa_first_review: dict[int, dict] = {
            _i: {
                "verdict": _q.get("verdict"),
                "score": _q.get("qa_score"),
                "needs_heal": qa_needs_heal(_q),
                "summary": str(_q.get("summary") or "")[:400],
                "findings": [
                    str(_f)[:400]
                    for _k in ("logic_errors", "type_errors", "import_issues")
                    for _f in (_q.get(_k) or [])
                ][:6]
                + ([str(_q["plan_deviation"])[:400]] if _q.get("plan_deviation") else []),
            }
            for _i, _q in enumerate(qa_results)
            if isinstance(_q, dict)
        }
        # ── Gap A fix (session deb639d1): windowed-correction context widening ──
        # When a windowed splice is rejected for a brace/paren balance failure
        # (see ``_bracket_balance_reason``), the SAME fixed-size window handed
        # to the model next round is very likely to fail the same way again —
        # that is exactly what happened twice in the logged trace (a 47-line
        # window, rejected round 0, re-sent unchanged, rejected round 1 too).
        # Track a per-idx context widening so the NEXT round's window request
        # (see ``_find_changed_windows`` call below) gives the model more
        # surrounding code instead of repeating the same losing window size.
        _window_widen_hint: dict[int, int] = {}
        # ── Multi-window brace-imbalance collapse recovery (session 430d9711) ──
        # Sibling to _window_widen_hint above, for the MULTI-window path. When a
        # multi-window splice is rejected for a brace/bracket imbalance (an
        # un-completable cross-window edit), the affected idx is recorded here so
        # the NEXT round collapses its scattered windows into ONE atomic window
        # and routes through the proven single-window path. Only ever set on a
        # brace-imbalance rejection (today a guaranteed hard-block), so it can
        # only turn a guaranteed failure into a possible success — see
        # services.mw_collapse_recovery for the full proof.
        _mw_collapse_hint: dict[int, bool] = {}
        # ── Collapse-recovery reachability (session 3d9da3fd) ──────────────
        # The brace-collapse hint above only takes effect on the NEXT round.
        # When the brace-rejection happens on the FINAL normal round the fix is
        # unreachable and the symbol stays hard-blocked forever (proven: the
        # 2/10 DashboardAIAssistant block — collapse hint recorded round 1, but
        # rounds were [0, 1] so it never ran). We therefore allow ONE extra,
        # bounded "collapse-only" round that runs ONLY to consume a pending
        # collapse hint. With no pending hint the extra iteration breaks
        # immediately at the top, so normal runs behave exactly as before.
        _mw_budget = None
        _mw_stopped = set()  # exhausted/malformed symbols stay blocked; don't replay
        _mw_bonus_round_used = False

        for _qa_retry_round in range(MAX_QA_RETRIES + 1):
            if _plan_build or _skip_llm_qa:
                break
            if _qa_diff_first and _qa_retry_round >= _qa_auto_fix_rounds:
                break
            if _qa_retry_round >= MAX_QA_RETRIES:
                # Beyond the normal budget: this iteration exists solely to run
                # the collapse recovery for an idx that was brace-rejected on
                # the last normal round. No pending hint (or already used) →
                # behave exactly like the old range(MAX_QA_RETRIES) loop.
                if _mw_bonus_round_used or not any(_mw_collapse_hint.values()):
                    break
                _mw_bonus_round_used = True
                _dlog("qa_retry_bonus_collapse_round",
                      session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round,
                      collapse_pending=[i for i, v in _mw_collapse_hint.items() if v],
                      note="extra bounded round to run brace-collapse recovery that "
                           "was recorded on the final normal round (otherwise unreachable)")
            # ── Pipeline deadline gate ─────────────────────────────────────
            if _pipeline_over_budget():
                _dlog("pipeline_deadline_skip",
                      session_id=session_id, user_id=user_id,
                      phase="qa_retry_loop",
                      retry_round=_qa_retry_round,
                      elapsed_s=round(time.time() - _pipeline_t0, 1),
                      deadline_s=PIPELINE_DEADLINE_S)
                yield sse({"type": "progress",
                           "content": "⏱️ Approaching time limit — shipping changes as-is (QA corrections skipped)"})
                break
            _dlog("qa_retry_loop_start", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round, max_retries=MAX_QA_RETRIES,
                  total_changes=len(qa_results),
                  verdicts=[q.get("verdict") for q in qa_results],
                  scores=[q.get("qa_score") for q in qa_results])
            # ── Re-run QA for any change whose QA could not execute ───────────
            # A "skipped"/None-score result means the QA *check* failed to run
            # (transient LLM/API error) — NOT that the code is bad. Re-running
            # QA is the correct remedy; re-editing good code would risk
            # degrading it. If QA still can't score after the retries, the
            # hard 8/10 gate below excludes the change (never ships unscored).
            _unscored = [
                _ui for _ui, _uqd in enumerate(qa_results)
                if _uqd.get("verdict") == "skipped" or _uqd.get("qa_score") is None
            ]
            _dlog("qa_retry_unscored", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round, unscored_indices=_unscored)
            if _unscored:
                yield sse({"type": "progress",
                           "content": f"🔁 Re-running QA on {len(_unscored)} unscored change(s) — "
                                      f"attempt {_qa_retry_round + 1}/{MAX_QA_RETRIES}..."})
                _reqa_sk = [
                    (idx, asyncio.create_task(run_qa_agent(
                        original_code=change_shells[idx]["qa_original_content"],
                        new_code=change_shells[idx]["new_code"],
                        change_description=change_shells[idx]["description"],
                        new_logic=change_shells[idx]["description"],
                        symbol_path=change_shells[idx]["symbol"].name,
                        filename=change_shells[idx]["filename"],
                        other_files_context=_qa_other_context,
                        read_sources=symbol_maps_by_name,
                        session_id=session_id or "",
                        user_id=user_id,
                        architect_risks=all_qa_risks,
                        targeted_context=change_shells[idx]["targeted_ctx"],
                        qa_feedback=None,
                        same_run_context=companion_context(change_shells[idx], change_shells, _companion_budget, _earlier_proposals),
                        user_request=user_request,
                    )))
                    for idx in _unscored
                ]
                _pend_sk = {t for _, t in _reqa_sk}
                async with own_tasks(_pend_sk):
                    while _pend_sk:
                        _d_sk, _pend_sk = await asyncio.wait(_pend_sk, timeout=20.0)
                        if _pend_sk:
                            yield f"data: {json.dumps({'type': 'keepalive', 'content': ''})}\n\n"
                for idx, task in _reqa_sk:
                    try:
                        qa_results[idx] = task.result()
                    except Exception as _usc_exc:
                        _dlog("qa_retry_unscored_reqa_error", session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              error=str(_usc_exc), error_type=type(_usc_exc).__name__)

            # Find all still-blocked changes.
            # Trigger retry when:
            #   - verdict is "blocked" (any score), OR
            #   - score <= 5 with specific hard issues (missing imports, type errors)
            blocked_indices = []
            for _bi, _bqd in enumerate(qa_results):
                if _bi not in _mw_stopped and qa_needs_heal(_bqd):
                    blocked_indices.append(_bi)
            for _bi in blocked_indices:
                yield sse({"type": "qa_progress",
                           "change_id": change_shells[_bi]["change_id"],
                           "phase": "fixing", "round": _qa_retry_round + 1,
                           "rounds": (_qa_auto_fix_rounds if _qa_diff_first else MAX_QA_RETRIES)})
            _dlog("qa_retry_blocked_indices", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round,
                  blocked_count=len(blocked_indices),
                  blocked_indices=blocked_indices,
                  blocked_details=[{
                      "idx": bi,
                      "symbol": change_shells[bi]["symbol"].name,
                      "verdict": qa_results[bi].get("verdict"),
                      "score": qa_results[bi].get("qa_score"),
                      "summary": qa_results[bi].get("summary", "")[:200],
                  } for bi in blocked_indices])
            if not blocked_indices:
                _dlog("qa_retry_no_blocked_breaking", session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round)
                break

            # ── Pre-round snapshot (regression rollback target) ────────────
            # Captured BEFORE this round's correction attempt touches anything,
            # so a regressing fix (tsc errors go UP, not down) can be reverted
            # to the exact last-known-safe state below, instead of shipping a
            # worse edit or silently burning the retry budget on it.
            _pre_round_snapshot = {
                _bi: {
                    "new_code": change_shells[_bi]["new_code"],
                    "diff": change_shells[_bi]["diff"],
                    "qa_result": copy.deepcopy(qa_results[_bi]),
                    "full": _correction_snapshot.capture(change_shells[_bi], qa_results[_bi]),
                }
                for _bi in blocked_indices
            }
            _dlog("qa_retry_pre_round_snapshot_captured", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round, snapshot_indices=list(_pre_round_snapshot.keys()))

            # ── Disconnect checkpoint (QA-correction loop parity) ──────────
            # Evidence (trace 0b90bcde): a client disconnect 31.8s into a
            # QA-correction round vaporized an already-QA-safe edit (score
            # 9/10) alongside the blocked one — chat.py's safety net only
            # saves visible chat tokens. Before entering the long, risky
            # correction call, emit every change that already passed QA so
            # the stream wrapper can persist it if the connection dies.
            # Mirrors the symbol-resolution checkpoint (session e4e9d098);
            # unknown SSE types are ignored by all frontend parsers.
            _safe_indices = [
                _si for _si in range(len(change_shells))
                if _si not in blocked_indices and _si not in _mw_stopped
            ]
            if _safe_indices and not (_serial_plan or _serial_review):
                try:
                    _qa_ckpt_payload = {
                        "retry_round": _qa_retry_round,
                        "blocked_count": len(blocked_indices),
                        "resolved": [
                            {
                                "filename": change_shells[_si]["filename"],
                                "symbol": getattr(
                                    change_shells[_si]["symbol"], "name", "?"
                                ),
                                "description": change_shells[_si].get("description", ""),
                                "new_code": change_shells[_si].get("new_code", ""),
                            }
                            for _si in _safe_indices
                        ],
                    }
                    # Full-fidelity recovery attach (session 430d9711) — see
                    # the symbol-resolution checkpoint above. change_shells
                    # already carry symbol/new_code/diff/sf_entry, so the
                    # builder reuses their precomputed diff.
                    try:
                        from services.checkpoint_recovery import (
                            enrich_checkpoint_payload as _enrich_ckpt,
                        )
                        from services.session_file_store import (
                            resolve_session_file_id as _rsf_ckpt,
                        )
                        _enrich_ckpt(
                            _qa_ckpt_payload,
                            [change_shells[_si] for _si in _safe_indices],
                            make_diff=_make_diff,
                            resolve_file_id=lambda _fn: _rsf_ckpt(session_id, _fn),
                            session_id=session_id, user_id=user_id, dlog=_dlog,
                        )
                    except Exception as _enrich_err:
                        _dlog("qa_retry_checkpoint_enrich_error",
                              session_id=session_id, user_id=user_id,
                              phase="round_start",
                              error=str(_enrich_err)[:200])
                    _dlog("qa_retry_checkpoint_emitted",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round,
                          phase="round_start",
                          safe_count=len(_safe_indices),
                          blocked_count=len(blocked_indices),
                          recoverable=bool(_qa_ckpt_payload.get("changes_by_file")),
                          payload_bytes=len(json.dumps(_qa_ckpt_payload)))
                    yield sse({"type": "checkpoint",
                               "content": json.dumps(_qa_ckpt_payload)})
                except Exception as _qa_ckpt_err:
                    _dlog("qa_retry_checkpoint_error",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round,
                          phase="round_start",
                          error=str(_qa_ckpt_err)[:200])

            yield sse({"type": "progress",
                       "content": f"🔁 Fixing {len(blocked_indices)} blocked change(s) — "
                                  f"attempt {_qa_retry_round + 1}/{MAX_QA_RETRIES}..."})

            # Build correction calls for all blocked changes
            correction_tasks = []
            # Correction uses Sonnet — cheaper + less prone to hallucination
            # on large symbols than Opus.  Architect model stays for the
            # initial edit; only the *fix* loop is downgraded.
            # Defined BEFORE the loop: every blocked idx may be deferred to
            # the multi-window path (continue), leaving the loop body never
            # executed — the tasks_created _dlog below still references it.
            _correction_model = _qa_heal_correction_model(aclient, arch_model)  # correction upgraded to Sonnet 5 (with a Claude key; see _qa_heal_correction_model)
            _corr_msgs_by_idx = {}  # Save per-correction messages for ReAct follow-ups
            _correction_window_info = {}  # Per-idx window info for windowed corrections
            _multi_window_pending = []   # Indices that need multi-window sequential correction
            _multi_window_meta = {}      # Per-idx saved prompt metadata for multi-window
            for idx in blocked_indices:
                # ── Pipeline deadline gate (per-correction) ────────────────
                if _pipeline_over_budget():
                    _dlog("pipeline_deadline_skip",
                          session_id=session_id, user_id=user_id,
                          phase="correction_build_loop",
                          retry_round=_qa_retry_round, idx=idx,
                          remaining_blocked=[bi for bi in blocked_indices if bi >= idx],
                          elapsed_s=round(time.time() - _pipeline_t0, 1),
                          deadline_s=PIPELINE_DEADLINE_S)
                    yield sse({"type": "progress",
                               "content": "⏱️ Approaching time limit — skipping remaining corrections"})
                    break
                cs     = change_shells[idx]
                qa_d   = qa_results[idx]
                symbol = cs["symbol"]

                # Summarise every issue QA found
                issue_lines = []
                if qa_d.get("summary"):
                    issue_lines.append(f"Summary: {qa_d['summary']}")
                for issue in qa_d.get("import_issues", []):
                    issue_lines.append(f"Import issue: {issue}")
                for err in qa_d.get("type_errors", []):
                    issue_lines.append(f"Type error: {err}")
                for lerr in qa_d.get("logic_errors", []):
                    issue_lines.append(f"Logic error: {lerr}")
                if qa_d.get("plan_deviation"):
                    issue_lines.append(f"Plan deviation: {qa_d['plan_deviation']}")
                for risk in qa_d.get("downstream_risks", []):
                    issue_lines.append(f"Downstream risk: {risk}")

                issues_block = "\n".join(f"  • {l}" for l in issue_lines) or "  • See QA summary above."

                # Include the diff so Claude sees exactly which lines it dropped.
                # The #1 QA block cause is accidentally removing unchanged lines —
                # the diff makes this immediately visible via the - markers.
                diff_text = _make_diff(symbol.code, cs["new_code"], symbol.name)
                removed_lines = [
                    line[1:].rstrip()
                    for line in diff_text.splitlines()
                    if line.startswith("-") and not line.startswith("---") and line[1:].strip()
                ]
                diff_block = (
                    f"\n\nDIFF (- = removed from original, + = added by you):\n"
                    f"```diff\n{diff_text}\n```\n"
                    + (
                        f"\n⚠️ You removed {len(removed_lines)} line(s) from the original. "
                        f"Only lines the user explicitly asked to change should be removed — "
                        f"everything else must be preserved exactly.\n"
                        if removed_lines else ""
                    )
                )

                # Large symbols must NOT be re-emitted in full — that is the #1 cause
                # of degradation (the model can only see part of an 800+ line symbol, so
                # "re-emit everything" makes it drop the rest). For anything sizeable, steer
                # to a TARGETED old_code/new_code edit which is spliced into the full symbol
                # server-side. Small symbols may still be re-emitted whole.
                # Use the ACTUAL broken code size (cs["new_code"]) for format
                # decision, not the original symbol size. Prior correction
                # rounds may have expanded the code (e.g. 102 → 124 lines),
                # and the model needs to return code at the current size.
                _sym_line_count = len(cs["new_code"].splitlines())
                _orig_line_count = len(symbol.code.splitlines())
                _qa_score_val = qa_d.get("qa_score") or 0
                # Very large symbols (300+ lines) MUST always use targeted edits —
                # Claude physically cannot re-emit thousands of lines in a
                # correction response; it will produce a fragment that gets
                # rejected.  For medium symbols (60-300 lines), allow full
                # replacement when QA says the code is fundamentally incomplete
                # (score ≤ 4) since a targeted snippet can't add 10 missing
                # features scattered across a 190-line symbol.
                _is_large_symbol = _sym_line_count > 300 or (
                    _sym_line_count > 60 and _qa_score_val > 4
                )

                _dlog("correction_format_decision",
                      session_id=session_id, user_id=user_id,
                      symbol=symbol.name,
                      sym_line_count=_sym_line_count,
                      orig_line_count=_orig_line_count,
                      qa_score=_qa_score_val,
                      is_large_symbol=_is_large_symbol,
                      threshold_reason="300+ lines" if _sym_line_count > 300 else
                                       f"60+ lines AND score {_qa_score_val} > 4" if _is_large_symbol else
                                       "small symbol")

                if _is_large_symbol:
                    # ── Windowed correction ──────────────────────────────────
                    # Instead of sending the full 2000-line symbol and asking
                    # the model for a complex fixes-array format, we:
                    #   1. Diff original vs broken edit to find changed region
                    #   2. Show only that region ± 20 lines of context
                    #   3. Model returns corrected window (standard format)
                    #   4. Server splices window back (deterministic, no matching)
                    # Gap A fix: widen context on a prior brace-balance rejection
                    # instead of re-sending the exact window that already failed.
                    _ctx_lines_for_window = _window_widen_hint.get(idx, 20)
                    # ── Multi-window brace-imbalance collapse recovery ──
                    # If this idx was brace-rejected on the multi-window path a
                    # prior round, collapse all scattered clusters into ONE
                    # atomic window (routes through the proven single-window
                    # branch) instead of re-running the same losing N-window
                    # decomposition. See services.mw_collapse_recovery.
                    from services.mw_collapse_recovery import (
                        should_collapse as _mw_should_collapse,
                        build_span_collapsed_window as _mw_build_span_collapsed,
                    )
                    _mw_collapse_active = _mw_should_collapse(idx, _mw_collapse_hint)
                    # Always start from the real diff windows. When collapse is
                    # active we still augment (below) and THEN span-collapse, so
                    # the QA-ref fix site (e.g. a missing declaration referenced
                    # from the changed region) is provably inside the single
                    # atomic window — see build_span_collapsed_window.
                    _all_windows = _find_changed_windows(
                        symbol.code, cs["new_code"], context_lines=_ctx_lines_for_window
                    )
                    if idx in _window_widen_hint:
                        _dlog("correction_windowed_context_widened",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              symbol=symbol.name,
                              context_lines=_ctx_lines_for_window,
                              reason="prior_round_brace_balance_rejection")

                    # ── Fix 2: Augment with QA-referenced locations ───────
                    # When QA identifies issues at locations NOT covered by
                    # any diff window (e.g., timed-out plan items left dead
                    # code at line 1830 but the diff only shows line ~165),
                    # add windows there so the correction model can see AND
                    # edit the code it needs to fix.
                    # Evidence (session 82eb1056, line 542): correction
                    # emitted <search_request> because the target code at
                    # line ~1830 was outside all diff windows.
                    # Build the authoritative symbol allow-list from the AST
                    # symbol table (tree-sitter) for THIS file, so QA-referenced
                    # windows are seeded ONLY by real defined symbols — never by
                    # generic camelCase prose tokens (overflowX, maxWidth, Box,
                    # Dialog). Structural, version-proof fix for the QA-reference
                    # garbage-window bug (sessions ca544fc4 / c0df52ac).
                    _qa_known_symbols = None
                    try:
                        _qa_fname = cs.get("filename")
                        _qa_smap_entry = symbol_maps_by_name.get(_qa_fname) if _qa_fname else None
                        if _qa_smap_entry and _qa_smap_entry[0] is not None:
                            _qa_known_symbols = {
                                s.name for s in _qa_smap_entry[0].symbols
                                if getattr(s, "name", None)
                            }
                            _dlog("qa_ref_known_symbols_built",
                                  session_id=session_id, user_id=user_id,
                                  filename=_qa_fname,
                                  symbol_count=len(_qa_known_symbols),
                                  symbol_sample=sorted(_qa_known_symbols)[:25])
                        else:
                            _dlog("qa_ref_known_symbols_unavailable",
                                  session_id=session_id, user_id=user_id,
                                  filename=_qa_fname,
                                  reason=("no_entry" if not _qa_smap_entry
                                          else "null_symbol_map"),
                                  fallback="frequency_backstop")
                    except Exception as _e_ks:
                        _dlog("qa_ref_known_symbols_error",
                              session_id=session_id, user_id=user_id,
                              error=str(_e_ks), fallback="frequency_backstop")
                        _qa_known_symbols = None

                    # ── Local-declaration fix (bug proven: session 497169c1) ──
                    # File-level AST symbols alone miss every local the model
                    # declares INSIDE this one large symbol (handleDiscover,
                    # estimatedTotal, ...). Union those in so QA prose that
                    # names them still grounds correctly. See
                    # _extract_local_declared_identifiers docstring for the
                    # full proof. This only adds names found at a real
                    # declaration site in the symbol's own code — it cannot
                    # reopen the generic-token bug (b2f5f18) since prose/DOM
                    # tokens are never declared this way.
                    try:
                        _qa_local_symbols = _extract_local_declared_identifiers(symbol.code)
                    except Exception as _e_ls:
                        _qa_local_symbols = set()
                        _dlog("qa_ref_local_symbols_error",
                              session_id=session_id, user_id=user_id,
                              error=str(_e_ls))
                    if _qa_local_symbols:
                        _qa_known_symbols = (_qa_known_symbols or set()) | _qa_local_symbols
                    _dlog("qa_ref_local_symbols_extracted",
                          session_id=session_id, user_id=user_id,
                          filename=cs.get("filename"),
                          symbol=symbol.name,
                          local_symbol_count=len(_qa_local_symbols),
                          local_symbol_sample=sorted(_qa_local_symbols)[:25],
                          combined_known_symbol_count=(
                              len(_qa_known_symbols) if _qa_known_symbols is not None else 0
                          ))

                    # Augment with QA-referenced locations FIRST — even when
                    # collapse recovery is active. For an *omission* bug (a
                    # newly-referenced identifier whose declaration was never
                    # added) the fix site is an UNCHANGED region that only
                    # appears as a window because augmentation seeds it from the
                    # QA finding. If we skipped augmentation on the collapse
                    # round we would span only the changed usage and the model
                    # could never reach the declaration site (proven: session
                    # 3d9da3fd, DashboardAIAssistant.jsx researchCountry).
                    _target_lines = evidence_lines(qa_d, cs["new_code"], _qa_known_symbols)
                    _target_qa = {"summary": " ".join(f"L{n + 1}" for n in sorted(_target_lines))}
                    _all_windows = _augment_windows_with_qa_refs(
                        _all_windows, _target_qa, symbol.code, cs["new_code"],
                        known_symbols=_qa_known_symbols,
                    )
                    if _mw_collapse_active:
                        # A prior round brace-rejected the scattered multi-window
                        # splice (an un-completable cross-window edit). Collapse
                        # the augmented windows into ONE atomic span so the
                        # changed usage AND the QA-ref fix site are corrected
                        # together, with no cross-window boundary to imbalance.
                        # Routes through the proven single-window path (its own
                        # brace guard still protects against shipping broken
                        # code). See services.mw_collapse_recovery.
                        _span = _mw_build_span_collapsed(
                            _all_windows, symbol.code, cs["new_code"],
                            _ctx_lines_for_window, _dlog,
                            session_id=session_id, user_id=user_id,
                            retry_round=_qa_retry_round, idx=idx, symbol=symbol.name,
                        )
                        if _span:
                            _all_windows = _span
                        # Consume the hint: it has now been attempted this round.
                        # "Pending" hereafter means recorded-but-not-yet-attempted,
                        # which is exactly what the bonus-round guard keys off, so
                        # a normal (non-final-round) collapse never triggers the
                        # extra iteration.
                        _mw_collapse_hint.pop(idx, None)

                    if len(_all_windows) == 1:
                        _window_info = _all_windows[0]
                        _correction_window_info[idx] = _window_info
                        _wl = _window_info["window_line_count"]
                        _ws1 = _window_info["window_start"] + 1   # 1-indexed
                        _we1 = _window_info["window_end"] + 1

                        # A collapse-recovery window can span the WHOLE symbol
                        # (see mw_span_collapse_snapped_full_symbol). In that
                        # case the partial-window wording is actively harmful:
                        # "Do NOT return the entire symbol" contradicts
                        # "Return ALL {n} lines" and invites truncation
                        # (proven: 3d9da3fd_round5 — a 92% slice made the model
                        # close open JSX early and the splice brace-rejected).
                        _window_is_full_symbol = (
                            _window_info["window_start"] == 0
                            and _we1 >= _sym_line_count
                        )
                        if _window_is_full_symbol:
                            _format_instructions = (
                                f"You are seeing the ENTIRE symbol ({_sym_line_count} lines). "
                                f"There is nothing outside these lines.\n\n"
                                f"Return a <surgical_edit> block with the CORRECTED version of the "
                                f"complete symbol.\n\n"
                                f"Format:\n"
                                f"<surgical_edit>\n"
                                f'{{"filename": "{cs["filename"]}", "symbol": "{symbol.name}", '
                                f'"new_code": "<the complete corrected symbol>"}}\n'
                                f"</surgical_edit>\n\n"
                                f"RULES:\n"
                                f"- Return the COMPLETE symbol from its first line to its final closing brace\n"
                                f"- Every bracket/brace/paren you open must be closed within your output\n"
                                f"- Do NOT include line-number prefixes (the \"1234 | \" part) in new_code\n"
                                f"- Fix every issue listed above while preserving the original request\n"
                                f"- Adding or removing lines is fine"
                            )
                            _original_code_block = (
                                f"ORIGINAL CODE (complete symbol, "
                                f"{_window_info['total_orig_lines']} lines — before your edit):\n"
                                f"```\n{_window_info['numbered_original']}\n```"
                            )
                            _broken_code_block = (
                                f"YOUR BROKEN EDIT (complete symbol — fix this):\n"
                                f"```\n{_window_info['numbered_broken']}\n```"
                            )
                        else:
                            _format_instructions = (
                                f"This symbol is {_sym_line_count} lines. You are seeing ONLY the "
                                f"changed region (lines {_ws1}–{_we1}, {_wl} lines) plus context.\n\n"
                                f"Return a <surgical_edit> block with the CORRECTED version of this "
                                f"window. The server will splice it back into the full symbol automatically.\n\n"
                                f"Format:\n"
                                f"<surgical_edit>\n"
                                f'{{"filename": "{cs["filename"]}", "symbol": "{symbol.name}", '
                                f'"new_code": "<corrected lines {_ws1}–{_we1}>"}}\n'
                                f"</surgical_edit>\n\n"
                                f"RULES:\n"
                                f"- Return ALL {_wl} lines of the window (context lines + corrected changes)\n"
                                f"- Do NOT return the entire {_sym_line_count}-line symbol\n"
                                f"- Do NOT include line-number prefixes (the \"1234 | \" part) in new_code\n"
                                f"- Fix every issue listed above while preserving the original request\n"
                                f"- Adding or removing lines within the window is fine"
                            )
                            _original_code_block = (
                                f"ORIGINAL CODE (lines {_ws1}–{_we1} of "
                                f"{_window_info['total_orig_lines']} total — before your edit):\n"
                                f"```\n{_window_info['numbered_original']}\n```"
                            )
                            _broken_code_block = (
                                f"YOUR BROKEN EDIT (lines {_ws1}–{_we1} — fix this):\n"
                                f"```\n{_window_info['numbered_broken']}\n```"
                            )
                        # ── Suffix context: show a few lines after the window
                        # so the correction agent knows what comes next and
                        # won't re-emit those lines in its output.
                        _sfx_all = cs["new_code"].splitlines()
                        _sfx_start = _window_info["window_end"] + 1  # 0-indexed
                        _sfx_count = min(5, len(_sfx_all) - _sfx_start)
                        if _sfx_count > 0:
                            _sfx_preview = "\n".join(
                                f"{_sfx_start + i + 1:4d} | {_sfx_all[_sfx_start + i]}"
                                for i in range(_sfx_count)
                            )
                            _broken_code_block += (
                                f"\n\nLINES AFTER YOUR WINDOW (read-only — do NOT include these in your output):\n"
                                f"```\n{_sfx_preview}\n```"
                            )
                        _dlog("correction_windowed_prompt",
                              session_id=session_id, user_id=user_id,
                              symbol=symbol.name,
                              window_start=_ws1, window_end=_we1,
                              window_lines=_wl,
                              total_lines=_sym_line_count,
                              total_orig_lines=_window_info["total_orig_lines"],
                              prompt_original_chars=len(_window_info["numbered_original"]),
                              prompt_broken_chars=len(_window_info["numbered_broken"]))
                    elif len(_all_windows) > 1:
                        # ── Multi-window: scattered changes need N independent corrections ──
                        # Don't build prompt or create task here — defer to
                        # sequential processing after the main parallel correction loop.
                        _correction_window_info[idx] = _all_windows  # store LIST
                        _multi_window_pending.append(idx)
                        _multi_window_meta[idx] = {
                            "targets": _target_lines,
                            "issues_block": issues_block,
                            "diff_block": diff_block,
                        }
                        _dlog("correction_multi_window_deferred",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round,
                              symbol=symbol.name,
                              sym_line_count=_sym_line_count,
                              window_count=len(_all_windows),
                              windows_summary=[{
                                  "ci": w["cluster_index"],
                                  "ws": w["window_start"] + 1,
                                  "we": w["window_end"] + 1,
                                  "lines": w["window_line_count"],
                                  "changed": w["changed_line_count"],
                              } for w in _all_windows],
                              total_window_lines=sum(w["window_line_count"] for w in _all_windows),
                              note="deferred to sequential multi-window processing")
                        continue  # Skip prompt building + task creation for this idx
                    else:
                        # _find_changed_windows returned empty — diff found no
                        # changes, or an internal error.  Shouldn't happen during
                        # correction (we know codes differ), but degrade safely.
                        _dlog("correction_windowed_fallback_null_window",
                              session_id=session_id, user_id=user_id,
                              symbol=symbol.name,
                              sym_line_count=_sym_line_count,
                              new_code_len=len(cs["new_code"]),
                              codes_identical=symbol.code == cs["new_code"],
                              reason="find_changed_window returned None for large symbol")
                        _correction_window_info[idx] = None
                        _format_instructions = (
                            f"Write a corrected <surgical_edit> block whose \"new_code\" contains the "
                            f"COMPLETE symbol code (nothing omitted) using the exact symbol name "
                            f"`{symbol.name}`."
                        )
                        _original_code_block = (
                            f"ORIGINAL CODE (what the symbol looks like NOW — before your change):\n"
                            f"```\n{symbol.code}\n```"
                        )
                        _broken_code_block = (
                            f"YOUR BROKEN CODE (what you wrote — DO NOT reuse this verbatim):\n"
                            f"```\n{cs['new_code']}\n```"
                        )
                else:
                    _correction_window_info[idx] = None
                    _format_instructions = (
                        f"Write a corrected <surgical_edit> block whose \"new_code\" contains the "
                        f"COMPLETE symbol code (nothing omitted) using the exact symbol name "
                        f"`{symbol.name}`."
                    )
                    _original_code_block = (
                        f"ORIGINAL CODE (what the symbol looks like NOW — before your change):\n"
                        f"```\n{symbol.code}\n```"
                    )
                    _broken_code_block = (
                        f"YOUR BROKEN CODE (what you wrote — DO NOT reuse this verbatim):\n"
                        f"```\n{cs['new_code']}\n```"
                    )

                # ── Cross-edit context: what new symbols did sibling edits add? ──
                _cross_edit_ctx = _build_cross_edit_context(change_shells, idx)
                if _cross_edit_ctx:
                    _dlog("correction_cross_edit_injected",
                          session_id=session_id, user_id=user_id,
                          symbol=symbol.name,
                          retry_round=_qa_retry_round,
                          cross_edit_chars=len(_cross_edit_ctx))

                # ── Correction history: what was tried before + why it failed ──
                _history_block = ""
                _prev_attempts = _correction_history.get(idx, [])
                if _prev_attempts:
                    _hist_parts = []
                    for _ha in _prev_attempts:
                        _hist_parts.append(
                            f"  Round {_ha['round']}: "
                            f"QA rejected (score {_ha.get('qa_score', '?')}/10) — "
                            f"{_ha.get('qa_summary', 'no summary')}"
                        )
                        if _ha.get("code_preview"):
                            _hist_parts.append(
                                f"    Code tried: {_ha['code_preview']}"
                            )
                    _history_block = (
                        "\n\nPREVIOUS CORRECTION ATTEMPTS (do NOT repeat these — "
                        "they were already tried and rejected):\n"
                        + "\n".join(_hist_parts) + "\n"
                    )
                    _dlog("correction_history_injected",
                          session_id=session_id, user_id=user_id,
                          symbol=symbol.name,
                          retry_round=_qa_retry_round,
                          prior_attempts=len(_prev_attempts),
                          history_chars=len(_history_block))

                correction_prompt = (
                    f"QA reviewed your <surgical_edit> for `{symbol.name}` in "
                    f"`{cs['filename']}` and found it BLOCKED (score "
                    f"{qa_d.get('qa_score', '?')}/10). You must fix all issues "
                    f"before this can be applied.\n\n"
                    f"Issues to fix:\n{issues_block}"
                    f"{diff_block}\n\n"
                    f"{_original_code_block}\n\n"
                    f"{_broken_code_block}"
                    f"{_cross_edit_ctx}"
                    f"{_history_block}\n\n"
                    f"Requirements:\n"
                    f"1. Fix every issue listed above\n"
                    f"2. Still implement the original request: {cs['description']}\n"
                    f"3. Preserve everything you are not explicitly changing\n"
                    f"4. Use the exact symbol name: `{symbol.name}`\n\n"
                    f"If part of the fix requires code OUTSIDE `{symbol.name}` "
                    f"(for example, a new import statement, a new lazy() "
                    f"declaration, or a new constant that must live near the top "
                    f"of the file) — do NOT put that code inside \"new_code\". Keep "
                    f"\"new_code\" scoped strictly to a correct, complete version of "
                    f"`{symbol.name}` itself (if `{symbol.name}` itself needs no "
                    f"change, return it unchanged). Instead, add two extra fields "
                    f"to your JSON:\n"
                    f"  \"file_level_anchor\": the EXACT existing line of code "
                    f"(copied verbatim, unmodified) that the new code should be "
                    f"inserted immediately after (e.g. the last existing import "
                    f"line),\n"
                    f"  \"file_level_insert\":  the new line(s) to insert after that "
                    f"anchor.\n"
                    f"Only use these fields for insertions outside the symbol. Omit "
                    f"them entirely if no such change is needed.\n\n"
                    f"{_format_instructions}\n\n"
                    f"For JSX/TSX/HTML: first verify your corrected code has balanced tags — "
                    f"count every opening tag and confirm it has a matching closing tag at "
                    f"the correct nesting level. Then return the <surgical_edit> block."
                )

                # Slim context — correction_prompt is self-contained (includes
                # original code, broken code, diff, QA issues, description).
                # Using full current_messages risks token overflow in large
                # sessions (65-file context + search round-trips can exceed
                # model's max input tokens and kill auto-heal entirely).
                _corr_prompt_chars = len(correction_prompt)
                _dlog("correction_context_size",
                      session_id=session_id, user_id=user_id,
                      correction_prompt_chars=_corr_prompt_chars,
                      correction_prompt_est_tokens=_corr_prompt_chars // 4,
                      current_messages_chars=sum(len(m.get("content","")) for m in current_messages),
                      current_messages_count=len(current_messages),
                      symbol_name=symbol.name,
                      retry_round=_qa_retry_round)
                correction_messages = [
                    {"role": "user", "content": correction_prompt},
                ]
                _corr_msgs_by_idx[idx] = correction_messages

                # Thinking-config: explicit config for adaptive models
                _cbt_think_kw = _get_thinking_kwargs(_correction_model, 4000)
                _cbt_effort_kw = _get_effort_kwargs(_correction_model)
                correction_tasks.append((
                    idx,
                    asyncio.create_task(_qa_heal_correction_call(
                        aclient,
                        arch_model=arch_model, user_id=user_id, session_id=session_id,
                        model=_correction_model,
                        max_tokens=_max_output_tokens(_correction_model),
                        system=system_prompt,
                        messages=correction_messages,
                        **_cbt_think_kw,
                        **_cbt_effort_kw,
                    ))
                ))

            _dlog("qa_retry_correction_tasks_created", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round,
                  task_count=len(correction_tasks),
                  model=_correction_model,
                  indices=[idx for idx, _ in correction_tasks])
            # Wait for all correction calls with keepalives
            pending_corr = {t for _, t in correction_tasks}
            async with own_tasks(pending_corr):
                _single_started = time.monotonic()
                _single_windows = {
                    _task: (_idx, _correction_window_info[_idx])
                    for _idx, _task in correction_tasks
                    if isinstance(_correction_window_info.get(_idx), dict)
                }
                _single_heartbeat = False
                while pending_corr:
                    for _task, (_idx, _single) in _single_windows.items():
                        if _task in pending_corr:
                            yield sse(window_progress(
                                change_shells[_idx], _correction_model, _qa_retry_round + 1,
                                _qa_auto_fix_rounds if _qa_diff_first else MAX_QA_RETRIES,
                                0, [_single], "Repairing region · not written",
                                _single_started, _single_heartbeat,
                            ))
                    _single_heartbeat = True
                    done_corr, pending_corr = await asyncio.wait(
                        pending_corr, timeout=8.0 if _single_windows else 20.0,
                    )
                    if pending_corr:
                        yield f"data: {json.dumps({'type': 'keepalive', 'content': ''})}\n\n"

            # Parse corrected edit blocks and update change_shells
            fixed_indices = []
            for idx, task in correction_tasks:
                try:
                    corr_resp = task.result()
                    corr_text = "".join(
                        b.text for b in corr_resp.content if hasattr(b, "text")
                    )
                    # ── ReAct loop: if Claude asks for context, provide it ──
                    # Instead of giving up when correction has no edit block,
                    # check for <search_request>/<file_request> tags, execute
                    # them, feed results back, and let Claude produce the edit.
                    _MAX_CORR_REACT = 3
                    _react_msgs = list(_corr_msgs_by_idx.get(idx, []))
                    _got_edit = False
                    _last_hallucinated: list = []
                    _corr_react_round = 0
                    # ── Progress-based round extension ──
                    # Follow-ups that fetch never-before-seen context are
                    # free; bounded by an absolute hard ceiling.
                    _corr_abs_round = 0
                    _CORR_HARD_CEILING = 6
                    _corr_seen_ctx = set()

                    while _corr_react_round <= _MAX_CORR_REACT:
                        ei = corr_text.find(EDIT_OPEN)
                        ec = corr_text.find(EDIT_CLOSE, ei) if ei != -1 else -1
                        if ei != -1 and ec != -1:
                            _got_edit = True
                            break

                        if "<cannot_anchor" in corr_text:
                            # ── Verify the claim before trusting it (proven
                            # gap: session e58cdb54) ──
                            # A <cannot_anchor> is supposed to mean "I looked
                            # and truly cannot find where this goes." But the
                            # model can also use it to wrongly claim the
                            # requested code "already exists" — and until now
                            # the pipeline accepted that at face value with no
                            # check against the real file, silently abandoning
                            # a fix QA had correctly flagged as missing.
                            _ca_reason_m = re.search(
                                r'<cannot_anchor\s+reason=["\'](.*?)["\']\s*/?>',
                                corr_text, re.DOTALL
                            )
                            _ca_reason = (
                                _ca_reason_m.group(1) if _ca_reason_m
                                else corr_text[:300]
                            )
                            _qa_d_now = (
                                qa_results[idx] if idx < len(qa_results) else {}
                            )
                            _cur_filename = change_shells[idx]["filename"]
                            _cur_file_text = file_content_lookup_stream.get(
                                _cur_filename, ""
                            )
                            _hallucinated = _verify_cannot_anchor_claim(
                                _ca_reason, _qa_d_now.get("summary", ""),
                                _cur_file_text
                            )
                            if _hallucinated:
                                _last_hallucinated = _hallucinated

                            if _hallucinated and _corr_react_round < _MAX_CORR_REACT:
                                # Proven false: grepped the CURRENT actual file
                                # and found zero occurrences of something the
                                # model claims already exists. Don't give up —
                                # hand back hard proof and make it try again.
                                _dlog("correction_cannot_anchor_hallucination_rejected",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      react_round=_corr_react_round,
                                      symbol=change_shells[idx]["symbol"].name,
                                      claimed_reason=_ca_reason[:300],
                                      hallucinated_tokens=_hallucinated)
                                _proof_lines = "\n".join(
                                    f"  - '{t}': 0 occurrences (grepped the CURRENT "
                                    f"actual file just now — not asking your memory)"
                                    for t in _hallucinated
                                )
                                _react_msgs.extend([
                                    {"role": "assistant", "content": corr_text},
                                    {"role": "user", "content": (
                                        "VERIFICATION FAILED. You claimed the "
                                        "following already exist in the file, but "
                                        f"they do NOT:\n{_proof_lines}\n\n"
                                        "This was checked by grepping the file's "
                                        "real, current content just now. You must "
                                        "actually add them. If they belong outside "
                                        "the target symbol (e.g. an import line), "
                                        "use the file_level_anchor/file_level_insert "
                                        "fields as instructed earlier. Do not reply "
                                        "<cannot_anchor> again for these same items."
                                    )},
                                ])
                                _corr_react_round += 1  # bounded — counts against budget
                                _dlog("qa_retry_correction_react_followup",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      react_round=_corr_react_round,
                                      symbol=change_shells[idx]["symbol"].name,
                                      context_chars=len(_proof_lines),
                                      msg_count=len(_react_msgs))
                                try:
                                    _dlog("qa_retry_correction_react_call",
                                          model=_correction_model,
                                          wrapper="safe_claude_call",
                                          session_id=session_id, user_id=user_id)
                                    if aclient is not None:
                                        _fu_coro = _safe_claude_call_refusal_fallback(
                                            aclient,
                                            model=_correction_model,
                                            desired_text_tokens=12000,
                                            thinking_budget=4000,
                                            retry_on_starve=True,
                                            system=system_prompt,
                                            messages=_react_msgs,
                                        )
                                    elif _is_grok_model(arch_model):
                                        # No Anthropic key + Grok architect —
                                        # Grok correction fallback. Additive
                                        # third branch; Claude above / GPT below
                                        # unchanged. See
                                        # services/grok_correction.py.
                                        from services.grok_correction import safe_grok_correction_call
                                        _dlog("qa_retry_correction_react_grok_fallback",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx)
                                        _fu_coro = safe_grok_correction_call(
                                            _get_client_for_model(arch_model, user_id, session_id=session_id),
                                            model=arch_model,
                                            desired_text_tokens=12000,
                                            system=system_prompt,
                                            messages=_react_msgs,
                                            chat_create=_chat_create,
                                            dlog=_dlog,
                                            get_setting=get_setting,
                                            session_id=session_id, user_id=user_id,
                                        )
                                    else:
                                        # No Anthropic key (GPT-only user) — GPT
                                        # 5.6 Terra fallback. See
                                        # services/gpt_correction.py.
                                        from services.gpt_correction import safe_gpt_correction_call
                                        _dlog("qa_retry_correction_react_gpt_fallback",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx)
                                        _fu_coro = safe_gpt_correction_call(
                                            _get_client(user_id),
                                            model="gpt-5.6-terra",
                                            desired_text_tokens=12000,
                                            system=system_prompt,
                                            messages=_react_msgs,
                                            chat_create=_chat_create,
                                            dlog=_dlog,
                                            get_setting=get_setting,
                                            session_id=session_id, user_id=user_id,
                                        )
                                    _fu_task = asyncio.create_task(_fu_coro)
                                    async with own_tasks([_fu_task]):
                                        _ev = _tool_tracker.retarget(f"correction round {_qa_retry_round + 1}")
                                        if _ev:
                                            yield sse(_ev)
                                        while not _fu_task.done():
                                            try:
                                                await asyncio.wait_for(
                                                    asyncio.shield(_fu_task),
                                                    timeout=20.0,
                                                )
                                            except asyncio.TimeoutError:
                                                yield sse({"type": "progress",
                                                           "content": f"QA correction round {_qa_retry_round + 1}… "
                                                                       f"still working"})
                                    _fu_resp = _fu_task.result()
                                    corr_text = "".join(
                                        b.text for b in _fu_resp.content
                                        if hasattr(b, "text")
                                    )
                                    _dlog("qa_retry_correction_react_response",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          react_round=_corr_react_round,
                                          symbol=change_shells[idx]["symbol"].name,
                                          response_chars=len(corr_text),
                                          has_edit=EDIT_OPEN in corr_text)
                                except Exception as _react_exc:
                                    _dlog("qa_retry_correction_react_error",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          react_round=_corr_react_round,
                                          symbol=change_shells[idx]["symbol"].name,
                                          error=str(_react_exc),
                                          error_type=type(_react_exc).__name__)
                                    break  # API error — stop ReAct for this correction
                                continue  # re-evaluate the new corr_text at loop top

                            # Genuine cannot_anchor (or hallucination-proof
                            # budget exhausted) — clean abort routes to the
                            # existing keep-original path.
                            _dlog("qa_retry_correction_clean_abort",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  response_preview=corr_text[:300],
                                  hallucinated_tokens=_hallucinated)
                            break

                        if _corr_react_round >= _MAX_CORR_REACT:
                            break  # Exhausted ReAct rounds

                        # Look for search/file request tags in the response
                        _sr_match = re.search(
                            r'<search_request>\s*(.*?)\s*</search_request>',
                            corr_text, re.DOTALL
                        )
                        _fr_match = re.search(
                            r'<file_request>\s*(.*?)\s*</file_request>',
                            corr_text, re.DOTALL
                        )

                        # The build agent uses <repo_request> for repo tools in the main
                        # turn and can reach for it here too. Corrections have no repo
                        # tools, so answer it instead of treating the turn as "no edit"
                        # (proven in a live run: the round was wasted and the card stayed
                        # blocked one answer away from a fix).
                        _rr_match = re.search(r'<repo_request>', corr_text)

                        if not _sr_match and not _fr_match and not _rr_match:
                            # Bug fix (session 93f5cff6, all models): a response
                            # that opened <surgical_edit> but never wrote the
                            # closing tag — most likely cut off mid-JSON by an
                            # output-token limit on a large file_level_insert
                            # payload — was discarded here even though it has
                            # no further context request either (i.e. this WAS
                            # the model's final, complete-intent answer). The
                            # downstream parser chain (_extract_json_from_text /
                            # _regex_extract_edit_block) already exists to
                            # salvage exactly this kind of truncated payload —
                            # it just never got the chance to run. Give it that
                            # chance instead of giving up here.
                            if ei != -1:
                                _got_edit = True
                                _dlog("qa_retry_correction_edit_open_no_close_salvage",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      react_round=_corr_react_round,
                                      symbol=change_shells[idx]["symbol"].name,
                                      response_len=len(corr_text),
                                      note="EDIT_OPEN found, no EDIT_CLOSE, no "
                                           "further context request — treating as "
                                           "a truncated final answer and routing "
                                           "to the truncation-tolerant parser chain")
                                break
                            _dlog("qa_retry_correction_no_edit_no_react",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  response_len=len(corr_text),
                                  response_preview=corr_text[:500])
                            break  # No edit and no context request — give up

                        # Execute the context requests
                        _react_parts = []

                        if _sr_match:
                            _sr_data = _parse_search_content(_sr_match.group(1))
                            _sr_terms = (
                                _sr_data.get("terms", [])
                                if isinstance(_sr_data, dict) else []
                            )
                            if _sr_terms:
                                _sr_result = _resolve_search_multifile(
                                    _sr_terms, symbol_maps_by_name,
                                    file_content_lookup_stream
                                )
                                _react_parts.append(
                                    f"Search results for {_sr_terms}:\n{_sr_result}"
                                )
                                # Gap B fix (session deb639d1): the correction
                                # model can issue a <search_request> for terms
                                # that all belong to a NEIGHBORING function
                                # rather than the blocked symbol itself — proven
                                # in the logged trace, where a search for
                                # ["spawnEngine", "NO_MATCH_RAW_PATH",
                                # "ENGINE_SCRIPT_PATH"] (all identifiers of the
                                # sibling function `spawnEngine`) was used to
                                # "fix" `route_post_api_market_auto_match_start`,
                                # and the resulting new_code never mentioned the
                                # target symbol at all — correctly caught by
                                # `qa_retry_correction_fragment_rejected` downstream,
                                # but only AFTER a full round was spent producing
                                # a wrong-symbol answer. Catch the scope mismatch
                                # here, before that round is wasted, by steering
                                # the model back to the symbol it's actually
                                # supposed to be fixing.
                                _sr_sym_code = change_shells[idx]["symbol"].code or ""
                                _sr_terms_in_symbol = [
                                    t for t in _sr_terms
                                    if isinstance(t, str) and t
                                    and re.search(r'\b' + re.escape(t) + r'\b', _sr_sym_code)
                                ]
                                _sr_scope_mismatch = len(_sr_terms_in_symbol) == 0
                                _dlog("qa_retry_correction_search_executed",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      react_round=_corr_react_round,
                                      symbol=change_shells[idx]["symbol"].name,
                                      terms=_sr_terms,
                                      result_chars=len(_sr_result),
                                      terms_found_in_target_symbol=_sr_terms_in_symbol,
                                      scope_mismatch=_sr_scope_mismatch)
                                if _sr_scope_mismatch:
                                    _react_parts.append(
                                        f"\u26a0\ufe0f NONE of the search terms {_sr_terms} appear "
                                        f"anywhere in the symbol you are supposed to be fixing "
                                        f"(`{change_shells[idx]['symbol'].name}`). Those identifiers "
                                        f"belong to a DIFFERENT function. Re-check the symbol you were "
                                        f"asked to fix — its own code was already shown to you above — "
                                        f"and base your correction on THAT code, not on the search "
                                        f"results above."
                                    )
                                    _dlog("qa_retry_correction_search_scope_mismatch",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          react_round=_corr_react_round,
                                          symbol=change_shells[idx]["symbol"].name,
                                          terms=_sr_terms,
                                          note="all search terms belong to a different function than "
                                               "the target symbol — appended corrective reminder")

                        if _fr_match:
                            _fr_names = _parse_filereq_content(_fr_match.group(1))
                            for _fr_fn in _fr_names[:5]:
                                _fr_fn, _fr_content, _fr_cands = resolve_chat_file(
                                    _fr_fn, file_content_lookup_stream)
                                if _fr_content:
                                    _fr_lines = _fr_content.splitlines()
                                    _react_parts.append(
                                        f"FILE: {_fr_fn} ({len(_fr_lines)} lines)\n"
                                        f"```\n{_fr_content}\n```"
                                    )
                                else:
                                    _react_parts.append(
                                        file_not_found_message(_fr_fn, _fr_cands, False))
                            _dlog("qa_retry_correction_files_fetched",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  requested=_fr_names[:5])

                        if _rr_match and not _sr_match and not _fr_match:
                            _react_parts.append(
                                "Repo tools (<repo_request>) are not available while correcting. "
                                "Everything you can inspect for this fix is already shown above. "
                                "To read another session file use <file_request>. If you cannot "
                                "verify something, write your best corrected <surgical_edit> now "
                                "and state the assumption in its description."
                            )
                            _dlog("qa_retry_correction_repo_request_answered",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name)

                        if not _react_parts:
                            _dlog("qa_retry_correction_no_edit_no_react",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  response_len=len(corr_text),
                                  response_preview=corr_text[:500])
                            break

                        _react_context = "\n\n".join(_react_parts)
                        _react_msgs.extend([
                            {"role": "assistant", "content": corr_text},
                            {"role": "user", "content": (
                                f"{_react_context}\n\n"
                                "Now write your corrected <surgical_edit> block. "
                                "Use the EXACT verbatim lines shown above as your "
                                "old_code anchor — copy them character-for-character. "
                                "If you cannot locate the exact code to anchor on, "
                                "reply <cannot_anchor reason='...'/> instead of "
                                "guessing — never fabricate an anchor."
                            )},
                        ])

                        _dlog("qa_retry_correction_react_followup",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              react_round=_corr_react_round,
                              symbol=change_shells[idx]["symbol"].name,
                              context_chars=len(_react_context),
                              msg_count=len(_react_msgs))

                        try:
                            _dlog("qa_retry_correction_react_call",
                                  model=_correction_model,
                                  wrapper="safe_claude_call",
                                  session_id=session_id, user_id=user_id)
                            if aclient is not None:
                                _fu_coro = _safe_claude_call_refusal_fallback(
                                    aclient,
                                    model=_correction_model,
                                    desired_text_tokens=12000,
                                    thinking_budget=4000,
                                    retry_on_starve=True,
                                    system=system_prompt,
                                    messages=_react_msgs,
                                )
                            elif _is_grok_model(arch_model):
                                # No Anthropic key + Grok architect — Grok
                                # correction fallback. Additive third branch;
                                # Claude above / GPT below unchanged. See
                                # services/grok_correction.py.
                                from services.grok_correction import safe_grok_correction_call
                                _dlog("qa_retry_correction_react_grok_fallback",
                                      session_id=session_id, user_id=user_id)
                                _fu_coro = safe_grok_correction_call(
                                    _get_client_for_model(arch_model, user_id, session_id=session_id),
                                    model=arch_model,
                                    desired_text_tokens=12000,
                                    system=system_prompt,
                                    messages=_react_msgs,
                                    chat_create=_chat_create,
                                    dlog=_dlog,
                                    get_setting=get_setting,
                                    session_id=session_id, user_id=user_id,
                                )
                            else:
                                # No Anthropic key (GPT-only user) — GPT 5.6
                                # Terra fallback. See services/gpt_correction.py.
                                from services.gpt_correction import safe_gpt_correction_call
                                _dlog("qa_retry_correction_react_gpt_fallback",
                                      session_id=session_id, user_id=user_id)
                                _fu_coro = safe_gpt_correction_call(
                                    _get_client(user_id),
                                    model="gpt-5.6-terra",
                                    desired_text_tokens=12000,
                                    system=system_prompt,
                                    messages=_react_msgs,
                                    chat_create=_chat_create,
                                    dlog=_dlog,
                                    get_setting=get_setting,
                                    session_id=session_id, user_id=user_id,
                                )
                            _fu_task = asyncio.create_task(_fu_coro)
                            async with own_tasks([_fu_task]):
                                _ev = _tool_tracker.retarget(f"correction round {_qa_retry_round + 1}")
                                if _ev:
                                    yield sse(_ev)
                                while not _fu_task.done():
                                    try:
                                        await asyncio.wait_for(
                                            asyncio.shield(_fu_task),
                                            timeout=20.0,
                                        )
                                    except asyncio.TimeoutError:
                                        yield sse({"type": "progress",
                                                   "content": f"QA correction round {_qa_retry_round + 1}… "
                                                               f"still working"})

                            _fu_resp = _fu_task.result()
                            corr_text = "".join(
                                b.text for b in _fu_resp.content
                                if hasattr(b, "text")
                            )
                            _dlog("qa_retry_correction_react_response",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  response_chars=len(corr_text),
                                  has_edit=EDIT_OPEN in corr_text)
                        except Exception as _react_exc:
                            _dlog("qa_retry_correction_react_error",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  react_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name,
                                  error=str(_react_exc),
                                  error_type=type(_react_exc).__name__)
                            break  # API error — stop ReAct for this correction

                        # ── Progress-based round extension ──
                        # _react_context is deterministic per fetched content,
                        # so a repeated hash means the model re-requested the
                        # same context (stalled). New context = free round.
                        _corr_abs_round += 1
                        _ctx_sig = hash(_react_context)
                        if _corr_abs_round >= _CORR_HARD_CEILING:
                            _corr_react_round = _MAX_CORR_REACT
                            _dlog("qa_retry_correction_hard_ceiling",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  abs_round=_corr_abs_round,
                                  symbol=change_shells[idx]["symbol"].name)
                        elif _ctx_sig not in _corr_seen_ctx:
                            # New context fetched — this follow-up is free.
                            _dlog("qa_retry_correction_productive_extension",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  abs_round=_corr_abs_round,
                                  counted_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name)
                        else:
                            _corr_react_round += 1
                            _dlog("qa_retry_correction_round_stalled",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  abs_round=_corr_abs_round,
                                  counted_round=_corr_react_round,
                                  symbol=change_shells[idx]["symbol"].name)
                        _corr_seen_ctx.add(_ctx_sig)

                    if not _got_edit:
                        _dlog("qa_retry_correction_no_edit_block",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              symbol=change_shells[idx]["symbol"].name,
                              react_rounds_tried=_corr_react_round,
                              response_len=len(corr_text),
                              response_preview=corr_text[:500])
                        # ── Record this non-attempt in correction history too ──
                        # Previously a clean_abort/no_edit_block round vanished
                        # with NO trace in _correction_history, so the next
                        # retry round had zero memory it was already tried.
                        # Proven in session e58cdb54: round 0 falsely claimed
                        # required imports "already exist" (disproved above);
                        # round 1 had no idea and jumped to a different dead
                        # end (re-submitting identical code) instead of
                        # correcting course with that knowledge.
                        _hist_note = "Model produced no usable edit this round."
                        if _last_hallucinated:
                            _hist_note = (
                                "Model claimed the following already exist, but "
                                "a grep of the real file proved they do NOT: "
                                + ", ".join(_last_hallucinated)
                            )
                        _correction_history.setdefault(idx, []).append({
                            "round": _qa_retry_round,
                            "qa_score": (
                                qa_results[idx].get("qa_score", "?")
                                if idx < len(qa_results) else "?"
                            ),
                            "qa_summary": _hist_note,
                            "code_preview": corr_text[:200],
                            "accepted": False,
                        })
                        _dlog("correction_history_recorded",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              symbol=change_shells[idx]["symbol"].name,
                              total_attempts=len(_correction_history[idx]),
                              accepted=False,
                              file_level_fixed=False,
                              via_symbol_accepted=False,
                              note="no_edit_or_clean_abort")
                        continue
                    if ei != -1:
                        # Bug fix (session 93f5cff6, all models): previously
                        # required BOTH tags (ei != -1 and ec != -1) to even
                        # attempt parsing — a response missing only the
                        # closing tag (round-1 example: 26,439 chars, a
                        # complete reasoning preamble + a fully-formed
                        # file_level_anchor/file_level_insert edit, just never
                        # terminated with </surgical_edit>) never reached this
                        # parser chain at all, even though every parser below
                        # (_extract_json_from_text's brace-balancer,
                        # _regex_extract_edit_block's field regexes) is
                        # already built to tolerate exactly this. Feed them
                        # whatever text exists from EDIT_OPEN to the end when
                        # the close tag is missing instead of skipping them.
                        _edit_truncated = ec == -1
                        raw_edit = corr_text[ei + len(EDIT_OPEN):(ec if ec != -1 else len(corr_text))]
                        edit_data = None
                        for _parse_attempt_label, _parse_fn in [
                            ("json.loads", lambda t: json.loads(t)),
                            ("repair_json", lambda t: json.loads(_repair_json(t))),
                            ("extract_json", lambda t: (lambda r: json.loads(r) if isinstance(r, str) else r)(_extract_json_from_text(t))),
                            ("regex_extract", lambda t: _regex_extract_edit_block(t)),
                        ]:
                            try:
                                edit_data = _parse_fn(raw_edit.strip())
                                if isinstance(edit_data, dict) and (
                                    edit_data.get("new_code")
                                    or (isinstance(edit_data.get("fixes"), list) and len(edit_data["fixes"]) > 0)
                                    or (edit_data.get("file_level_anchor") and edit_data.get("file_level_insert"))
                                ):
                                    _corr_ext_fmt = edit_data.pop("_extraction_format", None)
                                    _dlog("qa_retry_correction_parse_method", session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          method=_parse_attempt_label,
                                          extraction_format=_corr_ext_fmt,
                                          truncated_no_close_tag=_edit_truncated,
                                          has_fixes=isinstance(edit_data.get("fixes"), list),
                                          has_new_code=bool(edit_data.get("new_code")),
                                          has_file_level_anchor=bool(edit_data.get("file_level_anchor")))
                                    break
                                edit_data = None
                            except Exception:
                                edit_data = None
                        if not isinstance(edit_data, dict) or not (
                            edit_data.get("new_code")
                            or (isinstance(edit_data.get("fixes"), list) and len(edit_data["fixes"]) > 0)
                            or (edit_data.get("file_level_anchor") and edit_data.get("file_level_insert"))
                        ):
                            _dlog("qa_retry_correction_all_parsers_failed", session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  truncated_no_close_tag=_edit_truncated,
                                  raw_preview=raw_edit.strip()[:300])
                            continue
                        corrected_fixes = edit_data.get("fixes")
                        corrected_code = edit_data.get("new_code", "")
                        corrected_old  = edit_data.get("old_code", "")
                        corrected_edit_start_line = edit_data.get("edit_start_line")
                        corrected_edit_end_line   = edit_data.get("edit_end_line")
                        # File-level INSERTION channel (session e1ee32f5): lets the
                        # correction express a change that must land OUTSIDE the
                        # target symbol (e.g. a new lazy() import in the preamble)
                        # without stuffing it into new_code — which would trip the
                        # wrong_symbol_reason guard. See _apply_file_level_insertion
                        # and Path 2c below.
                        corrected_file_anchor = edit_data.get("file_level_anchor", "") or ""
                        corrected_file_insert = edit_data.get("file_level_insert", "") or ""
                        _sym_code = change_shells[idx]["symbol"].code

                        _dlog("qa_retry_correction_parsed", session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              symbol=change_shells[idx]["symbol"].name,
                              has_fixes_array=isinstance(corrected_fixes, list),
                              fixes_count=len(corrected_fixes) if isinstance(corrected_fixes, list) else 0,
                              has_new_code=bool(corrected_code),
                              new_code_len=len(corrected_code),
                              has_old_code=bool(corrected_old),
                              old_code_len=len(corrected_old),
                              sym_code_len=len(_sym_code),
                              has_file_level_anchor=bool(corrected_file_anchor),
                              anchor_len=len(corrected_file_anchor),
                              insert_len=len(corrected_file_insert),
                              edit_data_keys=list(edit_data.keys()) if isinstance(edit_data, dict) else [])

                        # Reconstruct a FULL symbol from the correction before it
                        # can be stored.  NEVER replace a change with a degenerate
                        # fragment (a 2-line snippet stored as the whole 850-line
                        # symbol).
                        #
                        # Priority order:
                        #   W. Windowed splice (large symbols — deterministic)
                        #   2. old_code/new_code snippet (verbatim match splice)
                        #   3. Full new_code replacement (fragment-checked)
                        accepted = None

                        # ── Path W: Windowed correction splice ──────────────
                        # If we used windowed correction, the model returned the
                        # corrected WINDOW only.  Splice it back into the broken
                        # full symbol at the known line positions.
                        _winfo = _correction_window_info.get(idx)
                        _windowed_path_attempted = False

                        # If model returned a fixes array when we asked for
                        # windowed new_code, log it clearly.
                        if _winfo and isinstance(corrected_fixes, list) and not corrected_code:
                            _dlog("correction_windowed_got_fixes_instead",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  fixes_count=len(corrected_fixes),
                                  note="model returned fixes array instead of windowed new_code — falling through")

                        if _winfo and corrected_code and not corrected_old:
                            _windowed_path_attempted = True
                            _broken_lines = change_shells[idx]["new_code"].splitlines()
                            _ws_0 = _winfo["window_start"]
                            _we_0 = _winfo["window_end"]

                            # Sanity-check: window bounds must be valid for the
                            # broken symbol. If not, skip windowed splice entirely.
                            if _we_0 >= len(_broken_lines) or _ws_0 < 0 or _ws_0 > _we_0:
                                _dlog("correction_windowed_bounds_invalid",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      ws_0=_ws_0, we_0=_we_0,
                                      broken_lines=len(_broken_lines),
                                      note="window bounds out of range — skipping windowed splice")
                            else:
                                # Strip line-number prefixes if model accidentally
                                # included them (e.g. "  42 | code...")
                                # SAFETY: Only strip if MAJORITY of non-empty lines
                                # have the prefix pattern. A single matching line like
                                # `1 | true` in JS could be real code — bulk detection
                                # prevents mangling real pipe operators.
                                _raw_corrected = corrected_code.splitlines()
                                _prefix_pat = re.compile(r'^\s*\d+\s*\|\s?')
                                _nonempty = [l for l in _raw_corrected if l.strip()]
                                _prefix_hits = sum(1 for l in _nonempty if _prefix_pat.match(l))
                                _prefix_ratio = _prefix_hits / max(len(_nonempty), 1)
                                _had_prefix = _prefix_ratio >= 0.7 and _prefix_hits >= 3

                                _dlog("correction_windowed_prefix_check",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      total_lines=len(_raw_corrected),
                                      nonempty_lines=len(_nonempty),
                                      prefix_hits=_prefix_hits,
                                      prefix_ratio=f"{_prefix_ratio:.2f}",
                                      will_strip=_had_prefix)

                                _corrected_lines = []
                                if _had_prefix:
                                    for _cl in _raw_corrected:
                                        _pfx = _prefix_pat.match(_cl)
                                        if _pfx:
                                            _corrected_lines.append(_cl[_pfx.end():])
                                        else:
                                            _corrected_lines.append(_cl)
                                else:
                                    _corrected_lines = list(_raw_corrected)

                                # ── Boundary dedup: strip lines at end of corrected
                                # window that duplicate the start of the untouched suffix.
                                # The correction agent sometimes re-emits closing lines
                                # (e.g. `""")`) that already exist right after the window,
                                # causing duplicate code at the splice seam.
                                _suffix_lines_after = _broken_lines[_we_0 + 1:]
                                if _suffix_lines_after and _corrected_lines:
                                    _max_ov = min(len(_corrected_lines), len(_suffix_lines_after), 10)
                                    _overlap = 0
                                    for _ov_k in range(1, _max_ov + 1):
                                        if _corrected_lines[-_ov_k:] == _suffix_lines_after[:_ov_k]:
                                            _overlap = _ov_k
                                    if _overlap > 0:
                                        _dlog("correction_windowed_boundary_dedup",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx,
                                              symbol=change_shells[idx]["symbol"].name,
                                              overlap_lines=_overlap,
                                              stripped=[l.rstrip() for l in _corrected_lines[-_overlap:]],
                                              suffix_head=[l.rstrip() for l in _suffix_lines_after[:_overlap]])
                                        _corrected_lines = _corrected_lines[:-_overlap]

                                _expected_window_lines = _we_0 - _ws_0 + 1
                                _line_delta = len(_corrected_lines) - _expected_window_lines

                                _result_lines = list(_broken_lines)
                                _result_lines[_ws_0 : _we_0 + 1] = _corrected_lines
                                _spliced = "\n".join(_result_lines)
                                _frag_w = _fragment_reason(_sym_code, _spliced)
                                # Gap A fix: reject a structurally-corrupted splice
                                # (unbalanced braces/parens/brackets) BEFORE it ships
                                # to tsc — see _bracket_balance_reason docstring for
                                # the exact logged failure this closes.
                                # Judge what the splice CHANGED, not the absolute
                                # balance: the scan cannot read every original (JSX
                                # copy with a stray "(") and used to veto every
                                # heal on such a symbol (session f8f0e6bf).
                                _brace_w = (
                                    _splice_balance_regression_reason(
                                        _sym_code, _spliced,
                                        change_shells[idx].get("filename") or "")
                                    if _frag_w is None else None
                                )

                                _dlog("correction_windowed_splice_attempt",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      window_start=_ws_0 + 1,
                                      window_end=_we_0 + 1,
                                      expected_window_lines=_expected_window_lines,
                                      corrected_lines_count=len(_corrected_lines),
                                      line_delta=_line_delta,
                                      had_line_prefixes=_had_prefix,
                                      broken_total_lines=len(_broken_lines),
                                      spliced_total_lines=len(_result_lines),
                                      spliced_len=len(_spliced),
                                      sym_code_len=len(_sym_code),
                                      is_fragment=_frag_w is not None,
                                      fragment_reason=_frag_w,
                                      is_brace_unbalanced=_brace_w is not None,
                                      brace_balance_reason=_brace_w)

                                if _frag_w is None and _brace_w is None:
                                    accepted = _spliced
                                    _dlog("correction_windowed_splice_accepted",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          original_lines=len(_sym_code.splitlines()),
                                          result_lines=len(_spliced.splitlines()),
                                          line_delta=_line_delta)
                                    # A previously-widened window that finally
                                    # produced a balanced splice — clear the hint
                                    # so a future correction round starts fresh.
                                    _window_widen_hint.pop(idx, None)
                                else:
                                    _dlog("correction_windowed_splice_rejected",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          fragment_reason=_frag_w,
                                          brace_balance_reason=_brace_w,
                                          spliced_len=len(_spliced),
                                          sym_code_len=len(_sym_code))
                                    if _brace_w is not None:
                                        # Gap A fix: widen the window for the NEXT
                                        # correction round instead of re-sending the
                                        # same fixed-size window that just produced
                                        # a structurally broken splice — proven to
                                        # repeat verbatim in the logged trace
                                        # (round 0 AND round 1 both failed the same
                                        # way on the same 47-line window).
                                        _prev_widen = _window_widen_hint.get(idx, 20)
                                        _window_widen_hint[idx] = min(_prev_widen + 40, 200)
                                        _dlog("correction_windowed_widen_scheduled",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx,
                                              symbol=change_shells[idx]["symbol"].name,
                                              prev_context_lines=_prev_widen,
                                              next_context_lines=_window_widen_hint[idx],
                                              reason=_brace_w)
                        elif _winfo and not corrected_code:
                            # Windowed correction was set up but model returned
                            # no new_code — log so we can diagnose.
                            _dlog("correction_windowed_no_new_code",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  has_old_code=bool(corrected_old),
                                  has_fixes=isinstance(corrected_fixes, list),
                                  note="windowed prompt sent but model returned no new_code")
                        elif _winfo and corrected_old:
                            # Model returned old_code/new_code format despite
                            # windowed prompt — Path 2 will handle it.
                            _dlog("correction_windowed_got_old_code_format",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  old_code_len=len(corrected_old),
                                  new_code_len=len(corrected_code),
                                  note="windowed prompt sent but model used old_code/new_code format — trying Path 2")

                        # ── Path L: edit_start_line/edit_end_line splice ──
                        # Claude is explicitly told it MAY answer a correction with
                        # edit_start_line/edit_end_line + new_code instead of a full
                        # symbol or an old_code/new_code snippet (this is the SAME
                        # format the main resolution path already supports via
                        # _apply_snippet_by_lines). Before this fix, this branch of
                        # the correction applier never read edit_start_line/
                        # edit_end_line at all, so a correction using this format
                        # fell straight through to Path 3 (full-symbol replacement),
                        # which fragment-rejected the small snippet and the
                        # correction was silently dropped even though it was a
                        # perfectly valid targeted edit.
                        #
                        # Windowed fallthrough (session 3d9da3fd_round6):
                        # When Path W is active (_winfo set) it OWNS the attempt
                        # first. But if Path W rejects (fragment / brace) AND the
                        # model also provided edit_start_line/edit_end_line, fall
                        # through here — that is exactly the surgical-fix shape
                        # Sonnet produces for a 1-line deps bug when asked to
                        # re-emit a 1147-line full-symbol window. Gating on
                        # `not _winfo` discarded the heal. Prefer symbol-relative
                        # numbering when coming from a windowed prompt (those
                        # prompts number 1..N inside the symbol).
                        if should_try_path_l_linesplice(
                                accepted=accepted,
                                has_new_code=bool(corrected_code),
                                has_old_code=bool(corrected_old),
                                has_edit_lines=bool(
                                    corrected_edit_start_line and corrected_edit_end_line
                                ),
                                has_winfo=bool(_winfo),
                                windowed_attempted=_windowed_path_attempted,
                        ):
                            _sym_abs_start = getattr(change_shells[idx]["symbol"], "start_line", 1) or 1
                            _prefer_rel = bool(_winfo and _windowed_path_attempted)
                            try:
                                _isl_corr = int(corrected_edit_start_line)
                                _iel_corr = int(corrected_edit_end_line)
                            except (TypeError, ValueError) as _ls_conv_err:
                                _isl_corr = _iel_corr = None
                                _dlog("correction_linesplice_non_numeric_bounds",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      raw_start=repr(corrected_edit_start_line),
                                      raw_end=repr(corrected_edit_end_line),
                                      error=str(_ls_conv_err),
                                      note="edit_start_line/edit_end_line were not valid ints — "
                                           "falling through to Path 2/3")

                            if _isl_corr is not None and _iel_corr is not None:
                                _ls_full, _ls_ok, _ls_reason, _ls_mode = (
                                    _apply_correction_line_splice(
                                        _sym_code, _sym_abs_start,
                                        _isl_corr, _iel_corr, corrected_code,
                                        prefer_symbol_relative=_prefer_rel,
                                    )
                                )

                                _dlog("correction_linesplice_attempt",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      edit_start_line=_isl_corr, edit_end_line=_iel_corr,
                                      sym_abs_start=_sym_abs_start,
                                      numbering_mode=_ls_mode,
                                      prefer_symbol_relative=_prefer_rel,
                                      windowed_fallthrough=_prefer_rel,
                                      ok=_ls_ok, reason=_ls_reason,
                                      new_code_len=len(corrected_code),
                                      sym_code_len=len(_sym_code))

                                if _ls_ok:
                                    _frag_ls = _fragment_reason(_sym_code, _ls_full)
                                    if _frag_ls is None:
                                        accepted = _ls_full
                                        _dlog("correction_linesplice_accepted",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx,
                                              symbol=change_shells[idx]["symbol"].name,
                                              edit_start_line=_isl_corr, edit_end_line=_iel_corr,
                                              numbering_mode=_ls_mode,
                                              windowed_fallthrough=_prefer_rel,
                                              result_lines=len(_ls_full.splitlines()))
                                        # Clear any widen hint — a surgical Path L
                                        # land is a successful correction for this idx.
                                        _window_widen_hint.pop(idx, None)
                                    else:
                                        _dlog("correction_linesplice_fragment_rejected",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=idx,
                                              symbol=change_shells[idx]["symbol"].name,
                                              edit_start_line=_isl_corr, edit_end_line=_iel_corr,
                                              fragment_reason=_frag_ls,
                                              note="line-splice bounds were valid but result "
                                                   "still failed fragment check — falling through "
                                                   "to Path 2/3")
                                else:
                                    _dlog("correction_linesplice_bounds_failed",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          edit_start_line=_isl_corr, edit_end_line=_iel_corr,
                                          sym_abs_start=_sym_abs_start,
                                          numbering_mode=_ls_mode,
                                          prefer_symbol_relative=_prefer_rel,
                                          reason=_ls_reason,
                                          note="edit_start_line/edit_end_line out of bounds for "
                                               "this symbol under both absolute and "
                                               "symbol-relative numbering — falling through "
                                               "to Path 2/3")

                        # ── Path 2: old_code/new_code snippet splice (fallback) ──
                        _file_level_fixed = False
                        if accepted is None and corrected_code and corrected_old:
                            _dlog("correction_old_code_splice_attempt",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  old_code_len=len(corrected_old),
                                  new_code_len=len(corrected_code),
                                  old_code_preview=corrected_old[:200],
                                  sym_code_len=len(_sym_code))

                            _full, _ok_snip, _snip_reason = _apply_snippet_to_symbol(
                                _sym_code, corrected_old, corrected_code,
                                change_shells[idx]["filename"],
                            )

                            _dlog("correction_old_code_splice_result",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  ok=_ok_snip,
                                  reason=_snip_reason,
                                  result_chars=len(_full) if _full else 0,
                                  old_new_identical=(corrected_old == corrected_code))

                            if _ok_snip:
                                accepted = _full
                            else:
                                _dlog("qa_retry_correction_splice_failed", session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      old_code_preview=corrected_old[:200],
                                      new_code_preview=corrected_code[:200],
                                      splice_reason=_snip_reason)

                                # ── Path 2b: FILE-LEVEL fallback (session 0183c92e fix) ──
                                # Corrections were symbol-scoped, so a fix to the
                                # file's import line (the most common QA fix — e.g.
                                # "add useCallback to the react import") could NEVER
                                # apply: the import line is outside the target symbol.
                                # Proven in session 0183c92e: the correction model
                                # produced the exact right old_code/new_code for the
                                # import line and the splice failed with "not found
                                # verbatim in the target symbol", shipping the broken
                                # edit. Fallback: locate old_code in the FULL file;
                                # if it matches exactly one region OUTSIDE the symbol,
                                # store it as a companion file-level operation that is
                                # applied together with the symbol edit.
                                _flv_file = change_shells[idx].get("file_content") or ""
                                _flv_old, _flv_ok, _flv_reason = _locate_snippet_in_text(
                                    _flv_file, corrected_old
                                )
                                if _flv_ok and _flv_old and _flv_old not in _sym_code:
                                    # A later round re-targeting the same text rewrites
                                    # the earlier round's replacement; drop that one.
                                    _supersede_correction_insertions(
                                        change_shells[idx], set(), find=_flv_old)
                                    _flv_op = {"find": _flv_old, "replace": corrected_code}
                                    change_shells[idx].setdefault("_extra_ops", []).append(_flv_op)
                                    # Surface the companion edit in the change diff.
                                    _flv_diff_text = ""
                                    try:
                                        _flv_diff_text = (
                                            "\n"
                                            + _make_diff(
                                                _flv_old, corrected_code,
                                                f"{change_shells[idx]['symbol'].name} (file-level companion)"
                                            )
                                        )
                                        change_shells[idx]["diff"] = (
                                            (change_shells[idx].get("diff") or "") + _flv_diff_text
                                        )
                                    except Exception:
                                        _flv_diff_text = ""
                                    # Make re-QA aware the companion edit ships with
                                    # this change (otherwise it re-blocks on the same
                                    # missing import it just fixed).
                                    _flv_note_text = (
                                        "\n  \u2022 [file-level companion edit in "
                                        + f"{change_shells[idx]['filename']}] applied together "
                                        "with this change:\n"
                                        + "    BEFORE: " + _flv_old[:300].replace("\n", "\n    ") + "\n"
                                        + "    AFTER:  " + corrected_code[:300].replace("\n", "\n    ")
                                    )
                                    change_shells[idx]["same_run"] = (
                                        (change_shells[idx].get("same_run") or "") + _flv_note_text
                                    )
                                    change_shells[idx].setdefault("_corr_inserts", []).append({
                                        "op": _flv_op, "names": set(), "find": _flv_old,
                                        "diff_text": _flv_diff_text, "note_text": _flv_note_text,
                                    })
                                    _file_level_fixed = True
                                    if idx not in fixed_indices:
                                        fixed_indices.append(idx)
                                    _dlog("correction_file_level_op_accepted",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          match_kind=_flv_reason,
                                          find_preview=_flv_old[:200],
                                          replace_preview=corrected_code[:200],
                                          extra_ops_count=len(change_shells[idx]["_extra_ops"]))
                                else:
                                    _dlog("correction_file_level_op_rejected",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=idx,
                                          symbol=change_shells[idx]["symbol"].name,
                                          reason=(_flv_reason if not _flv_ok
                                                  else "match lies inside the target symbol — symbol splice should have handled it"),
                                          old_code_preview=corrected_old[:200],
                                          file_level_fixed=_file_level_fixed,
                                          note="Path 2b did not fix this — _file_level_fixed stays False, "
                                               "so the no-accepted-correction path below will fire normally")

                        # ── Path 2c: FILE-LEVEL INSERTION fallback (session e1ee32f5) ──
                        # Parallel, additive path to Path 2b — but for a pure
                        # INSERTION (new import / lazy() decl that does NOT yet
                        # exist verbatim in the file). The correction model
                        # expresses it via file_level_anchor/file_level_insert
                        # (see the shared correction prompt). This MUST run before
                        # Path 3 so a correction that legitimately leaves the
                        # symbol unchanged (new_code == the symbol, or new_code
                        # scoped only to the insertion) is never mis-rejected by
                        # wrong_symbol_reason as sibling-corruption. The guard
                        # itself (wrong_symbol_reason) is left completely
                        # unchanged — it still fires full-force for any correction
                        # that has NO valid file_level_anchor (see Path 3 + the
                        # rejected branch below, which leaves _file_level_fixed
                        # False so Path 3 runs normally).
                        if (corrected_file_anchor and corrected_file_insert
                                and accepted is None and not _file_level_fixed):
                            _fli_fixed, _fli_reason = _apply_file_level_insertion(
                                change_shells, idx, corrected_file_anchor, corrected_file_insert
                            )
                            if _fli_fixed:
                                _file_level_fixed = True
                                if idx not in fixed_indices:
                                    fixed_indices.append(idx)
                                _dlog("correction_file_level_insert_accepted",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      anchor_preview=corrected_file_anchor[:150],
                                      insert_preview=corrected_file_insert[:200],
                                      extra_ops_count=len(change_shells[idx].get("_extra_ops") or []))
                                # If the symbol-scoped new_code is itself a real,
                                # correctly-scoped edit (mentions the symbol), accept
                                # it too — it ships alongside the insertion. If it
                                # does NOT mention the symbol (the model left the
                                # symbol unchanged as instructed), leave accepted None
                                # and ship via _extra_ops only. Do NOT run
                                # wrong_symbol_reason on a deliberately-unchanged
                                # symbol (that is the whole point of this path).
                                # Use the same guards as Path 3 instead of a bare
                                # `name in code` test: synthetic symbol names such as
                                # `_text_region_L96_150` never appear in real source,
                                # which silently dropped the real fix (missing await)
                                # and kept only the import insertion.
                                #
                                # Do NOT require corrected_code != _sym_code. _sym_code
                                # is the ORIGINAL symbol. A builder that moves a new
                                # function out of the symbol into file_level_insert
                                # returns the symbol exactly as it was: that means
                                # "remove what I appended to this symbol", and
                                # accepting it is what drops the buggy copy. Skipping
                                # it kept the bug in new_code next to the fixed insert
                                # (real failed run, sandbox run8 p11_F). A no-op is
                                # already ignored below (accepted == new_code).
                                if (corrected_code
                                        and wrong_symbol_reason(
                                            change_shells[idx]["symbol"].name,
                                            corrected_code, _sym_code) is None
                                        and _fragment_reason(_sym_code, corrected_code) is None):
                                    accepted = corrected_code
                            else:
                                # anchor missing / ambiguous — never guess a position.
                                # _file_level_fixed stays False so Path 3 (and its
                                # wrong_symbol_reason guard) runs normally below.
                                _dlog("correction_file_level_insert_rejected",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      reason=_fli_reason,
                                      anchor_preview=corrected_file_anchor[:150],
                                      note="file-level insertion not applied — _extra_ops untouched, "
                                           "Path 3 + wrong_symbol_reason guard fire normally")

                        # ── Path 3: Full new_code replacement (fragment-checked) ──
                        # SKIP if windowed correction was used — the corrected_code
                        # is a WINDOW, not a full symbol. Trying full-replacement
                        # would always fail the fragment check and produce
                        # misleading logs.
                        # SKIP if Path 2c already handled this via a file-level
                        # insertion and deliberately left the symbol unchanged —
                        # running wrong_symbol_reason here would falsely reject a
                        # correction that was told to keep the symbol as-is.
                        if (accepted is None and corrected_code and not corrected_old
                                and not _windowed_path_attempted and not _file_level_fixed):
                            _frag_reason = _fragment_reason(_sym_code, corrected_code)

                            _dlog("correction_full_replacement_attempt",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  new_code_len=len(corrected_code),
                                  sym_code_len=len(_sym_code),
                                  is_fragment=_frag_reason is not None,
                                  fragment_reason=_frag_reason)

                            # ── Wrong-symbol guard (session 6930f196) ──────
                            # See wrong_symbol_reason(): rejects a full
                            # replacement that never mentions the target
                            # symbol — the sibling-fix corruption that the
                            # fragment guard (<40-line skip) let through.
                            _sym_name_guard = change_shells[idx]["symbol"].name
                            _wrong_sym = (wrong_symbol_reason(_sym_name_guard, corrected_code, _sym_code)
                                          if _frag_reason is None else None)
                            if _wrong_sym:
                                _frag_reason = _wrong_sym
                                _dlog("correction_wrong_symbol_rejected",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=_sym_name_guard,
                                      corrected_len=len(corrected_code),
                                      corrected_preview=corrected_code[:200],
                                      checked_signature_fallback=True)

                            if _frag_reason is None:
                                accepted = corrected_code
                            else:
                                _dlog("qa_retry_correction_fragment_rejected", session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=idx,
                                      symbol=change_shells[idx]["symbol"].name,
                                      fragment_reason=_frag_reason,
                                      sym_len=len(_sym_code), corrected_len=len(corrected_code))

                        if accepted is None and not _file_level_fixed:
                            _dlog("qa_retry_correction_not_accepted", session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  reason="no_valid_correction_produced",
                                  windowed_attempted=_windowed_path_attempted,
                                  had_winfo=_winfo is not None,
                                  had_corrected_code=bool(corrected_code),
                                  had_corrected_old=bool(corrected_old),
                                  had_fixes_array=isinstance(corrected_fixes, list),
                                  corrected_code_len=len(corrected_code) if corrected_code else 0,
                                  sym_code_len=len(_sym_code))
                        elif _file_level_fixed and (
                                accepted is None or accepted == change_shells[idx]["new_code"]):
                            # Bug fix (session f10e5b33): symbol-level `accepted` stayed
                            # None because Path 2b's fix lands via _extra_ops, not
                            # `accepted` — but the file DID change. Without this branch
                            # the log above would fire and falsely claim nothing happened.
                            _dlog("qa_retry_correction_accepted_via_file_level_only",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  note="symbol-level accepted is None but a file-level "
                                       "companion edit (_extra_ops) was queued and will ship",
                                  extra_ops_count=len(change_shells[idx].get("_extra_ops") or []))
                        elif accepted == change_shells[idx]["new_code"]:
                            _dlog("qa_retry_correction_not_accepted", session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=idx,
                                  symbol=change_shells[idx]["symbol"].name,
                                  reason="corrected_code_identical_to_original")

                        # ── Record this attempt in correction history (Bug 2 fix) ──
                        # Every attempt — accepted or not — goes into history so
                        # round N+1 sees what was already tried + why it failed.
                        _qa_d_for_hist = qa_results[idx] if idx < len(qa_results) else {}
                        _hist_entry = {
                            "round": _qa_retry_round,
                            "qa_score": _qa_d_for_hist.get("qa_score", "?"),
                            "qa_summary": "; ".join(
                                _qa_d_for_hist.get("issues", [])[:3]
                            ) if _qa_d_for_hist.get("issues") else _qa_d_for_hist.get("verdict", "no details"),
                            "code_preview": (corrected_code or "")[:200],
                            "accepted": (
                                (accepted is not None and accepted != change_shells[idx]["new_code"])
                                or _file_level_fixed
                            ),
                        }
                        _correction_history.setdefault(idx, []).append(_hist_entry)
                        _dlog("correction_history_recorded",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=idx,
                              symbol=change_shells[idx]["symbol"].name,
                              total_attempts=len(_correction_history[idx]),
                              accepted=_hist_entry["accepted"],
                              file_level_fixed=_file_level_fixed,
                              via_symbol_accepted=(accepted is not None and accepted != change_shells[idx]["new_code"]))
                        if accepted is not None and accepted != change_shells[idx]["new_code"]:
                            change_shells[idx]["new_code"] = accepted
                            # Keep target_element/replacement consistent with the new full
                            # symbol so the applied operation stays non-destructive.
                            _new_tgt, _new_repl = _compute_target_element(_sym_code, accepted)
                            change_shells[idx]["_tgt"]  = _new_tgt
                            change_shells[idx]["_repl"] = _new_repl
                            change_shells[idx]["diff"]  = _make_diff(
                                _sym_code, accepted, change_shells[idx]["symbol"].name
                            )
                            # The file-level path may already have queued this
                            # change; a second entry would pay for a duplicate
                            # re-review of the same code.
                            if idx not in fixed_indices:
                                fixed_indices.append(idx)
                except Exception as _corr_exc:
                    _dlog("qa_retry_correction_parse_error", session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=idx,
                          symbol=change_shells[idx]["symbol"].name,
                          error=str(_corr_exc), error_type=type(_corr_exc).__name__)

            # ── Multi-window sequential corrections ──────────────────────────
            # When scattered changes produced N>1 clusters, each window gets
            # its own API call.  Process bottom-to-top so line numbers stay
            # stable across splices.
            # ── Progress visibility (multi-window is sequential and can take
            #    several minutes across many API calls with nothing else to
            #    show) — announce the batch up front so the user isn't left
            #    guessing whether the run is stuck.
            if len(_multi_window_pending) > 1:
                _dlog("mw_progress_batch_start",
                      session_id=session_id, user_id=user_id,
                      pending_count=len(_multi_window_pending))
                yield sse({"type": "progress",
                           "content": f"🔁 Fixing {len(_multi_window_pending)} flagged section(s) "
                                      f"one at a time — this can take a few minutes…"})
            for _mw_pos, _mw_idx in enumerate(_multi_window_pending):
                # ── Pipeline deadline gate (multi-window) ──────────────────
                if _pipeline_over_budget():
                    _dlog("pipeline_deadline_skip",
                          session_id=session_id, user_id=user_id,
                          phase="multi_window_pending_loop",
                          retry_round=_qa_retry_round, mw_idx=_mw_idx,
                          remaining_mw=[mi for mi in _multi_window_pending if mi >= _mw_idx],
                          elapsed_s=round(time.time() - _pipeline_t0, 1),
                          deadline_s=PIPELINE_DEADLINE_S)
                    yield sse({"type": "progress",
                               "content": "⏱️ Approaching time limit — skipping remaining multi-window corrections"})
                    break
                _mw_windows = _correction_window_info.get(_mw_idx)
                if not isinstance(_mw_windows, list) or not _mw_windows:
                    _dlog("correction_multi_window_skip_invalid",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_mw_idx,
                          reason="window info missing or not a list")
                    continue

                _mw_cs = change_shells[_mw_idx]
                _mw_qa = qa_results[_mw_idx]
                _mw_sym = _mw_cs["symbol"]
                _mw_meta = _multi_window_meta.get(_mw_idx, {})
                _mw_issues = _mw_meta.get("issues_block", "  • See QA summary.")
                _mw_diff = _mw_meta.get("diff_block", "")
                _mw_running_code = _mw_cs["new_code"]
                _mw_all_ok = True
                _mw_any_spliced = False   # Bug 3 fix: track partial success
                _mw_hard_fail = False
                _mw_correction_model = _qa_heal_correction_model(aclient, arch_model)  # correction upgraded to Sonnet 5 (with a Claude key; see _qa_heal_correction_model)
                # ── Memory-parity fix (proven live: session 36118be1) ──────
                # Multi-window history previously recorded ONLY qa_score +
                # qa_summary — no code_preview, no specific guard-rejection
                # reason — even though the single-window path (line ~23062)
                # records both. Proof this mattered: window_idx=1 of
                # MiniDataInsightsPanel was rejected by the duplication guard
                # with the IDENTICAL reason string ("repeated 4-line block,
                # first at window line 32, repeated at window line 51") in
                # retry_round 0 AND retry_round 1 — the model re-produced the
                # exact same duplicate because it was never told the specific
                # reason its last attempt was rejected, only a generic QA
                # score. These two vars capture the last rejection's reason
                # and a preview of the actual code that was rejected, per
                # window, so _mw_hist_entry below can carry the same memory
                # quality the single-window path already has.
                _mw_last_reject_reason: dict[int, str] = {}
                _mw_last_reject_preview: dict[int, str] = {}

                # ── Fix 2+3: Filter windows to only relevant ones ─────────
                # Fix 2: Skip windows with changed_line_count == 0 (no diff
                #   changes) — the edit didn't touch that region, so errors
                #   there are pre-existing, not introduced by the surgeon.
                # Fix 3: Use QA error line numbers to target correction at
                #   specific windows — only correct windows that overlap with
                #   at least one error line from QA feedback.
                # Combined: a window is relevant if it has diff changes OR
                #   contains at least one QA-reported error line.
                # Exception: QA-reference windows (_source=="qa_reference")
                #   are always relevant — QA explicitly flagged that location.
                #
                # Extract error line numbers from QA feedback.
                _mw_error_lines = _mw_meta["targets"]

                # Filter windows
                _mw_relevant_windows = []
                _mw_skipped_windows = []
                for _mw_fw in _mw_windows:
                    _fw_has_changes = _mw_fw.get("changed_line_count", 0) > 0
                    _fw_is_qa_ref = _mw_fw.get("_source") == "qa_reference"
                    _fw_has_error_line = bool(_mw_error_lines) and any(
                        _mw_fw["window_start"] <= el <= _mw_fw["window_end"]
                        for el in _mw_error_lines
                    )
                    # Reference windows now derive only from explicit evidence.
                    _mw_fw["_has_error_line"] = _fw_has_error_line or _fw_is_qa_ref
                    if _fw_has_changes or _fw_is_qa_ref or _fw_has_error_line:
                        _mw_relevant_windows.append(_mw_fw)
                    else:
                        _mw_skipped_windows.append(_mw_fw)

                if _mw_skipped_windows:
                    _dlog("correction_multi_window_filtered",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_mw_idx,
                          symbol=_mw_sym.name,
                          original_window_count=len(_mw_windows),
                          relevant_window_count=len(_mw_relevant_windows),
                          skipped_window_count=len(_mw_skipped_windows),
                          error_lines_found=len(_mw_error_lines),
                          error_lines_sample=sorted(_mw_error_lines)[:20],
                          skipped_summary=[{
                              "ci": w["cluster_index"],
                              "ws": w["window_start"] + 1,
                              "we": w["window_end"] + 1,
                              "changed": w.get("changed_line_count", 0),
                              "source": w.get("_source", "diff"),
                          } for w in _mw_skipped_windows])
                    _mw_windows = _mw_relevant_windows

                # If ALL windows were filtered out, skip this idx entirely
                if not _mw_windows:
                    _dlog("correction_multi_window_all_filtered",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_mw_idx,
                          symbol=_mw_sym.name,
                          note="all windows filtered — no changes or error lines to correct")
                    continue

                _dlog("correction_multi_window_start",
                      session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, idx=_mw_idx,
                      symbol=_mw_sym.name,
                      window_count=len(_mw_windows),
                      windows_summary=[{
                          "ci": w["cluster_index"],
                          "ws": w["window_start"] + 1,
                          "we": w["window_end"] + 1,
                          "lines": w["window_line_count"],
                          "changed": w.get("changed_line_count", 0),
                      } for w in _mw_windows],
                      error_lines_extracted=len(_mw_error_lines))

                _dlog("mw_progress_symbol_start",
                      session_id=session_id, user_id=user_id,
                      symbol=_mw_sym.name,
                      symbol_pos=_mw_pos + 1,
                      symbol_total=len(_multi_window_pending),
                      window_count=len(_mw_windows))
                yield sse({"type": "progress",
                           "content": f"🔁 Correcting {_mw_sym.name} "
                                      f"({_mw_pos + 1}/{len(_multi_window_pending)} sections, "
                                      f"{len(_mw_windows)} window(s))…"})

                # Process windows BOTTOM-TO-TOP — splicing later windows first
                # keeps earlier window line numbers valid.
                if _mw_budget is None:
                    _mw_budget = HealBudget()
                _mw_started = time.monotonic()
                _mw_retry_reason = ""
                _mw_queue = list(range(len(_mw_windows)))
                while _mw_queue:
                    _mw_wi = _mw_queue.pop()
                    _mw_ordinal = len(_mw_windows) - _mw_wi
                    def _mw_progress(detail, heartbeat=False):
                        return sse(window_progress(
                            _mw_cs, _mw_correction_model, _qa_retry_round + 1,
                            _qa_auto_fix_rounds if _qa_diff_first else MAX_QA_RETRIES,
                            _mw_wi, _mw_windows, detail, _mw_started, heartbeat,
                        ))

                    _mw_winfo = _mw_windows[_mw_wi]
                    _mw_ws1 = _mw_winfo["window_start"] + 1   # 1-indexed for display
                    _mw_we1 = _mw_winfo["window_end"] + 1
                    _mw_wl = _mw_winfo["window_line_count"]
                    _mw_sym_lc = len(_mw_sym.code.splitlines())

                    # Build per-window prompt (same format as single-window)
                    _mw_format = (
                        f"This symbol is {_mw_sym_lc} lines. You are seeing ONLY "
                        f"window {_mw_wi + 1} of {len(_mw_windows)} "
                        f"(lines {_mw_ws1}–{_mw_we1}, {_mw_wl} lines) plus context.\n\n"
                        f"Return a <surgical_edit> block with the CORRECTED version of this "
                        f"window. The server will splice it back automatically.\n\n"
                        f"Format:\n"
                        f"<surgical_edit>\n"
                        f'{{"filename": "{_mw_cs["filename"]}", "symbol": "{_mw_sym.name}", '
                        f'"new_code": "<corrected lines {_mw_ws1}–{_mw_we1}>"}}\n'
                        f"</surgical_edit>\n\n"
                        f"RULES:\n"
                        f"- Return ALL {_mw_wl} lines of the window (context + corrected changes)\n"
                        f"- Do NOT return the entire {_mw_sym_lc}-line symbol\n"
                        f"- Do NOT include line-number prefixes (the \"1234 | \" part) in new_code\n"
                        f"- Fix issues in THIS window while preserving the original request\n"
                        f"- Adding or removing lines within the window is fine"
                    )
                    _mw_orig_block = (
                        f"ORIGINAL CODE (window {_mw_wi + 1} — lines {_mw_ws1}–{_mw_we1} before your edit):\n"
                        f"```\n{_mw_winfo['numbered_original']}\n```"
                    )
                    _mw_broken_block = (
                        f"YOUR BROKEN EDIT (window {_mw_wi + 1} — lines {_mw_ws1}–{_mw_we1} — fix this):\n"
                        f"```\n{_mw_winfo['numbered_broken']}\n```"
                    )
                    # ── Suffix context for multi-window (same as single-window) ──
                    _mw_sfx_all = _mw_running_code.splitlines()
                    _mw_sfx_start = _mw_winfo["window_end"] + 1
                    _mw_sfx_count = min(5, len(_mw_sfx_all) - _mw_sfx_start)
                    if _mw_sfx_count > 0:
                        _mw_sfx_preview = "\n".join(
                            f"{_mw_sfx_start + i + 1:4d} | {_mw_sfx_all[_mw_sfx_start + i]}"
                            for i in range(_mw_sfx_count)
                        )
                        _mw_broken_block += (
                            f"\n\nLINES AFTER YOUR WINDOW (read-only — do NOT include these in your output):\n"
                            f"```\n{_mw_sfx_preview}\n```"
                        )
                    # ── Cross-edit context for multi-window (Bug 1 fix) ──
                    _mw_cross_edit = _build_cross_edit_context(change_shells, _mw_idx)
                    if _mw_cross_edit:
                        _dlog("correction_mw_cross_edit_injected",
                              session_id=session_id, user_id=user_id,
                              symbol=_mw_sym.name,
                              retry_round=_qa_retry_round,
                              window_idx=_mw_wi,
                              cross_edit_chars=len(_mw_cross_edit))

                    # ── Correction history for multi-window (Bug 2 fix) ──
                    _mw_history_block = ""
                    _mw_prev = _correction_history.get(_mw_idx, [])
                    if _mw_prev:
                        _mw_hist_parts = []
                        for _mwh in _mw_prev:
                            _mw_hist_parts.append(
                                f"  Round {_mwh['round']}: "
                                f"QA rejected (score {_mwh.get('qa_score', '?')}/10) — "
                                f"{_mwh.get('qa_summary', 'no summary')}"
                            )
                            # Memory-parity fix: mirror the single-window
                            # path's code_preview so the model can see what
                            # it actually wrote last round (previously always
                            # blank for multi-window — proven live to cause
                            # the same guard rejection to repeat verbatim
                            # across rounds, session 36118be1).
                            if _mwh.get("code_preview"):
                                _mw_hist_parts.append(
                                    f"    Code tried: {_mwh['code_preview']}"
                                )
                        _mw_history_block = (
                            "\n\nPREVIOUS CORRECTION ATTEMPTS (do NOT repeat these — "
                            "they were already tried and rejected):\n"
                            + "\n".join(_mw_hist_parts) + "\n"
                        )
                        _dlog("correction_mw_history_injected",
                              session_id=session_id, user_id=user_id,
                              symbol=_mw_sym.name,
                              retry_round=_qa_retry_round,
                              window_idx=_mw_wi,
                              prior_attempts=len(_mw_prev),
                              history_chars=len(_mw_history_block))

                    _mw_prompt = (
                        f"QA reviewed your <surgical_edit> for `{_mw_sym.name}` in "
                        f"`{_mw_cs['filename']}` and found it BLOCKED (score "
                        f"{_mw_qa.get('qa_score', '?')}/10). You must fix all issues.\n\n"
                        f"Issues to fix:\n{_mw_issues}"
                        f"{_mw_diff}\n\n"
                        f"{_mw_orig_block}\n\n"
                        f"{_mw_broken_block}"
                        f"{_mw_cross_edit}"
                        f"{_mw_history_block}\n\n"
                        f"Requirements:\n"
                        f"1. Fix only issues in this window. Other regions are read-only.\n"
                        f"2. Still implement the original request: {_mw_cs['description']}\n"
                        f"3. Preserve everything you are not explicitly changing\n"
                        f"4. Use the exact symbol name: `{_mw_sym.name}`\n\n"
                        f"{_mw_format}\n\n"
                        f"For JSX/TSX/HTML: verify balanced tags before returning."
                    )

                    if _mw_retry_reason:
                        _mw_prompt += (f"\nRejected previous response: {_mw_retry_reason}. "
                                       f"Return exactly one complete block covering all {_mw_wl} lines.")
                    _dlog("correction_multi_window_call",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_mw_idx,
                          symbol=_mw_sym.name,
                          window_idx=_mw_wi,
                          total_windows=len(_mw_windows),
                          window_start=_mw_ws1, window_end=_mw_we1,
                          window_lines=_mw_wl,
                          prompt_chars=len(_mw_prompt),
                          prompt_est_tokens=len(_mw_prompt) // 4)

                    # Fire immediately (not gated behind the 20s keepalive
                    # below) — most window calls finish in 5-25s, so without
                    # this the user would see nothing at all for them.
                    _dlog("mw_progress_window_start",
                          session_id=session_id, user_id=user_id,
                          symbol=_mw_sym.name,
                          window_index=_mw_ordinal,
                          window_total=len(_mw_windows),
                          window_start_line=_mw_ws1,
                          window_end_line=_mw_we1,
                          model=_mw_correction_model)
                    _mw_detail = ("Retrying this region, the last reply was not one complete edit: "
                                  + _mw_retry_reason
                                  if _mw_retry_reason else "Repairing region · not written")
                    yield _mw_progress(_mw_detail)
                    yield sse({"type": "progress",
                               "content": f"🔁 {_mw_sym.name}: window {_mw_ordinal}/"
                                          f"{len(_mw_windows)} (lines {_mw_ws1}–{_mw_we1}) "
                                          f"→ {_mw_correction_model}…"})

                    try:
                        # Thinking-config: explicit config for adaptive models
                        _mw_think_kw = _get_thinking_kwargs(_mw_correction_model, 4000)
                        _mw_effort_kw = _get_effort_kwargs(_mw_correction_model)
                        # ── One ReAct round for multi-window (session 6930f196) ──
                        # All 9 multi-window "no_edit" responses in that session
                        # were the model responsibly asking for context via
                        # <search_request> ("I need to see how recordDiffStats is
                        # implemented before I can build a correct fix"). The
                        # single-window path executes those; this path silently
                        # dropped them, starving the healer. Honor exactly one
                        # search/file-request round per window, then require the
                        # edit.
                        _mw_msgs = [{"role": "user", "content": _mw_prompt}]
                        _mw_text = ""
                        for _mw_react in range(2):
                            if _mw_react:
                                _mw_detail = "Checking requested context · not written"
                                yield _mw_progress(_mw_detail)
                            if _mw_budget.calls <= len(_mw_queue):
                                raise TimeoutError("Insufficient calls to finish all remaining regions")
                            _mw_budget.charge(PIPELINE_DEADLINE_S - _pipeline_elapsed())
                            _mw_task = asyncio.create_task(_qa_heal_correction_call(
                                aclient, arch_model=arch_model, user_id=user_id,
                                session_id=session_id, model=_mw_correction_model,
                                max_tokens=_max_output_tokens(_mw_correction_model), system=system_prompt,
                                messages=_mw_msgs,
                                **_mw_think_kw,
                                **_mw_effort_kw,
                            ))
                            async with own_tasks([_mw_task]):
                                while not _mw_task.done():
                                    _left = _mw_budget.remaining(PIPELINE_DEADLINE_S - _pipeline_elapsed())
                                    await asyncio.wait({_mw_task}, timeout=min(8.0, _left))
                                    _mw_budget.remaining(PIPELINE_DEADLINE_S - _pipeline_elapsed())
                                    if not _mw_task.done():
                                        yield _mw_progress(_mw_detail, heartbeat=True)
                            _mw_resp = _mw_task.result()
                            _mw_text = "".join(
                                b.text for b in _mw_resp.content if hasattr(b, "text")
                            )

                            _dlog("correction_multi_window_response",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  react_round=_mw_react,
                                  response_chars=len(_mw_text),
                                  has_edit=EDIT_OPEN in _mw_text)

                            if EDIT_OPEN in _mw_text or _mw_react > 0:
                                break  # got an edit, or already used the one ReAct round

                            _mw_sr = re.search(
                                r'<search_request>\s*(.*?)\s*</search_request>',
                                _mw_text, re.DOTALL)
                            _mw_fr = re.search(
                                r'<file_request>\s*(.*?)\s*</file_request>',
                                _mw_text, re.DOTALL)
                            _mw_react_parts = []
                            if _mw_sr:
                                _mw_sr_data = _parse_search_content(_mw_sr.group(1))
                                _mw_sr_terms = (_mw_sr_data.get("terms", [])
                                                if isinstance(_mw_sr_data, dict) else [])
                                if _mw_sr_terms:
                                    _mw_sr_result = _resolve_search_multifile(
                                        _mw_sr_terms, symbol_maps_by_name,
                                        file_content_lookup_stream)
                                    _mw_react_parts.append(
                                        f"Search results for {_mw_sr_terms}:\n{_mw_sr_result}")
                                    # Gap B fix, multi-window path (same class of
                                    # bug fixed for the single-window ReAct
                                    # search at qa_retry_correction_search_scope_mismatch
                                    # above): the correction model can request
                                    # search terms belonging to a NEIGHBORING
                                    # function instead of the blocked symbol
                                    # (`_mw_sym`) itself, wasting the whole
                                    # window's correction round on a wrong-symbol
                                    # answer. Steer it back before that happens.
                                    _mw_sr_sym_code = _mw_sym.code or ""
                                    _mw_sr_terms_in_symbol = [
                                        t for t in _mw_sr_terms
                                        if isinstance(t, str) and t
                                        and re.search(r'\b' + re.escape(t) + r'\b', _mw_sr_sym_code)
                                    ]
                                    _mw_sr_scope_mismatch = len(_mw_sr_terms_in_symbol) == 0
                                    _dlog("correction_mw_search_scope_check",
                                          session_id=session_id, user_id=user_id,
                                          retry_round=_qa_retry_round, idx=_mw_idx,
                                          symbol=_mw_sym.name, window_idx=_mw_wi,
                                          terms=_mw_sr_terms,
                                          terms_found_in_target_symbol=_mw_sr_terms_in_symbol,
                                          scope_mismatch=_mw_sr_scope_mismatch)
                                    if _mw_sr_scope_mismatch:
                                        _mw_react_parts.append(
                                            f"\u26a0\ufe0f NONE of the search terms {_mw_sr_terms} appear "
                                            f"anywhere in the symbol you are supposed to be fixing "
                                            f"(`{_mw_sym.name}`). Those identifiers belong to a "
                                            f"DIFFERENT function. Re-check the symbol you were asked "
                                            f"to fix — its own code was already shown to you above — "
                                            f"and base your correction on THAT code, not on the search "
                                            f"results above."
                                        )
                                        _dlog("correction_mw_search_scope_mismatch",
                                              session_id=session_id, user_id=user_id,
                                              retry_round=_qa_retry_round, idx=_mw_idx,
                                              symbol=_mw_sym.name, window_idx=_mw_wi,
                                              terms=_mw_sr_terms)
                            if _mw_fr:
                                for _mw_fr_fn in _parse_filereq_content(_mw_fr.group(1))[:3]:
                                    _mw_fr_fn, _mw_fr_content, _mw_fr_cands = resolve_chat_file(
                                        _mw_fr_fn, file_content_lookup_stream)
                                    if _mw_fr_content:
                                        _mw_react_parts.append(
                                            f"FILE: {_mw_fr_fn}\n```\n{_mw_fr_content}\n```")
                                    else:
                                        _mw_react_parts.append(
                                            file_not_found_message(_mw_fr_fn, _mw_fr_cands, False))
                            if not _mw_react_parts:
                                break  # no edit and no context request — genuine decline

                            _dlog("correction_mw_search_executed",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  had_search=_mw_sr is not None,
                                  had_filereq=_mw_fr is not None,
                                  context_chars=sum(len(p) for p in _mw_react_parts))
                            _mw_msgs = _mw_msgs + [
                                {"role": "assistant", "content": _mw_text},
                                {"role": "user", "content": (
                                    fit("\n\n".join(_mw_react_parts), label="the requested context",
                                        budget=budget_chars(model_for("plan_step"), 0.3))
                                    + "\n\nYou now have the context you asked for. "
                                    "Write your corrected <surgical_edit> block for THIS "
                                    "window exactly as instructed above — return ALL lines "
                                    "of the window, no line-number prefixes."
                                )},
                            ]

                        # Parse edit block
                        _mw_ei = _mw_text.find(EDIT_OPEN)
                        _mw_ec = _mw_text.find(EDIT_CLOSE, _mw_ei) if _mw_ei != -1 else -1

                        if (_mw_ei == -1 or _mw_ec == -1 or _mw_text.count(EDIT_OPEN) != 1
                                or _mw_text.count(EDIT_CLOSE) != 1):
                            raise WindowRejected("expected exactly one complete surgical_edit")

                        _mw_raw = _mw_text[_mw_ei + len(EDIT_OPEN):_mw_ec]
                        _mw_edit = None
                        _mw_parse_method = None
                        for _mw_pl, _mw_pf in [
                            ("json.loads", lambda t: json.loads(t)),
                            ("repair_json", lambda t: json.loads(_repair_json(t))),
                            ("extract_json", lambda t: (lambda r: json.loads(r) if isinstance(r, str) else r)(_extract_json_from_text(t))),
                            ("regex_extract", lambda t: _regex_extract_edit_block(t)),
                        ]:
                            try:
                                _mw_edit = _mw_pf(_mw_raw.strip())
                                if isinstance(_mw_edit, dict) and _mw_edit.get("new_code"):
                                    _mw_parse_method = _mw_pl
                                    break
                                _mw_edit = None
                            except Exception:
                                _mw_edit = None

                        if not _mw_edit or not _mw_edit.get("new_code"):
                            _dlog("correction_multi_window_parse_failed",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  raw_preview=_mw_raw[:300])
                            raise WindowRejected("invalid edit JSON or missing new_code")
                        if (not isinstance(_mw_edit["new_code"], str)
                                or not _mw_edit["new_code"].strip()
                                or _mw_edit.get("symbol", _mw_sym.name) != _mw_sym.name
                                or _mw_edit.get("filename", _mw_cs["filename"]) != _mw_cs["filename"]):
                            raise WindowRejected("empty code or wrong target")

                        _dlog("correction_multi_window_parsed",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name, window_idx=_mw_wi,
                              parse_method=_mw_parse_method,
                              new_code_len=len(_mw_edit["new_code"]))

                        # ── Line prefix stripping (same majority check) ──
                        _mw_new = _mw_edit["new_code"]
                        _mw_raw_lines = _mw_new.splitlines()
                        _mw_prefix_pat = re.compile(r'^\s*\d+\s*\|\s?')
                        _mw_nonempty = [l for l in _mw_raw_lines if l.strip()]
                        _mw_hits = sum(1 for l in _mw_nonempty if _mw_prefix_pat.match(l))
                        _mw_ratio = _mw_hits / max(len(_mw_nonempty), 1)
                        _mw_strip = _mw_ratio >= 0.7 and _mw_hits >= 3

                        _dlog("correction_multi_window_prefix_check",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name, window_idx=_mw_wi,
                              total_lines=len(_mw_raw_lines),
                              nonempty=len(_mw_nonempty),
                              prefix_hits=_mw_hits,
                              prefix_ratio=f"{_mw_ratio:.2f}",
                              will_strip=_mw_strip)

                        if _mw_strip:
                            _mw_corrected = [
                                l[_mw_prefix_pat.match(l).end():] if _mw_prefix_pat.match(l) else l
                                for l in _mw_raw_lines
                            ]
                        else:
                            _mw_corrected = list(_mw_raw_lines)

                        # ── Boundary dedup (same logic as single-window) ──
                        # NOTE: _mw_ws0/_mw_we0 MUST be assigned before this
                        # block — they were previously assigned only at the
                        # splice step below, causing UnboundLocalError on the
                        # first processed window (see correction_multi_window_error).
                        _mw_ws0 = _mw_winfo["window_start"]
                        _mw_we0 = _mw_winfo["window_end"]
                        _mw_broken_lines_pre = _mw_running_code.splitlines()
                        _mw_suffix_after = _mw_broken_lines_pre[_mw_we0 + 1:]
                        if _mw_suffix_after and _mw_corrected:
                            _mw_max_ov = min(len(_mw_corrected), len(_mw_suffix_after), 10)
                            _mw_overlap = 0
                            for _mw_ov_k in range(1, _mw_max_ov + 1):
                                if _mw_corrected[-_mw_ov_k:] == _mw_suffix_after[:_mw_ov_k]:
                                    _mw_overlap = _mw_ov_k
                            if _mw_overlap > 0:
                                _dlog("correction_multi_window_boundary_dedup",
                                      session_id=session_id, user_id=user_id,
                                      retry_round=_qa_retry_round, idx=_mw_idx,
                                      symbol=_mw_sym.name, window_idx=_mw_wi,
                                      overlap_lines=_mw_overlap,
                                      stripped=[l.rstrip() for l in _mw_corrected[-_mw_overlap:]],
                                      suffix_head=[l.rstrip() for l in _mw_suffix_after[:_mw_overlap]])
                                _mw_corrected = _mw_corrected[:-_mw_overlap]

                        # ── Zero-diff window edit guard (Bug #3 fix) ──
                        # Proven (trace surgical_debug_c0df52ac (1).jsonl,
                        # windows idx=3/idx=4): a window with
                        # changed_line_count==0 and no QA-reported error line
                        # inside it is context-only — the model was shown it
                        # only so it has surrounding context, not because
                        # anything there needs to change. Twice the
                        # correction model silently emitted an edit anyway
                        # (each deleting 1 line), and nothing rejected it —
                        # one deletion introduced a brand-new missing
                        # </Box> that required a second correction round to
                        # catch. Reject (do not splice) any window where the
                        # window had no legitimate edit reason AND the
                        # returned content actually differs from the
                        # original — same partial-success pattern as the
                        # no_edit case above (this window's correction is
                        # dropped, other windows still proceed).
                        _mw_orig_window_lines = _mw_broken_lines_pre[_mw_ws0:_mw_we0 + 1]
                        if (_mw_winfo.get("changed_line_count", 0) == 0
                                and not _mw_winfo.get("_has_error_line", False)
                                and _mw_corrected != _mw_orig_window_lines):
                            _dlog("correction_zero_diff_window_edit_rejected",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  window_start=_mw_ws1, window_end=_mw_we1,
                                  original_line_count=len(_mw_orig_window_lines),
                                  corrected_line_count=len(_mw_corrected),
                                  note=("window had changed_line_count=0 and no QA "
                                        "error line inside it, but model returned "
                                        "different content — rejected, not spliced"))
                            _mw_all_ok = False
                            _mw_hard_fail = True
                            break

                        # ── Splice into running code ──
                        # (_mw_ws0/_mw_we0 assigned above, before boundary dedup)
                        _mw_broken_lines = _mw_running_code.splitlines()

                        if _mw_we0 >= len(_mw_broken_lines) or _mw_ws0 < 0 or _mw_ws0 > _mw_we0:
                            _dlog("correction_multi_window_bounds_invalid",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  ws0=_mw_ws0, we0=_mw_we0,
                                  broken_lines=len(_mw_broken_lines))
                            _mw_all_ok = False
                            _mw_hard_fail = True  # Bug 3: bounds error = hard fail
                            break

                        _mw_expected = _mw_we0 - _mw_ws0 + 1
                        _mw_delta = len(_mw_corrected) - _mw_expected

                        # ── Content-loss size guard (GPT multi-window only) ──
                        # GPT sometimes returns a drastically truncated window
                        # (e.g. 4 lines instead of an expected 41) that used to
                        # be spliced in unconditionally, silently gutting JSX
                        # and cascading into unrecoverable syntax errors on
                        # later rounds. Reject windows that lost too much of
                        # their expected content instead of shipping truncated
                        # content (only applied to non-trivial windows — small
                        # windows legitimately shrink via normal edits).
                        if _mw_window_content_loss(_mw_expected, len(_mw_corrected)):
                            _dlog("correction_multi_window_content_loss_rejected",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  corrected_lines=len(_mw_corrected),
                                  expected_lines=_mw_expected,
                                  line_delta=_mw_delta,
                                  note="window rejected — not spliced, will retry next round instead of shipping truncated content")
                            _mw_last_reject_reason[_mw_idx] = (
                                f"window {_mw_wi + 1}/{len(_mw_windows)} rejected — "
                                f"content-loss guard: expected ~{_mw_expected} lines, "
                                f"got {len(_mw_corrected)} (truncated content)"
                            )
                            _mw_last_reject_preview[_mw_idx] = "\n".join(_mw_corrected)[:300]
                            raise WindowRejected(_mw_last_reject_reason[_mw_idx])

                        # ── Content-duplication guard (proven live: session ──
                        # 29fba21b, Dashboard.jsx, window_idx=3, window
                        # 2222-2281 expected 60 lines, model returned 83
                        # (+23, +38%), spliced unconditionally — no guard
                        # existed for "too long". Next QA round: "severely
                        # corrupted ... duplicated and scrambled content
                        # blocks". Detects the actual repeated-block
                        # signature directly rather than guessing from a
                        # ratio alone.
                        # ── Boilerplate-aware duplication guard ──
                        # Pass the ORIGINAL pre-edit source (_mw_broken_lines_pre)
                        # so blocks that already recur 2+ times there (e.g. the
                        # identical <TextField> opener of every sibling MUI field)
                        # are exempted as legitimate codebase boilerplate rather
                        # than flagged as model corruption. Proven live: session
                        # 497169c1, DataStarvationModal.jsx window_idx=2 — the
                        # correct min/max field split was vetoed 4/4 times across
                        # 2 sessions purely because of this recurring opener.
                        _mw_dup_exempt = []
                        _mw_dup_reason = _mw_window_content_duplication(
                            _mw_corrected,
                            reference_lines=_mw_broken_lines_pre,
                            exemptions_out=_mw_dup_exempt)
                        if _mw_dup_exempt:
                            _dlog("correction_multi_window_duplication_boilerplate_exempted",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  exempted_count=len(_mw_dup_exempt),
                                  exemptions=_mw_dup_exempt[:5],
                                  note="repeated block(s) already recur 2+ times in the original source — treated as legitimate codebase boilerplate, not model-introduced duplication")
                        if _mw_dup_reason:
                            _dlog("correction_multi_window_duplication_rejected",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  corrected_lines=len(_mw_corrected),
                                  expected_lines=_mw_expected,
                                  line_delta=_mw_delta,
                                  reason=_mw_dup_reason,
                                  note="window rejected — not spliced, will retry next round instead of shipping duplicated content")
                            _mw_last_reject_reason[_mw_idx] = (
                                f"window {_mw_wi + 1}/{len(_mw_windows)} rejected — "
                                f"duplication guard: {_mw_dup_reason}"
                            )
                            _mw_last_reject_preview[_mw_idx] = "\n".join(_mw_corrected)[:300]
                            raise WindowRejected(_mw_last_reject_reason[_mw_idx])

                        # ── Content-gain size guard (symmetric backstop) ──
                        # Coarse ratio backstop alongside the duplication
                        # check above, for degenerate over-length windows
                        # that aren't a literal repeated block (e.g.
                        # hallucinated extra content).
                        if _mw_window_content_gain(_mw_expected, len(_mw_corrected)):
                            _dlog("correction_multi_window_content_gain_rejected",
                                  session_id=session_id, user_id=user_id,
                                  retry_round=_qa_retry_round, idx=_mw_idx,
                                  symbol=_mw_sym.name, window_idx=_mw_wi,
                                  corrected_lines=len(_mw_corrected),
                                  expected_lines=_mw_expected,
                                  line_delta=_mw_delta,
                                  note="window rejected — not spliced, will retry next round instead of shipping over-length content")
                            _mw_last_reject_reason[_mw_idx] = (
                                f"window {_mw_wi + 1}/{len(_mw_windows)} rejected — "
                                f"content-gain guard: expected ~{_mw_expected} lines, "
                                f"got {len(_mw_corrected)} (over-length / hallucinated content)"
                            )
                            _mw_last_reject_preview[_mw_idx] = "\n".join(_mw_corrected)[:300]
                            raise WindowRejected(_mw_last_reject_reason[_mw_idx])

                        _mw_broken_lines[_mw_ws0:_mw_we0 + 1] = _mw_corrected
                        _mw_running_code = "\n".join(_mw_broken_lines) + (
                            "\n" if _mw_running_code.endswith("\n") else ""
                        )

                        _mw_any_spliced = True  # Bug 3: at least one window succeeded

                        _dlog("correction_multi_window_splice_done",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name, window_idx=_mw_wi,
                              window_start=_mw_ws1, window_end=_mw_we1,
                              corrected_lines=len(_mw_corrected),
                              expected_lines=_mw_expected,
                              line_delta=_mw_delta,
                              had_prefix=_mw_strip,
                              running_total_lines=len(_mw_broken_lines))

                        _mw_retry_reason = ""
                    except WindowRejected as _mw_exc:
                        from services.heal_reply import classify_heal_reply as _classify_heal
                        _dlog("heal_window_rejected", session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx, window_idx=_mw_wi,
                              reason=str(_mw_exc)[:200], will_retry=not _mw_retry_reason,
                              reply_class=_classify_heal(_mw_text or ""), where="heal_window")
                        _mw_last_reject_reason[_mw_idx] = str(_mw_exc)
                        if not _mw_retry_reason:
                            # Keep earlier splices private; retry just this window.
                            _mw_retry_reason = str(_mw_exc)
                            _mw_queue.append(_mw_wi)
                            continue
                        _mw_all_ok = False
                        _mw_hard_fail = True
                        break
                    except Exception as _mw_exc:
                        _mw_last_reject_reason[_mw_idx] = (
                            str(_mw_exc) if isinstance(_mw_exc, TimeoutError) else "Repair call failed"
                        )
                        _dlog("correction_multi_window_error",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name, window_idx=_mw_wi,
                              error=str(_mw_exc), error_type=type(_mw_exc).__name__)
                        _mw_all_ok = False
                        _mw_hard_fail = True  # Bug 3: exception = hard fail
                        break

                # ── Final result for this multi-window idx ──
                # Promote only a complete, changed, guard-checked proposal to re-QA.
                _mw_should_apply = (_mw_all_ok and not _mw_hard_fail and _mw_any_spliced
                                    and _mw_running_code != _mw_cs["new_code"])
                if not _mw_should_apply:
                    _mw_stopped.add(_mw_idx)
                    _mw_reason = _mw_last_reject_reason.get(_mw_idx, "No usable improvement")
                    yield _mw_progress(f"Held: {_mw_reason} · not written")
                if _mw_should_apply:
                    _mw_frag = _fragment_reason(_mw_sym.code, _mw_running_code)
                    # Gap A fix, multi-window path (same class of bug fixed for
                    # the single-window splice at _bracket_balance_reason's
                    # call site above — proven live on the exact same
                    # windowed-splice mechanism, just reached via the
                    # multi-window branch instead. A multi-window symbol
                    # accumulates several window splices into
                    # `_mw_running_code`; without this check a
                    # brace/paren-unbalanced result from any one window
                    # ships straight to tsc unchecked, same as the
                    # single-window gap this mirrors.
                    _mw_brace = (
                        _splice_balance_regression_reason(
                            _mw_sym.code, _mw_running_code,
                            change_shells[_mw_idx].get("filename") or "")
                        if _mw_frag is None else None
                    )
                    if _mw_frag is None and _mw_brace is None:
                        change_shells[_mw_idx]["new_code"] = _mw_running_code
                        _new_tgt, _new_repl = _compute_target_element(
                            _mw_sym.code, _mw_running_code
                        )
                        change_shells[_mw_idx]["_tgt"]  = _new_tgt
                        change_shells[_mw_idx]["_repl"] = _new_repl
                        change_shells[_mw_idx]["diff"]  = _make_diff(
                            _mw_sym.code, _mw_running_code, _mw_sym.name
                        )
                        fixed_indices.append(_mw_idx)
                        _dlog("correction_multi_window_accepted",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name,
                              window_count=len(_mw_windows),
                              all_ok=_mw_all_ok,
                              partial=not _mw_all_ok and _mw_any_spliced,
                              original_lines=len(_mw_sym.code.splitlines()),
                              result_lines=len(_mw_running_code.splitlines()))
                    else:
                        _dlog("correction_multi_window_fragment_rejected",
                              session_id=session_id, user_id=user_id,
                              retry_round=_qa_retry_round, idx=_mw_idx,
                              symbol=_mw_sym.name,
                              fragment_reason=_mw_frag,
                              is_brace_unbalanced=_mw_brace is not None,
                              brace_balance_reason=_mw_brace,
                              running_len=len(_mw_running_code),
                              sym_len=len(_mw_sym.code))
                        # ── Collapse recovery (session 430d9711) ──
                        # A brace/bracket imbalance here means the surgeon made
                        # an edit spanning a window boundary that could not be
                        # completed (e.g. one window left unedited). Record a
                        # hint so next round collapses the scattered windows
                        # into ONE atomic window instead of re-running the same
                        # losing decomposition. Only fires on brace imbalance —
                        # other rejection reasons keep their existing retries.
                        from services.mw_collapse_recovery import (
                            record_brace_collapse_hint as _mw_record_collapse,
                        )
                        _mw_record_collapse(
                            _mw_collapse_hint, _mw_idx,
                            is_brace_unbalanced=_mw_brace is not None,
                            dlog=_dlog,
                            session_id=session_id, user_id=user_id,
                            retry_round=_qa_retry_round, symbol=_mw_sym.name,
                        )
                else:
                    _dlog("correction_multi_window_failed",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_mw_idx,
                          symbol=_mw_sym.name,
                          any_spliced=_mw_any_spliced,
                          hard_fail=_mw_hard_fail,
                          note="no windows spliced or hard failure — no changes applied")

                _mw_ready = _mw_idx in fixed_indices
                if _mw_should_apply:
                    yield _mw_progress("Awaiting re-review · not written" if _mw_ready
                                       else "Held by symbol guard · not written")
                _dlog("mw_progress_symbol_done", session_id=session_id, user_id=user_id,
                      symbol=_mw_sym.name, applied=_mw_ready)
                yield sse({"type": "progress",
                           "content": (f"{_mw_sym.name} awaiting re-review" if _mw_ready
                                       else f"⚠️ {_mw_sym.name} correction held")})

                # ── Record multi-window attempt in correction history (Bug 2 fix) ──
                _mw_qa_for_hist = qa_results[_mw_idx] if _mw_idx < len(qa_results) else {}
                # Memory-parity fix (session 36118be1 evidence above): surface
                # the SPECIFIC guard-rejection reason + a preview of the code
                # that was actually rejected, when one of the size/duplication
                # guards fired this round. Falls back to "" (old behavior)
                # when no guard fired (e.g. plain QA-score rejection with no
                # hard-fail guard involved) — additive only, no path removed.
                _mw_reject_reason_this_round = _mw_last_reject_reason.get(_mw_idx, "")
                _mw_qa_summary_text = (
                    "; ".join(map(str, _mw_qa_for_hist.get("issues", [])[:3]))
                    if _mw_qa_for_hist.get("issues")
                    else _mw_qa_for_hist.get("verdict", "no details")
                )
                if _mw_reject_reason_this_round:
                    _mw_qa_summary_text = (
                        f"{_mw_qa_summary_text} | AUTO-GUARD REJECTED YOUR "
                        f"LAST ATTEMPT: {_mw_reject_reason_this_round}"
                    )
                _mw_hist_entry = {
                    "round": _qa_retry_round,
                    "qa_score": _mw_qa_for_hist.get("qa_score", "?"),
                    "qa_summary": _mw_qa_summary_text,
                    "code_preview": _mw_last_reject_preview.get(_mw_idx, ""),
                    "accepted": _mw_idx in fixed_indices,
                }
                _dlog("correction_mw_memory_parity_applied",
                      session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, idx=_mw_idx,
                      symbol=_mw_sym.name,
                      had_guard_reason=bool(_mw_reject_reason_this_round),
                      guard_reason=_mw_reject_reason_this_round,
                      code_preview_chars=len(_mw_hist_entry["code_preview"]))
                _correction_history.setdefault(_mw_idx, []).append(_mw_hist_entry)
                _dlog("correction_mw_history_recorded",
                      session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, idx=_mw_idx,
                      symbol=_mw_sym.name,
                      total_attempts=len(_correction_history[_mw_idx]),
                      accepted=_mw_hist_entry["accepted"])

            _dlog("qa_retry_fixed_indices", session_id=session_id, user_id=user_id,
                  retry_round=_qa_retry_round,
                  fixed_count=len(fixed_indices),
                  fixed_indices=fixed_indices,
                  fixed_symbols=[change_shells[i]["symbol"].name for i in fixed_indices] if fixed_indices else [])
            if not fixed_indices:
                # ── Evidence (trace 29fba21b (3)): a correction attempt can
                # legitimately produce ZERO fixed_indices in a round — e.g. our
                # multi-window content-gain/duplication guard correctly
                # rejects a bad window, which rolls back the WHOLE symbol
                # (hard_fail) even though other windows spliced clean. That is
                # NOT the same as "nothing left to try": qa_results for the
                # still-blocked symbol is untouched (only fixed_indices get
                # re-QA'd below), so blocked_indices will recompute the same
                # symbol as blocked next round and retry it fresh — this is
                # exactly what a manual resubmission does (and it worked,
                # 2 -> 9/10). Only stop early if we're out of retry budget;
                # otherwise let the loop use every round it's allowed.
                _dlog("qa_retry_no_fixes_this_round", session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round,
                      rounds_remaining=MAX_QA_RETRIES - _qa_retry_round - 1)
                if _qa_retry_round >= MAX_QA_RETRIES - 1:
                    # Pending brace-collapse hint needs the bonus iteration
                    # (range(MAX_QA_RETRIES + 1)); don't strand it here.
                    # Proven unreachable without this: 3d9da3fd_round3 —
                    # hint recorded on round 1, then this break fired before
                    # qa_retry_bonus_collapse_round / mw_span_collapse_built.
                    if should_defer_no_fixes_for_collapse(
                        _mw_collapse_hint, _mw_bonus_round_used,
                        _qa_retry_round, MAX_QA_RETRIES,
                    ):
                        _dlog(
                            "qa_retry_no_fixes_defer_for_collapse",
                            session_id=session_id, user_id=user_id,
                            retry_round=_qa_retry_round,
                            collapse_pending=[
                                i for i, v in _mw_collapse_hint.items() if v
                            ],
                            note="zero fixes on final normal round but collapse "
                                 "hint pending — continue so bonus collapse "
                                 "round can run",
                        )
                        continue
                    _dlog("qa_retry_no_fixes_breaking", session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round)
                    break  # No code changed AND out of rounds — stop retrying
                continue  # rounds remain — recompute blocked_indices and retry fresh

            # Re-run QA on all fixed changes in parallel
            # ── Pipeline deadline gate (re-QA) ─────────────────────────
            if _pipeline_over_budget():
                _dlog("pipeline_deadline_skip",
                      session_id=session_id, user_id=user_id,
                      phase="re_qa_after_corrections",
                      retry_round=_qa_retry_round,
                      fixed_count=len(fixed_indices),
                      elapsed_s=round(time.time() - _pipeline_t0, 1),
                      deadline_s=PIPELINE_DEADLINE_S)
                yield sse({"type": "progress",
                           "content": "⏱️ Approaching time limit — skipping re-QA, shipping corrected changes"})
                break
            reqa_tasks = [
                (idx, asyncio.create_task(run_qa_agent(
                    original_code=change_shells[idx]["symbol"].code,
                    new_code=change_shells[idx]["new_code"],
                    change_description=change_shells[idx]["description"],
                    new_logic=change_shells[idx]["description"],
                    symbol_path=change_shells[idx]["symbol"].name,
                    filename=change_shells[idx]["filename"],
                    other_files_context=_qa_other_context,
                    read_sources=symbol_maps_by_name,
                    session_id=session_id or "",
                    user_id=user_id,
                    architect_risks=all_qa_risks,
                    targeted_context=change_shells[idx]["targeted_ctx"],
                    qa_feedback=qa_results[idx],   # pass prior QA so it knows what to watch for
                    same_run_context=companion_context(change_shells[idx], change_shells, _companion_budget, _earlier_proposals),
                    user_request=user_request,
                )))
                for idx in fixed_indices
            ]

            pending_reqa = {t for _, t in reqa_tasks}
            async with own_tasks(pending_reqa):
                while pending_reqa:
                    done_reqa, pending_reqa = await asyncio.wait(pending_reqa, timeout=20.0)
                    if pending_reqa:
                        yield f"data: {json.dumps({'type': 'keepalive', 'content': ''})}\n\n"

            for idx, task in reqa_tasks:
                try:
                    qa_results[idx] = task.result()
                    new_verdict = qa_results[idx].get("verdict", "?")
                    new_score   = qa_results[idx].get("qa_score", "?")
                    icon = "✅" if new_verdict == "safe" else "⚠️" if new_verdict == "warning" else "🚫"
                    yield sse({"type": "progress",
                               "content": f"Re-QA {icon} {change_shells[idx]['symbol'].name}: "
                                          f"{qa_results[idx].get('summary', '')} (score: {new_score})"})
                except Exception as _reqa_exc:
                    _dlog("qa_retry_reqa_error", session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=idx,
                          symbol=change_shells[idx]["symbol"].name,
                          error=str(_reqa_exc), error_type=type(_reqa_exc).__name__)

            # ── Bug 3+4 fix: update history entries with actual re-QA results ──
            # History was recorded right after correction, before re-QA.
            # Now that re-QA has run, update the latest entry with the ACTUAL
            # QA score, summary, and whether it truly passed.  Without this,
            # round N+1 sees "Accepted: True" for code that re-QA blocked,
            # causing the model to repeat the same failing approach.
            for idx in fixed_indices:
                if idx in _correction_history and _correction_history[idx]:
                    _latest = _correction_history[idx][-1]
                    _accepted_before_reconcile = _latest.get("accepted")
                    _reqa_d = qa_results[idx] if idx < len(qa_results) else {}
                    _reqa_verdict = _reqa_d.get("verdict", "?")
                    _reqa_score = _reqa_d.get("qa_score", "?")
                    _latest["qa_score"] = _reqa_score
                    _latest["qa_summary"] = _reqa_d.get("summary", _latest.get("qa_summary", ""))
                    _latest["accepted"] = _reqa_verdict in ("safe", "warning")
                    _dlog("correction_history_updated_post_reqa",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=idx,
                          symbol=change_shells[idx]["symbol"].name,
                          reqa_score=_reqa_score, reqa_verdict=_reqa_verdict,
                          accepted=_latest["accepted"],
                          accepted_before_reconcile=_accepted_before_reconcile,
                          flipped_by_reconcile=(_accepted_before_reconcile != _latest["accepted"]))

            # ── Per-round tsc regression check + rollback (trace 414dfaef) ──
            # Re-measure the REAL compiler error count for every file this
            # round touched, using the exact same isolated-compile helper as
            # pre_check/final_gate. If a file's introduced-error count went UP
            # relative to the best count ever seen for it, this round's fix is
            # strictly worse than what we already had — revert every changed
            # idx in that file to its pre-round snapshot instead of keeping
            # the regression or spending the next retry round trying to dig
            # out of a hole this round dug. If it held steady or improved,
            # record the new baseline so a future round is judged against it.
            _round_touched_files = {change_shells[_fi]["filename"] for _fi in fixed_indices}
            for _rfname in _round_touched_files:
                _ridxs = _tsc_pre_groups.get(_rfname, [])
                if not _ridxs:
                    continue
                _r_introduced, _r_by_idx = await _tsc_file_introduced_errors(
                    _rfname, _ridxs, _tsc_round_cache, f"round_{_qa_retry_round}_check")
                _prev_best = _tsc_round_best.get(_rfname, 0)
                _new_count = len(_r_introduced)
                _dlog("qa_retry_round_tsc_check", session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, filename=_rfname,
                      prev_best_introduced=_prev_best, this_round_introduced=_new_count,
                      regressed=(_new_count > _prev_best),
                      attributed_owners=list((_r_by_idx or {}).keys()))
                if _new_count > _prev_best:
                    _rolled_back = []
                    for _ri in _ridxs:
                        if _ri in fixed_indices and _ri in _pre_round_snapshot:
                            _snap = _pre_round_snapshot[_ri]
                            qa_results[_ri] = _correction_snapshot.restore(change_shells[_ri], _snap["full"])
                            qa_results[_ri]["regression_detected"] = True
                            _rolled_back.append(_ri)
                            if _ri in _correction_history and _correction_history[_ri]:
                                _correction_history[_ri][-1]["accepted"] = False
                                _correction_history[_ri][-1]["qa_summary"] = (
                                    f"[auto-reverted: this attempt raised real compile errors "
                                    f"{_prev_best}\u2192{_new_count} in {_rfname}] "
                                    + _correction_history[_ri][-1].get("qa_summary", "")
                                )
                    _dlog("qa_retry_regression_detected", session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, filename=_rfname,
                          prev_best_introduced=_prev_best, new_introduced=_new_count,
                          rolled_back_indices=_rolled_back,
                          introduced_detail=[{"code": e.get("code", ""), "line": e.get("line"),
                                               "message": (e.get("message", "") or "")[:300]}
                                              for e in _r_introduced])
                    if _rolled_back:
                        yield sse({"type": "progress",
                                   "content": f"⛔ {_rfname}: that correction attempt introduced MORE "
                                              f"compile errors ({_prev_best}\u2192{_new_count}) than we "
                                              f"already had — reverted to the last safe version "
                                              f"(attempt {_qa_retry_round + 1}/{MAX_QA_RETRIES})."})
                else:
                    _tsc_round_best[_rfname] = _new_count

            # ── Per-round QA-SCORE regression check + rollback (trace 497169c1) ──
            # Sibling of the tsc regression guard above, but for the SEMANTIC QA
            # score rather than the compiler-error count. Smoking gun (session
            # 497169c1, "Retry with QA"): idx 0 went blocked(2) → round-0 fix →
            # warning(5) → round-1 fix → blocked(3), and the pipeline shipped the
            # 3. The tsc guard never fired (0→0 introduced errors both rounds),
            # so the strictly-worse round-1 result overwrote the better round-0
            # result and became the advisory-shipped version — nothing retained
            # the higher-scoring attempt. Because every regressing round is now
            # reverted (here and by the tsc guard), the pre-round snapshot is
            # always the best state achieved so far; so if this round's re-QA
            # score for an idx is strictly lower than its snapshot score (or ties
            # on score but drops to a worse verdict), revert that idx to the
            # snapshot. Fires ONLY when BOTH scores are real numbers: a
            # None/"skipped" re-QA means the QA *check* failed to run (handled by
            # the unscored machinery) — not that the code regressed — so we never
            # revert on that. Skips idxs the tsc guard already reverted this round.
            _qa_verdict_rank = {"safe": 2, "warning": 1, "blocked": 0}
            for _qri in fixed_indices:
                if _qri not in _pre_round_snapshot:
                    continue
                if qa_results[_qri].get("regression_detected"):
                    continue  # already reverted by the tsc guard this round
                _snap_q = _pre_round_snapshot[_qri]["qa_result"] or {}
                _new_score = qa_results[_qri].get("qa_score")
                _snap_score = _snap_q.get("qa_score")
                if (not isinstance(_new_score, (int, float))
                        or not isinstance(_snap_score, (int, float))):
                    _dlog("qa_retry_qa_score_regression_skipped_unscored",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round, idx=_qri,
                          this_round_score=_new_score, snapshot_score=_snap_score)
                    continue
                _new_verdict = qa_results[_qri].get("verdict")
                _snap_verdict = _snap_q.get("verdict")
                _score_regressed = _new_score < _snap_score
                _verdict_regressed = (
                    _new_score == _snap_score
                    and _qa_verdict_rank.get(_new_verdict, -1)
                        < _qa_verdict_rank.get(_snap_verdict, -1)
                )
                _dlog("qa_retry_qa_score_check", session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, idx=_qri,
                      symbol=change_shells[_qri]["symbol"].name,
                      filename=change_shells[_qri]["filename"],
                      snapshot_score=_snap_score, this_round_score=_new_score,
                      snapshot_verdict=_snap_verdict, this_round_verdict=_new_verdict,
                      score_regressed=_score_regressed,
                      verdict_regressed=_verdict_regressed)
                if not (_score_regressed or _verdict_regressed):
                    continue
                _snap = _pre_round_snapshot[_qri]
                qa_results[_qri] = _correction_snapshot.restore(change_shells[_qri], _snap["full"])
                qa_results[_qri]["regression_detected"] = True
                qa_results[_qri]["qa_score_regression_detected"] = True
                if _qri in _correction_history and _correction_history[_qri]:
                    _correction_history[_qri][-1]["accepted"] = False
                    _correction_history[_qri][-1]["qa_summary"] = (
                        f"[auto-reverted: this attempt lowered the QA score "
                        f"{_snap_score}\u2192{_new_score} "
                        f"(verdict {_snap_verdict}\u2192{_new_verdict}); kept the "
                        f"higher-scoring prior version] "
                        + _correction_history[_qri][-1].get("qa_summary", "")
                    )
                _dlog("qa_retry_qa_score_regression_detected",
                      session_id=session_id, user_id=user_id,
                      retry_round=_qa_retry_round, idx=_qri,
                      symbol=change_shells[_qri]["symbol"].name,
                      filename=change_shells[_qri]["filename"],
                      snapshot_score=_snap_score, this_round_score=_new_score,
                      snapshot_verdict=_snap_verdict, this_round_verdict=_new_verdict,
                      score_regressed=_score_regressed,
                      verdict_regressed=_verdict_regressed,
                      reverted_to_snapshot_score=_snap_score)
                yield sse({"type": "progress",
                           "content": f"⛔ {change_shells[_qri]['symbol'].name}: that correction "
                                      f"attempt lowered the QA score ({_snap_score}\u2192{_new_score}) — "
                                      f"reverted to the higher-scoring version "
                                      f"(attempt {_qa_retry_round + 1}/{MAX_QA_RETRIES})."})

            # ── Gap C fix (session deb639d1): end-of-round disconnect checkpoint ──
            # The existing checkpoint above only fires at the START of each
            # retry round, built from blocked_indices as they stood BEFORE this
            # round's corrections ran. Proven gap: a 6-symbol turn had one
            # symbol (`AutoMatchModal`) fixed AND re-QA'd safe (score 9) during
            # round 0, but round 1 started immediately after (`qa_retry_loop_start`
            # at 05:11:50.78) and the SSE stream disconnected 2.36s later
            # (`sse_stream_disconnect`, total_duration_s=530.3) — before chat.py's
            # safety net ever received a checkpoint reflecting the round-0 fix.
            # It fell back to the STALE round-0-start checkpoint and recovered
            # only the 3 symbols that were safe before round 0 even began,
            # silently dropping the newly-approved fix along with the still-
            # blocked ones. Emitting a checkpoint again HERE — right after this
            # round's corrections are re-QA'd and regression-checked, using the
            # freshest qa_results — means a disconnect at ANY point afterward
            # (including seconds into the next round) still finds an up-to-date
            # checkpoint already delivered, not one frozen at round-start.
            _post_round_blocked = []
            for _pbi, _pbqd in enumerate(qa_results):
                _pbv = _pbqd.get("verdict", "safe")
                _pbs = _pbqd.get("qa_score") or 10
                if _pbi in _mw_stopped or _pbv == "blocked" or _pbs <= 7:
                    _post_round_blocked.append(_pbi)
            _post_round_safe = [
                _psi for _psi in range(len(change_shells)) if _psi not in _post_round_blocked
            ]
            if _post_round_safe and not (_serial_plan or _serial_review):
                try:
                    _qa_post_ckpt_payload = {
                        "retry_round": _qa_retry_round,
                        "blocked_count": len(_post_round_blocked),
                        "resolved": [
                            {
                                "filename": change_shells[_psi]["filename"],
                                "symbol": getattr(
                                    change_shells[_psi]["symbol"], "name", "?"
                                ),
                                "description": change_shells[_psi].get("description", ""),
                                "new_code": change_shells[_psi].get("new_code", ""),
                            }
                            for _psi in _post_round_safe
                        ],
                    }
                    # Full-fidelity recovery attach (session 430d9711) — see
                    # the symbol-resolution checkpoint above.
                    try:
                        from services.checkpoint_recovery import (
                            enrich_checkpoint_payload as _enrich_ckpt,
                        )
                        from services.session_file_store import (
                            resolve_session_file_id as _rsf_ckpt,
                        )
                        _enrich_ckpt(
                            _qa_post_ckpt_payload,
                            [change_shells[_psi] for _psi in _post_round_safe],
                            make_diff=_make_diff,
                            resolve_file_id=lambda _fn: _rsf_ckpt(session_id, _fn),
                            session_id=session_id, user_id=user_id, dlog=_dlog,
                        )
                    except Exception as _enrich_err:
                        _dlog("qa_retry_checkpoint_enrich_error",
                              session_id=session_id, user_id=user_id,
                              phase="round_end",
                              error=str(_enrich_err)[:200])
                    _dlog("qa_retry_checkpoint_emitted",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round,
                          phase="round_end",
                          safe_count=len(_post_round_safe),
                          blocked_count=len(_post_round_blocked),
                          recoverable=bool(_qa_post_ckpt_payload.get("changes_by_file")),
                          payload_bytes=len(json.dumps(_qa_post_ckpt_payload)))
                    yield sse({"type": "checkpoint",
                               "content": json.dumps(_qa_post_ckpt_payload)})
                except Exception as _qa_post_ckpt_err:
                    _dlog("qa_retry_checkpoint_error",
                          session_id=session_id, user_id=user_id,
                          retry_round=_qa_retry_round,
                          phase="round_end",
                          error=str(_qa_post_ckpt_err)[:200])

        # ── tsc compile check — final verification after all retries ──────────
        # Re-run tsc on the FINAL content of every change. Anything that still
        # introduces a compile error is marked verdict="blocked" / score<=3 via
        # _force_block_on_tsc. NOTE: with the advisory-only QA gate below, this
        # no longer withholds the change — it ships with a loud QA advisory
        # warning so the user can decide whether to apply it.
        # Grouped by file — composed exactly like the pre-check, so a change
        # set the correction loop fixed is never re-broken here by isolated
        # re-validation (session 6930f196: safe/10 at 00:15:05, re-blocked at
        # 00:15:12 by the old per-change final gate).
        _tsc_final_cache: dict = {}
        _tsc_final_groups: dict = {}
        if not _plan_build:
            for _ti, _tcs in enumerate(change_shells):
                _tsc_final_groups.setdefault(_tcs["filename"], []).append(_ti)
        for _tfname, _tidxs in _tsc_final_groups.items():
            _t_introduced, _t_by_idx = await _tsc_file_introduced_errors(
                _tfname, _tidxs, _tsc_final_cache, "final_gate")
            if _t_introduced:
                _block_map = _t_by_idx if _t_by_idx else {
                    _ti: _t_introduced for _ti in _tidxs
                }
                for _ti, _errs in _block_map.items():
                    if _errs:
                        _force_block_on_tsc(_ti, _errs, " remain after auto-fix")
                yield sse({"type": "progress",
                           "content": f"🔴 tsc check: {_tfname} still has "
                                      f"{len(_t_introduced)} compile error(s) after composing "
                                      f"{len(_tidxs)} edit(s) "
                                      f"({len(_block_map)} owning) — shipping with a QA warning, "
                                      f"review before applying"})

        # ── Grok-only second QA pass — final accuracy round ────────────────
        # Grok 4.5 diffs still slipped through the standard QA with subtler
        # logic mistakes than Claude/GPT diffs (user-reported, confirmed via
        # research — see grok_second_qa.py header for cited evidence). This
        # runs ONE additional, independent CoVe-style verification pass,
        # Grok-only, after all retries have already settled — the true
        # "final" QA round. It only ever escalates on a concrete, cited
        # defect; it never re-blocks on vague grounds (overcorrection-safe).
        # New file, isolated: does not touch run_qa_agent / run_qa_for_changes.
        _second_pass = str(get_setting("qa_grok_second_pass", "0") or "0").strip().lower() in (
            "1", "true", "yes", "on",
        )
        if _second_pass and _is_grok_model(arch_model) and not _plan_build:
            _dlog("grok_second_qa_round_start",
                  session_id=session_id, user_id=user_id,
                  arch_model=arch_model, change_count=len(change_shells))
            try:
                from services.grok_second_qa import run_grok_second_qa_pass
                _g2_tasks = [
                    (idx, asyncio.create_task(run_grok_second_qa_pass(
                        qa_results[idx],
                        original_code=change_shells[idx]["symbol"].code,
                        new_code=change_shells[idx]["new_code"],
                        change_description=change_shells[idx]["description"],
                        filename=change_shells[idx]["filename"],
                        symbol_path=change_shells[idx]["symbol"].name,
                        session_id=session_id or "",
                        user_id=user_id,
                    )))
                    for idx in range(len(qa_results))
                    if qa_results[idx].get("verdict") != "blocked"
                ]
                for _g2_idx, _g2_task in _g2_tasks:
                    try:
                        qa_results[_g2_idx] = await _g2_task
                    except Exception as _g2_task_err:
                        _dlog("grok_second_qa_task_error",
                              session_id=session_id, user_id=user_id,
                              filename=change_shells[_g2_idx]["filename"],
                              error_type=type(_g2_task_err).__name__,
                              error=str(_g2_task_err)[:300])
                        # Fail open — keep the existing first-pass qa_result.
                yield sse({"type": "progress",
                           "content": f"🔎 Grok second-pass QA: verified {len(_g2_tasks)} change(s)"})
                _dlog("grok_second_qa_round_done",
                      session_id=session_id, user_id=user_id,
                      verified_count=len(_g2_tasks),
                      escalated_count=sum(
                          1 for idx in range(len(qa_results))
                          if qa_results[idx].get("grok_second_pass", {}).get("verdict") == "concrete_issue_found"
                      ))
            except Exception as _g2_round_err:
                _dlog("grok_second_qa_round_error",
                      session_id=session_id, user_id=user_id,
                      error_type=type(_g2_round_err).__name__,
                      error=str(_g2_round_err)[:300])
                # Fail open — never let this extra round affect delivery.

        # ── Assemble SurgicalChange objects from results
        # ADVISORY 8/10 GATE — NOT a hard block. Every change ships regardless
        # of QA outcome. Anything blocked, skipped (QA could not run), unscored,
        # or below _GATE_MIN (8) after every retry ships WITH a visible
        # "QA advisory ... Shipping anyway" progress message and a
        # qa_advisory_warning _dlog entry, so the user sees exactly what QA
        # flagged and why. (Historically this was a hard gate that withheld
        # sub-8 changes into skipped_changes; it was intentionally softened
        # to advisory-only — see the "QA is advisory-only" note in the loop.)
        # ── v3.13.0: Same-file companion gate elevation ─────────────────
        # If edits to the same file form a batch, and at least one edit in
        # that batch passes the hard gate (>=8), elevate companion edits
        # from warning (score 5-7) to pass. Edits scored "blocked" (1-4)
        # stay blocked — those have real bugs, not cross-dependency issues.
        # This prevents half-done states (e.g. CDN tag ships but the
        # function that uses it gets blocked).
        _file_groups = {}  # filename -> list of indices
        for _gi, _cs in enumerate(change_shells):
            _file_groups.setdefault(_cs["filename"], []).append(_gi)

        for _gfname, _gindices in _file_groups.items():
            if len(_gindices) < 2:
                continue  # single edit, no companion logic needed
            # Check if any edit in this file group already passes
            _any_passed = any(
                qa_results[_gi].get("qa_score") is not None
                and qa_results[_gi].get("qa_score") >= 8
                and qa_results[_gi].get("verdict") not in ("blocked", "skipped")
                for _gi in _gindices
            )
            if not _any_passed:
                continue
            for _gi in _gindices:
                _gqa = qa_results[_gi]
                _gscore = _gqa.get("qa_score")
                _gverdict = _gqa.get("verdict", "skipped")
                # Elevate warning (5-7) to safe — companion already passed
                if (
                    _gscore is not None and 5 <= _gscore <= 7 and _gverdict == "warning"
                    and companion_may_elevate(_gqa, _correction_history.get(_gi))
                ):
                    _old_score = _gscore
                    _gqa["qa_score"] = 8
                    _gqa["verdict"] = "safe"
                    _gqa["summary"] = (
                        f"[companion-elevated from {_old_score}/10] "
                        + _gqa.get("summary", "")
                    )
                    _dlog("qa_companion_elevation",
                          session_id=session_id,
                          filename=_gfname,
                          symbol=change_shells[_gi]["symbol"].name,
                          old_score=_old_score,
                          new_score=8,
                          companion_group=[
                              change_shells[_cgi]["symbol"].name for _cgi in _gindices
                          ],
                          user_id=user_id)

        # ── Composed recheck: an LLM-only block caused by a sibling's missing text ──
        # QA judges each change before its file-level companions exist (log bd721882:
        # "CHAT_USER_COLUMN is not defined", defined by a sibling in the same batch).
        # One recheck per eligible change, with the siblings' BEFORE/AFTER text.
        if _qa_enabled and not _skip_llm_qa and not _plan_build and len(change_shells) > 1:
            async def _recheck_qa(_cs, _sibling_text):
                return await run_qa_agent(
                    original_code=_cs["qa_original_content"],
                    new_code=_cs["new_code"],
                    change_description=(
                        _cs["description"] + "\n\n" + _cs["_x_note"]
                        if _cs.get("_x_note") else _cs["description"]
                    ),
                    new_logic=_cs["description"],
                    symbol_path=_cs["symbol"].name,
                    filename=_cs["filename"],
                    other_files_context=_qa_other_context,
                    read_sources=symbol_maps_by_name,
                    session_id=session_id or "",
                    user_id=user_id,
                    architect_risks=all_qa_risks,
                    targeted_context=_cs["targeted_ctx"],
                    qa_feedback=None,
                    same_run_context=companion_context(_cs, change_shells, _companion_budget, _earlier_proposals) + "\n\nOther changes in this file, with their text:\n" + _sibling_text,
                    user_request=user_request,
                )
            from services.qa_recheck import recheck_composed as _recheck_composed
            await _recheck_composed(
                change_shells, qa_results, run_qa=_recheck_qa, dlog=_dlog,
                session_id=session_id, user_id=user_id)

        # ── Heal outcome: one line per change that QA flagged ─────────────────
        # Answers "what did the reviewer say, did the builder get it, did the
        # re-review agree?" without reading the whole trace.
        for _ho_i, _ho_first in _qa_first_review.items():
            if _ho_i >= len(change_shells) or _ho_i >= len(qa_results):
                continue
            _ho_flagged = bool(_ho_first.get("needs_heal"))
            _ho_tries = _correction_history.get(_ho_i, [])
            if not _ho_flagged and not _ho_tries:
                continue
            _ho_final = qa_results[_ho_i] if isinstance(qa_results[_ho_i], dict) else {}
            _ho_score = _ho_final.get("qa_score")
            _ho_ok = (
                _ho_final.get("verdict") in ("safe", "warning")
                and isinstance(_ho_score, (int, float)) and _ho_score >= 8
            )
            _ho_elevated = str(_ho_final.get("summary") or "").startswith("[companion-elevated")
            _ho_state = (
                "elevated" if (_ho_tries and _ho_ok and _ho_elevated)
                else "healed" if (_ho_tries and _ho_ok)
                else "unhealed" if _ho_tries
                else "not_attempted" if _ho_flagged
                else "ok"
            )
            _dlog("qa_heal_outcome",
                  session_id=session_id, user_id=user_id,
                  filename=change_shells[_ho_i]["filename"],
                  symbol=change_shells[_ho_i]["symbol"].name,
                  outcome=_ho_state,
                  rounds_allowed=(_qa_auto_fix_rounds if _qa_diff_first else MAX_QA_RETRIES),
                  rounds_used=len(_ho_tries),
                  first_review=_ho_first,
                  attempts=[
                      {
                          "round": _a.get("round"),
                          "accepted": _a.get("accepted"),
                          "builder_code_chars": len(_a.get("code_preview") or ""),
                          "re_review_score": _a.get("qa_score"),
                          "re_review_summary": str(_a.get("qa_summary") or "")[:300],
                      }
                      for _a in _ho_tries
                  ],
                  final_verdict=_ho_final.get("verdict"),
                  final_score=_ho_score,
                  final_summary=str(_ho_final.get("summary") or "")[:400])

        _GATE_MIN = 8
        try:
            _GATE_MIN = int(get_setting("qa_gate_min", "8") or 8)
        except (TypeError, ValueError):
            _GATE_MIN = 8
        _dlog("qa_settings", session_id=session_id, user_id=user_id,
              qa_enabled=_qa_enabled, qa_diff_first=_qa_diff_first,
              qa_auto_fix_rounds=_qa_auto_fix_rounds, qa_gate_min=_GATE_MIN)
        _plan_lint_texts: dict = {}
        for i, (cs, qa_dict) in enumerate(zip(change_shells, qa_results)):
            symbol = cs["symbol"]
            filename = cs["filename"]
            sf_entry = cs["sf_entry"]

            _gv = qa_dict.get("verdict", "skipped")
            _gs = qa_dict.get("qa_score")
            _by_design = qa_dict.get("skipped_reason") in ("plan_build", "off", "over_budget")
            # --- QA is advisory-only: warn but never block edits ---
            if (_gv in ("blocked", "skipped") or _gs is None or _gs < _GATE_MIN) and not _by_design:
                _gscore_txt = str(_gs) if _gs is not None else "n/a"
                _greason = (
                    qa_dict.get("summary")
                    or qa_dict.get("skipped_reason")
                    or "QA did not produce a score"
                )
                # ── hard_blocked distinction (trace 414dfaef) ───────────────
                # A genuine "blocked" verdict — real, confirmed problems the
                # retry loop could not resolve within its budget — is a
                # materially different situation from a borderline
                # warning/unscored edit, and was previously given the exact
                # same small 🔶 badge and folded into the same generic
                # "advisory" log line. That's how a 2/10 blocked edit with
                # compiler-confirmed errors shipped indistinguishable from a
                # routine unscored re-check. Mark it explicitly so the
                # frontend can show a louder, distinct warning + the
                # one-click "Retry with QA" action instead.
                if _gv == "blocked":
                    qa_dict["hard_blocked"] = True
                _qa_advisory_icon = "⚠️" if _gv == "skipped" else ("🔴" if qa_dict.get("hard_blocked") else "🔶")
                _qa_advisory_suffix = (
                    " Shipping as a visible, unapplied diff — use \u201cRetry with QA\u201d to try again."
                    if qa_dict.get("hard_blocked") else " Shipping anyway."
                )
                yield sse({"type": "progress",
                           "content": f"{_qa_advisory_icon} QA advisory — {symbol.name} "
                                      f"(verdict: {_gv}, score: {_gscore_txt}/10): "
                                      f"{_greason[:120]}.{_qa_advisory_suffix}"})
                _dlog("qa_advisory_warning",
                      session_id=session_id,
                      filename=filename,
                      symbol=symbol.name,
                      verdict=_gv,
                      score=_gs,
                      reason=_greason[:300],
                      advisory=True,
                      hard_blocked=qa_dict.get("hard_blocked", False),
                      regression_detected=qa_dict.get("regression_detected", False),
                      user_id=user_id)
                try:
                    _log_qa_result(session_id, filename, symbol.name, qa_dict)
                except Exception:
                    pass
                # NOTE: no continue — edit proceeds below

            all_qa_risks.extend(qa_dict.get("downstream_risks", []))

            # Finalize Apply-gate provenance once — tags LLM-only blocked when
            # no machine source was stamped (Option A; never invents tsc/structural
            # from free-text LLM prose).
            try:
                from services.qa_provenance import finalize_block_provenance
                finalize_block_provenance(qa_dict)
            except Exception:
                pass
            _dlog("qa_block_provenance",
                  session_id=session_id,
                  filename=filename,
                  symbol=symbol.name,
                  verdict=qa_dict.get("verdict"),
                  score=qa_dict.get("qa_score"),
                  block_sources=qa_dict.get("block_sources") or [],
                  machine_verified=bool(qa_dict.get("machine_verified")),
                  hard_blocked=bool(qa_dict.get("hard_blocked")),
                  user_id=user_id)

            qa_result_obj = _QAResult(
                verdict=qa_dict.get("verdict", "skipped"),
                qa_score=qa_dict.get("qa_score"),
                summary=qa_dict.get("summary", ""),
                import_issues=qa_dict.get("import_issues", []),
                downstream_risks=qa_dict.get("downstream_risks", []),
                type_errors=qa_dict.get("type_errors", []),
                logic_errors=qa_dict.get("logic_errors", []),
                plan_deviation=qa_dict.get("plan_deviation", ""),
                skipped_reason=qa_dict.get("skipped_reason"),
                risk_verdicts=qa_dict.get("risk_verdicts", []),
                hard_blocked=qa_dict.get("hard_blocked", False),
                regression_detected=qa_dict.get("regression_detected", False),
                block_sources=list(qa_dict.get("block_sources") or []),
                machine_verified=bool(qa_dict.get("machine_verified")),
            )

            if not _plan_build:
                verdict_icon = (
                    "\u2705" if qa_dict.get("verdict") == "safe"
                    else "\u26a0\ufe0f" if qa_dict.get("verdict") == "warning"
                    else "\U0001f6ab"
                )
                yield sse({
                    "type": "progress",
                    "content": (
                        f"QA {verdict_icon} {qa_dict.get('summary', '')} "
                        f"(score: {qa_dict.get('qa_score', '?')})"
                    ),
                })

            _dlog("qa_gate_passed",
                  session_id=session_id,
                  filename=filename,
                  symbol=symbol.name,
                  verdict=_gv,
                  score=_gs,
                  user_id=user_id)
            _final_ops, _dropped_ops = _build_operations(symbol.code, cs["new_code"], cs.get("_extra_ops"))
            _sentinel_gone = bool(_dropped_ops) and _sentinel_dropped(_dropped_ops, symbol.code, cs["new_code"])
            if _dropped_ops:
                _dlog("change_operations_merged", session_id=session_id, user_id=user_id,
                      filename=filename, symbol=symbol.name, dropped=len(_dropped_ops),
                      sentinel_dropped=_sentinel_gone)
            change = SurgicalChange(
                id=cs.get("change_id") or str(uuid.uuid4()),
                symbol=symbol,
                original_code=symbol.code,
                new_code=cs["new_code"],
                diff=cs["diff"],
                confidence=qa_dict.get("qa_score") or 8,
                description=cs["description"],
                applied=False,
                qa_result=qa_result_obj,
                # Companion file-level ops (e.g. import-line fixes from the
                # correction loop) ride along after the sentinel symbol op;
                # apply_change applies them to the same file in the same apply.
                operations=_final_ops,
                target_element=cs["_tgt"],
                replacement=cs["_repl"],
            )

            # Dry-run the change against the text it was built from. Only the
            # proven contradictory class is blocked; anything else is logged.
            try:
                from services.emit_simulation import simulate_emit, block_for_conflict
                _sim = simulate_emit(change, filename, cs.get("file_content"), session_id=session_id)
                if not _sim.get("ok"):
                    _dlog("emit_apply_simulation_failed", session_id=session_id, user_id=user_id,
                          filename=filename, symbol=symbol.name, atomic=_sim.get("atomic"), where="emit_simulation",
                          reason=_sim.get("reason"), ops=len(_final_ops))
                    if _sim.get("atomic"):
                        block_for_conflict(change)
                elif _sentinel_gone and _sim.get("after"):
                    # The companion replaced the original edit: show what applies.
                    change.diff = _make_diff(cs["file_content"], _sim["after"], symbol.name) or change.diff
            except Exception as _sim_exc:
                from services.log_safe import log_swallowed
                log_swallowed("natural_pipeline.emit_simulation", _sim_exc, filename=filename)

            if filename not in changes_by_file:
                # ── file_id is load-bearing ──────────────────────────────
                # The frontend applies an edit via
                # GET/PUT /chat/{sid}/files/{file_id}. An empty file_id makes
                # that URL collapse to /chat/{sid}/files/, which FastAPI
                # 307-redirects to the list route — the edit silently becomes
                # un-appliable. If the entry has no id (a producer that did
                # not persist its content), recover it by filename before
                # emitting, and log loudly if we still cannot.
                _fid = (sf_entry.get("id") or "") if sf_entry else ""
                if not _fid:
                    try:
                        from services.session_file_store import (
                            resolve_session_file_id,
                        )
                        _fid = resolve_session_file_id(session_id, filename) or ""
                    except Exception:
                        _fid = ""
                    _dlog("changes_file_id_recovered" if _fid
                          else "changes_file_id_missing",
                          session_id=session_id, user_id=user_id,
                          filename=filename, file_id=_fid,
                          had_entry=bool(sf_entry))
                changes_by_file[filename] = {
                    "filename": filename,
                    "file_id": _fid,
                    "changes": [],
                }
            _dumped = change.model_dump()
            if qa_dict.get("qa_score") is None:
                _dumped["confidence"] = None
            if _plan_build:
                _lint_text = cs.get("file_content") or ""
                for _op in change.operations or []:
                    _find = getattr(_op, "find", None)
                    _repl = getattr(_op, "replace", None)
                    if _find is None and isinstance(_op, dict):
                        _find = _op.get("find")
                        _repl = _op.get("replace")
                    if _find and _find in _lint_text:
                        _lint_text = _lint_text.replace(_find, _repl or "", 1)
                _plan_lint_texts[filename] = _lint_text
            changes_by_file[filename]["changes"].append(_dumped)
            summary_parts.append(cs["description"] or f"Updated {symbol.name} in {filename}")
            _composed_src.setdefault(filename, cs.get("file_content"))

        # Changes that each apply alone can still conflict with each other. Apply each file's
        # changes together, as Apply All will, and block only the first change that breaks.
        for _cf_name, _cf_entry in changes_by_file.items():
            try:
                from services.emit_simulation import simulate_emit_all, block_for_conflict
                _cf_objs = [SurgicalChange(**c) for c in _cf_entry["changes"]]
                _cf = simulate_emit_all(_cf_objs, _cf_name, _composed_src.get(_cf_name), session_id=session_id)
                if not _cf.get("ok"):
                    _bad = _cf_objs[_cf["failing_index"]]
                    block_for_conflict(_bad)
                    _cf_entry["changes"][_cf["failing_index"]]["qa_result"] = _bad.qa_result.model_dump()
                    _dlog("emit_apply_simulation_failed", session_id=session_id, user_id=user_id,
                          filename=_cf_name, symbol=_bad.symbol.name, atomic=True, where="emit_composed",
                          reason=_cf.get("reason"), change_id=_cf.get("failing_id"))
            except Exception as _cf_exc:
                log_swallowed("natural_pipeline.emit_composed", _cf_exc, filename=_cf_name)

        # ── Process new file blocks ───────────────────────────────────────
        new_files: list = []
        for file_raw in new_file_blocks_raw:
            try:
                file_data = json.loads(file_raw.strip())
            except json.JSONDecodeError:
                try:
                    file_data = json.loads(_repair_json(file_raw.strip()))
                except Exception:
                    # ── GPT raw-content fallback ──────────────────────────────
                    # GPT models sometimes write raw file content inside
                    # <new_file> tags instead of the required JSON wrapper.
                    # Detect this and recover instead of silently dropping.
                    _raw_stripped = file_raw.strip()
                    _inferred = _infer_new_file_from_raw(_raw_stripped, user_request)
                    if _inferred:
                        _dlog("newfile_json_parse_recovered",
                              session_id=session_id, user_id=user_id,
                              inferred_filename=_inferred["filename"],
                              content_len=len(_inferred["content"]),
                              raw_preview=_raw_stripped[:120])
                        file_data = _inferred
                    else:
                        _dlog("newfile_json_parse_failed",
                              session_id=session_id, user_id=user_id,
                              raw_len=len(_raw_stripped),
                              raw_preview=_raw_stripped[:200])
                        continue

            filename = file_data.get("filename", "")
            content = file_data.get("content", "")
            language = file_data.get("language", "")
            summary = file_data.get("summary", "")

            if not filename or not content:
                continue

            # Auto-detect language from extension if not provided
            if not language:
                ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
                ext_map = {
                    "ts": "typescript", "tsx": "typescript", "js": "javascript",
                    "jsx": "javascript", "py": "python", "go": "go", "rs": "rust",
                    "css": "css", "html": "html", "json": "json", "md": "markdown",
                    "csv": "csv", "tsv": "csv", "xlsx": "csv", "xls": "csv",
                }
                language = ext_map.get(ext, "text")

            # ── R22: Excel binary creation via persist_result ─────────────
            _nf_ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            if _nf_ext in ("xlsx", "xls"):
                try:
                    from services.datalab.config import datalab_enabled
                    if datalab_enabled():
                        import csv as _csv_mod
                        import io as _io_mod
                        _csv_reader = _csv_mod.reader(_io_mod.StringIO(content))
                        _all_rows = list(_csv_reader)
                        if _all_rows:
                            _xl_columns = _all_rows[0]
                            _xl_data_rows = _all_rows[1:]
                        else:
                            _xl_columns = []
                            _xl_data_rows = []
                        from services.datalab import persist as _dl_persist
                        _xl_desc = _dl_persist.persist_result(
                            session_id=session_id,
                            source_file_id="",
                            source_filename=filename,
                            source_kind="excel",
                            source_delimiter=",",
                            columns=_xl_columns,
                            rows=_xl_data_rows,
                            transform_sql="",
                            origin="generated",
                            sheet_name=file_data.get("sheet_name", "Sheet1"),
                        )
                        _dlog("newfile_xlsx_persist_ok",
                              session_id=session_id, user_id=user_id,
                              filename=_xl_desc["filename"],
                              file_id=_xl_desc["file_id"],
                              rows=_xl_desc["row_count"],
                              cols=_xl_desc["column_count"],
                              bytes=_xl_desc["byte_size"])
                        yield sse({"type": "progress",
                                   "content": f"📊 Created: {_xl_desc['filename']} ({_xl_desc['row_count']} rows × {_xl_desc['column_count']} cols)"})
                        summary_parts.append(summary or f"Created {_xl_desc['filename']}")
                        # Skip normal new_files append — persist_result already created the file
                        continue
                    else:
                        _dlog("newfile_xlsx_datalab_disabled",
                              session_id=session_id, user_id=user_id,
                              filename=filename)
                        # Fall through: save as CSV fallback
                        filename = filename.rsplit(".", 1)[0] + ".csv"
                except Exception as _xl_err:
                    _dlog("newfile_xlsx_persist_error",
                          session_id=session_id, user_id=user_id,
                          filename=filename,
                          error=str(_xl_err),
                          error_type=type(_xl_err).__name__)
                    # Fall through: save as CSV fallback
                    filename = filename.rsplit(".", 1)[0] + ".csv"

            # QA: check the new file against codebase context.
            # A plan build does not run that check.
            if not _plan_build and (not (_serial_plan or _serial_review) or _qa_enabled):
                codebase_ctx = _build_codebase_context_for_creator(symbol_maps_by_name)
                try:
                    qa = await _run_qa_for_new_file(
                        file_result={"filename": filename, "content": content,
                                     "language": language, "summary": summary},
                        codebase_context=codebase_ctx,
                        user_id=user_id,
                        user_request=user_request,
                    )
                    qa_icon = {"safe": "✅", "warning": "⚠️", "blocked": "🚫"}.get(
                        qa.get("verdict", "skipped"), "⚠️"
                    )
                    yield sse({"type": "progress",
                               "content": f"{qa_icon} {filename} — {qa.get('summary', 'ready')}"})
                    file_data["qa_result"] = qa
                except Exception:
                    yield sse({"type": "progress", "content": f"⚠️ {filename} — QA unavailable"})
                    file_data["qa_result"] = {"verdict": "skipped", "qa_score": None, "summary": "QA unavailable"}

            _new_row = {
                "filename": filename,
                "content": content,
                "language": language,
                "summary": summary,
            }
            if not _plan_build:
                _new_row["qa_result"] = file_data.get("qa_result", {})
            new_files.append(_new_row)
            summary_parts.append(summary or f"Created {filename}")

        if not changes_by_file and not new_files:
            # ── Degenerate-drop guard ────────────────────────────────────────
            # The model emitted one or more edit/file blocks, yet NONE survived
            # resolution (snippet anchors never matched a large symbol, target
            # symbol not found, etc.). Emitting a bare "done" here reports phantom
            # success — the user sees nothing happen with no explanation, and the
            # QA gate is bypassed entirely (it ran on 0 changes). Instead surface
            # the dropped edits explicitly so the failure is visible and is never
            # silently shipped as success.
            _dlog("degenerate_drop",
                  session_id=session_id,
                  edit_blocks=len(edit_blocks_raw) if 'edit_blocks_raw' in dir() else 0,
                  new_file_blocks=len(new_file_blocks_raw) if 'new_file_blocks_raw' in dir() else 0,
                  skipped_changes=skipped_changes_struct[:10],
                  user_id=user_id)
            if edit_blocks_raw or new_file_blocks_raw or _outside_skipped:
                from services.plan_artifact import plain_skip_reason as _plain_skip
                _skipped = skipped_changes_struct or [
                    {"filename": "", "symbol": "", "reason": "unresolved"}
                ]
                _lines = [_plain_skip(s) for s in _skipped[:10]]
                _msg = "\n".join(f"• {line}" for line in _lines)
                _fail_result = {
                    "intent": "edit",
                    "summary": _lines[0] if len(_lines) == 1 else "Some edits still need work",
                    "reasoning": "",
                    "risks": [] if _plan_build else all_qa_risks,
                    "skipped_changes": _skipped,
                    "failed_steps": [
                        {
                            "filename": s.get("filename") or "",
                            "symbol": s.get("symbol") or "",
                            "reason": _plain_skip(s),
                        }
                        for s in _skipped[:10]
                    ],
                    "changes_by_file": {},
                    "new_files": [],
                    "natural_text": _msg,
                }
                if _plan_build:
                    _fail_result["plan_review"] = True
                if _serial_plan:
                    _fail_result['edit_review'] = dict(verdict='blocked', summary=_msg,
                                                       focused_attempts=_focused_attempts)
                _end = _finish_phase()
                if _end:
                    yield sse(_end)
                yield sse({"type": "smart_result", "model": _model_used, "content": json.dumps(_fail_result)})
            yield sse(_natural_done_payload(_model_used))
            return

        # Determine intent: create if any new files, edit otherwise, mixed if both
        has_edits = bool(changes_by_file)
        has_new_files = bool(new_files)
        intent = "create" if (has_new_files and not has_edits) else "edit"
        if has_new_files and has_edits:
            intent = "create"  # mixed create+edit — NewFileCard handles both

        # Strip edit blocks from display text (regex handles truncated/unclosed tags)
        import re as _re_strip
        _display_text = _re_strip.sub(r'<surgical_edit>.*?</surgical_edit>', '', full_response, flags=_re_strip.DOTALL)
        _display_text = _re_strip.sub(r'<surgical_edit>[\s\S]*$', '', _display_text)
        _display_text = _re_strip.sub(r'<new_file>.*?</new_file>', '', _display_text, flags=_re_strip.DOTALL)
        _display_text = _re_strip.sub(r'<new_file>[\s\S]*$', '', _display_text)
        _display_text = _display_text.strip()

        _lint_notes = []
        if _plan_build and _plan_lint_texts:
            try:
                from services.linter_validator import validate_linters as _validate_linters
                for _lfn, _ltext in _plan_lint_texts.items():
                    for _err in (_validate_linters(_ltext, _lfn) or [])[:12]:
                        _emsg = (_err or {}).get("message") or ""
                        if _emsg:
                            _lint_notes.append(f"{_lfn}: {_emsg}")
            except Exception as _lint_err:
                _dlog("plan_lint_error",
                      session_id=session_id, user_id=user_id,
                      error=str(_lint_err)[:200])
        _file_n = len(changes_by_file) + len(new_files)
        _step_done = sum(len(v.get("changes") or []) for v in changes_by_file.values()) + len(new_files)
        from services.plan_artifact import _skip_is_already_done
        _still = [
            s for s in (skipped_changes_struct or [])
            if not _skip_is_already_done(str(s.get("reason") or ""))
        ]
        result = {
            "intent": intent,
            "summary": (
                f"Built {_step_done} of {_step_done + len(_still) + len(_verified_existing_rows)} steps across {_file_n} files"
                + (f" ({len(_verified_existing_rows)} already present)" if _verified_existing_rows else "")
                + (
                    f"; {len(_plan_unapplied_parts)} part(s) of a step were not applied"
                    if _plan_unapplied_parts else ""
                )
                if _plan_build
                else "; ".join(summary_parts[:3])
            ),
            "reasoning": "" if _plan_build else "Changes from natural conversation",
            "risks": [] if _plan_build else all_qa_risks,
            "skipped_changes": skipped_changes_struct,
            "verified_existing": _verified_existing_rows,
            "qa_autofix_rounds": _qa_auto_fix_rounds if _qa_diff_first else None,
            "changes_by_file": changes_by_file,
            "new_files": new_files,
            "natural_text": "" if _plan_build else _display_text,
        }
        if not _qa_enabled and not _plan_build:
            result["qa_status"] = "off"
        if not _plan_build and _still:
            # The agent wrote its closing message before resolution ran, so it
            # can describe an edit that was dropped. Say so on the card.
            from services.plan_artifact import plain_skip_reason as _plain_skip_partial
            result["failed_steps"] = [
                {
                    "filename": s.get("filename") or "",
                    "symbol": s.get("symbol") or "",
                    "reason": _plain_skip_partial(s),
                }
                for s in _still[:12]
            ]
        if _plan_build:
            from services.plan_artifact import plain_skip_reason as _plain_skip
            result["plan_review"] = True
            result["lint_notes"] = _lint_notes
            result["plan_answered_steps"] = list(_plan_answered_steps)
            result["plan_created_steps"] = list(_plan_created_steps)
            if _plan_unapplied_parts:
                result["unapplied_parts"] = list(_plan_unapplied_parts)
            result["failed_steps"] = [
                {
                    "filename": s.get("filename") or "",
                    "symbol": s.get("symbol") or "",
                    "reason": _plain_skip(s),
                }
                for s in _still[:12]
            ]

        if _serial_plan or _serial_review:
            yield sse({"type": "progress", "content": "Reviewing all proposed files against your request…"})
            if _plan_unapplied_parts:
                result['unapplied_parts'] = list(_plan_unapplied_parts)

            async def _ask_review(**kwargs):
                return await _qa_heal_correction_call(
                    aclient, arch_model=arch_model, session_id=session_id, user_id=user_id,
                    model=_qa_heal_correction_model(aclient, arch_model), **kwargs)

            result['focused_attempts'] = _focused_attempts
            if _serial_plan:
                result['focused_steps'] = _plan_answered_steps + _plan_created_steps
            _summary, _verdict = await _serial.review(
                result, file_content_lookup, user_request, _serial_plan or _serial_review, _ask_review,
                _qa_enabled, lambda: PIPELINE_DEADLINE_S - _pipeline_elapsed(), session_id, _visit_text)
            result['edit_review'] = {'verdict': _verdict, 'summary': _summary,
                                     'focused_attempts': _focused_attempts}
            _dlog("serial_review_verdict", session_id=session_id, user_id=user_id, verdict=_verdict,
                  summary=str(_summary)[:400], focused_attempts=dict(_focused_attempts or {}),
                  files=sorted(result.get("changes_by_file") or {})[:20])
            _note = f"\n\n**Combined review ({_verdict}):** {_summary}"
            if _focused_attempts:
                _note += '\n\nFocused edit attempts: ' + ', '.join(
                    f'`{name}`: {count}' for name, count in _focused_attempts.items()) + '.'
            if _verdict == 'blocked':
                _note += ' Proposal withheld. No changes applied.'
                result.update(changes_by_file={}, new_files=[], summary='Proposal withheld after candidate checks')
                changes_by_file, new_files = {}, []
            else:
                _note += ' Review the proposal before choosing Apply.'
            result['natural_text'] += _note
            yield sse({'type': 'token', 'content': _note})

        _dlog("smart_result_emitted",
              session_id=session_id,
              changes_count=sum(len(v.get("changes", [])) for v in changes_by_file.values()),
              new_files_count=len(new_files),
              skipped_count=len(skipped_changes_struct),
              files=list(changes_by_file.keys()),
              user_id=user_id)
        _end = _finish_phase()
        if _end:
            yield sse(_end)
        if not _diff_first_sent:
            yield sse({"type": "smart_result", "model": _model_used, "content": json.dumps(result)})
        _qa_notes_out = []
        for _qa_file in list(changes_by_file.values()):
            for _qa_change in (_qa_file.get("changes") or []):
                _qa = _qa_change.get("qa_result") or {}
                if not _qa:
                    continue
                _note = {
                    "type": "qa_note",
                    "change_id": _qa_change.get("id") or "",
                    "level": _qa.get("verdict") or "info",
                    "message": (_qa.get("summary") or "")[:500],
                    "machine_verified": bool(_qa.get("machine_verified")),
                    "qa_result": _qa,
                }
                # The early diff-first card was sent before QA healed anything.
                # Ship the final code with the note so clients and the persisted
                # message do not keep the pre-heal version.
                _early = _early_card_code.get(_qa_change.get("id") or "")
                if _diff_first_sent and _early is not None and (
                        (_qa_change.get("new_code") or "", _qa_change.get("diff") or "",
                         _qa_change.get("operations") or []) != _early):
                    _note["healed_change"] = {
                        k: _qa_change.get(k)
                        for k in ("new_code", "diff", "operations", "target_element",
                                  "replacement", "confidence")
                        if k in _qa_change
                    }
                _qa_notes_out.append(_note)
                yield sse(_note)
        if _qa_notes_out or _diff_first_sent:
            yield sse({"type": "qa_done", "risks": all_qa_risks})
            _dlog("qa_notes_emitted", session_id=session_id, user_id=user_id,
                  notes=len(_qa_notes_out))
        _dlog("pipeline_complete",
              session_id=session_id, user_id=user_id,
              pipeline_total_s=round(time.time() - _pipeline_t0, 1))
        yield sse(_natural_done_payload(_model_used))

    except BaseException as e:
        if not _agent_loop_done:
            _abort = {
                "error_type": type(e).__name__,
                "error": str(e)[:300],
                "phase": _grok_loop_phase,
                "turn": _agent_loop_turn,
            }
            try:
                _abort.update(_grok_api_error_fields(e))
                _abort["phase"] = _grok_loop_phase
                _abort["turn"] = _agent_loop_turn
            except Exception:
                pass
            _dlog("agent_loop_aborted",
                  session_id=session_id, user_id=user_id, **_abort)
        if not isinstance(e, Exception) or isinstance(e, asyncio.CancelledError):
            raise
        import traceback as _tb
        _dlog("execute_task_exception",
              session_id=session_id,
              error=str(e)[:500],
              error_type=type(e).__name__,
              traceback=_tb.format_exc()[-2000:],
              user_id=user_id)
        _shown = (
            f"{_friendly_error(e)} "
            f"[{type(e).__name__}; event execute_task_exception]"
        )
        yield f"data: {json.dumps({'type': 'error', 'content': _shown, 'error_type': type(e).__name__})}\n\n"
