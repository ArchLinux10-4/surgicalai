"""Two-model AI pipeline facade. Implementation lives in submodules; this module re-exports every name the old single-file services/pipeline.py exposed."""

import ast
import asyncio
import copy
import json
import re
import uuid
import difflib
import time
import logging
from pathlib import Path
from typing import Optional
from openai import OpenAI
import httpx
import json as _json_mod
import datetime as _dt
import os as _os
import uuid as _uuid_dlog
import random as _rnd_dlog
import hashlib as _hashlib
from database import get_setting, get_user_api_key
from crypto_utils import decrypt_api_key
from models.schemas import (
    SurgicalOperation,
    ArchitectPlan, ChangeTarget, ChangeType, SurgicalChange,
    SurgicalAnalyzeResponse, SymbolMap, SymbolInfo, SymbolType
)
from services.ast_parser import ASTParser
from services.diagram_spec import DIAGRAM_RULES as _DIAGRAM_RULES  # noqa: E402
from services.prose_break import separate_turn_prose  # noqa: E402,F401
from services.grok_provider import _is_grok_model, get_grok_client, strip_unsupported_params  # noqa: E402
from services.prompt_cache import (  # noqa: E402
    claude_cache_control,
    claude_system_blocks,
    openai_prompt_cache_kwargs,
)
from services.grok_provider import grok_429_user_message, GROK_429_BILLING  # noqa: E402
from services.grok_agent_tools import (  # noqa: E402
    build_grok_agent_tools as _grok_build_tools,
    StreamedToolCallAccumulator as _GrokToolCallAccumulator,
    translate_tool_calls as _grok_translate_tool_calls,
    normalize_dispatch_pair as _grok_normalize_dispatch_pair,
    build_grok_system_suffix as _grok_build_system_suffix,
    build_grok_agent_instruction as _grok_build_agent_instruction,
    format_tool_call_progress as _grok_format_tool_progress,
    aiter_sync as _grok_aiter_sync,
    extract_reasoning_delta as _grok_extract_reasoning_delta,
    summarize_translation_progress as _grok_summarize_translation_progress,
)
from services.grok_retry import (  # noqa: E402
    grok_chat_create_with_billing_guard as _grok_chat_create_with_billing_guard,
    GrokBillingCapError as _GrokBillingCapError,
    grok_api_error_fields as _grok_api_error_fields,
    grok_request_fields as _grok_request_fields,
)
from services.gpt_retry import (  # noqa: E402
    api_call_with_billing_guard as _gpt_api_call_with_billing_guard,
    GPTBillingCapError as _GPTBillingCapError,
    gpt_429_user_message as _gpt_429_user_message,
    GPT_429_BILLING as _GPT_429_BILLING,
)
from services.anthropic_billing import (  # noqa: E402
    AnthropicCreditExhaustedError as _AnthropicCreditExhaustedError,
    raise_if_anthropic_credit_error as _raise_if_anthropic_credit_error,
    anthropic_credit_user_message as _anthropic_credit_user_message,
    save_credit_pause as _save_credit_pause,
    credit_pause_public_view as _credit_pause_public_view,
    get_credit_pause as _get_credit_pause,
)
from services.grok_ask_plan_native import (  # noqa: E402
    run_grok_ask_plan_native_stream as _grok_run_ask_plan_native_stream,
)
from services.grok_loop_guard import (  # noqa: E402
    check_repeated_calls as _grok_check_repeated_calls,
)
from services.claude_web_search import (  # noqa: E402
    build_web_search_tool as _build_claude_web_search_tool,
    ClaudeWebSearchStreamTracker as _ClaudeWebSearchStreamTracker,
)
import uuid
from typing import Optional
from services.agent_tool_spec import (
    code_tools_text as _code_tools_text,
    edit_ladder as _edit_ladder,
    limits_block as _limits_block,
    DEFAULT_MAX_TURNS as _DEFAULT_MAX_TURNS,
)
from services.best_practices import BUILD_BEST_PRACTICES

from .common import (  # noqa: F401
    AsyncAnthropic,
    HAS_ANTHROPIC,
    HAS_GOOGLE_GENAI,
    HISTORY_WINDOW,
    LARGE_FILE_WINDOW,
    SYMBOL_FOCUS_WINDOW,
    TEXT_SEARCH_WINDOW,
    _DEFAULT_ARCH_MODEL,
    _DLOG_EXPIRE_DAYS,
    _DLOG_MAX_BYTES,
    _DLOG_PATH,
    _dlog,
    _google_genai,
    _google_types,
    _sse_line,
    logger,
    parser,
)

from .file_manifest import (  # noqa: F401
    _FILE_LISTED_ONLY,
    _FILE_MODIFIED,
    _FILE_NEW,
    _FILE_UNCHANGED,
    _classify_session_files,
    _ensure_file_manifest_table,
    _file_content_hash,
    _file_status_badge,
    _humanize_elapsed,
    _mark_files_full_shown,
)

from .file_requests import (  # noqa: F401
    CLAUDE_CONTEXT_TAG_KINDS,
    CONTEXT_TAG_KINDS,
    _FILEREQ_BARREL_NAMES,
    _FILEREQ_EXT_SWAP,
    _clean_history_content,
    _clean_history_version,
    _eos_recover_blocks,
    _extract_edit_blocks,
    _looks_like_edit_block,
    _looks_like_filename,
    _parse_filereq_content,
    _parse_history_content,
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

from .file_context import (  # noqa: F401
    _build_codebase_context_for_creator,
    _build_creator_user_msg,
    _build_focused_window,
    _build_natural_file_context,
    _build_symbol_correction,
    _extract_search_terms,
    _fetch_requested_files_context,
    _fuzzy_find_symbol,
    _grep_relevant_sections,
    _react_grep_cache,
    _resolve_search_multifile,
    _resolve_search_terms,
    _score_file_relevance,
    _score_symbol_relevance,
    _smart_code_context,
)

from .model_caps import (  # noqa: F401
    NO_TEMPERATURE_MODELS,
    REASONING_EFFORT_MODELS,
    _ADAPTIVE_THINKING_MODELS,
    _GPT62_MODELS,
    _GPT6_TOOLS_REQUIRE_NONE_EFFORT,
    _GPT_TOOLS_EFFORT_REJECTED_RE,
    _MAX_OUTPUT_DEFAULT,
    _MODEL_MAX_OUTPUT,
    _NO_FORCED_TOOL_CHOICE_MODELS,
    _NO_XHIGH_EFFORT_MODELS,
    _STRICT_UNSUPPORTED_SCHEMA_KEYS,
    _THINKING_CAPABLE_PATTERNS,
    _THINKING_EXCLUDED_MODELS,
    _bounded_thinking_params,
    _chat_rejects_tools_with_effort,
    _claude_tool_choice_kwargs,
    _get_effort_kwargs,
    _get_thinking_kwargs,
    _is_claude_model,
    _is_gemini_model,
    _is_gpt_model,
    _is_starved,
    _max_output_tokens,
    _rejects_forced_tool_choice,
    _supports_thinking,
    _uses_adaptive_thinking,
)

from .llm_calls import (  # noqa: F401
    _CORRECTION_INPUT_CHAR_BUDGET,
    _QARefusalError,
    _QA_REFUSAL_FALLBACK_MODEL,
    _chat_create,
    _extract_claude_text,
    _fit_correction_messages,
    _friendly_error,
    _gemini_metered,
    _get_anthropic_key,
    _get_client,
    _get_client_for_model,
    _get_gemini_key,
    _has_internal_keys,
    _is_refusal_response,
    _iter_openai_stream_chunks,
    _ollama_chat,
    _record_gemini_stream_usage,
    _record_ollama_stream_usage,
    _resolve_key,
    _safe_claude_call,
    _safe_claude_call_refusal_fallback,
    _safe_claude_call_sync,
    _should_use_ollama,
    _stream_and_collect,
    _strip_internal_keys,
    rename_openai_max_tokens,
)

from .prompts import (  # noqa: F401
    ARCHITECT_SYSTEM,
    CHAT_PERSONA,
    CLAUDE_EDITOR_SYSTEM,
    FILE_CREATOR_SYSTEM,
    NATURAL_SYSTEM,
    QA_CREATE_SYSTEM,
    QA_SYSTEM,
    SMART_ARCHITECT_SYSTEM,
    SURGEON_SYSTEM,
    SURGEON_TOOL_USE_SYSTEM,
    _CODE_QUALITY_SECTION,
    _DIAGNOSIS_KEYWORDS,
    _DIAGNOSIS_SECTION,
    _NATURAL_AFTER_LADDER,
    _NATURAL_BEFORE_LADDER,
    _NATURAL_DATA_SECTION,
    _NATURAL_HEAD,
    _NATURAL_TAG,
    _NATURAL_TAIL,
    _SPREADSHEET_SECTION,
    _assemble_natural,
    _build_architect_system,
    _natural_tag,
    grok_natural_system,
)

from .chat_stream import (  # noqa: F401
    _ASK_PLAN_GH_WRITE_TOOLS,
    _ask_plan_build_tool_instructions,
    _ask_plan_execute_tool_round,
    _ask_plan_strip_tool_tags,
    _gh_prompt_bits,
    run_chat,
    run_chat_stream,
)

from .json_repair import (  # noqa: F401
    _build_architect_checkpoint_resolved,
    _extract_json_from_text,
    _extract_json_with_keys,
    _infer_new_file_from_raw,
    _json_unescape_string,
    _regex_extract_edit_block,
    _repair_json,
    _salvage_fields_from_truncated_json,
    normalize_plan_new_file,
)

from .plan_window import (  # noqa: F401
    PLAN_EXECUTE_DECL_EXPAND_BUDGET,
    PLAN_DECOMPOSE_MAX_PARTS,
    PLAN_EXECUTE_MAX_WINDOW,
    PLAN_FOLLOWUP_MAX_PARTS,
    _camel_token_permutations,
    _description_idents,
    _find_decl_lines_in_symbol,
    apply_plan_edit_to_content,
    compute_plan_execute_window,
    expand_plan_execute_window_for_declarations,
    parse_plan_followup_verdict,
    parse_plan_step_refusal,
    plan_step_excerpt,
    symbol_outline,
)

from .qa import (  # noqa: F401
    ComplianceTracker,
    MAX_QA_RETRIES,
    _log_qa_result,
    _qa_fallback_from_prose,
    _rescue_trailing_context,
    _run_qa_for_new_file,
    _run_tests_inline,
    _verify_cannot_anchor_claim,
    attribute_tsc_errors_to_indices,
    diff_introduced_errors,
    companion_context,
    run_qa_agent,
    run_qa_for_changes,
    wrong_symbol_reason,
    qa_needs_heal,
    companion_may_elevate,
)

from .snippet_apply import (  # noqa: F401
    INTENTIONAL_DELETE_MAX_SPAN,
    MAX_FUZZY_SCAN_LINES,
    _VOID_HTML_TAGS,
    _apply_correction_line_splice,
    _apply_file_level_insertion,
    _apply_fuzzy_splice,
    _apply_line_targeted_fixes,
    _apply_snippet_by_lines,
    _apply_snippet_to_symbol,
    _augment_windows_with_qa_refs,
    _bracket_balance_reason,
    _brace_delta_reason,
    _is_structural_refusal,
    snippet_edit_refusal,
    _splice_balance_regression_reason,
    _build_cross_edit_context,
    _compute_target_element,
    _delimiter_parity_reason,
    _extract_local_declared_identifiers,
    _extract_qa_reference_lines,
    _filter_correction_edits,
    _finalize_snippet_apply,
    _find_changed_window,
    _find_changed_windows,
    _fragment_reason,
    _html_jsx_closer_counts,
    _html_jsx_tag_nets,
    _is_intentional_line_deletion,
    _iter_html_jsx_tag_events,
    _line_splice_would_lose_content,
    _locate_snippet_fuzzy,
    _locate_snippet_in_text,
    _make_diff,
    _mw_window_content_duplication,
    _mw_window_content_gain,
    _mw_window_content_loss,
    _new_code_is_delete_residue,
    _number_lines,
    _plan_chain_splice_method,
    _post_splice_structure_reason,
    _superseded_tail_reason,
    compose_symbol_edits,
    should_defer_no_fixes_for_collapse,
    should_try_path_l_linesplice,
)

from .natural_pipeline import (  # noqa: F401
    _PlanStepTimeout,
    _PlanSymbolNotFound,
    _execute_single_edit,
    _execute_single_new_file,
    _plan_step_followups,
    _qa_heal_correction_call,
    _qa_heal_correction_model,
    _retry_truncated_edit,
    _retry_truncated_newfile,
    run_natural_pipeline_stream,
)

from .tool_specs import (  # noqa: F401
    AGENTIC_TOOLS_V2,
    AGENTIC_TOOLS_V2_OPENAI,
    CORRECTION_TOOLS,
    CORRECTION_TOOLS_OPENAI,
    SURGEON_TOOLS_ANTHROPIC,
    SURGEON_TOOLS_OPENAI,
    _ARCH_SEARCH_TOOLS_EXT,
    _GH_CTX_TOOLS_EXT,
    _P12_TOOLS,
    _P13_TOOLS,
    _anthropic_to_openai_tools,
    _github_context_tools_flag,
)

from .smart_pipeline import (  # noqa: F401
    _build_claude_context,
    _extract_new_js_code,
    _fetch_semantic_context,
    _find_script_close_line,
    _is_script_injection_issue,
    analyze_and_plan,
    analyze_and_plan_stream,
    analyze_multi_file,
    run_architect,
    run_impact_analysis,
    run_surgeon,
)

import sys as _sys
import types as _types

_MISSING = object()
_SUBMODULES = tuple(
    _sys.modules[f"{__name__}.{m}"]
    for m in ('common', 'file_manifest', 'file_requests', 'file_context', 'model_caps', 'llm_calls', 'prompts', 'chat_stream', 'json_repair', 'plan_window', 'qa', 'snippet_apply', 'natural_pipeline', 'tool_specs', 'smart_pipeline')
)


class _PipelineModule(_types.ModuleType):
    """Make monkeypatch.setattr(pipeline, name, value) reach code that moved to submodules.

    A function that moved keeps its own module globals, so a patch on the facade would be
    invisible to it. Forward the new value to every submodule whose global of that name is the
    same object as the facade's current one. Undo works because it also goes through setattr.
    """

    def __setattr__(self, name, value):
        old = self.__dict__.get(name, _MISSING)
        super().__setattr__(name, value)
        if old is _MISSING or name.startswith("__"):
            return
        for sub in _SUBMODULES:
            if sub.__dict__.get(name, _MISSING) is old:
                sub.__dict__[name] = value


_sys.modules[__name__].__class__ = _PipelineModule

