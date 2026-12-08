"""services.pipeline.smart_pipeline: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import os as _os
import httpx
import json
import re
import time
import uuid
from database import get_setting
from models.schemas import (
    ArchitectPlan,
    ChangeTarget,
    ChangeType,
    SurgicalAnalyzeResponse,
    SurgicalChange,
    SymbolInfo,
    SymbolMap,
    SymbolType,
)
from pathlib import Path
from services.grok_provider import (
    _is_grok_model,
    get_grok_client,
)
from services.prompt_cache import claude_system_blocks
from typing import Optional
from .common import (
    AsyncAnthropic,
    HAS_GOOGLE_GENAI,
    HISTORY_WINDOW,
    SYMBOL_FOCUS_WINDOW,
    TEXT_SEARCH_WINDOW,
    _DEFAULT_ARCH_MODEL,
    _dlog,
    _google_genai,
    _google_types,
    _sse_line,
    logger,
    parser,
)
from .file_context import (
    _build_codebase_context_for_creator,
    _build_creator_user_msg,
    _extract_search_terms,
    _grep_relevant_sections,
    _react_grep_cache,
    _resolve_search_terms,
)
from .file_manifest import (
    _classify_session_files,
    _file_status_badge,
)
from .json_repair import (
    _extract_json_from_text,
    _repair_json,
)
from .llm_calls import (
    _chat_create,
    _extract_claude_text,
    _fit_correction_messages,
    _friendly_error,
    _gemini_metered,
    _get_anthropic_key,
    _get_client,
    _get_client_for_model,
    _get_gemini_key,
    _is_refusal_response,
    _iter_openai_stream_chunks,
    _record_ollama_stream_usage,
    _safe_claude_call,
    _safe_claude_call_sync,
    _should_use_ollama,
)
from .model_caps import (
    NO_TEMPERATURE_MODELS,
    REASONING_EFFORT_MODELS,
    _bounded_thinking_params,
    _claude_tool_choice_kwargs,
    _get_effort_kwargs,
    _get_thinking_kwargs,
    _is_claude_model,
    _is_gemini_model,
    _max_output_tokens,
    _supports_thinking,
)
from .prompts import (
    ARCHITECT_SYSTEM,
    CLAUDE_EDITOR_SYSTEM,
    FILE_CREATOR_SYSTEM,
    SURGEON_SYSTEM,
    SURGEON_TOOL_USE_SYSTEM,
    _DIAGNOSIS_KEYWORDS,
    _build_architect_system,
)
from .qa import (
    ComplianceTracker,
    _rescue_trailing_context,
    _run_qa_for_new_file,
    _run_tests_inline,
    run_qa_agent,
    run_qa_for_changes,
)
from .snippet_apply import (
    _compute_target_element,
    _make_diff,
)
from .tool_specs import (
    AGENTIC_TOOLS_V2,
    AGENTIC_TOOLS_V2_OPENAI,
    CORRECTION_TOOLS,
    CORRECTION_TOOLS_OPENAI,
    SURGEON_TOOLS_ANTHROPIC,
    SURGEON_TOOLS_OPENAI,
    _ARCH_SEARCH_TOOLS_EXT,
)

def run_architect(
    symbol_map: SymbolMap,
    user_request: str,
    file_content: str,
    model: Optional[str] = None,
    user_id: str = ""
) -> ArchitectPlan:
    """
    GPT-5 (Architect): reads symbol map + request → produces structured change plan.
    Never sees raw code — works from the symbol map for efficiency and accuracy.
    """
    arch_model = model or get_setting("architect_model", _DEFAULT_ARCH_MODEL)
    temp = float(get_setting("temperature_architect", "0.0"))
    client = _get_client_for_model(arch_model, user_id)

    # Build a compact symbol map summary (not the raw code)
    symbol_summary = []
    for sym in symbol_map.symbols:
        entry = f"  [{sym.symbol_type.value}] {sym.full_path}"
        if sym.signature:
            entry += f" — {sym.signature}"
        entry += f" (lines {sym.start_line}-{sym.end_line})"
        symbol_summary.append(entry)

    # Include first 200 lines of file for context (imports, top-level structure)
    file_preview_lines = file_content.splitlines()[:200]
    file_preview = "\n".join(file_preview_lines)
    if len(file_content.splitlines()) > 200:
        file_preview += f"\n... [{len(file_content.splitlines()) - 200} more lines]"

    user_msg = f"""FILE: {symbol_map.file_path}
LANGUAGE: {symbol_map.language}
TOTAL LINES: {symbol_map.total_lines}

SYMBOL MAP:
{chr(10).join(symbol_summary)}

IMPORTS:
{chr(10).join(symbol_map.imports[:30])}

FILE PREVIEW (first 200 lines):
{file_preview}

USER REQUEST:
{user_request}

Produce the surgical change plan as JSON."""

    response = _chat_create(client,
        model=arch_model,
        messages=[
            {"role": "system", "content": ARCHITECT_SYSTEM},
            {"role": "user", "content": user_msg}
        ],
        temperature=temp,
        response_format={"type": "json_object"}
    )

    raw = response.choices[0].message.content
    data = json.loads(raw)

    # Parse and validate targets — only keep those that exist in symbol map
    valid_symbols = {sym.full_path for sym in symbol_map.symbols}
    valid_symbols.update({sym.name for sym in symbol_map.symbols})

    # Text-search assist: find quoted text from user request in the file
    _quoted_texts = re.findall(r"""['"](.+?)['"]""", user_request)
    _text_line_map = {}  # text -> line number where found
    file_lines = file_content.splitlines()
    for qt in _quoted_texts:
        if len(qt) >= 3:  # only meaningful text
            for i, line in enumerate(file_lines, 1):
                if qt.lower() in line.lower():
                    _text_line_map[qt] = i
                    break

    validated_targets = []
    for t in data.get("targets", []):
        target = ChangeTarget(
            symbol_path=t.get("symbol_path", ""),
            change_type=ChangeType(t.get("change_type", "modify")),
            description=t.get("description", ""),
            new_logic=t.get("new_logic", ""),
            dependencies=t.get("dependencies", []),
            confidence=t.get("confidence", 7),
            import_changes=t.get("import_changes", []),
            context_needs=t.get("context_needs", []),
            target_line=t.get("target_line"),  # v3.11.1
        )
        validated_targets.append(target)

    # Text-search redirection: if user mentioned specific text, verify it exists
    # in the targeted symbol. If not, redirect to the correct symbol or create a virtual one.
    if _text_line_map and validated_targets:
        for qt, target_line in _text_line_map.items():
            for i, target in enumerate(validated_targets):
                # Find the symbol this target points to
                matched_sym = None
                for sym in symbol_map.symbols:
                    if sym.full_path == target.symbol_path or sym.name == target.symbol_path:
                        matched_sym = sym
                        break
                if matched_sym and qt.lower() not in matched_sym.code.lower():
                    # The quoted text isn't in the targeted symbol — redirect!
                    # Find the narrowest symbol containing the target line
                    best_sym = None
                    best_size = float("inf")
                    for sym in symbol_map.symbols:
                        if sym.start_line <= target_line <= sym.end_line:
                            sym_size = sym.end_line - sym.start_line
                            if sym_size < best_size:
                                best_size = sym_size
                                best_sym = sym
                    if best_sym and best_sym.full_path != target.symbol_path:
                        validated_targets[i] = ChangeTarget(
                            symbol_path=best_sym.full_path,
                            change_type=target.change_type,
                            description=target.description,
                            new_logic=target.new_logic,
                            dependencies=target.dependencies,
                            confidence=target.confidence,
                            import_changes=target.import_changes,
                            context_needs=target.context_needs,
                            target_line=target.target_line,  # v3.11.1
                        )
                    elif not best_sym:
                        # No symbol contains this line — create a virtual window
                        total = len(file_lines)
                        win_start = max(1, target_line - 25)
                        win_end = min(total, target_line + 25)
                        win_code = "\n".join(file_lines[win_start - 1:win_end])
                        vname = f"_text_region_L{target_line}"
                        virtual_sym = SymbolInfo(
                            name=vname,
                            symbol_type=SymbolType.VARIABLE,
                            start_line=win_start,
                            end_line=win_end,
                            parent=None,
                            indentation=0,
                            code=win_code,
                            signature=f"text region around line {target_line}"
                        )
                        symbol_map.symbols.append(virtual_sym)
                        validated_targets[i] = ChangeTarget(
                            symbol_path=vname,
                            change_type=target.change_type,
                            description=target.description,
                            new_logic=target.new_logic,
                            dependencies=target.dependencies,
                            confidence=target.confidence,
                            import_changes=target.import_changes,
                            context_needs=target.context_needs,
                            target_line=target.target_line,  # v3.11.1
                        )

    # ── v3.11.1: Containment validation ──────────────────────────────────────
    # If the Architect named a symbol (e.g. hook "useCountUp") whose line range
    # does NOT contain target_line (e.g. L301), redirect to the symbol that
    # actually CONTAINS that line (e.g. "LoginPage" L124-506).
    # This catches LLM reasoning errors where a helper/hook is named instead of
    # the enclosing component, causing the Surgeon to operate on wrong code.
    for _cv_i, _cv_target in enumerate(validated_targets):
        if _cv_target.target_line is not None:
            _cv_sym = next(
                (s for s in symbol_map.symbols
                 if s.full_path == _cv_target.symbol_path or s.name == _cv_target.symbol_path),
                None
            )
            if _cv_sym and not (_cv_sym.start_line <= _cv_target.target_line <= _cv_sym.end_line):
                _cv_containing = next(
                    (s for s in symbol_map.symbols
                     if s.start_line <= _cv_target.target_line <= s.end_line),
                    None
                )
                if _cv_containing:
                    print(
                        f"[ARCHITECT] v3.11.1 containment fix: '{_cv_target.symbol_path}' "
                        f"(L{_cv_sym.start_line}–{_cv_sym.end_line}) does not contain "
                        f"target_line {_cv_target.target_line} → redirecting to "
                        f"'{_cv_containing.full_path}' (L{_cv_containing.start_line}–{_cv_containing.end_line})"
                    )
                    validated_targets[_cv_i] = ChangeTarget(
                        symbol_path=_cv_containing.full_path,
                        change_type=_cv_target.change_type,
                        description=_cv_target.description,
                        new_logic=_cv_target.new_logic,
                        dependencies=_cv_target.dependencies,
                        confidence=_cv_target.confidence,
                        import_changes=_cv_target.import_changes,
                        context_needs=_cv_target.context_needs,
                        surgeon_context=_cv_target.surgeon_context,
                        target_line=_cv_target.target_line,
                    )

    return ArchitectPlan(
        summary=data.get("summary", ""),
        targets=validated_targets,
        new_symbols_needed=data.get("new_symbols_needed", []),
        import_changes=data.get("import_changes", []),
        risks=data.get("risks", [])
    )


# ─── Script-injection safety helpers (v3.3.1) ────────────────────────────────

def _extract_new_js_code(symbol_code: str, new_code: str) -> str:
    """
    Extract genuinely new JavaScript added by the Surgeon (functions, arrow fns,
    const/let assignments that are new). Uses regex to avoid pulling in
    base64 garbage or truncated original lines.
    """
    import re as _re
    orig_fn_names = set(_re.findall(r'function\s+(\w+)', symbol_code))

    # Find new named functions
    fn_pattern = _re.compile(
        r'(?:^|\n)([ \t]*function\s+\w+\s*\([^)]*\)\s*\{[^}]*(?:\{[^}]*\}[^}]*)*\})',
        _re.MULTILINE | _re.DOTALL
    )
    new_fns = []
    for m in fn_pattern.finditer(new_code):
        body = m.group(1).strip()
        nm = _re.search(r'function\s+(\w+)', body)
        if nm and nm.group(1) not in orig_fn_names:
            new_fns.append(body)

    if new_fns:
        return "\n\n".join(new_fns)

    # Fallback: lines in new_code that aren't in original, filtered for JS-likeness
    orig_set = set(symbol_code.splitlines())
    fallback = [
        l for l in new_code.splitlines()
        if l.strip()
        and l not in orig_set
        and "</script>" not in l.lower()
        and len(l) < 300        # skip base64 blobs
        and not _re.search(r'[A-Za-z0-9+/]{50,}', l)  # skip base64 data
    ]
    return "\n".join(fallback)


def _is_script_injection_issue(symbol_code: str, new_code: str) -> tuple:
    """
    Detect whether the Surgeon truncated the window or fabricated a </script>.
    Returns (has_issue: bool, extracted_function: str).
    has_issue = True means we must use the safe INSERT path instead of REPLACE.
    """
    if not new_code:
        return False, ""

    orig_lines = symbol_code.splitlines()
    new_lines = new_code.splitlines()

    # Issue 1: Surgeon returned significantly fewer lines (truncation)
    is_truncation = len(new_lines) < len(orig_lines) * 0.75

    # Issue 2: Phantom </script> — new_code has more </script> occurrences than original
    orig_close = sum(1 for l in orig_lines if "</script>" in l.lower())
    new_close  = sum(1 for l in new_lines  if "</script>" in l.lower())
    is_phantom = new_close > orig_close

    if not (is_truncation or is_phantom):
        return False, ""

    extracted = _extract_new_js_code(symbol_code, new_code)
    if extracted:
        return True, extracted
    return False, ""


def _find_script_close_line(file_content: str, hint_line: int) -> str:
    """
    Find the line text of the </script> tag that closes the script block
    containing hint_line.  Searches FORWARD from hint_line.
    Returns the exact line string (with leading whitespace) so we can use it
    as insert_anchor in apply_change.
    """
    lines = file_content.splitlines()
    # Search forward from hint_line for </script>
    for i in range(hint_line, len(lines)):
        if "</script>" in lines[i].lower():
            return lines[i]
    # Fallback: search backward
    for i in range(hint_line - 1, -1, -1):
        if "</script>" in lines[i].lower():
            return lines[i]
    return "</script>"


# ─────────────────────────────────────────────────────────────────────────────

def _fetch_semantic_context(file_content: str, context_needs: list, symbol: "SymbolInfo") -> str:
    """
    Semantic context harvester — extracts specific code sections the Surgeon actually needs.

    Called by run_surgeon() when Architect specifies context_needs.
    Returns a formatted multi-section string to inject into the Surgeon prompt.
    Only returns sections OUTSIDE the symbol's own line range (no duplicates).

    Available context types:
      "style_block"        — full <style> tag or CSS-in-JS block
      "state_declarations" — all useState/useReducer/useRef declarations
      "hooks"              — all React hook call lines
      "css_vars"           — CSS custom property declarations (--var-name: value)
      "imports_block"      — full import section (comprehensive, beyond the 40-line header)
      "type_declarations"  — TypeScript interface/type definitions
      "constants"          — module-level const/let export declarations
    """
    if not context_needs:
        return ""

    all_lines = file_content.splitlines()
    sym_start = getattr(symbol, "start_line", 1)
    sym_end = getattr(symbol, "end_line", len(all_lines))
    sections: list = []

    def outside(lineno: int) -> bool:
        return lineno < sym_start or lineno > sym_end

    for need in context_needs:

        if need == "style_block":
            # Locate <style> block
            in_style = False
            style_lines: list = []
            style_start = -1
            for i, ln in enumerate(all_lines):
                if not in_style and re.search(r"<style[\s>]", ln):
                    in_style = True
                    style_start = i + 1
                    style_lines = [ln]
                elif in_style:
                    style_lines.append(ln)
                    if "</style>" in ln:
                        break
            if style_lines and style_start > 0 and outside(style_start):
                cap = 120
                body = style_lines[:cap]
                if len(style_lines) > cap:
                    body.append(f"  ... ({len(style_lines) - cap} more lines) ...")
                sections.append(
                    f"STYLE BLOCK (L{style_start}–L{style_start + len(style_lines) - 1})"
                    f" — reference only, match these exact colors/classes:\n"
                    + "\n".join(body)
                )

        elif need == "state_declarations":
            state_lines: list = []
            for i, ln in enumerate(all_lines):
                lineno = i + 1
                if outside(lineno) and re.search(r"\buse(?:State|Reducer|Ref)\s*[<(]", ln):
                    state_lines.append(f"  L{lineno}: {ln.rstrip()}")
            if state_lines:
                sections.append(
                    "STATE DECLARATIONS (reference only — all useState/useReducer/useRef in file):\n"
                    + "\n".join(state_lines[:40])
                )

        elif need == "hooks":
            hook_lines: list = []
            for i, ln in enumerate(all_lines):
                lineno = i + 1
                if outside(lineno) and re.search(r"\buse[A-Z]\w*\s*\(", ln):
                    hook_lines.append(f"  L{lineno}: {ln.rstrip()}")
            if hook_lines:
                sections.append(
                    "HOOK DECLARATIONS (reference only — all React hook calls):\n"
                    + "\n".join(hook_lines[:30])
                )

        elif need == "css_vars":
            css_lines: list = []
            for i, ln in enumerate(all_lines):
                lineno = i + 1
                if outside(lineno) and (re.search(r"--[\w-]+\s*:", ln) or "var(--" in ln):
                    css_lines.append(f"  L{lineno}: {ln.rstrip()}")
            if css_lines:
                sections.append(
                    "CSS CUSTOM PROPERTIES (reference only — use these exact variable names for colors/spacing):\n"
                    + "\n".join(css_lines[:50])
                )

        elif need == "imports_block":
            import_lines: list = []
            for i, ln in enumerate(all_lines):
                stripped = ln.strip()
                if stripped.startswith("import ") or stripped.startswith("from "):
                    import_lines.append(f"  L{i + 1}: {ln.rstrip()}")
                elif import_lines and not stripped:
                    pass  # blank line between imports — keep scanning
                elif import_lines:
                    break  # first non-import, non-blank line = end of block
            if import_lines:
                sections.append(
                    "IMPORTS BLOCK (reference only — full list of imports):\n"
                    + "\n".join(import_lines[:60])
                )

        elif need == "type_declarations":
            type_lines: list = []
            for i, ln in enumerate(all_lines):
                lineno = i + 1
                stripped = ln.strip()
                if outside(lineno) and re.match(
                    r"^(?:export\s+)?(?:interface|type)\s+[A-Z]", stripped
                ):
                    type_lines.append(f"  L{lineno}: {ln.rstrip()}")
            if type_lines:
                sections.append(
                    "TYPE DECLARATIONS (reference only — TypeScript interfaces and types):\n"
                    + "\n".join(type_lines[:40])
                )

        elif need == "constants":
            const_lines: list = []
            for i, ln in enumerate(all_lines):
                lineno = i + 1
                indent_len = len(ln) - len(ln.lstrip())
                stripped = ln.strip()
                if (outside(lineno)
                        and indent_len < 2
                        and re.match(r"^(?:export\s+)?const\s+[A-Z_]", stripped)):
                    const_lines.append(f"  L{lineno}: {ln.rstrip()}")
            if const_lines:
                sections.append(
                    "MODULE CONSTANTS (reference only — export const values):\n"
                    + "\n".join(const_lines[:30])
                )

    return "\n\n".join(sections)


def run_surgeon(
    symbol: SymbolInfo,
    target: ChangeTarget,
    file_content: str,
    model: Optional[str] = None,
    user_id: str = "",
    architect_risks: list = None,
    linter_feedback: list = None,    # linter error dicts — injected on compile-error retry
    extra_context: str = "",         # resolved surgeon_context from context_resolver
    qa_feedback: dict = None,        # QA verdict from previous attempt — injected on semantic retry
    forbid_noop: bool = False,       # if True, reject the empty "already correct" escape hatch
) -> tuple:
    """
    Surgeon: receives ONE code chunk + plan, returns search-and-replace operations.
    Returns (new_code, confidence, surgeon_notes, import_needed, operations).

    Claude (Architect) has already planned the change and specified exactly what context
    the Surgeon needs via surgeon_context. The pipeline resolves that context and passes
    it here as extra_context. GPT receives a complete brief and executes with precision.

    v3.4.0:  Returns JSON operations [{find, replace}].
    v3.10.0: extra_context injects Claude-resolved code; linter_feedback injects compile errors.
    v3.11.0: qa_feedback closes the coordination loop — when QA rejects an attempt, the
             Surgeon now sees the verdict on retry instead of receiving identical inputs.
    """
    client = _get_client(user_id)
    surg_model = model or get_setting("surgeon_model", "claude-sonnet-5")
    temp = float(get_setting("temperature_surgeon", "0.1"))
    client = _get_client_for_model(surg_model, user_id)

    # ── Symbol-proportional context window ───────────────────────────────────────────────
    # Window size = max(50, 40% of symbol size), capped at 300.
    # A 300-line component gets ~120 lines of surround; a 10-line function still gets ±50.
    # This replaces the old fixed ±50 constant.
    all_lines = file_content.splitlines()
    _symbol_lines = symbol.end_line - symbol.start_line + 1
    _window = min(max(50, int(_symbol_lines * 0.4)), 300)
    context_start = max(0, symbol.start_line - _window - 1)
    context_end = min(len(all_lines), symbol.end_line + _window)
    before_context = "\n".join(all_lines[context_start:symbol.start_line - 1])
    after_context = "\n".join(all_lines[symbol.end_line:context_end])

    # File header — top 40 lines (imports, key state) so Surgeon knows what's available
    # Only inject if the symbol doesn't already start near the top of the file
    _file_header = ""
    if symbol.start_line > 50:
        header_lines = all_lines[:40]
        _file_header = (
            "\nFILE HEADER (imports + key declarations — read-only, do NOT include in operations):\n"
            + "\n".join(header_lines) + "\n"
        )

    # Thread import_changes from Architect plan if present
    _import_hint = ""
    if target.import_changes:
        _import_hint = "\nREQUIRED IMPORT CHANGES (include in imports_needed):\n" + "\n".join(
            f"  {ic}" for ic in target.import_changes
        )

    # ── Architect-directed semantic context ───────────────────────────────────────────────
    # Architect specifies which OTHER file regions the Surgeon needs (e.g. style_block,
    # state_declarations). These are fetched by semantic TYPE — not by line proximity —
    # so a <style> block 200 lines away is still shown when the change needs it.
    _semantic_ctx = _fetch_semantic_context(file_content, target.context_needs or [], symbol)
    _semantic_section = (
        "\n\nSEMANTIC CONTEXT (requested by Architect — reference only; "
        "do NOT use these lines as find strings unless you are explicitly modifying that section):\n"
        + _semantic_ctx
    ) if _semantic_ctx else ""

    _risks_list = architect_risks or []
    _risks_block = "\n".join(f"- {r}" for r in _risks_list) if _risks_list else "(none — skip risk_verdicts)"

    # Build linter feedback block for retry attempts
    _linter_block = ""
    if linter_feedback:
        from services.linter_validator import format_feedback_block as _fmt_feedback, linter_tool_name as _ltool
        _sig_lower = (symbol.signature or "").lower()
        if any(ext in _sig_lower for ext in (".ts", ".tsx", ".js", ".jsx")):
            _tool_name = "tsc"
        elif ".py" in _sig_lower:
            _tool_name = "pyflakes"
        else:
            _tool_name = "tsc"
        _linter_block = "\n\n" + _fmt_feedback(linter_feedback, _tool_name)

    # Inject resolved extra_context (from context_resolver via surgeon_context plan)
    _extra_ctx_block = (
        f"\n\n{extra_context.strip()}"
        if extra_context and extra_context.strip()
        else ""
    )

    # ── v3.11.0: QA feedback block (the missing coordination link) ───────────
    # Previously the Surgeon retried with byte-identical inputs because QA's
    # verdict went only to the QA agent, never back to the Surgeon. Now we
    # surface the rejection so the Surgeon knows what to fix.
    _qa_feedback_block = ""
    if qa_feedback:
        _qa_lines: list = []
        _summary = (qa_feedback.get("summary") or "").strip()
        if _summary:
            _qa_lines.append(f"QA summary: {_summary[:300]}")
        _plan_dev = (qa_feedback.get("plan_deviation") or "").strip()
        if _plan_dev:
            _qa_lines.append(f"Plan deviation: {_plan_dev[:400]}")
        for _qk in ("import_issues", "type_errors", "logic_errors", "downstream_risks"):
            for _qi in (qa_feedback.get(_qk) or [])[:3]:
                _qa_lines.append(f"  - {_qk.replace('_', ' ')}: {str(_qi)[:200]}")
        # risk_verdicts is a list of dicts; surface blocked ones
        for _rv in (qa_feedback.get("risk_verdicts") or [])[:3]:
            if isinstance(_rv, dict) and _rv.get("status") in ("blocked", "warning"):
                _qa_lines.append(
                    f"  - {_rv.get('status', 'risk')}: "
                    f"{str(_rv.get('reason') or _rv.get('risk') or '')[:200]}"
                )
        if _qa_lines:
            _noop_clause = (
                "Do NOT emit the empty 'already correct' SEARCH/REPLACE block — "
                "QA has just rejected this exact code, so changes are required.\n"
                if forbid_noop else ""
            )
            _qa_feedback_block = (
                "\n\nPREVIOUS ATTEMPT WAS REJECTED BY QA. "
                "Re-read the CHANGE PLAN above and address EVERY item below in this attempt. "
                "Pay special attention to identifier names called out — those constants/"
                "tokens/symbols must be modified.\n"
                + _noop_clause
                + "\n".join(_qa_lines)
            )
            _dlog("surgeon_qa_feedback_injected",
                  symbol=symbol.name if symbol else "?",
                  feedback_len=len(_qa_feedback_block),
                  qa_lines_count=len(_qa_lines),
                  forbid_noop=forbid_noop,
                  summary=(qa_feedback.get("summary") or "")[:120])

    # For DELETE operations, new_logic is typically empty — make the instruction explicit
    # so the Surgeon doesn't misread "nothing to add" as "already correct".
    _ct_val = target.change_type.value if hasattr(target, "change_type") and target.change_type else "modify"

    # ── DETERMINISTIC DELETE for focused-window targets ──────────────────────────
    # When the Architect targeted a specific line inside a large context window
    # (symbol.name starts with _focused_L / _text_region_L / ends with _window),
    # the Surgeon cannot reliably identify which lines to delete — the window is too
    # large and the task description too vague.  Instead we extract the exact
    # declaration boundaries ourselves using brace-depth scanning and short-circuit
    # the LLM call entirely.  This is deterministic, zero-latency, and zero-hallucination.
    _is_focus_window = bool(
        symbol.name and (
            symbol.name.startswith("_focused_L")
            or symbol.name.startswith("_text_region_L")
            or symbol.name.endswith("_window")
        )
    )
    if _ct_val == "delete" and _is_focus_window and target.target_line and file_content:
        _fc_lines = file_content.splitlines()
        _tl0 = target.target_line - 1                    # 0-indexed
        if 0 <= _tl0 < len(_fc_lines):
            # Walk forward through the declaration using simple brace-depth counting.
            # Works for: object literals, function bodies, class declarations.
            # Single-line declarations (depth stays 0) are handled as a 1-line slice.
            _depth = sum(1 if c == "{" else -1 if c == "}" else 0 for c in _fc_lines[_tl0])
            _end0 = _tl0
            if _depth > 0:
                while _end0 + 1 < len(_fc_lines) and _depth > 0:
                    _end0 += 1
                    for c in _fc_lines[_end0]:
                        if c == "{":
                            _depth += 1
                        elif c == "}":
                            _depth -= 1
            # Absorb one trailing blank line so we don't leave a double-blank gap
            if _end0 + 1 < len(_fc_lines) and not _fc_lines[_end0 + 1].strip():
                _end0 += 1
            _find_text = "\n".join(_fc_lines[_tl0 : _end0 + 1])
            if _find_text and _find_text in symbol.code:
                import re as _re_det
                _new_sym = symbol.code.replace(_find_text, "", 1)
                # Collapse any triple-blank runs left behind
                _new_sym = _re_det.sub(r"\n{3,}", "\n\n", _new_sym)
                _det_ops = [{"find": _find_text, "replace": ""}]
                print(f"[SURGEON] Deterministic delete: removed L{target.target_line}–{_end0 + 1} ({_end0 - _tl0 + 1} lines)")
                return _new_sym, 9, [f"Deterministic delete at L{target.target_line}"], [], _det_ops

    if _ct_val == "delete":
        _new_logic_display = (
            "[DELETE OPERATION — remove the TARGET CODE lines shown below entirely from the file. "
            "Your SEARCH block must contain those exact lines; your REPLACE block must be completely empty. "
            "This is NOT 'already correct' — the TARGET CODE must be deleted.]"
        )
    else:
        _new_logic_display = target.new_logic

    user_msg = f"""CHANGE PLAN:
Type: {target.change_type.value}
Description: {target.description}
New logic required: {_new_logic_display}{_import_hint}{_file_header}{_semantic_section}{_linter_block}{_extra_ctx_block}{_qa_feedback_block}

CONTEXT BEFORE (read-only reference, do NOT include in operations):
{before_context}

TARGET CODE (lines {symbol.start_line}-{symbol.end_line}) -- your "find" text should come from here:
{symbol.code}

CONTEXT AFTER (read-only reference, do NOT include in operations):
{after_context}

Return SEARCH/REPLACE blocks ONLY. No JSON, no explanations outside blocks."""

    # ── Feature flag: tool_use vs text SEARCH/REPLACE ───────────────────────────
    _surgeon_raw = get_setting("surgeon_tool_use", "false")
    _use_tool_use = _surgeon_raw == "true"
    # NOTE: no session_id kwarg here — run_surgeon has no session_id in scope
    # (previously caused a guaranteed NameError on the non-streaming path).
    _dlog("flag_check_surgeon_tool_use",
          raw_value=_surgeon_raw, resolved=_use_tool_use,
          env_upper=_os.environ.get("SURGEON_TOOL_USE", "<not set>"),
          env_lower=_os.environ.get("surgeon_tool_use", "<not set>"),
          user_id=user_id)

    if _use_tool_use:
        # ── TOOL USE PATH (Phase 1) ─────────────────────────────────────────────
        # Claude/GPT call structured tools instead of writing free-text blocks.
        # Zero regex parsing. Zero tag recovery. Structured JSON from the SDK.
        _tu_user_msg = user_msg.replace(
            "Return SEARCH/REPLACE blocks ONLY. No JSON, no explanations outside blocks.",
            "Use the provided tools to make your changes. Do not output any text — only tool calls."
        )
        print(f"[SURGEON][TOOL_USE] Enabled — calling {surg_model} with structured tools")

        operations = []
        confidence = target.confidence
        surgeon_notes = []
        import_needed_lines = []

        _use_multi_turn = get_setting("multi_turn_surgeon", "false") == "true"

        _gpt_multi_turn_requested = _use_multi_turn and not _is_claude_model(surg_model)
        _gpt_multi_turn_surgeon_active = False
        if _gpt_multi_turn_requested:
            from services.gpt_correction import gpt_multi_turn_surgeon_enabled as _gpt_mt_enabled
            _gpt_multi_turn_surgeon_active = _gpt_mt_enabled(get_setting)
            if not _gpt_multi_turn_surgeon_active:
                _dlog("multi_turn_surgeon_gpt_disabled_by_flag", model=surg_model, user_id=user_id,
                      note="GPT multi-turn implemented but disabled by flag — using single-turn tool_use")

        if _is_claude_model(surg_model) and _use_multi_turn:
            # ── MULTI-TURN VERIFICATION PATH (Phase 3) ─────────────────────────
            # Claude makes edits one at a time, sees verification after each.
            # Eliminates old_code mismatch failures: if an edit doesn't match,
            # Claude sees the error + hint and can fix it on the next turn.
            # Max turns capped to prevent runaway conversations.
            _anthropic_key = _get_anthropic_key(user_id)
            from anthropic import Anthropic as _AnthropicSync
            _sync_aclient = _AnthropicSync(api_key=_anthropic_key)

            _mt_messages = [{"role": "user", "content": _tu_user_msg}]
            _mt_working_code = symbol.code    # in-memory working copy
            _MT_MAX_TURNS = 5                 # safety cap
            _mt_total_edits = 0
            _mt_failed_edits = 0
            _mt_turn = 0

            _dlog("surgeon_multi_turn_start",
                  session_id=getattr(target, '_session_id', ''),
                  user_id=user_id,
                  model=surg_model,
                  symbol=symbol.name,
                  symbol_lines=symbol.end_line - symbol.start_line + 1,
                  max_turns=_MT_MAX_TURNS,
                  forbid_noop=forbid_noop)

            for _mt_turn in range(_MT_MAX_TURNS):
                _mt_api_start = time.time()
                try:
                    _mt_resp = _safe_claude_call_sync(
                        _sync_aclient, model=surg_model,
                        desired_text_tokens=12000, thinking_budget=4000,
                        system=SURGEON_TOOL_USE_SYSTEM,
                        messages=_mt_messages,
                        tools=SURGEON_TOOLS_ANTHROPIC,
                    )
                except Exception as _mt_api_err:
                    print(f"[SURGEON][MULTI_TURN] API error on turn {_mt_turn+1}: {_mt_api_err}")
                    _dlog("surgeon_multi_turn_api_error",
                          turn=_mt_turn + 1,
                          error=str(_mt_api_err)[:500],
                          model=surg_model,
                          user_id=user_id,
                          ops_so_far=len(operations))
                    # Return whatever we have so far (graceful degradation)
                    if operations:
                        surgeon_notes.append(f"Multi-turn: API error on turn {_mt_turn+1}, returning {len(operations)} ops collected so far")
                        break
                    return symbol.code, 0, [f"Surgeon: multi-turn API error — {str(_mt_api_err)[:100]}"], [], []

                _mt_api_elapsed = time.time() - _mt_api_start
                _mt_stop = _mt_resp.stop_reason
                _mt_block_count = len(_mt_resp.content)

                print(f"[SURGEON][MULTI_TURN] Turn {_mt_turn+1}/{_MT_MAX_TURNS}: "
                      f"stop_reason={_mt_stop}, blocks={_mt_block_count}, "
                      f"latency={_mt_api_elapsed:.1f}s, ops_so_far={len(operations)}")

                # Process tool calls in this turn
                _mt_tool_results = []
                _mt_turn_had_noop = False

                for _blk in _mt_resp.content:
                    if _blk.type == "tool_use":
                        if _blk.name == "edit_code":
                            _old = _blk.input.get("old_code", "")
                            _new = _blk.input.get("new_code", "")
                            _mt_total_edits += 1

                            if _old and _old in _mt_working_code:
                                # ✅ Edit matches — apply in-memory
                                _mt_working_code = _mt_working_code.replace(_old, _new, 1)
                                operations.append({"find": _old, "replace": _new})

                                # Build verification context (±3 lines around edit)
                                _edit_pos = _mt_working_code.find(_new) if _new else 0
                                _ctx_lines = _mt_working_code.splitlines()
                                _edit_line = _mt_working_code[:max(0, _edit_pos)].count("\n") + 1
                                _ctx_start = max(0, _edit_line - 4)
                                _ctx_end = min(len(_ctx_lines), _edit_line + _new.count("\n") + 4)
                                _ctx_snippet = "\n".join(
                                    f"{_ctx_start + j + 1}: {l}"
                                    for j, l in enumerate(_ctx_lines[_ctx_start:_ctx_end])
                                )

                                _result_payload = {
                                    "success": True,
                                    "message": f"Edit applied successfully at line {_edit_line}",
                                    "lines_changed": _new.count("\n") + 1,
                                    "context": _ctx_snippet
                                }
                                _mt_tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": _blk.id,
                                    "content": json.dumps(_result_payload)
                                })

                                _dlog("surgeon_multi_turn_edit_ok",
                                      turn=_mt_turn + 1,
                                      edit_num=_mt_total_edits,
                                      edit_line=_edit_line,
                                      old_len=len(_old),
                                      new_len=len(_new),
                                      working_code_len=len(_mt_working_code),
                                      user_id=user_id)
                                print(f"[SURGEON][MULTI_TURN]   ✅ edit_code applied at L{_edit_line} "
                                      f"(old={len(_old)}→new={len(_new)} chars)")

                            else:
                                # ❌ old_code doesn't match — send error with hint
                                _mt_failed_edits += 1

                                # Find the closest matching line for a helpful hint
                                _hint_lines = []
                                _old_first_line = _old.strip().split("\n")[0] if _old.strip() else ""
                                if _old_first_line:
                                    for _hi, _hl in enumerate(_mt_working_code.splitlines(), 1):
                                        if _old_first_line.strip() in _hl.strip():
                                            _hint_lines.append(f"L{_hi}: {_hl.rstrip()}")
                                            if len(_hint_lines) >= 3:
                                                break

                                _err_payload = {
                                    "success": False,
                                    "error": "old_code not found in current file content. "
                                             "The text must match exactly, including indentation and whitespace.",
                                    "old_code_preview": _old[:200],
                                    "hint": f"Similar lines found: {'; '.join(_hint_lines)}" if _hint_lines else
                                            "No similar lines found. Try requesting the current file content."
                                }
                                _mt_tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": _blk.id,
                                    "content": json.dumps(_err_payload),
                                    "is_error": True
                                })

                                _dlog("surgeon_multi_turn_edit_fail",
                                      turn=_mt_turn + 1,
                                      edit_num=_mt_total_edits,
                                      old_code_len=len(_old),
                                      old_code_preview=_old[:300],
                                      hint_lines=_hint_lines,
                                      working_code_len=len(_mt_working_code),
                                      user_id=user_id)
                                print(f"[SURGEON][MULTI_TURN]   ❌ edit_code FAILED — old_code not found "
                                      f"(old={len(_old)} chars, hints={len(_hint_lines)})")

                        elif _blk.name == "replace_symbol":
                            _new = _blk.input.get("new_code", "")
                            operations.append({"find": _mt_working_code, "replace": _new})
                            _mt_working_code = _new
                            _mt_total_edits += 1

                            _mt_tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": _blk.id,
                                "content": json.dumps({
                                    "success": True,
                                    "message": f"Symbol fully replaced ({len(_new.splitlines())} lines)",
                                    "new_length": len(_new.splitlines())
                                })
                            })
                            _dlog("surgeon_multi_turn_replace_symbol",
                                  turn=_mt_turn + 1,
                                  new_len=len(_new),
                                  user_id=user_id)
                            print(f"[SURGEON][MULTI_TURN]   ✅ replace_symbol ({len(_new)} chars)")

                        elif _blk.name == "no_change_needed":
                            _reason = _blk.input.get("reason", "")
                            _mt_turn_had_noop = True
                            print(f"[SURGEON][MULTI_TURN]   no_change_needed: {_reason[:200]}")

                            if forbid_noop:
                                # QA rejected — force Claude to make real edits
                                _mt_tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": _blk.id,
                                    "content": json.dumps({
                                        "success": False,
                                        "error": "QA has rejected the current code. Changes ARE required. "
                                                 "Re-read the CHANGE PLAN and make the specified modifications."
                                    }),
                                    "is_error": True
                                })
                                _dlog("surgeon_multi_turn_noop_rejected",
                                      turn=_mt_turn + 1,
                                      reason=_reason[:300],
                                      user_id=user_id)
                            else:
                                # Legitimate noop — return immediately
                                _dlog("surgeon_multi_turn_noop_accepted",
                                      turn=_mt_turn + 1,
                                      reason=_reason[:300],
                                      user_id=user_id)
                                return symbol.code, 10, [f"Surgeon: already implemented — {_reason[:100]}"], [], []

                    elif _blk.type == "text":
                        print(f"[SURGEON][MULTI_TURN]   text block ({len(_blk.text)} chars)")

                # ── Turn exit conditions ──────────────────────────────────────
                # 1. end_turn with no pending tool results → Claude is done
                if _mt_stop == "end_turn":
                    _dlog("surgeon_multi_turn_end_turn",
                          turn=_mt_turn + 1,
                          total_ops=len(operations),
                          total_edits=_mt_total_edits,
                          failed_edits=_mt_failed_edits,
                          user_id=user_id)
                    print(f"[SURGEON][MULTI_TURN] end_turn on turn {_mt_turn+1} — done")
                    break

                # 2. No tool results to send back → nothing to continue with
                if not _mt_tool_results:
                    _dlog("surgeon_multi_turn_no_tools",
                          turn=_mt_turn + 1,
                          stop_reason=_mt_stop,
                          user_id=user_id)
                    print(f"[SURGEON][MULTI_TURN] No tool results on turn {_mt_turn+1} — done")
                    break

                # 3. All edits failed and this is the last turn → stop
                if _mt_turn >= _MT_MAX_TURNS - 1:
                    _dlog("surgeon_multi_turn_budget_exhausted",
                          turns_used=_mt_turn + 1,
                          total_ops=len(operations),
                          failed_edits=_mt_failed_edits,
                          user_id=user_id)
                    print(f"[SURGEON][MULTI_TURN] Budget exhausted after {_mt_turn+1} turns")
                    break

                # ── Continue conversation ─────────────────────────────────────
                # Convert response.content to serializable format for messages.
                # Preserve thinking blocks + signatures in original order —
                # Opus 5.5 / Fable 5.1 400 when a continued tool turn omits them.
                _mt_assistant_content = []
                for _blk in _mt_resp.content:
                    if _blk.type == "thinking":
                        _mt_assistant_content.append({
                            "type": "thinking",
                            "thinking": _blk.thinking,
                            "signature": getattr(_blk, "signature", ""),
                        })
                    elif _blk.type == "tool_use":
                        _mt_assistant_content.append({
                            "type": "tool_use",
                            "id": _blk.id,
                            "name": _blk.name,
                            "input": _blk.input
                        })
                    elif _blk.type == "text":
                        _mt_assistant_content.append({
                            "type": "text",
                            "text": _blk.text
                        })

                _mt_messages.append({"role": "assistant", "content": _mt_assistant_content})
                _mt_messages.append({"role": "user", "content": _mt_tool_results})

                print(f"[SURGEON][MULTI_TURN] Continuing → turn {_mt_turn+2} "
                      f"(msgs={len(_mt_messages)}, ops={len(operations)}, "
                      f"failed={_mt_failed_edits})")

            # ── Multi-turn summary ────────────────────────────────────────────
            _mt_final_turns = _mt_turn + 1
            _dlog("surgeon_multi_turn_complete",
                  turns_used=_mt_final_turns,
                  max_turns=_MT_MAX_TURNS,
                  total_ops=len(operations),
                  total_edits=_mt_total_edits,
                  failed_edits=_mt_failed_edits,
                  working_code_len=len(_mt_working_code),
                  original_code_len=len(symbol.code),
                  model=surg_model,
                  user_id=user_id)
            print(f"[SURGEON][MULTI_TURN] Complete: {len(operations)} ops in "
                  f"{_mt_final_turns} turn(s), {_mt_failed_edits} failed edits")

            if _mt_failed_edits > 0 and not operations:
                # All edits failed — return with confidence 0
                surgeon_notes.append(f"Multi-turn: {_mt_failed_edits} edit(s) failed, 0 succeeded")
                confidence = 0
            elif _mt_failed_edits > 0:
                surgeon_notes.append(f"Multi-turn: {_mt_failed_edits} edit(s) failed, {len(operations)} succeeded")

        elif _gpt_multi_turn_surgeon_active:
            # ── MULTI-TURN VERIFICATION PATH — GPT (Phase 4, new) ───────────────
            # GPT equivalent of the Claude multi-turn branch above. Same
            # per-edit verification-context / failed-edit-hint loop, using
            # OpenAI tool-calling instead of Anthropic tool_use. See
            # services/gpt_correction.py:run_gpt_multi_turn_surgeon for the
            # full implementation and rationale.
            from services.gpt_correction import run_gpt_multi_turn_surgeon
            _dlog("surgeon_multi_turn_gpt_dispatch", model=surg_model, user_id=user_id,
                  session_id=getattr(target, '_session_id', ''), forbid_noop=forbid_noop)
            _gpt_mt_result = run_gpt_multi_turn_surgeon(
                client, model=surg_model, user_msg=_tu_user_msg,
                symbol_code=symbol.code, forbid_noop=forbid_noop,
                chat_create=_chat_create, dlog=_dlog,
                surgeon_tool_use_system=SURGEON_TOOL_USE_SYSTEM,
                surgeon_tools_openai=SURGEON_TOOLS_OPENAI,
                session_id=getattr(target, '_session_id', ''), user_id=user_id,
            )
            if _gpt_mt_result.get("early_return") is not None:
                return _gpt_mt_result["early_return"]
            operations = _gpt_mt_result.get("operations", [])
            if _gpt_mt_result.get("confidence") is not None:
                confidence = _gpt_mt_result["confidence"]
            surgeon_notes.extend(_gpt_mt_result.get("notes", []))

        elif _is_claude_model(surg_model):
            # ── SINGLE-TURN TOOL USE (Phase 1 — unchanged) ──────────────────────
            _anthropic_key = _get_anthropic_key(user_id)
            from anthropic import Anthropic as _AnthropicSync
            _sync_aclient = _AnthropicSync(api_key=_anthropic_key)
            try:
                _dlog("surgeon_tool_use_call_config", model=surg_model,
                      wrapper="safe_claude_call_sync", user_id=user_id,
                      session_id=getattr(target, '_session_id', ''))
                _tu_resp = _safe_claude_call_sync(
                    _sync_aclient, model=surg_model,
                    desired_text_tokens=12000, thinking_budget=4000,
                    system=SURGEON_TOOL_USE_SYSTEM,
                    messages=[{"role": "user", "content": _tu_user_msg}],
                    tools=SURGEON_TOOLS_ANTHROPIC,
                )
                _tu_stop = _tu_resp.stop_reason
                print(f"[SURGEON][TOOL_USE] Claude response: stop_reason={_tu_stop}, "
                      f"content_blocks={len(_tu_resp.content)}")
                if _tu_stop == "max_tokens":
                    _dlog("surgeon_tool_use_truncated_refused",
                          model=surg_model,
                          stop_reason=_tu_stop,
                          user_id=user_id)
                    print("[SURGEON][TOOL_USE] Truncated at max_tokens — refusing partial tool input")
                    return symbol.code, 0, ["Surgeon: output truncated at token limit — no edit applied"], [], []
                for _blk in _tu_resp.content:
                    if _blk.type == "tool_use":
                        print(f"[SURGEON][TOOL_USE]   tool={_blk.name}, "
                              f"input_keys={list(_blk.input.keys()) if isinstance(_blk.input, dict) else '?'}")
                        if _blk.name == "edit_code":
                            _old = _blk.input.get("old_code", "")
                            _new = _blk.input.get("new_code", "")
                            operations.append({"find": _old, "replace": _new})
                        elif _blk.name == "replace_symbol":
                            _new = _blk.input.get("new_code", "")
                            operations.append({"find": symbol.code, "replace": _new})
                        elif _blk.name == "no_change_needed":
                            _reason = _blk.input.get("reason", "")
                            print(f"[SURGEON][TOOL_USE]   no_change_needed: {_reason[:200]}")
                            if forbid_noop:
                                print("[SURGEON][TOOL_USE] Rejected no_change_needed after QA failure")
                                return symbol.code, 0, ["Surgeon: refused noop after QA rejection"], [], []
                            return symbol.code, 10, [f"Surgeon: already implemented — {_reason[:100]}"], [], []
                    elif _blk.type == "text":
                        print(f"[SURGEON][TOOL_USE]   text block ({len(_blk.text)} chars) — ignored")
            except Exception as _tu_err:
                print(f"[SURGEON][TOOL_USE] Claude tool_use call failed: {_tu_err}")
                _dlog("surgeon_tool_use_error",
                      error=str(_tu_err)[:500],
                      model=surg_model,
                      user_id=user_id)
                return symbol.code, 0, [f"Surgeon: tool_use API error — {str(_tu_err)[:100]}"], [], []
        else:
            # GPT / OpenAI-compatible tool_use path
            try:
                _tu_resp = _chat_create(client,
                    model=surg_model,
                    messages=[
                        {"role": "system", "content": SURGEON_TOOL_USE_SYSTEM},
                        {"role": "user", "content": _tu_user_msg}
                    ],
                    temperature=temp,
                    tools=SURGEON_TOOLS_OPENAI,
                    tool_choice="required",  # docs: force >=1 tool call — text-only
                                             # replies would silently become noops
                )
                # Phase 1 guard: refuse output that stayed truncated after retry.
                # Partial tool_call JSON must never be parsed into operations.
                if getattr(_tu_resp, "_sai_truncated", False):
                    _dlog("surgeon_tool_use_truncated_refused",
                          model=surg_model, user_id=user_id)
                    print("[SURGEON][TOOL_USE] GPT output truncated after retry — refusing")
                    return symbol.code, 0, ["Surgeon: output truncated — retry"], [], []
                _tu_calls = _tu_resp.choices[0].message.tool_calls or []
                print(f"[SURGEON][TOOL_USE] GPT response: {len(_tu_calls)} tool call(s)")
                if not _tu_calls:
                    # Without this, zero tool calls fell through to operations=[]
                    # → confidence 10 → falsely reported "already correct".
                    _dlog("surgeon_tool_use_no_tool_calls",
                          model=surg_model, user_id=user_id,
                          finish_reason=getattr(_tu_resp.choices[0], "finish_reason", None))
                    print("[SURGEON][TOOL_USE] GPT returned no tool calls — refusing")
                    return symbol.code, 0, ["Surgeon: no tool calls returned — retry"], [], []
                for _tc in _tu_calls:
                    import json as _json_tu
                    try:
                        _tc_args = _json_tu.loads(_tc.function.arguments)
                    except Exception as _jpe:
                        print(f"[SURGEON][TOOL_USE] Failed to parse tool args: {_jpe}")
                        continue
                    print(f"[SURGEON][TOOL_USE]   tool={_tc.function.name}, "
                          f"arg_keys={list(_tc_args.keys())}")
                    if _tc.function.name == "edit_code":
                        _old = _tc_args.get("old_code", "")
                        _new = _tc_args.get("new_code", "")
                        operations.append({"find": _old, "replace": _new})
                    elif _tc.function.name == "replace_symbol":
                        _new = _tc_args.get("new_code", "")
                        operations.append({"find": symbol.code, "replace": _new})
                    elif _tc.function.name == "no_change_needed":
                        _reason = _tc_args.get("reason", "")
                        print(f"[SURGEON][TOOL_USE]   no_change_needed: {_reason[:200]}")
                        if forbid_noop:
                            print("[SURGEON][TOOL_USE] Rejected no_change_needed after QA failure")
                            return symbol.code, 0, ["Surgeon: refused noop after QA rejection"], [], []
                        return symbol.code, 10, [f"Surgeon: already implemented — {_reason[:100]}"], [], []
            except Exception as _tu_err:
                print(f"[SURGEON][TOOL_USE] GPT tool_use call failed: {_tu_err}")
                _dlog("surgeon_tool_use_error",
                      error=str(_tu_err)[:500],
                      model=surg_model,
                      user_id=user_id)
                return symbol.code, 0, [f"Surgeon: tool_use API error — {str(_tu_err)[:100]}"], [], []

        print(f"[SURGEON][TOOL_USE] Final: {len(operations)} operation(s) extracted")

        # Noop check: if QA rejected and all ops are empty, refuse
        if forbid_noop and operations:
            _all_empty = all(
                not (op.get("find", "") or "").strip() and not (op.get("replace", "") or "").strip()
                for op in operations
            )
            if _all_empty:
                print("[SURGEON][TOOL_USE] Rejected all-empty ops after QA failure")
                return symbol.code, 0, ["Surgeon: refused empty-block noop after QA rejection"], [], []

    else:
        # ── ORIGINAL TEXT PATH (unchanged) ───────────────────────────────────────

        if _is_claude_model(surg_model):
            # Claude Surgeon path — Anthropic SDK (OpenAI client cannot call Claude models)
            _anthropic_key = _get_anthropic_key(user_id)
            from anthropic import Anthropic as _AnthropicSync
            _sync_aclient = _AnthropicSync(api_key=_anthropic_key)
            from services.api_retry import api_call_with_retry
            # Thinking-config fix: adaptive models consume max_tokens for
            _dlog("surgeon_text_call_config", model=surg_model,
                  wrapper="safe_claude_call_sync", user_id=user_id)
            _claude_surgeon_resp = _safe_claude_call_sync(
                _sync_aclient, model=surg_model,
                desired_text_tokens=12000, thinking_budget=4000,
                system=SURGEON_SYSTEM,
                messages=[{"role": "user", "content": user_msg}],
            )
            raw = _extract_claude_text(_claude_surgeon_resp)
            # Truncation guard (mirrors the GPT _sai_truncated refusal below):
            # a max_tokens cut can leave zero complete SEARCH/REPLACE blocks,
            # and the raw-fallback would then apply the truncated text as a
            # FULL symbol replacement. Refuse and let the caller retry instead.
            if getattr(_claude_surgeon_resp, "stop_reason", None) == "max_tokens":
                _dlog("surgeon_claude_text_truncated_refused",
                      model=surg_model, raw_len=len(raw or ""), user_id=user_id)
                print("[SURGEON] Claude output truncated at max_tokens — refusing partial output")
                return symbol.code, 0, ["Surgeon: output truncated — retry"], [], []
        else:
            response = _chat_create(client,
                model=surg_model,
                messages=[
                    {"role": "system", "content": SURGEON_SYSTEM},
                    {"role": "user", "content": user_msg}
                ],
                temperature=temp
            )
            raw = response.choices[0].message.content
            # Phase 1 guard: _chat_create marks responses that stayed truncated
            # even after its budget-doubling retry. Parsing partial output here
            # risks writing half a symbol into the file — refuse instead.
            if getattr(response, "_sai_truncated", False):
                _dlog("surgeon_truncated_output_refused",
                      model=surg_model, raw_len=len(raw or ""), user_id=user_id)
                print("[SURGEON] Output truncated (finish_reason=length after retry) — refusing partial output")
                return symbol.code, 0, ["Surgeon: output truncated — retry"], [], []
            raw = raw or ""

        # Parse Aider-style SEARCH/REPLACE blocks
        operations = []
        confidence = target.confidence
        surgeon_notes = []
        import_needed_lines = []

        raw = raw.strip()

        # Already-correct shortcut — but if QA just rejected this exact code,
        # "already correct" is a lie. Force a retry instead of silently passing.
        if raw.startswith("ALREADY_CORRECT"):
            if forbid_noop:
                print("[SURGEON] Rejected ALREADY_CORRECT after QA failure — Surgeon must produce real edits")
                return symbol.code, 0, ["Surgeon: refused noop after QA rejection"], [], []
            return symbol.code, 10, ["Surgeon: already implemented"], [], []

        # Extract all <<<<<<< SEARCH / ======= / >>>>>>> REPLACE blocks
        _sr_pattern = re.compile(r"<{7} SEARCH\r?\n(.*?)\r?\n={7}\r?\n(.*?)\r?\n>{7} REPLACE", re.DOTALL)
        _matches = _sr_pattern.findall(raw)

        if not _matches:
            # If the raw output contains SEARCH/REPLACE markers the regex didn't match,
            # the Surgeon tried to use the format but produced malformed blocks.
            # NEVER inject raw output containing those markers — it would write
            # <<<<<<< SEARCH / ======= / >>>>>>> REPLACE directly into the file.
            _has_sr_markers = ("<<<<<<< SEARCH" in raw or ">>>>>>> REPLACE" in raw
                               or ("=======" in raw and "SEARCH" in raw))
            if _has_sr_markers:
                print("[SURGEON] Malformed SEARCH/REPLACE blocks detected — refusing raw fallback to avoid injecting markers")
                return symbol.code, 0, ["Surgeon: malformed SEARCH/REPLACE output — retry"], [], []
            # Safe: no markers present — treat whole raw as full symbol replacement
            print("[SURGEON] No SEARCH/REPLACE blocks found — using raw as full replacement")
            _clean = raw.strip("\n")
            if _clean:
                operations = [{"find": symbol.code, "replace": _clean}]
        else:
            for _find, _replace in _matches:
                operations.append({"find": _find, "replace": _replace})
            print(f"[SURGEON] Parsed {len(_matches)} SEARCH/REPLACE block(s)")

        # v3.11.0: If QA just rejected and Surgeon only produced empty blocks, refuse.
        # An empty SEARCH/REPLACE pair is the same noop escape hatch as ALREADY_CORRECT.
        if forbid_noop and operations:
            _all_empty = all(
                not (op.get("find", "") or "").strip() and not (op.get("replace", "") or "").strip()
                for op in operations
            )
            if _all_empty:
                print("[SURGEON] Rejected all-empty SEARCH/REPLACE after QA failure")
                return symbol.code, 0, ["Surgeon: refused empty-block noop after QA rejection"], [], []
    # ── Mechanical trailing-context rescue ──────────────────────────────────────────────
    # Must run BEFORE apply so QA + diff both see the corrected ops.
    # Detects 'find' strings that captured structural lines after the change target
    # (closing tags, sibling divs, next functions) and rescues them back into 'replace'.
    _ct_str = target.change_type.value if hasattr(target, "change_type") and target.change_type else "modify"
    operations = _rescue_trailing_context(operations, change_type=_ct_str)

    # ---- Compute new_code by applying operations to full file (same as apply path) ----
    # This guarantees QA/diff sees the same result the user would get after applying.
    _original_for_qa = symbol.code
    new_code = symbol.code
    try:
        if operations and file_content:
            from services.surgical_editor import apply_operations as _apply_ops
            ops_dicts = [{"find": op.get("find",""), "replace": op.get("replace","")} for op in operations]
            modified_file = _apply_ops(file_content, ops_dicts, hint_line=symbol.start_line)
            # Extract the window around the symbol for QA/diff
            # QA always gets the full original symbol vs full new symbol — no windowing.
            # Windowing by original end_line truncates the new code when the Surgeon
            # expands a small symbol (e.g. 2-line LiveDot → 60-line component).
            # Instead: apply ops directly to symbol.code to get the exact new symbol content.
            _original_for_qa = symbol.code
            _qa_code = symbol.code
            for _qa_op in ops_dicts:
                _qf = _qa_op.get("find", "")
                _qr = _qa_op.get("replace", "")
                if _qf and _qf in _qa_code:
                    _qa_code = _qa_code.replace(_qf, _qr, 1)
            new_code = _qa_code
            print(f"[MATCH] apply_operations OK: {len(operations)} ops, QA gets full symbol ({len(new_code)} chars)")
    except (ValueError, Exception) as _apply_err:
        # Operations couldn't be applied to full file — fall back to symbol.code matching
        print(f"[MATCH] apply_operations failed ({_apply_err}), falling back to symbol.code")
        _dlog("apply_operations_failed",
              error_type=type(_apply_err).__name__,
              error=str(_apply_err)[:300],
              op_count=len(operations),
              user_id=user_id)
        new_code = symbol.code
        for op in operations:
            find_text = op.get("find", "")
            replace_text = op.get("replace", "")
            if not find_text:
                continue
            idx = new_code.find(find_text)
            if idx != -1:
                new_code = new_code[:idx] + replace_text + new_code[idx + len(find_text):]
            else:
                # Try stripped match
                ft = find_text.strip()
                if ft:
                    for li, raw_line in enumerate(new_code.splitlines(keepends=True)):
                        if ft in raw_line.strip():
                            lines = new_code.splitlines(keepends=True)
                            indent = raw_line[:len(raw_line) - len(raw_line.lstrip())]
                            before = "".join(lines[:li])
                            after = "".join(lines[li + 1:])
                            new_code = before + indent + replace_text.lstrip() + "\n" + after
                            break

    # Store effective original for QA (Pydantic-safe)
    try:
        object.__setattr__(symbol, '_file_window_original', _original_for_qa)
    except Exception:
        pass

    # Confidence: empty operations = already correct
    if not operations:
        confidence = 10

    # Confidence reduction for suspicious results
    orig_line_count = len(symbol.code.splitlines())
    new_line_count = len(new_code.splitlines())
    if new_line_count < orig_line_count * 0.3:
        confidence = min(confidence, 5)

    return new_code, confidence, surgeon_notes, import_needed_lines, operations


# ---------------------------------------------------------------------------
# Helper: _build_claude_context
# ---------------------------------------------------------------------------

def _build_claude_context(
    symbol_map,
    file_content: str,
    file_path: str,
    user_request: str,
    project_memory: Optional[str] = None,
    search_results=None,
) -> str:
    """
    Build the context string to include in the Claude user message.

    Parameters
    ----------
    symbol_map      : SymbolMap from the AST parser
    file_content    : raw file text
    file_path       : path shown to Claude
    user_request    : the user's natural-language request
    project_memory  : optional project-level memory string
    search_results  : optional list of resolved search result dicts
    """
    lines = file_content.splitlines()
    total_lines = len(lines)

    # Determine language from extension
    ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else "unknown"
    lang_map = {
        "py": "Python", "js": "JavaScript", "jsx": "JavaScript (JSX)",
        "ts": "TypeScript", "tsx": "TypeScript (TSX)", "go": "Go",
        "rs": "Rust", "java": "Java", "rb": "Ruby", "php": "PHP",
        "cpp": "C++", "c": "C", "cs": "C#", "swift": "Swift",
        "kt": "Kotlin", "vue": "Vue", "html": "HTML", "css": "CSS",
        "scss": "SCSS", "json": "JSON", "yaml": "YAML", "yml": "YAML",
        "md": "Markdown",
    }
    language = lang_map.get(ext, ext.upper() if ext else "Unknown")

    parts = []

    # Header
    parts.append(f"FILE: {file_path}")
    parts.append(f"LANGUAGE: {language}")
    parts.append(f"TOTAL LINES: {total_lines}")
    parts.append("")

    # Symbol map
    parts.append("SYMBOL MAP:")
    if hasattr(symbol_map, "symbols") and symbol_map.symbols:
        for sym in symbol_map.symbols:
            sym_type = getattr(sym, "type", "symbol")
            sym_name = getattr(sym, "full_path", None) or getattr(sym, "name", "?")
            start = getattr(sym, "start_line", "?")
            end = getattr(sym, "end_line", "?")
            sig = getattr(sym, "signature", None)
            if sig:
                parts.append(f"  [{sym_type}] {sym_name} (lines {start}-{end}) — {sig}")
            else:
                parts.append(f"  [{sym_type}] {sym_name} (lines {start}-{end})")
    else:
        parts.append("  (no symbols found)")
    parts.append("")

    # Imports (up to 40 lines)
    import_lines = []
    for line in lines[:40]:
        stripped = line.strip()
        if (
            stripped.startswith("import ")
            or stripped.startswith("from ")
            or stripped.startswith("#include")
            or stripped.startswith("require(")
            or stripped.startswith("use ")
        ):
            import_lines.append(line)
        elif import_lines and not stripped:
            # blank line after imports — keep scanning
            pass
    if import_lines:
        parts.append("IMPORTS:")
        parts.extend(import_lines[:40])
        parts.append("")

    # File content
    if total_lines <= 400:
        parts.append("FILE CONTENT:")
        parts.append(file_content)
    else:
        parts.append("FILE CONTENT (partial — first 80 lines):")
        parts.append("\n".join(lines[:80]))
        parts.append("")
        # Grep relevant sections using the existing helper from pipeline.py
        try:
            grep_sections = _grep_relevant_sections(
                user_request, file_path, file_content, window=60, max_lines=200
            )
            if grep_sections:
                parts.append("RELEVANT SECTIONS (grep):")
                parts.append(grep_sections)
        except Exception as _grep_exc:
            # _build_claude_context has no user_id parameter — referencing it here
            # masked the real grep failure behind a NameError. Omit it.
            _dlog("grep_relevant_sections_failed",
                  error=str(_grep_exc)[:200])

    parts.append("")

    # Search results from previous rounds
    if search_results:
        for sr in search_results:
            term = sr.get("term", "")
            found = sr.get("found", False)
            code = sr.get("code", "")
            start = sr.get("start_line", "?")
            end = sr.get("end_line", "?")
            if found and code:
                parts.append(f"SYMBOL CODE REQUESTED:")
                parts.append(f"symbol: {term} (lines {start}-{end})")
                parts.append(code)
                parts.append("")
            else:
                parts.append(f"SYMBOL CODE REQUESTED: {term} — NOT FOUND in file")
                parts.append("")

    # Project memory
    if project_memory:
        parts.append("PROJECT MEMORY:")
        parts.append(project_memory)
        parts.append("")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Main entry point: analyze_and_plan_stream
# ---------------------------------------------------------------------------

async def analyze_and_plan_stream(
    file_path: str,
    file_content: str,
    user_request: str,
    session_id: Optional[str] = None,
    project_memory: Optional[str] = None,
    pinned_context: Optional[list] = None,
    user_id: str = "",
):
    """
    Claude-first async generator that replaces the old Architect+Surgeon pipeline.

    Yields SSE strings ("data: {...}\\n\\n").

    Flow:
      1. Parse file symbols
      2. Call Claude (streaming) with file context + user request
      3. Handle search loop (Claude may request more symbol code)
      4. Build SurgicalChange objects
      5. Run QA
      6. Yield final result
    """
    # Lazy imports from the parent pipeline module context
    # (these will be resolved at call time from the merged module namespace)
    import asyncio
    from models.schemas import SurgicalChange, SurgicalAnalyzeResponse, ArchitectPlan  # noqa: F401

    try:
        def sse(obj: dict) -> str:
            return _sse_line(obj)

        # ------------------------------------------------------------------
        # Step 1: Parse file
        # ------------------------------------------------------------------
        yield sse({"type": "progress", "content": "Parsing file structure..."})
        symbol_map = parser.parse(file_content, file_path)
        n_sym = len(symbol_map.symbols) if hasattr(symbol_map, "symbols") and symbol_map.symbols else 0

        # ------------------------------------------------------------------
        # Step 2: Get Anthropic key and model
        # ------------------------------------------------------------------
        # NOTE: architect_model must be resolved BEFORE the progress message below
        # references it — referencing it earlier caused a guaranteed
        # UnboundLocalError on the very first yield of every agent-mode run
        # (Python scoping: any assignment anywhere in the function makes the
        # name local to the whole function).
        architect_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)
        yield sse({"type": "progress", "content": f"Found {n_sym} symbols. {architect_model} is analyzing..."})
        _model_used = architect_model
        _agent_use_claude = _is_claude_model(architect_model)
        if _agent_use_claude:
            anthropic_key = _get_anthropic_key(user_id)
            aclient = AsyncAnthropic(api_key=anthropic_key)
        else:
            # Agent Mode's non-Claude branch built a raw OpenAI client here, so a
            # non-OpenAI OpenAI-compatible architect model (Grok — and, already
            # today, Gemini) would have been sent to api.openai.com with the
            # user's OpenAI key and an unknown model id. Grok is routed to xAI's
            # endpoint so Agent Mode actually works for it (rule: Grok gets the
            # same access GPT has). GPT behaviour is byte-identical — the
            # _get_client(user_id) call below is unchanged for every non-Grok
            # model. The equivalent Gemini mis-route is pre-existing and left
            # untouched (out of scope for this change).
            if _is_grok_model(architect_model):
                _dlog("agent_mode_grok_client", session_id=session_id,
                      user_id=user_id, model=architect_model)
                _agent_oai_client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
            else:
                _agent_oai_client = _get_client(user_id)
            anthropic_key = None  # may not have one
            try:
                anthropic_key = _get_anthropic_key(user_id)
            except Exception:
                pass  # GPT-only user — QA will fall back to GPT too
        _dlog("agent_mode_model_route", model=architect_model,
              use_claude=_agent_use_claude, user_id=user_id)

        # ------------------------------------------------------------------
        # Step 3: Search loop — Claude can request symbols via "search" intent
        # ------------------------------------------------------------------
        MAX_SEARCH_ROUNDS = 10
        search_results = []
        plan_data = None

        for round_num in range(MAX_SEARCH_ROUNDS + 1):
            context = _build_claude_context(
                symbol_map,
                file_content,
                file_path,
                user_request,
                project_memory=project_memory,
                search_results=search_results if search_results else None,
            )

            user_message = f"{context}\n\nUSER REQUEST:\n{user_request}"

            messages = [{"role": "user", "content": user_message}]

            model_kwargs = {
                "model": architect_model,
                "max_tokens": _max_output_tokens(architect_model),
                "system": claude_system_blocks(CLAUDE_EDITOR_SYSTEM),
                "messages": messages,
            }
            model_kwargs.update(_get_thinking_kwargs(architect_model, 8000))
            model_kwargs.update(_get_effort_kwargs(architect_model))

            full_text = ""

            if _agent_use_claude:
                in_thinking = False
                async with aclient.messages.stream(**model_kwargs) as stream:
                    async for event in stream:
                        event_type = getattr(event, "type", None)

                        if event_type == "content_block_start":
                            block = getattr(event, "content_block", None)
                            if block and getattr(block, "type", "") == "thinking":
                                in_thinking = True
                                yield sse({"type": "thinking_start", "content": ""})

                        elif event_type == "content_block_delta":
                            delta = getattr(event, "delta", None)
                            if delta:
                                thinking_chunk = getattr(delta, "thinking", None)
                                text_chunk = getattr(delta, "text", None)
                                if thinking_chunk:
                                    yield sse({"type": "thinking", "content": thinking_chunk})
                                elif text_chunk:
                                    full_text += text_chunk

                        elif event_type == "content_block_stop":
                            if in_thinking:
                                yield sse({"type": "thinking_end", "content": ""})
                                in_thinking = False

                # -- Agent Mode starvation detection + auto-retry ----------
                _dlog("agent_stream_done", model=architect_model,
                      round=round_num, text_len=len(full_text),
                      session_id=session_id, user_id=user_id)

                if not full_text.strip():
                    _retry_budget = 16_000
                    _retry_max = _bounded_thinking_params(
                        architect_model, _retry_budget
                    )["max_tokens"]
                    _dlog("agent_thinking_starvation_detected",
                          model=architect_model, original_budget=8000,
                          retry_budget=_retry_budget, retry_max=_retry_max,
                          round=round_num, session_id=session_id,
                          user_id=user_id)
                    yield sse({"type": "progress",
                               "content": "Re-analyzing with expanded capacity..."})

                    _retry_kwargs = {
                        "model": architect_model,
                        "max_tokens": _retry_max,
                        "system": claude_system_blocks(CLAUDE_EDITOR_SYSTEM),
                        "messages": messages,
                    }
                    _retry_kwargs.update(
                        _get_thinking_kwargs(architect_model, _retry_budget)
                    )
                    _retry_kwargs.update(_get_effort_kwargs(architect_model))

                    in_thinking = False
                    async with aclient.messages.stream(**_retry_kwargs) as stream:
                        async for event in stream:
                            event_type = getattr(event, "type", None)

                            if event_type == "content_block_start":
                                block = getattr(event, "content_block", None)
                                if block and getattr(block, "type", "") == "thinking":
                                    in_thinking = True
                                    yield sse({"type": "thinking_start",
                                               "content": ""})

                            elif event_type == "content_block_delta":
                                delta = getattr(event, "delta", None)
                                if delta:
                                    t_chunk = getattr(delta, "thinking", None)
                                    txt_chunk = getattr(delta, "text", None)
                                    if t_chunk:
                                        yield sse({"type": "thinking",
                                                   "content": t_chunk})
                                    elif txt_chunk:
                                        full_text += txt_chunk

                            elif event_type == "content_block_stop":
                                if in_thinking:
                                    yield sse({"type": "thinking_end",
                                               "content": ""})
                                    in_thinking = False

                    _dlog("agent_starvation_retry_done",
                          model=architect_model, retry_text_len=len(full_text),
                          round=round_num, session_id=session_id,
                          user_id=user_id)

                    if not full_text.strip():
                        _dlog("agent_starvation_final_fail",
                              model=architect_model, round=round_num,
                              session_id=session_id, user_id=user_id)
                # -- End starvation recovery -------------------------------
            else:
                # GPT path — blocking call, same prompt.
                # NOTE: _chat_create() already applies its own internal
                # truncation/empty-output retry for reasoning models (gpt5_hardening,
                # default ON — see services/gpt_reasoning.py:create_with_truncation_retry).
                # That inner retry is silent (no SSE progress, no agent_* dlog events),
                # so it does not give the user the same visible recovery Claude's
                # Agent-Mode branch gets. The block below adds a SECOND, user-visible
                # retry tier that only fires if full_text is STILL empty after the
                # inner retry already ran — same trigger condition and dlog naming as
                # the Claude branch above, so both providers are symmetric end-to-end.
                _agent_gpt_messages = [
                    {"role": "system", "content": CLAUDE_EDITOR_SYSTEM},
                    {"role": "user", "content": user_message},
                ]
                yield sse({"type": "progress", "content": f"Architect ({architect_model}) analyzing..."})
                _agent_oai_resp = await asyncio.to_thread(
                    lambda: _chat_create(
                        _agent_oai_client, architect_model,
                        messages=_agent_gpt_messages,
                        response_format={"type": "json_object"},
                        session_id=session_id or "",
                    )
                )
                full_text = _agent_oai_resp.choices[0].message.content or ""
                _dlog("agent_mode_gpt_search_response", model=architect_model,
                      round=round_num, response_len=len(full_text),
                      session_id=session_id, user_id=user_id)

                # -- Agent Mode starvation detection + auto-retry (GPT) --------
                if not full_text.strip():
                    from services.gpt_reasoning import RETRY_MAX_COMPLETION_TOKENS as _GPT_RETRY_BUDGET
                    _gpt_base_model = architect_model.split(":")[0].lower()
                    _dlog("agent_thinking_starvation_detected",
                          model=architect_model, original_budget=None,
                          retry_budget=_GPT_RETRY_BUDGET, retry_max=_GPT_RETRY_BUDGET,
                          round=round_num, session_id=session_id,
                          user_id=user_id)
                    yield sse({"type": "progress",
                               "content": "Re-analyzing with expanded capacity..."})

                    _gpt_retry_kwargs = {
                        "response_format": {"type": "json_object"},
                        "max_completion_tokens": _GPT_RETRY_BUDGET,
                    }
                    if _gpt_base_model in REASONING_EFFORT_MODELS:
                        _gpt_retry_kwargs["reasoning_effort"] = "high"

                    _agent_oai_retry_resp = await asyncio.to_thread(
                        lambda: _chat_create(
                            _agent_oai_client, architect_model,
                            messages=_agent_gpt_messages,
                            session_id=session_id or "",
                            **_gpt_retry_kwargs,
                        )
                    )
                    full_text = _agent_oai_retry_resp.choices[0].message.content or ""

                    _dlog("agent_starvation_retry_done",
                          model=architect_model, retry_text_len=len(full_text),
                          round=round_num, session_id=session_id,
                          user_id=user_id)

                    if not full_text.strip():
                        _dlog("agent_starvation_final_fail",
                              model=architect_model, round=round_num,
                              session_id=session_id, user_id=user_id)
                # -- End starvation recovery (GPT) ------------------------------

            # Parse JSON from response
            try:
                _raw_plan = _extract_json_from_text(full_text)
                plan_data = json.loads(_raw_plan) if isinstance(_raw_plan, str) else _raw_plan
            except (ValueError, json.JSONDecodeError) as parse_err:
                # NOTE: this used to hardcode "Claude" even when architect_model was
                # GPT — pre-existing bug found 2026-07-31 while adding the GPT
                # starvation-retry tier above, which makes this path reachable for
                # GPT users too (empty/unparseable response that survives the retry).
                _dlog("agent_mode_plan_parse_error", model=architect_model,
                      round=round_num, response_len=len(full_text),
                      error=str(parse_err)[:200], session_id=session_id,
                      user_id=user_id)
                yield sse({
                    "type": "error",
                    "content": (
                        f"{architect_model} returned unexpected output. Please try again.\n\n"
                        f"Detail: {str(parse_err)[:200]}"
                    ),
                })
                return

            intent = plan_data.get("intent", "edit")

            if intent == "search":
                terms = plan_data.get("search_terms", [])
                if not terms or round_num >= MAX_SEARCH_ROUNDS:
                    # Out of search budget — treat as needs_clarification
                    plan_data = {
                        "intent": "needs_clarification",
                        "clarification_response": plan_data.get(
                            "reasoning",
                            "I need more information to make this change. Could you tell me "
                            "the exact function name or paste the relevant code section?",
                        ),
                    }
                    break

                yield sse({"type": "progress", "content": f"Looking up: {', '.join(terms[:3])}..."})
                new_results = _resolve_search_terms(terms, symbol_map, file_content)
                search_results.extend(new_results)
                continue  # loop again with expanded search_results

            # Got a final (non-search) response
            break

        if plan_data is None:
            yield sse({"type": "error", "content": f"No response from {architect_model}. Please try again."})
            return

        intent = plan_data.get("intent", "edit")

        # ------------------------------------------------------------------
        # Handle chat / clarification intents
        # ------------------------------------------------------------------
        if intent in ("chat", "needs_clarification"):
            response_text = plan_data.get("chat_response") or plan_data.get(
                "clarification_response", ""
            )
            yield sse({"type": "chat", "content": response_text})
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        if intent != "edit":
            yield sse({"type": "error", "content": f"Unexpected intent '{intent}' from {architect_model}."})
            return

        # ------------------------------------------------------------------
        # Build SurgicalChange objects
        # ------------------------------------------------------------------
        changes_data = plan_data.get("changes", [])
        if not changes_data:
            response = plan_data.get(
                "reasoning", "No changes needed — the code already satisfies your request."
            )
            yield sse({"type": "chat", "content": response})
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        yield sse({"type": "progress", "content": f"Running QA on {len(changes_data)} change(s)..."})

        changes = []
        for ch in changes_data:
            symbol_path = ch.get("symbol_path", "")
            new_code = ch.get("new_code", "")
            description = ch.get("description", "")
            confidence = ch.get("confidence", 9)

            if not symbol_path or not new_code:
                continue

            # Find symbol in AST map — exact match first
            symbol = None
            for s in symbol_map.symbols:
                if getattr(s, "full_path", None) == symbol_path or getattr(s, "name", None) == symbol_path:
                    symbol = s
                    break

            if symbol is None:
                # Partial match fallback
                for s in symbol_map.symbols:
                    s_fp = getattr(s, "full_path", "") or ""
                    s_name = getattr(s, "name", "") or ""
                    if symbol_path in s_fp or s_name in symbol_path:
                        symbol = s
                        break

            if symbol is None:
                yield sse({
                    "type": "progress",
                    "content": f"Warning: symbol '{symbol_path}' not found in file map — skipping",
                })
                continue

            diff = _make_diff(symbol.code, new_code, symbol_path)
            _tgt, _repl = _compute_target_element(symbol.code, new_code)

            change = SurgicalChange(
                id=str(uuid.uuid4()),
                symbol=symbol,
                original_code=symbol.code,
                new_code=new_code,
                diff=diff,
                confidence=confidence,
                description=description,
                applied=False,
                # KEY: symbol.code is extracted directly from the file by the AST parser
                # so it is GUARANTEED to be an exact substring — always reliable.
                operations=[{"find": symbol.code, "replace": new_code}],
                target_element=_tgt,
                replacement=_repl,
            )
            changes.append(change)

        if not changes:
            yield sse({
                "type": "chat",
                "content": (
                    "I analyzed the file but couldn't map the change to a specific symbol. "
                    "Please re-upload the file and try again."
                ),
            })
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        # ------------------------------------------------------------------
        # QA check — structural + LLM, with retry loop
        # ------------------------------------------------------------------
        yield sse({"type": "progress", "content": "Running QA..."})

        # ── GPT-reliability instrumentation (bug: GPT path hangs at QA with 0 changes) ──
        # Cannot be proven from code alone — needs a live trace. Log QA entry so a
        # single live run reveals whether QA is invoked with an empty change set.
        _dlog("qa_entry_change_count",
              session_id=session_id, user_id=user_id,
              model=architect_model,
              num_changes=(len(changes) if changes else 0),
              file=(file_path or ""))

        qa = await run_qa_for_changes(changes, file_content, user_request, anthropic_key, architect_model, user_id=user_id)
        qa_risks = qa.get("risks", [])

        # Structural QA: deterministic checks for missing imports, etc.
        try:
            from services.structural_qa import run_structural_qa, has_blocking_issues as _sq_blocking, filter_preexisting_issues as _filter_sq_aps
        except ImportError:
            _sq_blocking = None
            _filter_sq_aps = None

        _sq_has_errors = False
        if _sq_blocking is not None:
            for _sq_ch in changes:
                _sq_new = getattr(_sq_ch, "new_code", "") or ""
                _sq_orig = getattr(_sq_ch, "original_code", "") or ""
                _sq_fname = file_path or ""
                _sq_issues = run_structural_qa(
                    _sq_new, _sq_orig, _sq_fname,
                    file_content=file_content or "",
                    all_changes=[
                        {"filename": file_path or "", "new_code": getattr(_c, "new_code", "") or ""}
                        for _c in changes
                    ],
                )
                # Filter out pre-existing issues (session d007eaf1 fix)
                _sq_raw_count = len(_sq_issues)
                if _filter_sq_aps is not None:
                    _sq_issues = _filter_sq_aps(
                        _sq_issues, _sq_orig, _sq_fname,
                        file_content=file_content or "",
                    )
                if _sq_raw_count != len(_sq_issues):
                    _dlog("aps_structural_qa_preexisting_filtered",
                          session_id=session_id,
                          raw_issues=_sq_raw_count,
                          after_filter=len(_sq_issues),
                          file=_sq_fname,
                          user_id=user_id)
                if _sq_blocking(_sq_issues):
                    _sq_has_errors = True
                    _sq_msgs = [si["message"] for si in _sq_issues if si["severity"] == "error"]
                    # ── GPT-reliability instrumentation (bug: LLM QA false "safe" score) ──
                    # Cannot be proven from code alone — needs a live trace. Record the
                    # delta between what the LLM QA reported and what structural QA caught
                    # BEFORE the score is capped below.
                    _dlog("llm_qa_vs_structural_delta",
                          session_id=session_id, user_id=user_id,
                          model=architect_model,
                          llm_verdict=qa.get("verdict"),
                          llm_score=qa.get("qa_score"),
                          structural_blocking_count=len(_sq_msgs),
                          structural_messages=_sq_msgs[:5],
                          file=_sq_fname)
                    qa["verdict"] = "blocked"
                    qa["qa_score"] = min(qa.get("qa_score", 10) or 10, 3)
                    qa_risks.extend([f"[STRUCTURAL] {m}" for m in _sq_msgs])
                    try:
                        from services.qa_provenance import append_structural_block_sources
                        append_structural_block_sources(
                            qa,
                            [si for si in _sq_issues if si.get("severity") == "error"],
                        )
                    except Exception:
                        pass
                    yield sse({"type": "progress",
                               "content": f"🔍 Structural QA: {len(_sq_msgs)} blocking issue(s) found"})

        # Retry loop: if QA blocked, send issues back to Claude for a fix
        _APS_MAX_RETRIES = 2
        _aps_verdict = qa.get("verdict", "safe")
        _aps_score   = qa.get("qa_score", 10) or 10
        _aps_blocked = (_aps_verdict == "blocked") or (_aps_score <= 7)

        if _aps_blocked:
            # ── GPT-reliability instrumentation (bug: correction loop timeout on large symbols) ──
            # Cannot be proven from code alone — needs a live trace. Record change count and
            # total edited-code size at correction entry so a timeout can be correlated to symbol size.
            _dlog("aps_correction_loop_entry",
                  session_id=session_id, user_id=user_id,
                  model=architect_model,
                  num_changes=(len(changes) if changes else 0),
                  total_new_code_len=(sum(len(getattr(_c, "new_code", "") or "") for _c in changes) if changes else 0),
                  qa_verdict=_aps_verdict, qa_score=_aps_score)
            for _aps_attempt in range(_APS_MAX_RETRIES):
                yield sse({"type": "progress",
                           "content": f"🔁 Fixing blocked code — attempt {_aps_attempt + 1}/{_APS_MAX_RETRIES}..."})

                # Build feedback for Claude
                _fb_parts = [f"QA BLOCKED (score {qa.get('qa_score', '?')}/10):"]
                if qa.get("summary"):
                    _fb_parts.append(f"Summary: {qa['summary']}")
                for _fb_r in qa.get("risks", []):
                    _fb_parts.append(f"• {_fb_r}")
                for _fb_i in qa.get("issues", []):
                    _fb_parts.append(f"• {_fb_i}")
                _fb_text = "\n".join(_fb_parts)

                # Phase 4: tool_use vs free-text correction path
                _correction_raw = str(get_setting("correction_tool_use", "false")).lower()
                _use_correction_tool_use = _correction_raw == "true"
                _dlog("flag_check_correction_tool_use",
                      raw_value=_correction_raw, resolved=_use_correction_tool_use,
                      env_upper=_os.environ.get("CORRECTION_TOOL_USE", "<not set>"),
                      session_id=session_id, user_id=user_id)
                if _use_correction_tool_use:
                    # ── Multi-turn tool_use correction ──────────────────────────
                    try:
                        _dlog("correction_tool_use_start",
                              session_id=session_id, user_id=user_id,
                              attempt=_aps_attempt + 1,
                              qa_score=qa.get("qa_score"),
                              qa_verdict=qa.get("verdict"),
                              model=architect_model)
                        _corr_msgs = [
                            {"role": "user", "content": user_message},
                            {"role": "assistant", "content": full_text},
                            {"role": "user", "content": (
                                f"Your code changes were rejected by QA:\n\n{_fb_text}\n\n"
                                f"Fix all issues. Use submit_fix() for each corrected symbol. "
                                f"Use request_symbol_code() to see the current state of any symbol first. "
                                f"Call done_fixing() when all fixes are complete.\n\n"
                                f"The new_code must be COMPLETE — include all imports, all functions, nothing omitted."
                            )},
                        ]
                        _corr_changes = []
                        _CORR_MAX_TURNS = 5
                        _corr_done = False
                
                        for _corr_turn in range(_CORR_MAX_TURNS):
                            _dlog("correction_tool_use_turn",
                                  session_id=session_id, turn=_corr_turn + 1,
                                  msg_count=len(_corr_msgs),
                                  fixes_so_far=len(_corr_changes))
                            try:
                                if _agent_use_claude:
                                    _corr_resp = await _safe_claude_call(
                                        AsyncAnthropic(api_key=anthropic_key),
                                        model="claude-sonnet-5",
                                        desired_text_tokens=64000,
                                        system=CLAUDE_EDITOR_SYSTEM,
                                        messages=_fit_correction_messages(
                                            _corr_msgs, session_id=session_id, user_id=user_id),
                                        tools=CORRECTION_TOOLS,
                                        tool_choice={"type": "auto"},
                                    )
                                else:
                                    # GPT correction: structured tool_use (same tools as Claude)
                                    # Budget the payload so the full symbol + prior changes
                                    # survive (no blind 8k chop); clip head+tail only if huge.
                                    _corr_oai_msgs = _fit_correction_messages(
                                        [{"role": "system", "content": CLAUDE_EDITOR_SYSTEM}]
                                        + [
                                            {"role": m.get("role", "user"),
                                             "content": str(m.get("content", ""))}
                                            for m in _corr_msgs
                                            if isinstance(m.get("content"), str)
                                        ],
                                        session_id=session_id, user_id=user_id,
                                    )
                                    _corr_oai_resp = await asyncio.to_thread(
                                        lambda: _chat_create(
                                            _agent_oai_client, architect_model,
                                            messages=_corr_oai_msgs,
                                            tools=CORRECTION_TOOLS_OPENAI,
                                        )
                                    )
                                    _corr_oai_msg = _corr_oai_resp.choices[0].message
                                    _corr_oai_tcalls = _corr_oai_msg.tool_calls or []

                                    if not _corr_oai_tcalls:
                                        # No tool calls — try parsing text as JSON fallback
                                        _corr_text = (_corr_oai_msg.content or "").strip()
                                        _dlog("agent_mode_gpt_correction_no_tools_fallback",
                                              model=architect_model, text_len=len(_corr_text),
                                              session_id=session_id)
                                        try:
                                            _raw_corr = _extract_json_from_text(_corr_text)
                                            _corr_data = json.loads(_raw_corr) if isinstance(_raw_corr, str) else _raw_corr
                                            for _rc in (_corr_data.get("changes", []) or []):
                                                _rc_sp = _rc.get("symbol_path", "")
                                                _rc_nc = _rc.get("new_code", "")
                                                if _rc_sp and _rc_nc:
                                                    _fix_sym = None
                                                    for _s in symbol_map.symbols:
                                                        if getattr(_s, "full_path", None) == _rc_sp or getattr(_s, "name", None) == _rc_sp:
                                                            _fix_sym = _s
                                                            break
                                                    if _fix_sym:
                                                        _fix_diff = _make_diff(_fix_sym.code, _rc_nc, _rc_sp)
                                                        _fix_tgt, _fix_repl = _compute_target_element(_fix_sym.code, _rc_nc)
                                                        _corr_changes.append(SurgicalChange(
                                                            id=str(uuid.uuid4()),
                                                            symbol=_fix_sym,
                                                            original_code=_fix_sym.code,
                                                            new_code=_rc_nc,
                                                            diff=_fix_diff,
                                                            confidence=_rc.get("confidence", 9),
                                                            description=_rc.get("description", "GPT correction"),
                                                            applied=False,
                                                            operations=[{"find": _fix_sym.code, "replace": _rc_nc}],
                                                            target_element=_fix_tgt,
                                                            replacement=_fix_repl,
                                                        ))
                                        except Exception:
                                            pass
                                        _corr_done = True
                                        break

                                    # Process tool calls (OpenAI format)
                                    _corr_oai_tool_results = []
                                    for _cotc in _corr_oai_tcalls:
                                        _cotc_name = _cotc.function.name
                                        try:
                                            _cotc_input = json.loads(_cotc.function.arguments) if _cotc.function.arguments else {}
                                        except json.JSONDecodeError as _cotc_pe:
                                            # Bug class (verified via OpenAI community + industry reports):
                                            # malformed/truncated tool-call arguments JSON must NOT be
                                            # silently treated as an empty dict — that produces misleading
                                            # "not found"/"empty" tool results and the model never learns
                                            # its own JSON was invalid, so it repeats the same broken call.
                                            # Tell the model explicitly so it can resend valid JSON.
                                            _dlog("agent_mode_gpt_correction_args_json_error",
                                                  session_id=session_id, turn=_corr_turn + 1,
                                                  tool=_cotc_name, error=str(_cotc_pe)[:200],
                                                  raw=(_cotc.function.arguments or "")[:200])
                                            _corr_oai_tool_results.append({
                                                "role": "tool",
                                                "tool_call_id": _cotc.id,
                                                "content": json.dumps({
                                                    "error": f"Arguments for '{_cotc_name}' were not valid JSON: {_cotc_pe}",
                                                    # Include the model's own broken output (truncated), not just
                                                    # the parser error — per best-practice repair-prompt design,
                                                    # showing the exact malformed snippet lets the model spot its
                                                    # own specific mistake instead of blindly retrying the same way.
                                                    "your_call_was": (_cotc.function.arguments or "")[:300],
                                                    "hint": "Re-call this tool with corrected, properly escaped JSON arguments. This call did not run.",
                                                }),
                                            })
                                            continue

                                        if _cotc_name == "done_fixing":
                                            _corr_done = True
                                            _dlog("agent_mode_gpt_correction_done",
                                                  session_id=session_id, turn=_corr_turn + 1,
                                                  summary=_cotc_input.get("summary", ""),
                                                  total_fixes=len(_corr_changes))
                                            _corr_oai_tool_results.append({
                                                "role": "tool",
                                                "tool_call_id": _cotc.id,
                                                "content": json.dumps({"status": "ok"}),
                                            })
                                            break

                                        elif _cotc_name == "request_symbol_code":
                                            _req_sp = _cotc_input.get("symbol_path", "")
                                            _found_sym = None
                                            for _s in symbol_map.symbols:
                                                if getattr(_s, "full_path", None) == _req_sp or getattr(_s, "name", None) == _req_sp:
                                                    _found_sym = _s
                                                    break
                                            if not _found_sym:
                                                for _s in symbol_map.symbols:
                                                    if _req_sp in (getattr(_s, "full_path", "") or "") or (getattr(_s, "name", "") or "") in _req_sp:
                                                        _found_sym = _s
                                                        break
                                            if _found_sym:
                                                _corr_oai_tool_results.append({
                                                    "role": "tool",
                                                    "tool_call_id": _cotc.id,
                                                    "content": json.dumps({
                                                        "symbol_path": _found_sym.full_path,
                                                        "code": _found_sym.code,
                                                        "lines": len((_found_sym.code or "").splitlines())
                                                    }),
                                                })
                                            else:
                                                _available = [getattr(_s, "full_path", getattr(_s, "name", "?")) for _s in symbol_map.symbols[:20]]
                                                _corr_oai_tool_results.append({
                                                    "role": "tool",
                                                    "tool_call_id": _cotc.id,
                                                    "content": json.dumps({
                                                        "error": f"Symbol '{_req_sp}' not found",
                                                        "available_symbols": _available
                                                    }),
                                                })

                                        elif _cotc_name == "submit_fix":
                                            _fix_sp = _cotc_input.get("symbol_path", "")
                                            _fix_nc = _cotc_input.get("new_code", "")
                                            _fix_desc = _cotc_input.get("description", "")
                                            _fix_conf = _cotc_input.get("confidence", 9)

                                            _fix_sym = None
                                            for _s in symbol_map.symbols:
                                                if getattr(_s, "full_path", None) == _fix_sp or getattr(_s, "name", None) == _fix_sp:
                                                    _fix_sym = _s
                                                    break
                                            if not _fix_sym:
                                                for _s in symbol_map.symbols:
                                                    if _fix_sp in (getattr(_s, "full_path", "") or "") or (getattr(_s, "name", "") or "") in _fix_sp:
                                                        _fix_sym = _s
                                                        break

                                            if _fix_sym and _fix_nc:
                                                _fix_diff = _make_diff(_fix_sym.code, _fix_nc, _fix_sp)
                                                _fix_tgt, _fix_repl = _compute_target_element(_fix_sym.code, _fix_nc)
                                                _corr_changes.append(SurgicalChange(
                                                    id=str(uuid.uuid4()),
                                                    symbol=_fix_sym,
                                                    original_code=_fix_sym.code,
                                                    new_code=_fix_nc,
                                                    diff=_fix_diff,
                                                    confidence=_fix_conf,
                                                    description=_fix_desc,
                                                    applied=False,
                                                    operations=[{"find": _fix_sym.code, "replace": _fix_nc}],
                                                    target_element=_fix_tgt,
                                                    replacement=_fix_repl,
                                                ))
                                                _dlog("agent_mode_gpt_correction_fix_accepted",
                                                      session_id=session_id, symbol=_fix_sym.full_path,
                                                      new_code_lines=len(_fix_nc.splitlines()),
                                                      confidence=_fix_conf)
                                                _corr_oai_tool_results.append({
                                                    "role": "tool",
                                                    "tool_call_id": _cotc.id,
                                                    "content": json.dumps({
                                                        "status": "accepted",
                                                        "symbol": _fix_sym.full_path,
                                                        "new_code_lines": len(_fix_nc.splitlines())
                                                    }),
                                                })
                                            elif not _fix_sym:
                                                _available = [getattr(_s, "full_path", getattr(_s, "name", "?")) for _s in symbol_map.symbols[:20]]
                                                _corr_oai_tool_results.append({
                                                    "role": "tool",
                                                    "tool_call_id": _cotc.id,
                                                    "content": json.dumps({
                                                        "error": f"Symbol '{_fix_sp}' not found",
                                                        "available_symbols": _available
                                                    }),
                                                })
                                            else:
                                                _corr_oai_tool_results.append({
                                                    "role": "tool",
                                                    "tool_call_id": _cotc.id,
                                                    "content": json.dumps({"error": "new_code is empty"}),
                                                })

                                    # Check exit conditions
                                    if _corr_done:
                                        break
                                    if not _corr_oai_tool_results:
                                        _dlog("agent_mode_gpt_correction_no_tool_results",
                                              session_id=session_id, turn=_corr_turn + 1)
                                        break

                                    # Add assistant + tool results for next turn (OpenAI format)
                                    _corr_asst = {"role": "assistant", "content": _corr_oai_msg.content or None}
                                    _corr_asst["tool_calls"] = [
                                        {"id": tc.id, "type": "function",
                                         "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                        for tc in _corr_oai_tcalls
                                    ]
                                    _corr_oai_msgs.append(_corr_asst)
                                    _corr_oai_msgs.extend(_corr_oai_tool_results)

                                    _dlog("agent_mode_gpt_correction_tool_use",
                                          model=architect_model, turn=_corr_turn + 1,
                                          changes=len(_corr_changes),
                                          session_id=session_id)
                                    continue  # next correction turn
                            except Exception as _corr_api_err:
                                _dlog("correction_tool_use_api_error",
                                      session_id=session_id, turn=_corr_turn + 1,
                                      error_type=type(_corr_api_err).__name__,
                                      error=str(_corr_api_err)[:300],
                                      fixes_so_far=len(_corr_changes))
                                break
                
                            _tool_results = []
                
                            for _cblk in _corr_resp.content:
                                if not hasattr(_cblk, "type") or _cblk.type != "tool_use":
                                    continue
                
                                if _cblk.name == "done_fixing":
                                    _corr_done = True
                                    _dlog("correction_tool_use_done",
                                          session_id=session_id, turn=_corr_turn + 1,
                                          summary=(_cblk.input or {}).get("summary", ""),
                                          total_fixes=len(_corr_changes))
                                    _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                          "content": json.dumps({"status": "ok"})})
                                    break
                
                                elif _cblk.name == "request_symbol_code":
                                    _req_sp = (_cblk.input or {}).get("symbol_path", "")
                                    _found_sym = None
                                    for _s in symbol_map.symbols:
                                        if getattr(_s, "full_path", None) == _req_sp or getattr(_s, "name", None) == _req_sp:
                                            _found_sym = _s
                                            break
                                    if not _found_sym:
                                        for _s in symbol_map.symbols:
                                            if _req_sp in (getattr(_s, "full_path", "") or "") or (getattr(_s, "name", "") or "") in _req_sp:
                                                _found_sym = _s
                                                break
                                    if _found_sym:
                                        _dlog("correction_tool_use_symbol_requested",
                                              session_id=session_id, symbol=_found_sym.full_path,
                                              code_lines=len((_found_sym.code or "").splitlines()))
                                        _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                              "content": json.dumps({
                                                                  "symbol_path": _found_sym.full_path,
                                                                  "code": _found_sym.code,
                                                                  "lines": len((_found_sym.code or "").splitlines())
                                                              })})
                                    else:
                                        _available = [getattr(_s, "full_path", getattr(_s, "name", "?")) for _s in symbol_map.symbols[:20]]
                                        _dlog("correction_tool_use_symbol_not_found",
                                              session_id=session_id, requested=_req_sp,
                                              available_count=len(symbol_map.symbols))
                                        _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                              "content": json.dumps({
                                                                  "error": f"Symbol '{_req_sp}' not found",
                                                                  "available_symbols": _available
                                                              }), "is_error": True})
                
                                elif _cblk.name == "submit_fix":
                                    _fix_sp = (_cblk.input or {}).get("symbol_path", "")
                                    _fix_nc = (_cblk.input or {}).get("new_code", "")
                                    _fix_desc = (_cblk.input or {}).get("description", "")
                                    _fix_conf = (_cblk.input or {}).get("confidence", 9)
                
                                    # Symbol lookup — exact match first, then fuzzy
                                    _fix_sym = None
                                    for _s in symbol_map.symbols:
                                        if getattr(_s, "full_path", None) == _fix_sp or getattr(_s, "name", None) == _fix_sp:
                                            _fix_sym = _s
                                            break
                                    if not _fix_sym:
                                        for _s in symbol_map.symbols:
                                            if _fix_sp in (getattr(_s, "full_path", "") or "") or (getattr(_s, "name", "") or "") in _fix_sp:
                                                _fix_sym = _s
                                                break
                
                                    if _fix_sym and _fix_nc:
                                        _fix_diff = _make_diff(_fix_sym.code, _fix_nc, _fix_sp)
                                        _fix_tgt, _fix_repl = _compute_target_element(_fix_sym.code, _fix_nc)
                                        _corr_changes.append(SurgicalChange(
                                            id=str(uuid.uuid4()),
                                            symbol=_fix_sym,
                                            original_code=_fix_sym.code,
                                            new_code=_fix_nc,
                                            diff=_fix_diff,
                                            confidence=_fix_conf,
                                            description=_fix_desc,
                                            applied=False,
                                            operations=[{"find": _fix_sym.code, "replace": _fix_nc}],
                                            target_element=_fix_tgt,
                                            replacement=_fix_repl,
                                        ))
                                        _dlog("correction_tool_use_fix_accepted",
                                              session_id=session_id, symbol=_fix_sym.full_path,
                                              new_code_lines=len(_fix_nc.splitlines()),
                                              confidence=_fix_conf,
                                              description=_fix_desc[:80])
                                        _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                              "content": json.dumps({
                                                                  "status": "accepted",
                                                                  "symbol": _fix_sym.full_path,
                                                                  "new_code_lines": len(_fix_nc.splitlines())
                                                              })})
                                    elif not _fix_sym:
                                        _available = [getattr(_s, "full_path", getattr(_s, "name", "?")) for _s in symbol_map.symbols[:20]]
                                        _dlog("correction_tool_use_fix_symbol_not_found",
                                              session_id=session_id, requested=_fix_sp,
                                              available_count=len(symbol_map.symbols))
                                        _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                              "content": json.dumps({
                                                                  "error": f"Symbol '{_fix_sp}' not found. Use request_symbol_code to see available symbols.",
                                                                  "available_symbols": _available
                                                              }), "is_error": True})
                                    else:
                                        _dlog("correction_tool_use_fix_empty_code",
                                              session_id=session_id, symbol=_fix_sp)
                                        _tool_results.append({"type": "tool_result", "tool_use_id": _cblk.id,
                                                              "content": json.dumps({"error": "new_code is empty"}),
                                                              "is_error": True})
                
                            # Check exit conditions
                            if _corr_done:
                                break
                            if _corr_resp.stop_reason == "end_turn" and not _tool_results:
                                _dlog("correction_tool_use_end_turn_no_tools",
                                      session_id=session_id, turn=_corr_turn + 1)
                                break
                
                            # Continue conversation for next turn
                            if _tool_results:
                                _corr_msgs.append({"role": "assistant", "content": _corr_resp.content})
                                _corr_msgs.append({"role": "user", "content": _tool_results})
                            else:
                                _dlog("correction_tool_use_no_tool_results",
                                      session_id=session_id, turn=_corr_turn + 1,
                                      stop_reason=_corr_resp.stop_reason)
                                break
                
                        # Apply correction results
                        if _corr_changes:
                            changes = _corr_changes
                            _dlog("correction_tool_use_applying",
                                  session_id=session_id, num_fixes=len(_corr_changes))
                            # Re-run QA on the fix (pass prior qa as feedback so judge can verify fix)
                            qa = await run_qa_for_changes(changes, file_content, user_request, anthropic_key, architect_model, user_id=user_id, qa_feedback=qa)
                            qa_risks = qa.get("risks", [])
                            # Re-run structural QA
                            if _sq_blocking is not None:
                                _sq_still_bad = False
                                for _sq_ch2 in changes:
                                    _sq_n2 = getattr(_sq_ch2, "new_code", "") or ""
                                    _sq_o2 = getattr(_sq_ch2, "original_code", "") or ""
                                    _sq_i2 = run_structural_qa(
                                        _sq_n2, _sq_o2, file_path or "",
                                        file_content=file_content or "",
                                        all_changes=[
                                            {"filename": file_path or "", "new_code": getattr(_c, "new_code", "") or ""}
                                            for _c in changes
                                        ],
                                    )
                                    # Filter pre-existing (session d007eaf1 fix)
                                    _sq_i2_raw = len(_sq_i2)
                                    if _filter_sq_aps is not None:
                                        _sq_i2 = _filter_sq_aps(
                                            _sq_i2, _sq_o2, file_path or "",
                                            file_content=file_content or "",
                                        )
                                    if _sq_i2_raw != len(_sq_i2):
                                        _dlog("aps_rerun_tool_sq_preexisting_filtered",
                                              session_id=session_id,
                                              raw=_sq_i2_raw, after=len(_sq_i2),
                                              attempt=_aps_attempt + 1,
                                              user_id=user_id)
                                    if _sq_blocking(_sq_i2):
                                        _sq_still_bad = True
                                        _sq_m2 = [x["message"] for x in _sq_i2 if x["severity"] == "error"]
                                        qa["verdict"] = "blocked"
                                        qa["qa_score"] = min(qa.get("qa_score", 10) or 10, 3)
                                        qa_risks.extend([f"[STRUCTURAL] {m}" for m in _sq_m2])
                                        try:
                                            from services.qa_provenance import append_structural_block_sources
                                            append_structural_block_sources(
                                                qa,
                                                [x for x in _sq_i2 if x.get("severity") == "error"],
                                            )
                                        except Exception:
                                            pass
                                if not _sq_still_bad and qa.get("verdict") != "blocked":
                                    yield sse({"type": "progress",
                                               "content": f"✅ Retry {_aps_attempt + 1} passed QA (score: {qa.get('qa_score', '?')})"})
                                    break
                            elif qa.get("verdict") != "blocked" and (qa.get("qa_score", 0) or 0) >= 5:
                                yield sse({"type": "progress",
                                           "content": f"✅ Retry {_aps_attempt + 1} passed QA (score: {qa.get('qa_score', '?')})"})
                                break
                        else:
                            _dlog("correction_tool_use_no_fixes",
                                  session_id=session_id, attempt=_aps_attempt + 1)
                
                    except Exception as _corr_exc:
                        _dlog("correction_tool_use_failed",
                              session_id=session_id,
                              error_type=type(_corr_exc).__name__,
                              error=str(_corr_exc)[:300],
                              attempt=_aps_attempt + 1,
                              user_id=user_id)
                else:
                    # ── Existing free-text correction path ──────────────────────

                    try:
                        _retry_msgs = [
                            {"role": "user", "content": user_message},
                            {"role": "assistant", "content": full_text},
                            {"role": "user", "content": (
                                f"Your code changes were rejected by QA:\n\n{_fb_text}\n\n"
                                f"Please fix all issues and return the corrected JSON with the "
                                f"same structure (changes array with symbol_path, new_code, description, confidence). "
                                f"The new_code must be COMPLETE — include all imports, all functions, nothing omitted."
                            )},
                        ]
                        if _agent_use_claude:
                            _dlog("correction_retry_call_config",
                                  model="claude-sonnet-5",
                                  wrapper="safe_claude_call",
                                  session_id=session_id, user_id=user_id)
                            _retry_resp = await _safe_claude_call(
                                AsyncAnthropic(api_key=anthropic_key),
                                model="claude-sonnet-5",
                                desired_text_tokens=64000,
                                system=CLAUDE_EDITOR_SYSTEM,
                                messages=_retry_msgs,
                            )
                            _retry_text = "".join(
                                b.text for b in _retry_resp.content if hasattr(b, "text")
                            )
                        else:
                            # GPT free-text correction
                            # Budget the payload so the full symbol + prior changes survive
                            # (no blind 8k chop); clip head+tail only if pathologically huge.
                            _retry_oai_msgs = _fit_correction_messages(
                                [{"role": "system", "content": CLAUDE_EDITOR_SYSTEM}]
                                + [
                                    {"role": m.get("role", "user"),
                                     "content": str(m.get("content", ""))}
                                    for m in _retry_msgs
                                    if isinstance(m.get("content"), str)
                                ],
                                session_id=session_id, user_id=user_id,
                            )
                            _retry_oai_resp = await asyncio.to_thread(
                                lambda: _chat_create(
                                    _agent_oai_client, architect_model,
                                    messages=_retry_oai_msgs,
                                    response_format={"type": "json_object"},
                                )
                            )
                            _retry_text = _retry_oai_resp.choices[0].message.content or ""
                            _dlog("agent_mode_gpt_retry", model=architect_model,
                                  response_len=len(_retry_text), session_id=session_id)
                        _raw_retry = _extract_json_from_text(_retry_text)
                        _retry_data = json.loads(_raw_retry) if isinstance(_raw_retry, str) else _raw_retry
                        _retry_changes_data = _retry_data.get("changes", [])

                        if _retry_changes_data:
                            # Rebuild changes from retry
                            _new_changes = []
                            for _rc in _retry_changes_data:
                                _rc_sp = _rc.get("symbol_path", "")
                                _rc_nc = _rc.get("new_code", "")
                                _rc_desc = _rc.get("description", "")
                                _rc_conf = _rc.get("confidence", 9)
                                if not _rc_sp or not _rc_nc:
                                    continue
                                _rc_sym = None
                                for s in symbol_map.symbols:
                                    if getattr(s, "full_path", None) == _rc_sp or getattr(s, "name", None) == _rc_sp:
                                        _rc_sym = s
                                        break
                                if not _rc_sym:
                                    for s in symbol_map.symbols:
                                        if _rc_sp in (getattr(s, "full_path", "") or "") or (getattr(s, "name", "") or "") in _rc_sp:
                                            _rc_sym = s
                                            break
                                if not _rc_sym:
                                    continue
                                _rc_diff = _make_diff(_rc_sym.code, _rc_nc, _rc_sp)
                                _rc_tgt, _rc_repl = _compute_target_element(_rc_sym.code, _rc_nc)
                                _new_changes.append(SurgicalChange(
                                    id=str(uuid.uuid4()),
                                    symbol=_rc_sym,
                                    original_code=_rc_sym.code,
                                    new_code=_rc_nc,
                                    diff=_rc_diff,
                                    confidence=_rc_conf,
                                    description=_rc_desc,
                                    applied=False,
                                    operations=[{"find": _rc_sym.code, "replace": _rc_nc}],
                                    target_element=_rc_tgt,
                                    replacement=_rc_repl,
                                ))
                            if _new_changes:
                                changes = _new_changes
                                # Re-run QA on the fix (pass prior qa as feedback so judge can verify fix)
                                qa = await run_qa_for_changes(changes, file_content, user_request, anthropic_key, architect_model, user_id=user_id, qa_feedback=qa)
                                qa_risks = qa.get("risks", [])
                                # Re-run structural QA
                                if _sq_blocking is not None:
                                    _sq_still_bad = False
                                    for _sq_ch2 in changes:
                                        _sq_n2 = getattr(_sq_ch2, "new_code", "") or ""
                                        _sq_o2 = getattr(_sq_ch2, "original_code", "") or ""
                                        _sq_i2 = run_structural_qa(
                                        _sq_n2, _sq_o2, file_path or "",
                                        file_content=file_content or "",
                                        all_changes=[
                                            {"filename": file_path or "", "new_code": getattr(_c, "new_code", "") or ""}
                                            for _c in changes
                                        ],
                                    )
                                        # Filter pre-existing (session d007eaf1 fix)
                                        _sq_i2_raw = len(_sq_i2)
                                        if _filter_sq_aps is not None:
                                            _sq_i2 = _filter_sq_aps(
                                                _sq_i2, _sq_o2, file_path or "",
                                                file_content=file_content or "",
                                            )
                                        if _sq_i2_raw != len(_sq_i2):
                                            _dlog("aps_rerun_freetext_sq_preexisting_filtered",
                                                  session_id=session_id,
                                                  raw=_sq_i2_raw, after=len(_sq_i2),
                                                  attempt=_aps_attempt + 1,
                                                  user_id=user_id)
                                        if _sq_blocking(_sq_i2):
                                            _sq_still_bad = True
                                            _sq_m2 = [x["message"] for x in _sq_i2 if x["severity"] == "error"]
                                            qa["verdict"] = "blocked"
                                            qa["qa_score"] = min(qa.get("qa_score", 10) or 10, 3)
                                            qa_risks.extend([f"[STRUCTURAL] {m}" for m in _sq_m2])
                                            try:
                                                from services.qa_provenance import append_structural_block_sources
                                                append_structural_block_sources(
                                                    qa,
                                                    [x for x in _sq_i2 if x.get("severity") == "error"],
                                                )
                                            except Exception:
                                                pass
                                    if not _sq_still_bad and qa.get("verdict") != "blocked":
                                        yield sse({"type": "progress",
                                                   "content": f"✅ Retry {_aps_attempt + 1} passed QA (score: {qa.get('qa_score', '?')})"})
                                        break
                                elif qa.get("verdict") != "blocked" and (qa.get("qa_score", 0) or 0) >= 5:
                                    yield sse({"type": "progress",
                                               "content": f"✅ Retry {_aps_attempt + 1} passed QA (score: {qa.get('qa_score', '?')})"})
                                    break
                    except Exception as _retry_exc:
                        _dlog("auto_heal_retry_failed",
                              session_id=session_id,
                              error_type=type(_retry_exc).__name__,
                              error=str(_retry_exc)[:300],
                              user_id=user_id)

        # ------------------------------------------------------------------
        # Build final response object and yield
        # ------------------------------------------------------------------
        plan_obj = ArchitectPlan(
            summary=plan_data.get("summary", ""),
            targets=[],
            risks=plan_data.get("risks", []) + qa_risks,
        )

        result_obj = SurgicalAnalyzeResponse(
            session_id=session_id or str(uuid.uuid4()),
            plan=plan_obj,
            changes=changes,
            tokens_used=0,
        )

        yield sse({"type": "result", "content": result_obj.model_dump_json()})
        yield sse({"type": "done", "content": "", "model": _model_used})

    except Exception as e:
        yield f"data: {json.dumps({'type': 'error', 'content': _friendly_error(e)})}\n\n"


def analyze_multi_file(file_paths: list, file_contents: dict, user_request: str, session_id=None, user_id: str = ""):
    """
    Analyze multiple files and produce a coordinated change plan.
    The architect sees ALL symbol maps, then surgeons work per-file.
    """
    # Parse all files
    all_maps = {}
    for fp in file_paths:
        content = file_contents.get(fp, "")
        if content:
            all_maps[fp] = parser.parse(content, fp)

    # Build combined symbol summary for architect
    combined_summary = []
    for fp, smap in all_maps.items():
        combined_summary.append(f"\n### File: {fp}")
        for sym in smap.symbols:
            entry = f"  [{sym.symbol_type.value}] {sym.full_path}"
            if sym.signature:
                entry += f" — {sym.signature}"
            combined_summary.append(entry)

    # Single architect call for ALL files
    arch_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)
    # NOTE (Grok): `arch_model` is user-selectable, so an unguarded
    # `_get_client(user_id)` here would misroute a `grok-*` selection to
    # api.openai.com. Route Grok to xAI; GPT path is byte-identical.
    if _is_grok_model(arch_model):
        _dlog("multi_file_architect_grok_client", session_id=session_id,
              model=arch_model, user_id=user_id)
        client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
    else:
        client = _get_client(user_id)

    multi_user_msg = f"""MULTI-FILE ANALYSIS REQUEST

FILES AND SYMBOLS:
{chr(10).join(combined_summary)}

USER REQUEST:
{user_request}

Produce the surgical change plan. For each target, include the file_path field to indicate which file it belongs to.
Add "file_path" to each target object."""

    response = _chat_create(client,
        model=arch_model,
        messages=[
            {"role": "system", "content": ARCHITECT_SYSTEM + '\nIMPORTANT: Add "file_path" field to each target indicating which file the change belongs to.'},
            {"role": "user", "content": multi_user_msg}
        ],
        temperature=float(get_setting("temperature_architect", "0.0")),
        response_format={"type": "json_object"}
    )

    raw = json.loads(response.choices[0].message.content)

    # Group changes by file
    changes_by_file = {}
    overall_summary = raw.get("summary", "")

    for t in raw.get("targets", []):
        fp = t.get("file_path", file_paths[0] if file_paths else "")
        if fp not in changes_by_file:
            changes_by_file[fp] = []

        target = ChangeTarget(
            symbol_path=t.get("symbol_path", ""),
            change_type=ChangeType(t.get("change_type", "modify")),
            description=t.get("description", ""),
            new_logic=t.get("new_logic", ""),
            dependencies=t.get("dependencies", []),
            confidence=t.get("confidence", 7),
            import_changes=t.get("import_changes", []),
            context_needs=t.get("context_needs", []),
        )
        changes_by_file[fp].append(target)

    # Run surgeon per file
    result_by_file = {}
    for fp, targets in changes_by_file.items():
        if fp not in all_maps:
            continue
        smap = all_maps[fp]
        content = file_contents.get(fp, "")
        changes = []

        for target in targets:
            symbol = None
            for sym in smap.symbols:
                if sym.full_path == target.symbol_path or sym.name == target.symbol_path:
                    symbol = sym
                    break
            if symbol is None:
                continue
            new_code, confidence, _surg_notes, _needed_imports, _operations = run_surgeon(symbol, target, content, user_id=user_id)
            diff = _make_diff(symbol.code, new_code, target.symbol_path)
            _tgt_elem, _replacement = _compute_target_element(symbol.code, new_code)

            # v3.3.1: detect script injection truncation / phantom </script>
            _inject_issue, _injected_fn = _is_script_injection_issue(symbol.code, new_code)
            _insert_mode2 = False
            _insert_anchor2 = None
            if _inject_issue and _injected_fn:
                _insert_anchor_line2 = _find_script_close_line(content, symbol.end_line)
                _insert_mode2 = True
                _insert_anchor2 = _insert_anchor_line2
                _tgt_elem = None
                _replacement = _injected_fn
                new_code = symbol.code

            changes.append(SurgicalChange(
                id=str(uuid.uuid4()),
                symbol=symbol,
                original_code=symbol.code,
                new_code=new_code if not _insert_mode2 else symbol.code + "\n" + _injected_fn,
                diff=diff,
                confidence=confidence,
                description=target.description,
                applied=False,
                target_element=_tgt_elem,
                replacement=_replacement,
                insert_mode=_insert_mode2,
                insert_anchor=_insert_anchor2
            ))

        result_by_file[fp] = SurgicalAnalyzeResponse(
            session_id=session_id or str(uuid.uuid4()),
            plan=ArchitectPlan(summary=overall_summary, targets=targets, risks=raw.get("risks", [])),
            changes=changes,
            tokens_used=0
        )

    return result_by_file, overall_summary


def run_impact_analysis(symbol_path: str, file_path: str, file_content: str, workspace_path: str = None):
    """
    Analyze what other code will be impacted if we change a given symbol.
    Scans other files in the workspace if workspace_path provided.
    """
    from models.schemas import ImpactResult, ImpactAnalysisResponse
    import os

    symbol_name = symbol_path.split(".")[-1]
    impacts = []

    # Scan workspace files for references
    search_paths = []
    if workspace_path and os.path.isdir(workspace_path):
        for root, dirs, files in os.walk(workspace_path):
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in ('node_modules', '__pycache__', '.venv', 'dist', 'build')]
            for fname in files:
                fp = os.path.join(root, fname)
                if fp != file_path and any(fname.endswith(ext) for ext in ['.py', '.js', '.ts', '.tsx', '.jsx', '.go', '.rs', '.java']):
                    search_paths.append(fp)

    for fp in search_paths[:50]:  # limit scan
        try:
            with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()

            if symbol_name in content:
                # Check type of reference
                if re.search(rf'import.*{re.escape(symbol_name)}', content):
                    impacts.append(ImpactResult(
                        symbol_path=symbol_path,
                        file_path=fp,
                        impact_type="imports",
                        description=f"Imports {symbol_name}"
                    ))
                elif re.search(rf'{re.escape(symbol_name)}\s*\(', content):
                    impacts.append(ImpactResult(
                        symbol_path=symbol_path,
                        file_path=fp,
                        impact_type="calls",
                        description=f"Calls {symbol_name}()"
                    ))
                else:
                    impacts.append(ImpactResult(
                        symbol_path=symbol_path,
                        file_path=fp,
                        impact_type="uses",
                        description=f"References {symbol_name}"
                    ))
        except Exception:
            pass

    risk = "low" if len(impacts) == 0 else "medium" if len(impacts) < 5 else "high"
    summary = f"Changing {symbol_name} affects {len(impacts)} other location(s)." if impacts else f"No external references found for {symbol_name}."

    return ImpactAnalysisResponse(
        target_symbol=symbol_path,
        impacts=impacts[:20],
        risk_level=risk,
        summary=summary
    )


def analyze_and_plan(
    file_path: str,
    file_content: str,
    user_request: str,
    session_id: Optional[str] = None,
    user_id: str = ""
) -> SurgicalAnalyzeResponse:
    """
    Full pipeline: parse → architect → surgeon → diff → response.
    """
    # Step 1: Parse symbol map
    symbol_map = parser.parse(file_content, file_path)

    # Step 2: Architect produces plan
    plan = run_architect(symbol_map, user_request, file_content, user_id=user_id)

    # Step 3: For each target, find symbol and run surgeon
    changes = []

    for target in plan.targets:
        # Find the symbol in the map
        symbol = None
        for sym in symbol_map.symbols:
            if sym.full_path == target.symbol_path or sym.name == target.symbol_path:
                symbol = sym
                break

        if symbol is None:
            # For ADD: find parent class and add new symbol there
            if target.change_type == ChangeType.ADD:
                parent_path = ".".join(target.symbol_path.split(".")[:-1])
                parent_symbol = None
                if parent_path:
                    for sym in symbol_map.symbols:
                        if sym.full_path == parent_path or sym.name == parent_path:
                            parent_symbol = sym
                            break
                if parent_symbol is not None:
                    new_code, confidence, _surg_notes, _needed_imports, _operations = run_surgeon(parent_symbol, target, file_content, user_id=user_id)
                    diff = _make_diff(parent_symbol.code, new_code, f"{target.symbol_path} (added to {parent_path})")
                    _tgt_elem, _replacement = _compute_target_element(parent_symbol.code, new_code)
                    # v3.3.1: injection guard
                    _inj_ns, _fn_ns = _is_script_injection_issue(parent_symbol.code, new_code)
                    _im_ns, _ia_ns = False, None
                    if _inj_ns and _fn_ns:
                        _ia_ns = _find_script_close_line(file_content, parent_symbol.end_line)
                        _im_ns = True
                        _tgt_elem = None
                        _replacement = _fn_ns
                        new_code = parent_symbol.code
                    change = SurgicalChange(
                        id=str(uuid.uuid4()),
                        symbol=parent_symbol,
                        original_code=parent_symbol.code,
                        new_code=new_code if not _im_ns else parent_symbol.code + "\n" + _fn_ns,
                        diff=diff,
                        confidence=confidence,
                        description=target.description,
                        applied=False,
                        target_element=_tgt_elem,
                        replacement=_replacement,
                        insert_mode=_im_ns,
                        insert_anchor=_ia_ns
                    )
                    changes.append(change)
            continue

        if target.change_type == ChangeType.DELETE:
            # Deletion: mark with empty code
            change = SurgicalChange(
                id=str(uuid.uuid4()),
                symbol=symbol,
                original_code=symbol.code,
                new_code="",
                diff=_make_diff(symbol.code, "", target.symbol_path),
                confidence=target.confidence,
                description=target.description,
                applied=False
            )
            changes.append(change)
            continue

        # Run surgeon to get replacement code
        new_code, confidence, _surg_notes, _needed_imports, _operations = run_surgeon(symbol, target, file_content, user_id=user_id)
        diff = _make_diff(symbol.code, new_code, target.symbol_path)
        _tgt_elem3, _replacement3 = _compute_target_element(symbol.code, new_code)

        # v3.3.1: detect script injection truncation / phantom </script>
        _inject_issue3, _injected_fn3 = _is_script_injection_issue(symbol.code, new_code)
        _insert_mode3 = False
        _insert_anchor3 = None
        if _inject_issue3 and _injected_fn3:
            _insert_anchor_line3 = _find_script_close_line(file_content, symbol.end_line)
            _insert_mode3 = True
            _insert_anchor3 = _insert_anchor_line3
            _tgt_elem3 = None
            _replacement3 = _injected_fn3
            new_code = symbol.code

        change = SurgicalChange(
            id=str(uuid.uuid4()),
            symbol=symbol,
            original_code=symbol.code,
            new_code=new_code if not _insert_mode3 else symbol.code + "\n" + _injected_fn3,
            diff=diff,
            confidence=confidence,
            description=target.description,
            applied=False,
            target_element=_tgt_elem3,
            replacement=_replacement3,
            insert_mode=_insert_mode3,
            insert_anchor=_insert_anchor3
        )
        changes.append(change)

    return SurgicalAnalyzeResponse(
        session_id=session_id or str(uuid.uuid4()),
        plan=plan,
        changes=changes,
        tokens_used=0
    )


async def run_file_creator(
    file_spec: dict,
    codebase_context: str,
    user_id: str = "",
) -> dict:
    """
    Claude writes a complete new file based on:
    - file_spec: {filename, description, based_on, content_guidance}
    - codebase_context: formatted symbol maps + key code patterns from session files

    Returns {filename, content, language, summary} or raises on failure.
    """
    creator_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)

    # Route based on user's model — respect GPT selection instead of overriding
    if not _is_claude_model(creator_model):
        # GPT / OpenAI / Grok path — use the user's chosen model.
        # NOTE (Grok): this non-Claude branch fires for a `grok-*` selection
        # too, so route Grok to xAI's endpoint; GPT path is byte-identical.
        if _is_grok_model(creator_model):
            _dlog("file_creator_grok_client", model=creator_model, user_id=user_id)
            client = get_grok_client(user_id, dlog=_dlog)
        else:
            client = _get_client(user_id)
        user_msg = _build_creator_user_msg(file_spec, codebase_context)
        _dlog("file_creator_gpt_path", model=creator_model, user_id=user_id)
        response = _chat_create(
            client, creator_model,
            messages=[
                {"role": "system", "content": FILE_CREATOR_SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
            temperature=0.2,
            response_format={"type": "json_object"},
        )
        raw = response.choices[0].message.content
        data = json.loads(raw)
        data["filename"] = file_spec.get("filename", data.get("filename", "new_file.ts"))
        return data

    # Claude path
    try:
        aclient = AsyncAnthropic(api_key=_get_anthropic_key(user_id))
    except Exception:
        # Fall back to OpenAI if no Anthropic key configured
        client = _get_client(user_id)
        user_msg = _build_creator_user_msg(file_spec, codebase_context)
        _dlog("file_creator_claude_no_key_fallback", user_id=user_id)
        response = _chat_create(
            client, "gpt-4.1",
            messages=[
                {"role": "system", "content": FILE_CREATOR_SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
            temperature=0.2,
            response_format={"type": "json_object"},
        )
        raw = response.choices[0].message.content
        data = json.loads(raw)
        data["filename"] = file_spec.get("filename", data.get("filename", "new_file.ts"))
        return data

    user_msg = _build_creator_user_msg(file_spec, codebase_context)

    # Thinking-config fix: adaptive models consume max_tokens for thinking + text
    _fc_think_kw = _get_thinking_kwargs(creator_model, 4000)
    _fc_effort_kw = _get_effort_kwargs(creator_model)
    response_chunks = []
    async with aclient.messages.stream(
        model=creator_model,
        max_tokens=16000,
        system=FILE_CREATOR_SYSTEM,
        messages=[{"role": "user", "content": user_msg}],
        **_fc_think_kw,
        **_fc_effort_kw,
    ) as stream:
        async for text in stream.text_stream:
            response_chunks.append(text)

    raw = "".join(response_chunks).strip()
    # Strip markdown fences if Claude wrapped it anyway
    if raw.startswith("```"):
        lines = raw.split("\n")
        raw = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

    data = json.loads(raw)
    # Ensure filename matches what was requested (Claude sometimes drifts)
    data["filename"] = file_spec.get("filename", data.get("filename", "new_file.ts"))
    return data


async def _run_claude_direct_rewrite(
    file_content: str,
    filename: str,
    change_description: str,
    new_logic: str,
    architect_plan: dict,
    anthropic_key: str,
    model: str,
) -> dict:
    """
    Size-based routing: when the change is a large/multi-region rewrite and the Surgeon
    is Claude, skip SEARCH/REPLACE entirely. Claude receives the FULL file and uses
    tool_use to output the COMPLETE new file — no truncation, no focused window needed.
    Returns {"new_file_content": str, "confidence": int, "notes": list}
    """
    import asyncio
    from anthropic import AsyncAnthropic as _DirectAnthropic
    _da_client = _DirectAnthropic(api_key=anthropic_key)

    _dr_tools = [{
        "name": "submit_file_rewrite",
        "description": (
            "Submit the COMPLETE rewritten file content. "
            "You MUST output every line from the first import to the last closing brace. "
            "No ellipsis, no truncation, no 'rest unchanged' comments."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "new_file_content": {
                    "type": "string",
                    "description": "The complete new file — every line from top to bottom"
                },
                "confidence": {
                    "type": "integer",
                    "description": "Confidence 1-10",
                    "minimum": 1,
                    "maximum": 10
                },
                "notes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Short notes about major changes made"
                }
            },
            "required": ["new_file_content", "confidence"]
        }
    }]

    _dr_system = (
        "You are a senior software engineer performing a large-scale code rewrite. "
        "You will receive the CURRENT file and a description of what must change. "
        "Output the COMPLETE new file using the submit_file_rewrite tool. "
        "CRITICAL: Output EVERY line. Do NOT skip, truncate, or use ellipsis. "
        "The file must be syntactically valid and complete."
    )

    _architect_risks = architect_plan.get("risks", [])
    _risks_block = "\n".join(f"- {r}" for r in _architect_risks) if _architect_risks else "(none)"

    _dr_user = (
        f"FILE: {filename}\n\n"
        f"CHANGE REQUIRED:\n{change_description}\n\n"
        f"{'ADDITIONAL DETAILS:\n' + new_logic + chr(10) * 2 if new_logic and new_logic.strip() else ''}"
        f"ARCHITECT RISKS TO ADDRESS:\n{_risks_block}\n\n"
        f"CURRENT FILE CONTENT ({len(file_content.splitlines())} lines):\n"
        f"```\n{file_content}\n```\n\n"
        f"Rewrite the file. Output the COMPLETE new file via submit_file_rewrite."
    )

    import time as _time_dr
    _dr_max_attempts = 3
    _dr_delay = 10  # seconds between 529 retries
    for _dr_attempt in range(_dr_max_attempts):
        try:
            # Thinking-config: explicit config for adaptive models
            _dr_think_kw = _get_thinking_kwargs(model, 4000)
            _dr_effort_kw = _get_effort_kwargs(model)
            _dr_tc_kw = _claude_tool_choice_kwargs(
                model, "submit_file_rewrite", _dr_tools)
            async with _da_client.messages.stream(
                model=model,
                max_tokens=_max_output_tokens(model),
                system=_dr_system,
                messages=[{"role": "user", "content": _dr_user}],
                **_dr_tc_kw,
                **_dr_think_kw,
                **_dr_effort_kw,
            ) as _dr_stream:
                _dr_resp = await _dr_stream.get_final_message()
            break  # success
        except Exception as _dr_e:
            _dr_msg = str(_dr_e)
            if ("529" in _dr_msg or "overloaded" in _dr_msg.lower()) and _dr_attempt < _dr_max_attempts - 1:
                print(f"[DIRECT_REWRITE] 529 overloaded (attempt {_dr_attempt+1}/{_dr_max_attempts}), retrying in {_dr_delay}s...")
                await asyncio.sleep(_dr_delay)
                _dr_delay = min(_dr_delay * 2, 60)
                continue
            raise  # non-529 or final attempt

    # ── Truncation gate: never parse partial tool input as a complete file ──
    _dr_stop = getattr(_dr_resp, "stop_reason", None)
    _dlog("direct_rewrite_stop_reason",
          stop_reason=_dr_stop,
          model=model,
          filename=filename,
          max_tokens=_max_output_tokens(model))
    if _dr_stop == "max_tokens":
        print(f"[DIRECT_REWRITE] TRUNCATED at max_tokens={_max_output_tokens(model)} — refusing partial file")
        _dlog("direct_rewrite_truncated_refused", model=model, filename=filename)
        raise RuntimeError(
            f"[DIRECT_REWRITE] Output truncated at {_max_output_tokens(model)} tokens — "
            f"file too large for a single-shot rewrite; no partial file was written"
        )

    if _is_refusal_response(_dr_resp):
        _dlog("direct_rewrite_refused", model=model, filename=filename)
        raise RuntimeError("[DIRECT_REWRITE] Claude declined the request (stop_reason=refusal)")

    for _blk in _dr_resp.content:
        if getattr(_blk, "type", None) == "tool_use" and getattr(_blk, "name", None) == "submit_file_rewrite":
            _inp = _blk.input if isinstance(_blk.input, dict) else {}
            return {
                "new_file_content": _inp.get("new_file_content", ""),
                "confidence": _inp.get("confidence", 8),
                "notes": _inp.get("notes", []),
            }

    raise RuntimeError("[DIRECT_REWRITE] Claude did not call submit_file_rewrite — check model/key")


async def _run_gpt_direct_rewrite(
    file_content: str,
    filename: str,
    change_description: str,
    new_logic: str,
    architect_plan: dict,
    user_id: str,
    model: str,
) -> dict:
    """
    GPT equivalent of _run_claude_direct_rewrite. Uses OpenAI tool_use to
    output the COMPLETE new file — mirrors the Claude path for feature parity.
    Returns {"new_file_content": str, "confidence": int, "notes": list}
    """
    # NOTE (Grok): `model` here is the caller's surgeon-model route
    # (`_surg_model_route = get_setting("surgeon_model", ...)`), reached via the
    # non-Claude `else` branch at the call site — so it can be a `grok-*` id.
    # An unguarded `_get_client(user_id)` would misroute it to api.openai.com.
    # Route Grok to xAI; GPT path is byte-identical.
    if _is_grok_model(model):
        _dlog("gpt_direct_rewrite_grok_client", model=model, user_id=user_id)
        client = get_grok_client(user_id, dlog=_dlog)
    else:
        client = _get_client(user_id)

    _dr_tools_oai = [{
        "type": "function",
        "function": {
            "name": "submit_file_rewrite",
            "description": (
                "Submit the COMPLETE rewritten file content. "
                "You MUST output every line from the first import to the last closing brace. "
                "No ellipsis, no truncation, no 'rest unchanged' comments."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "new_file_content": {
                        "type": "string",
                        "description": "The complete new file — every line from top to bottom"
                    },
                    "confidence": {
                        "type": "integer",
                        "description": "Confidence 1-10"
                    },
                    "notes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Short notes about major changes made"
                    }
                },
                "required": ["new_file_content", "confidence"]
            }
        }
    }]

    _dr_system = (
        "You are a senior software engineer performing a large-scale code rewrite. "
        "You will receive the CURRENT file and a description of what must change. "
        "Output the COMPLETE new file using the submit_file_rewrite tool. "
        "CRITICAL: Output EVERY line. Do NOT skip, truncate, or use ellipsis. "
        "The file must be syntactically valid and complete."
    )

    _architect_risks = architect_plan.get("risks", [])
    _risks_block = "\n".join(f"- {r}" for r in _architect_risks) if _architect_risks else "(none)"

    _dr_user = (
        f"FILE: {filename}\n\n"
        f"CHANGE REQUIRED:\n{change_description}\n\n"
        f"{'ADDITIONAL DETAILS:\n' + new_logic + chr(10) * 2 if new_logic and new_logic.strip() else ''}"
        f"ARCHITECT RISKS TO ADDRESS:\n{_risks_block}\n\n"
        f"CURRENT FILE CONTENT ({len(file_content.splitlines())} lines):\n"
        f"```\n{file_content}\n```\n\n"
        f"Rewrite the file. Output the COMPLETE new file via submit_file_rewrite."
    )

    _dlog("gpt_direct_rewrite_start", model=model, filename=filename,
          file_lines=len(file_content.splitlines()), user_id=user_id)

    response = _chat_create(
        client, model,
        messages=[
            {"role": "system", "content": _dr_system},
            {"role": "user", "content": _dr_user},
        ],
        tools=_dr_tools_oai,
        tool_choice={"type": "function", "function": {"name": "submit_file_rewrite"}},
    )

    # Truncation guard
    if getattr(response, "_sai_truncated", False):
        _dlog("gpt_direct_rewrite_truncated", model=model, filename=filename)
        raise RuntimeError(
            f"[GPT_DIRECT_REWRITE] Output truncated — file too large for single-shot rewrite"
        )

    # Parse tool_calls
    tool_calls = response.choices[0].message.tool_calls or []
    for _tc in tool_calls:
        if _tc.function.name == "submit_file_rewrite":
            import json as _json_dr
            _inp = _json_dr.loads(_tc.function.arguments)
            _dlog("gpt_direct_rewrite_success", model=model, filename=filename,
                  confidence=_inp.get("confidence", 0),
                  new_lines=len(_inp.get("new_file_content", "").splitlines()))
            return {
                "new_file_content": _inp.get("new_file_content", ""),
                "confidence": _inp.get("confidence", 8),
                "notes": _inp.get("notes", []),
            }

    _dlog("gpt_direct_rewrite_no_tool_call", model=model, filename=filename)
    raise RuntimeError("[GPT_DIRECT_REWRITE] GPT did not call submit_file_rewrite")


async def run_smart_pipeline_stream(
    session_files: list,
    user_request: str,
    conversation_history: list,
    session_id: str = None,
    project_memory: str = None,
    session_summary: str = "",
    user_id: str = "",
    steer_inbox=None,
):
    """
    v1.3 Smart pipeline: given uploaded session files + a request,
    auto-routes to surgical edit OR chat response.
    Yields SSE chunks.

    Chunk types:
    - {type: "progress", content: "status message"}
    - {type: "token", content: "text chunk"}  (for chat intent)
    - {type: "smart_result", content: JSON string}  (for edit intent)
    - {type: "done", content: ""}
    - {type: "error", content: "error message"}
    """
    import asyncio

    def sse(obj):
        return _sse_line(obj)

    run_id = str(uuid.uuid4())
    _model_used = ""
    compliance = ComplianceTracker(run_id=run_id, session_id=session_id or "", intent="unknown")

    try:
        # Detect create intent keywords in the request even before Architect runs.
        # This lets the pipeline skip the early-return for no-files when the user
        # is clearly asking to build/create something new from scratch.
        _CREATE_KEYWORDS = {
            "create", "build", "make", "generate", "scaffold", "new file",
            "new component", "new page", "new hook", "new service", "new module",
            "write a", "write me a", "add a new", "create a new",
            "spreadsheet", "excel", "csv", "xlsx",
        }
        _req_lower_pre = user_request.lower()
        _looks_like_create = any(kw in _req_lower_pre for kw in _CREATE_KEYWORDS)

        if not session_files and not _looks_like_create:
            # No files — pure chat mode, stream response
            compliance.set_intent("chat")
            compliance.mark("architect_routing", ran=True, output_summary="no-files pure chat")
            yield sse({"type": "progress", "content": "Thinking..."})
            chat_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)
            _model_used = chat_model
            system = """You are SurgicalAI, a world-class coding assistant. You help people build real software.

CRITICAL BEHAVIOR — SCOPE BEFORE YOU CODE:
When a user asks you to build something new (an app, a script, a feature), do NOT immediately dump a full code solution.
Instead, FIRST have a short scoping conversation:
1. Acknowledge what they want to build in 1 friendly sentence
2. Ask 1-2 smart clarifying questions to understand their needs (e.g., what platform, what data to track, any specific features they care about most)
3. ONLY after they answer, generate the code

EXCEPTION: If the user's request already has enough detail (they mention specific features, tech stack, or say "just make something simple"), you can skip straight to building.

When you DO generate code:
- Prefer single-file solutions for simplicity (HTML+JS, single Python script, etc.)
- Include clear instructions for how to run it — assume the user is NOT a developer
- End with "Want me to add X, Y, or Z?" to invite iteration


SPREADSHEET CREATION: If the user asks to create, generate, or export a spreadsheet, CSV, or Excel file,
tell them to upload any source files and you'll create the spreadsheet directly — no code needed.
You have built-in tools for generating downloadable CSV and Excel files.
Be warm, friendly, and encouraging. You're helping a person build something real."""
            if project_memory:
                system += f"\n\n## Project Memory\n{project_memory}"
            if session_summary:
                system += f"\n\n## Earlier Conversation Summary\n{session_summary}"
            msgs = [{"role": "system", "content": system}] + conversation_history[-HISTORY_WINDOW:] + [{"role": "user", "content": user_request}]

            if _is_claude_model(chat_model):
                # ── Claude streaming with extended thinking ──
                aclient = AsyncAnthropic(api_key=_get_anthropic_key(user_id))
                claude_msgs = conversation_history[-HISTORY_WINDOW:] + [{"role": "user", "content": user_request}]
                async with aclient.messages.stream(
                    model=chat_model,
                    max_tokens=_max_output_tokens(chat_model),
                    **_get_thinking_kwargs(chat_model, 10000),
                    **_get_effort_kwargs(chat_model),
                    system=system,
                    messages=claude_msgs,
                ) as astream:
                    current_block = None
                    async for event in astream:
                        if event.type == "content_block_start":
                            current_block = getattr(event.content_block, 'type', None)
                            if current_block == "thinking":
                                yield sse({"type": "thinking_start", "content": ""})
                        elif event.type == "content_block_delta":
                            if hasattr(event.delta, 'thinking'):
                                yield sse({"type": "thinking", "content": event.delta.thinking})
                            elif hasattr(event.delta, 'text'):
                                yield sse({"type": "token", "content": event.delta.text})
                        elif event.type == "content_block_stop":
                            if current_block == "thinking":
                                yield sse({"type": "thinking_end", "content": ""})
                yield sse({"type": "done", "content": "", "model": _model_used})
                return
            elif _is_gemini_model(chat_model) and HAS_GOOGLE_GENAI:
                # ── Gemini streaming with thinking blocks ──
                gemini_key = _get_gemini_key(user_id)
                gclient = _google_genai.Client(api_key=gemini_key)
                gemini_msgs = [
                    {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                    for m in msgs if m["role"] != "system"
                ]
                thinking_cfg = _google_types.ThinkingConfig(thinking_budget=10000) if _supports_thinking(chat_model) else None
                gcfg = _google_types.GenerateContentConfig(
                    system_instruction=system or None,
                    thinking_config=thinking_cfg,
                )
                in_thinking = False
                async for gchunk in _gemini_metered(await gclient.aio.models.generate_content_stream(
                    model=chat_model, contents=gemini_msgs, config=gcfg
                ), chat_model):
                    for gpart in (gchunk.candidates or [{}])[0].content.parts if (gchunk.candidates and gchunk.candidates[0].content) else []:
                        is_thought = getattr(gpart, "thought", False)
                        if is_thought:
                            if not in_thinking:
                                yield sse({"type": "thinking_start", "content": ""})
                                in_thinking = True
                            if gpart.text:
                                yield sse({"type": "thinking", "content": gpart.text})
                        else:
                            if in_thinking:
                                yield sse({"type": "thinking_end", "content": ""})
                                in_thinking = False
                            if gpart.text:
                                yield sse({"type": "token", "content": gpart.text})
                if in_thinking:
                    yield sse({"type": "thinking_end", "content": ""})
                yield sse({"type": "done", "content": "", "model": _model_used})
                return
            elif _should_use_ollama(chat_model):
                # ── Ollama streaming with <think> tag parsing ──
                from services.offline.offline_client import ollama_connect_url
                base_url = ollama_connect_url(get_setting("ollama_base_url", "http://localhost:11434"))
                ollama_model = chat_model.replace("ollama:", "") if chat_model.startswith("ollama:") else get_setting("ollama_model", "qwen2.5-coder:7b")
                in_thinking = False
                _last_ollama = None
                from services.offline.offline_client import ollama_request_options
                with httpx.stream(
                    "POST",
                    f"{base_url}/api/chat",
                    json={
                        "model": ollama_model,
                        "messages": msgs[-HISTORY_WINDOW:],
                        "stream": True,
                        **ollama_request_options(ollama_model),
                    },
                    timeout=120,
                ) as resp:
                    for line in resp.iter_lines():
                        if line:
                            try:
                                data = json.loads(line)
                                _last_ollama = data
                                token = data.get("message", {}).get("content", "")
                                while token:
                                    if not in_thinking:
                                        ts = token.find("<think>")
                                        if ts != -1:
                                            before = token[:ts]
                                            if before:
                                                yield sse({"type": "token", "content": before})
                                            yield sse({"type": "thinking_start", "content": ""})
                                            in_thinking = True
                                            token = token[ts + 7:]
                                        else:
                                            yield sse({"type": "token", "content": token})
                                            token = ""
                                    else:
                                        te = token.find("</think>")
                                        if te != -1:
                                            tc = token[:te]
                                            if tc:
                                                yield sse({"type": "thinking", "content": tc})
                                            yield sse({"type": "thinking_end", "content": ""})
                                            in_thinking = False
                                            token = token[te + 8:]
                                        else:
                                            yield sse({"type": "thinking", "content": token})
                                            token = ""
                            except Exception:
                                pass
                if in_thinking:
                    yield sse({"type": "thinking_end", "content": ""})
                _record_ollama_stream_usage(_last_ollama, chat_model)
                yield sse({"type": "done", "content": "", "model": _model_used})
                return

            # NOTE (Grok): fall-through non-Claude/Gemini/Ollama branch — a
            # `grok-*` `chat_model` reaches here, so route Grok to xAI's
            # endpoint; GPT path is byte-identical.
            if _is_grok_model(chat_model):
                _dlog("smart_pipeline_chat_grok_client", session_id=session_id,
                      model=chat_model, user_id=user_id)
                client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
            else:
                client = _get_client(user_id)
            stream = _chat_create(client, model=chat_model, messages=msgs, temperature=0.3, stream=True)
            for chunk in _iter_openai_stream_chunks(stream, model=chat_model,
                                                     session_id=session_id, user_id=user_id):
                delta = chunk.choices[0].delta
                if delta.content:
                    yield sse({"type": "token", "content": delta.content})
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        # Parse all session files
        yield sse({"type": "progress", "content": f"Reading {len(session_files)} file(s)..."})

        # ── Classify files: new vs unchanged vs modified ─────────────────
        _smart_file_statuses = _classify_session_files(
            session_id or "", session_files, conversation_history,
        )

        file_summaries = []
        symbol_maps_by_name = {}

        image_files = []  # files to be passed as vision content blocks

        for sf in session_files:
            fname = sf["filename"]
            content = sf["content"]
            file_type = sf.get("file_type", "code")

            # File status badge
            _sfs = _smart_file_statuses.get(fname, {})
            _sbadge = _file_status_badge(_sfs.get("status", "")) if _sfs else ""
            _sbadge_suffix = f"  {_sbadge}" if _sbadge else ""

            if file_type == "image":
                # Don't add to text summaries — will be passed as vision content block
                image_files.append(sf)
                file_summaries.append(f"FILE: {fname} [IMAGE — passed as visual context]{_sbadge_suffix}")
                symbol_maps_by_name[fname] = (None, sf)
                continue

            if file_type in ("pdf", "csv", "excel", "text"):
                # Data files (csv/excel) already row-capped at 200 rows —
                # show full markdown.  PDF/text stay conservative.
                _data_limit = 60_000 if file_type in ("csv", "excel") else 8_000
                preview = content[:_data_limit] + (f"\n... [{len(content) - _data_limit} more chars not shown]" if len(content) > _data_limit else "")
                file_summaries.append(
                    f"FILE: {fname} [{file_type.upper()}]{_sbadge_suffix}\nCONTENT:\n{preview}"
                )
                symbol_maps_by_name[fname] = (None, sf)
                continue

            try:
                smap = parser.parse(content, fname)
                symbol_maps_by_name[fname] = (smap, sf)
                # ── Full symbol index — all symbols, compact format ──────────
                # Showing all symbols costs ~45 chars each — negligible in a
                # 200k context. Claude needs the full map to navigate a large
                # file without keyword guessing.
                _PRIORITY_TYPES = {"function": 0, "method": 1, "class": 2, "variable": 3}
                _sorted_syms = sorted(
                    smap.symbols,
                    key=lambda s: (
                        _PRIORITY_TYPES.get(s.symbol_type.value, 9),
                        s.end_line - s.start_line,
                    )
                )
                _total_syms = len(smap.symbols)

                # For very large files (>500 symbols) show functions/classes only
                _show_syms = _sorted_syms
                _index_note = ""
                if _total_syms > 500:
                    _show_syms = [
                        s for s in _sorted_syms
                        if s.symbol_type.value in ("class", "function", "method", "arrow_function")
                    ]
                    _index_note = (
                        f"\n  [Showing {len(_show_syms)} functions/classes of {_total_syms} total. "
                        f"Use search to find any symbol by name.]"
                    )

                syms = []
                for s in _show_syms:
                    size = s.end_line - s.start_line + 1
                    flag = " ⚠️LARGE" if size > 500 else ""
                    syms.append(
                        f"  [{s.symbol_type.value}] {s.full_path:<45} "
                        f"L{s.start_line}–{s.end_line}  ({size}L){flag}"
                    )

                _sym_header = f"SYMBOL INDEX — SYMBOLS: ({_total_syms} total — full map):"
                _sym_index_footer = (
                    "\nTo fetch any symbol's full code: use search intent with its exact name."
                    "\nTo find something by content: use search intent with a keyword or string literal."
                )
                _file_summary = (
                    f"FILE: {fname} ({sf.get('lines', len(content.splitlines()))} lines, "
                    f"{sf.get('language', 'code')}){_sbadge_suffix}\n"
                    f"{_sym_header}\n"
                    + ("\n".join(syms) if syms else "  (no symbols parsed)")
                    + _index_note
                    + _sym_index_footer
                )

                # Initial grep: inject code preview for large files
                if _total_syms > 60:
                    _history_answer_terms = []
                    for _hm in reversed(conversation_history[-4:]):
                        if _hm.get("role") == "user":
                            _ans_text = str(_hm.get("content", ""))[:300]
                            if _ans_text.strip() and _ans_text.strip() != user_request.strip():
                                _history_answer_terms = _extract_search_terms(_ans_text)
                            break
                    _grep_hit = _grep_relevant_sections(
                        user_request, fname, content,
                        extra_terms=_history_answer_terms or None,
                    )
                    if _grep_hit:
                        _file_summary += _grep_hit
                file_summaries.append(_file_summary)
            except Exception as e:
                file_summaries.append(f"FILE: {fname} — could not parse: {e}")
                symbol_maps_by_name[fname] = (None, sf)

        compliance.mark("symbol_map_read", ran=True,
                        output_summary=f"{len([f for f in file_summaries if 'SYMBOL' in f])} files parsed with symbol maps")
        _large_file_count = sum(
            1 for fname, (smap, _sf) in symbol_maps_by_name.items()
            if smap and len(smap.symbols) > 60
        )
        _progress_msg = (
            f"Architect analyzing your request... (keyword search active on {_large_file_count} large file(s))"
            if _large_file_count else
            "Architect analyzing your request..."
        )
        yield sse({"type": "progress", "content": _progress_msg})

        # Build real conversation history turns for Claude (passed as actual message list)
        # This replaces the flat-text RECENT CONVERSATION block — Claude treats real turns as memory.
        _arch_history_msgs = []
        for _hmsg in conversation_history[-HISTORY_WINDOW:]:
            _hrole = _hmsg.get("role", "user")
            if _hrole not in ("user", "assistant"):
                _hrole = "user"
            _hcontent = str(_hmsg.get("content", ""))[:4000]
            if _hcontent.strip():
                _arch_history_msgs.append({"role": _hrole, "content": _hcontent})

        # context_msg = file summaries + current request (no longer embeds history as text)
        context_msg = f"""UPLOADED FILES:
{chr(10).join(file_summaries)}

USER REQUEST:
{user_request}"""

        if project_memory:
            context_msg = f"PROJECT MEMORY:\n{project_memory}\n\n" + context_msg
        if session_summary:
            context_msg = f"EARLIER CONVERSATION SUMMARY (compacted history before recent turns):\n{session_summary}\n\n" + context_msg

        arch_model = get_setting("architect_model", _DEFAULT_ARCH_MODEL)
        _model_used = arch_model

        # Detect if this is a diagnostic request — inject extra guidance if so
        _req_lower = user_request.lower()
        _is_diagnostic = any(kw in _req_lower for kw in _DIAGNOSIS_KEYWORDS)
        # Detect if session contains data files (CSV/Excel/text) for spreadsheet awareness
        _has_data_files = any(
            sf.get("file_type") in ("csv", "excel", "text")
            for sf in session_files
        )
        _architect_system = _build_architect_system(is_diagnostic=_is_diagnostic, session_id=session_id, has_data_files=_has_data_files)
        _dlog("architect_prompt_assembly",
              has_project_memory=bool(project_memory),
              project_memory_len=len(project_memory) if project_memory else 0,
              has_session_summary=bool(session_summary),
              is_diagnostic=_is_diagnostic,
              has_data_files=_has_data_files,
              total_system_len=len(_architect_system))

        if _is_claude_model(arch_model):
            # -- Claude Architect with ReAct agentic search loop --
            # Claude drives iterative grep searches until it has enough context.
            # Each "search" intent response triggers a grep + re-call (up to 4 rounds).
            aclient = AsyncAnthropic(api_key=_get_anthropic_key(user_id))


            _agentic_raw = get_setting("agentic_tool_use", "false").lower()
            _use_agentic_tools = _agentic_raw == "true"
            _dlog("flag_check_agentic_tool_use",
                  raw_value=_agentic_raw, resolved=_use_agentic_tools,
                  env_upper=_os.environ.get("AGENTIC_TOOL_USE", "<not set>"),
                  session_id=session_id, user_id=user_id,
                  extra_search_tools_loaded=len(_ARCH_SEARCH_TOOLS_EXT))
            _agentic_plan_set = False

            if _use_agentic_tools:
                # ── Phase 2: Tool-Use ReAct Loop ──────────────────────────────
                # Claude uses search_codebase/request_file tools for context
                # gathering and submit_plan for the final plan.
                # Eliminates: JSON fence stripping, _repair_json, brace matching,
                # chat_response regex salvage, intent=search JSON parsing.
                print(f"[AGENTIC][TOOL_USE] Enabled for session {session_id}")

                # Scale rounds by file size (same logic as legacy path)
                _tu_largest = max(
                    (sf_.get("lines", len(sf_.get("content", "").splitlines()))
                     for _, sf_ in symbol_maps_by_name.values()
                     if isinstance(sf_, dict)),
                    default=0,
                )
                if _tu_largest > 5000:
                    _TU_MAX_ROUNDS = 10
                elif _tu_largest > 1000:
                    _TU_MAX_ROUNDS = 8
                else:
                    _TU_MAX_ROUNDS = 6

                # Build initial user content (with images if present)
                if image_files:
                    _CLAUDE_VIS = {"image/jpeg", "image/png", "image/gif", "image/webp"}
                    _tu_user_content = [{"type": "text", "text": context_msg}]
                    for _iv_sf in image_files:
                        _iv_data = _iv_sf["content"]
                        if _iv_data.startswith("data:"):
                            _iv_parts = _iv_data.split(",", 1)
                            _iv_mt = _iv_parts[0].split(":")[1].split(";")[0]
                            _iv_b64 = _iv_parts[1]
                        else:
                            _iv_ext = Path(_iv_sf["filename"]).suffix.lower().lstrip(".")
                            _iv_mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg",
                                        "png": "image/png", "webp": "image/webp",
                                        "gif": "image/gif"}.get(_iv_ext, "image/png")
                            _iv_mt = _iv_mime
                            _iv_b64 = _iv_data
                        if _iv_mt in _CLAUDE_VIS:
                            # Annotate image with new/unchanged/modified status
                            _iv_fname = _iv_sf.get("filename", "unknown")
                            _iv_fs = _smart_file_statuses.get(_iv_fname, {})
                            _iv_badge = _file_status_badge(_iv_fs.get("status", "")) if _iv_fs else ""
                            if _iv_badge:
                                _tu_user_content.append({
                                    "type": "text",
                                    "text": f"[Image: {_iv_fname} — {_iv_badge}]",
                                })
                            _tu_user_content.append({
                                "type": "image",
                                "source": {"type": "base64", "media_type": _iv_mt, "data": _iv_b64}
                            })
                else:
                    _tu_user_content = context_msg

                _tu_messages = list(_arch_history_msgs) + [{"role": "user", "content": _tu_user_content}]
                _tu_round = 0
                _tu_searched = []
                _tu_extra_searched = set()  # dedupe key for find_callers/find_usages/get_lines
                plan = None

                # ── P10: Adaptive round extension (ported from ReAct) ──
                # Productive rounds (that surface new code locations) get
                # refunded so they don't count against _TU_MAX_ROUNDS.
                # Bounded by an absolute hard ceiling on total rounds.
                _tu_abs_round = 0
                _TU_HARD_CEILING = 20
                _tu_seen_across = set()

                # Import once per Architect call; failure degrades gracefully —
                # the three extra tools simply report "unavailable" instead of
                # crashing the whole tool-use loop.
                try:
                    from services.architect_search_tools import execute_architect_search_tool
                    _dlog("architect_search_tools_import_ok", session_id=session_id)
                except Exception as _e_ast_imp:
                    execute_architect_search_tool = None
                    _dlog("architect_search_tools_import_failed",
                          error=str(_e_ast_imp), session_id=session_id)

                if steer_inbox is not None:
                    yield sse({"type": "steer_ready"})
                while _tu_round < _TU_MAX_ROUNDS:
                    _tu_round += 1
                    _tu_abs_round += 1
                    if _tu_round > 1 and steer_inbox is not None:
                        from services.steering import apply_steer_at_boundary as _apply_steer
                        _tu_messages, _steer_evs = _apply_steer(
                            _tu_messages, steer_inbox, session_id or "")
                        for _sev in _steer_evs:
                            yield sse(_sev)
                    print(f"[AGENTIC][TOOL_USE] Round {_tu_round}/{_TU_MAX_ROUNDS} (abs={_tu_abs_round})")

                    # Inject budget warning on final round
                    if _tu_round == _TU_MAX_ROUNDS:
                        _tu_messages.append({
                            "role": "user",
                            "content": (
                                "[SEARCH BUDGET EXHAUSTED] You MUST call submit_plan now. "
                                "No more search_codebase, request_file, find_callers, "
                                "find_usages, or get_lines calls. "
                                "Plan with the context you have."
                            )
                        })

                    # ── Streaming call with tools ──
                    _tu_tcalls = {}  # index -> {name, id, json}
                    _tu_thinking = []
                    _tu_text = []
                    _tu_final_msg = None

                    _tu_attempt = 0
                    _tu_retry_delay = 10
                    while _tu_attempt < 3:
                        _tu_attempt += 1
                        _tu_tcalls = {}
                        _tu_thinking = []
                        _tu_text = []
                        try:
                            _tu_kwargs = {
                                "model": arch_model,
                                "max_tokens": _max_output_tokens(arch_model),
                                "system": _architect_system,
                                "messages": _tu_messages,
                                "tools": AGENTIC_TOOLS_V2,
                            }
                            _tu_kwargs.update(_get_thinking_kwargs(arch_model, 10000))
                            _tu_kwargs.update(_get_effort_kwargs(arch_model))

                            async with aclient.messages.stream(**_tu_kwargs) as _tu_stream:
                                _tu_cur_blk = None
                                async for _tu_ev in _tu_stream:
                                    if _tu_ev.type == "content_block_start":
                                        _tu_cur_blk = getattr(_tu_ev.content_block, "type", None)
                                        if _tu_cur_blk == "thinking":
                                            yield sse({"type": "thinking_start", "content": ""})
                                        elif _tu_cur_blk == "tool_use":
                                            _tu_tcalls[_tu_ev.index] = {
                                                "name": _tu_ev.content_block.name,
                                                "id": _tu_ev.content_block.id,
                                                "json": ""
                                            }
                                            print(f"[AGENTIC][TOOL_USE] Tool started: {_tu_ev.content_block.name}")
                                    elif _tu_ev.type == "content_block_delta":
                                        if hasattr(_tu_ev.delta, "thinking"):
                                            yield sse({"type": "thinking", "content": _tu_ev.delta.thinking})
                                            _tu_thinking.append(_tu_ev.delta.thinking)
                                        elif hasattr(_tu_ev.delta, "text"):
                                            _tu_text.append(_tu_ev.delta.text)
                                        elif hasattr(_tu_ev.delta, "partial_json"):
                                            if _tu_ev.index in _tu_tcalls:
                                                _tu_tcalls[_tu_ev.index]["json"] += _tu_ev.delta.partial_json
                                    elif _tu_ev.type == "content_block_stop":
                                        if _tu_cur_blk == "thinking":
                                            yield sse({"type": "thinking_end", "content": ""})
                                # Get final message for conversation history (includes signatures)
                                _tu_final_msg = await _tu_stream.get_final_message()
                            break  # success
                        except Exception as _tu_err:
                            _tu_es = str(_tu_err)
                            _tu_el = _tu_es.lower()
                            _tu_transient = (
                                "500" in _tu_es or "529" in _tu_es
                                or "overloaded" in _tu_el
                                or "internal_server_error" in _tu_el
                            )
                            if _tu_transient and _tu_attempt < 3:
                                yield sse({"type": "progress",
                                           "content": f"AI service busy (attempt {_tu_attempt}/3) — retrying in {_tu_retry_delay}s..."})
                                await asyncio.sleep(_tu_retry_delay)
                                _tu_retry_delay = min(_tu_retry_delay * 2, 60)
                                continue
                            if image_files and ("image" in _tu_el or "unsupported" in _tu_el):
                                yield sse({"type": "progress", "content": "Images failed — retrying text-only..."})
                                _tu_messages[-1] = {"role": "user", "content": context_msg}
                                continue
                            raise

                    # ── Parse tool calls ──
                    _tu_parsed = []
                    for _ti in sorted(_tu_tcalls):
                        _tc = _tu_tcalls[_ti]
                        try:
                            _tc_args = json.loads(_tc["json"]) if _tc["json"] else {}
                        except json.JSONDecodeError:
                            _tc_args = {}
                            print(f"[AGENTIC][TOOL_USE] JSON parse error for {_tc['name']}: {_tc['json'][:200]}")
                        _tu_parsed.append({"name": _tc["name"], "id": _tc["id"], "input": _tc_args})
                        print(f"[AGENTIC][TOOL_USE] Tool: {_tc['name']} id={_tc['id'][:12]} keys={list(_tc_args.keys())}")

                    # ── Check for submit_plan ──
                    _tu_plan = next((t for t in _tu_parsed if t["name"] == "submit_plan"), None)
                    if _tu_plan:
                        plan = _tu_plan["input"]
                        plan.setdefault("intent", "edit" if plan.get("targets") else "chat")
                        print(f"[AGENTIC][TOOL_USE] Plan submitted: intent={plan.get('intent')} targets={len(plan.get('targets', []))} round={_tu_round}")
                        break

                    # ── No tools → text fallback (backward compat) ──
                    if not _tu_parsed:
                        _tu_raw = "".join(_tu_text).strip()
                        print(f"[AGENTIC][TOOL_USE] No tools, text fallback ({len(_tu_raw)} chars)")
                        if _tu_raw.startswith("```"):
                            _fl = _tu_raw.split("\n")
                            if _fl[-1].strip() == "```":
                                _tu_raw = "\n".join(_fl[1:-1])
                            else:
                                _tu_raw = "\n".join(_fl[1:])
                        try:
                            plan = json.loads(_tu_raw)
                        except json.JSONDecodeError:
                            try:
                                plan = json.loads(_repair_json(_tu_raw))
                            except json.JSONDecodeError:
                                _bs = _tu_raw.find("{")
                                _be = _tu_raw.rfind("}")
                                if _bs >= 0 and _be > _bs:
                                    try:
                                        plan = json.loads(_tu_raw[_bs:_be + 1])
                                    except json.JSONDecodeError:
                                        plan = {"intent": "chat", "chat_response": _tu_raw}
                                else:
                                    plan = {"intent": "chat", "chat_response": _tu_raw}
                        break

                    # ── Search/request tools → execute and loop ──
                    _tu_known_tools = {
                        "search_codebase", "request_file",
                        "find_callers", "find_usages", "get_lines",
                        "list_prs", "get_pr_diff", "get_pr_comments",
                        "list_issues", "get_issue_comments", "diff_branches",
                        "list_files", "read_file", "search_code", "push_files",
                        "push_session_file", "check_deploy",  # P12
                    }
                    _tu_search = [t for t in _tu_parsed if t["name"] in _tu_known_tools]
                    if not _tu_search:
                        # Unknown tools — treat text as chat
                        _dlog("tu_gate_no_known_tools",
                              tool_names=[t["name"] for t in _tu_parsed],
                              session_id=session_id, round=_tu_round)
                        plan = {"intent": "chat", "chat_response": "".join(_tu_text) or "I couldn't determine what to do."}
                        break

                    # Build assistant message for conversation history
                    _tu_asst = []
                    if _tu_final_msg:
                        for _blk in _tu_final_msg.content:
                            if _blk.type == "thinking":
                                _tu_asst.append({
                                    "type": "thinking",
                                    "thinking": _blk.thinking,
                                    "signature": getattr(_blk, "signature", ""),
                                })
                            elif _blk.type == "text":
                                _tu_asst.append({"type": "text", "text": _blk.text})
                            elif _blk.type == "tool_use":
                                _tu_asst.append({
                                    "type": "tool_use",
                                    "id": _blk.id,
                                    "name": _blk.name,
                                    "input": _blk.input,
                                })
                    _tu_messages.append({"role": "assistant", "content": _tu_asst})

                    # Execute search/request tools
                    _tu_results = []
                    _tu_round_locs = set()  # P10: location keys found this round
                    for _tc in _tu_search:
                        if _tc["name"] == "search_codebase":
                            _s_terms = _tc["input"].get("terms", [])
                            _s_new = [t for t in _s_terms if t.lower() not in {s.lower() for s in _tu_searched}]
                            if not _s_new:
                                _tu_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": _tc["id"],
                                    "content": "All requested terms already searched. Call submit_plan with what you have."
                                })
                                continue
                            yield sse({"type": "progress", "content":
                                       f"Searching for: {', '.join(_s_new[:3])} (round {_tu_round}/{_TU_MAX_ROUNDS})..."})
                            # 2-pass grep (same as legacy path)
                            _s_hits = []
                            _s_seen = set()
                            for _s_fn, (_s_sm, _s_sf) in symbol_maps_by_name.items():
                                _s_ct = _s_sf.get("content", "") if isinstance(_s_sf, dict) else ""
                                if not _s_ct:
                                    continue
                                _s_lns = _s_ct.splitlines()
                                # Pass 1: AST symbol name match
                                if _s_sm:
                                    for _s_t in _s_new:
                                        _s_tl = _s_t.lower()
                                        for _s_sym in _s_sm.symbols:
                                            if _s_sym.name.lower() == _s_tl or _s_sym.full_path.lower() == _s_tl:
                                                _sk = f"{_s_fn}::{_s_sym.full_path}"
                                                if _sk not in _s_seen:
                                                    _s_seen.add(_sk)
                                                    _sl = _s_sym.code.splitlines()
                                                    _sn = "\n".join(
                                                        f"{_s_sym.start_line + j:5d}: {_sl[j]}"
                                                        for j in range(len(_sl))
                                                    )
                                                    _s_hits.append(
                                                        f"SYMBOL MATCH [{_s_fn} :: {_s_sym.full_path} "
                                                        f"({_s_sym.symbol_type.value}, L{_s_sym.start_line}–{_s_sym.end_line})]:\n{_sn}"
                                                    )
                                                break
                                # Pass 2: keyword grep with enclosing symbol
                                for _s_t in _s_new:
                                    _s_tl = _s_t.lower()
                                    for _s_li, _s_ln in enumerate(_s_lns):
                                        if _s_tl not in _s_ln.lower():
                                            continue
                                        _s_lineno = _s_li + 1
                                        _s_enc = None
                                        if _s_sm:
                                            _s_bsz = float("inf")
                                            for _s_sym in _s_sm.symbols:
                                                if _s_sym.start_line <= _s_lineno <= _s_sym.end_line:
                                                    _sz = _s_sym.end_line - _s_sym.start_line
                                                    if _sz < _s_bsz:
                                                        _s_bsz = _sz
                                                        _s_enc = _s_sym
                                        if _s_enc:
                                            _sk = f"{_s_fn}::{_s_enc.full_path}"
                                            if _sk not in _s_seen:
                                                _s_seen.add(_sk)
                                                _el = _s_enc.code.splitlines()
                                                _en = "\n".join(
                                                    f"{_s_enc.start_line + j:5d}: {_el[j]}"
                                                    for j in range(len(_el))
                                                )
                                                _s_hits.append(
                                                    f"GREP MATCH ('{_s_t}') [{_s_fn} :: {_s_enc.full_path} "
                                                    f"({_s_enc.symbol_type.value}, L{_s_enc.start_line}–{_s_enc.end_line})]:\n{_en}"
                                                )
                                        else:
                                            _sk = f"{_s_fn}::L{_s_lineno}"
                                            if _sk not in _s_seen:
                                                _s_seen.add(_sk)
                                                _ws = max(0, _s_li - 15)
                                                _we = min(len(_s_lns), _s_li + 16)
                                                _sr = "\n".join(
                                                    f"{_ws + j + 1:5d}: {_s_lns[_ws + j]}"
                                                    for j in range(_we - _ws)
                                                )
                                                _s_hits.append(f"GREP MATCH ('{_s_t}') [{_s_fn} L{_s_lineno}]:\n{_sr}")
                                        break  # one match per term per file
                            _tu_searched.extend(_s_new)
                            _tu_round_locs.update(_s_seen)  # P10: collect for yield tracking
                            _s_result = "\n\n".join(_s_hits) if _s_hits else "No matches found for: " + ", ".join(_s_new)
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _s_result[:16000]
                            })
                            if _s_hits:
                                _hp = ", ".join(
                                    h.split("::")[1].split("(")[0].strip() if "::" in h else h[:40]
                                    for h in _s_hits[:3]
                                )
                                yield sse({"type": "progress", "content":
                                           f"Found: {_hp}"
                                           + (f" +{len(_s_hits)-3} more" if len(_s_hits) > 3 else "")})
                        elif _tc["name"] == "request_file":
                            _rf_name = _tc["input"].get("filename", "")
                            _rf_match = None
                            for _rf_fn in symbol_maps_by_name:
                                if _rf_fn == _rf_name or _rf_fn.endswith(_rf_name) or _rf_name.endswith(_rf_fn):
                                    _rf_match = _rf_fn
                                    break
                            if _rf_match:
                                _, _rf_sf = symbol_maps_by_name[_rf_match]
                                _rf_ct = _rf_sf.get("content", "") if isinstance(_rf_sf, dict) else ""
                                _rf_lns = _rf_ct.splitlines()
                                _rf_num = "\n".join(f"{i+1:5d}: {l}" for i, l in enumerate(_rf_lns))
                                _rf_res = f"FILE: {_rf_match} ({len(_rf_lns)} lines)\n{_rf_num}"
                                yield sse({"type": "progress", "content": f"Loaded: {_rf_match} ({len(_rf_lns)} lines)"})
                            else:
                                _rf_res = f"File '{_rf_name}' not found. Available: {', '.join(symbol_maps_by_name.keys())}"
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _rf_res[:32000]
                            })
                        elif _tc["name"] in ("find_callers", "find_usages", "get_lines"):
                            _dlog("tu_extra_search_tool_call", tool_name=_tc["name"],
                                  tool_input=_tc["input"], session_id=session_id, round=_tu_round)
                            _es_key = f"{_tc['name']}:{sorted(_tc['input'].items())}"
                            if _es_key in _tu_extra_searched:
                                _es_res = "Already requested — call submit_plan with what you have."
                                _dlog("tu_extra_search_dedup_hit", tool_name=_tc["name"], key=_es_key)
                            elif execute_architect_search_tool is None:
                                _es_res = f"[{_tc['name']} unavailable — module failed to load]"
                                _dlog("tu_extra_search_tool_unavailable", tool_name=_tc["name"])
                            else:
                                _tu_extra_searched.add(_es_key)
                                _es_label = _tc["input"].get("name") or _tc["input"].get("filename", "")
                                yield sse({"type": "progress", "content":
                                           f"{_tc['name'].replace('_', ' ').title()}: {_es_label}..."})
                                _es_res = execute_architect_search_tool(
                                    _tc["name"], _tc["input"], symbol_maps_by_name, dlog=_dlog
                                )
                                _dlog("tu_extra_search_tool_result", tool_name=_tc["name"],
                                      result_len=len(_es_res), session_id=session_id)
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _es_res[:16000]
                            })

                        elif _tc["name"] == "push_files":
                            # ── P11: Block push_files during agentic search loop ──
                            # push_files bypasses QA, diff cards, and user review.
                            # The proper flow: include changes in submit_plan →
                            # edit pipeline → QA → diff card → user Apply → push.
                            _dlog("tu_push_files_blocked",
                                  tool_input=_tc["input"],
                                  session_id=session_id, round=_tu_round)
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": (
                                    "[BLOCKED] push_files is not allowed during the search/planning phase. "
                                    "To push code changes: include them in your submit_plan with intent='edit'. "
                                    "The edit pipeline will run QA, show a diff card, and let the user Apply + Push. "
                                    "This ensures all changes are reviewed before reaching the repo."
                                ),
                                "is_error": True,
                            })

                        elif _tc["name"] == "push_session_file":
                            # ── P12: Push already-applied session file to GitHub ──
                            _dlog("tu_push_session_file_call",
                                  tool_input=_tc["input"],
                                  session_id=session_id, round=_tu_round)
                            try:
                                from services.github_natural_tag import (
                                    push_session_file_from_db,
                                )
                                _psf_parsed = {"tool": "push_session_file", "args": _tc["input"]}
                                _psf_res = push_session_file_from_db(
                                    _psf_parsed, user_id, session_id, dlog=_dlog)
                            except Exception as _psf_err:
                                _dlog("tu_push_session_file_error",
                                      error=str(_psf_err),
                                      session_id=session_id, round=_tu_round)
                                _psf_res = f"[push_session_file failed: {_psf_err}]"
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _psf_res[:16000],
                            })

                        elif _tc["name"] == "check_deploy":
                            # ── P12: Check deployment status ──
                            _dlog("tu_check_deploy_call",
                                  tool_input=_tc["input"],
                                  session_id=session_id, round=_tu_round)
                            try:
                                from services.deploy_status import check_deploy_status
                                _cd_res = check_deploy_status(
                                    user_id, _tc["input"], dlog=_dlog)
                            except Exception as _cd_err:
                                _dlog("tu_check_deploy_error",
                                      error=str(_cd_err),
                                      session_id=session_id, round=_tu_round)
                                _cd_res = f"[check_deploy failed: {_cd_err}]"
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _cd_res[:16000],
                            })
                            yield sse({"type": "progress", "content": "Checked deploy status"})

                        elif _tc["name"] == "create_spreadsheet":
                            # ── P13: Create CSV/Excel via DataLab ──
                            _dlog("tu_create_spreadsheet_call",
                                  tool_input=_tc["input"],
                                  session_id=session_id, round=_tu_round)
                            try:
                                from services.datalab.config import datalab_enabled
                                if not datalab_enabled():
                                    _cs_res = "[create_spreadsheet unavailable — DataLab is not enabled on this server]"
                                    _dlog("tu_create_spreadsheet_disabled",
                                          session_id=session_id, round=_tu_round)
                                else:
                                    _cs_input = _tc["input"]
                                    _cs_filename = _cs_input.get("filename", "output.csv")
                                    _cs_columns = _cs_input.get("columns", [])
                                    _cs_rows = _cs_input.get("rows", [])
                                    _cs_sheet = _cs_input.get("sheet_name", "Sheet1")

                                    # Determine format from extension
                                    _cs_ext = _cs_filename.rsplit(".", 1)[-1].lower() if "." in _cs_filename else "csv"
                                    _cs_kind = "csv" if _cs_ext in ("csv", "tsv") else "excel"

                                    from services.datalab import persist as _dl_persist
                                    _cs_desc = _dl_persist.persist_result(
                                        session_id=session_id,
                                        source_file_id="",
                                        source_filename=_cs_filename,
                                        source_kind=_cs_kind,
                                        source_delimiter=",",
                                        columns=_cs_columns,
                                        rows=_cs_rows,
                                        transform_sql="",
                                        origin="generated",
                                        sheet_name=_cs_sheet,
                                    )
                                    _cs_res = (
                                        f"✅ Created {_cs_desc['filename']} "
                                        f"({_cs_desc['row_count']} rows × {_cs_desc['column_count']} columns, "
                                        f"{_cs_desc['byte_size']:,} bytes). "
                                        f"The file is now in the session file list and ready for download."
                                    )
                                    _dlog("tu_create_spreadsheet_ok",
                                          session_id=session_id, round=_tu_round,
                                          filename=_cs_desc["filename"],
                                          file_id=_cs_desc["file_id"],
                                          rows=_cs_desc["row_count"],
                                          cols=_cs_desc["column_count"],
                                          bytes=_cs_desc["byte_size"])
                                    yield sse({"type": "progress", "content":
                                               f"Created: {_cs_desc['filename']} ({_cs_desc['row_count']} rows)"})
                            except Exception as _cs_err:
                                _dlog("tu_create_spreadsheet_error",
                                      error=str(_cs_err),
                                      error_type=type(_cs_err).__name__,
                                      session_id=session_id, round=_tu_round)
                                _cs_res = f"[create_spreadsheet failed: {_cs_err}]"
                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _cs_res[:16000],
                            })

                        elif _tc["name"] in ("list_prs", "get_pr_diff", "get_pr_comments", "list_issues", "get_issue_comments", "diff_branches", "list_files", "read_file", "search_code"):
                            _dlog("tu_github_context_tool_call", tool_name=_tc["name"],
                                  tool_input=_tc["input"], session_id=session_id, round=_tu_round)
                            try:
                                from services.github_context_tools import execute_github_context_tool
                            except Exception as _e_gh_imp:
                                execute_github_context_tool = None
                                _dlog("github_context_tools_import_failed", error=str(_e_gh_imp))
                            if execute_github_context_tool is None:
                                _gh_res = f"[{_tc['name']} unavailable — module failed to load]"
                            else:
                                yield sse({"type": "progress", "content":
                                           f"GitHub: {_tc['name'].replace('_', ' ')}..."})
                                _gh_res = execute_github_context_tool(
                                    _tc["name"], _tc["input"], user_id, dlog=_dlog, session_id=session_id
                                )
                                _dlog("tu_github_context_tool_result", tool_name=_tc["name"],
                                      result_len=len(_gh_res), session_id=session_id)
                            # ── P7: Register read_file result as session file ──
                            # After a successful read_file, persist the COMPLETE
                            # file into symbol_maps_by_name so search_codebase and
                            # future edits work on it. Same pattern as natural pipeline.
                            if _tc["name"] == "read_file" and _gh_res and not _gh_res.startswith("["):
                                try:
                                    _rf_args = _tc["input"]
                                    _rf_parsed = {
                                        "tool": "read_file",
                                        "args": {
                                            "owner": _rf_args.get("owner", ""),
                                            "repo": _rf_args.get("repo", ""),
                                            "path": _rf_args.get("path", ""),
                                            "ref": _rf_args.get("ref", ""),
                                        }
                                    }
                                    from services.github_natural_tag import (
                                        fetch_and_register_github_file,
                                    )
                                    _rf_entry = fetch_and_register_github_file(
                                        _rf_parsed, user_id, session_id, dlog=_dlog)
                                    if _rf_entry and _rf_entry.get("content"):
                                        _rf_fname = _rf_entry["filename"]
                                        # Parse symbols and add to searchable index
                                        try:
                                            _rf_smap = parser.parse(_rf_entry["content"], _rf_fname)
                                            symbol_maps_by_name[_rf_fname] = (_rf_smap, _rf_entry)
                                        except Exception as _rf_parse_err:
                                            symbol_maps_by_name[_rf_fname] = (None, _rf_entry)
                                            _dlog("tu_read_file_parse_failed",
                                                  filename=_rf_fname, error=str(_rf_parse_err),
                                                  session_id=session_id)
                                        # P9: Clear term dedup so re-search finds new file content
                                        _tu_prev_searched = list(_tu_searched)
                                        _tu_searched.clear()
                                        _tu_round_locs.add(f"{_rf_fname}::REGISTERED")  # P10
                                        _dlog("tu_read_file_registered",
                                              filename=_rf_fname,
                                              content_chars=len(_rf_entry["content"]),
                                              lines=_rf_entry.get("lines"),
                                              symbol_count=_rf_entry.get("symbol_count"),
                                              total_files=len(symbol_maps_by_name),
                                              cleared_dedup_terms=len(_tu_prev_searched),
                                              session_id=session_id, round=_tu_round)
                                        _gh_res += (
                                            f"\n\n[NOTE: The complete file '{_rf_fname}' "
                                            f"({_rf_entry.get('lines')} lines) is now loaded in "
                                            f"this session and is EDITABLE + SEARCHABLE. You can "
                                            f"search_codebase for symbols in this file. To modify "
                                            f"it, emit standard <surgical_edit> blocks with "
                                            f'filename \"{_rf_fname}\" — the user will see a '
                                            f"diff card with a QA score.]"
                                        )
                                    else:
                                        _dlog("tu_read_file_not_registered",
                                              path=_rf_args.get("path", ""),
                                              session_id=session_id, round=_tu_round)
                                except Exception as _rf_reg_err:
                                    _dlog("tu_read_file_register_error",
                                          error=str(_rf_reg_err),
                                          session_id=session_id, round=_tu_round)

                            _tu_results.append({
                                "type": "tool_result",
                                "tool_use_id": _tc["id"],
                                "content": _gh_res[:16000]
                            })

                    _tu_messages.append({"role": "user", "content": _tu_results})

                    # ── P10: Adaptive round extension ──
                    # If this round surfaced new code locations, refund it
                    # (don't count against _TU_MAX_ROUNDS). Hard ceiling
                    # prevents runaway loops.
                    try:
                        _tu_new_locs = [
                            loc for loc in _tu_round_locs
                            if loc not in _tu_seen_across
                        ]
                        for loc in _tu_round_locs:
                            _tu_seen_across.add(loc)
                        if _tu_abs_round >= _TU_HARD_CEILING:
                            # Absolute ceiling — grant one final forced-planning round
                            _tu_round = _TU_MAX_ROUNDS - 1
                            _dlog("tu_hard_ceiling",
                                  session_id=session_id, user_id=user_id,
                                  abs_round=_tu_abs_round,
                                  max_rounds=_TU_MAX_ROUNDS)
                        elif _tu_new_locs and _tu_abs_round < _TU_HARD_CEILING:
                            # Productive round — refund it
                            _tu_round -= 1
                            _dlog("tu_round_productive_extension",
                                  session_id=session_id, user_id=user_id,
                                  abs_round=_tu_abs_round,
                                  counted_round=_tu_round,
                                  new_locations=len(_tu_new_locs),
                                  new_locs_sample=_tu_new_locs[:5])
                        elif not _tu_new_locs:
                            _dlog("tu_round_stalled",
                                  session_id=session_id, user_id=user_id,
                                  abs_round=_tu_abs_round,
                                  counted_round=_tu_round,
                                  tools_used=[t["name"] for t in _tu_search[:5]])
                    except Exception as _tu_ext_err:
                        # Extension is best-effort — never break the loop
                        _dlog("tu_extension_error",
                              session_id=session_id, user_id=user_id,
                              error=str(_tu_ext_err),
                              error_type=type(_tu_ext_err).__name__)

                    print(f"[AGENTIC][TOOL_USE] Round {_tu_round} done: {len(_tu_search)} tools, {len(_tu_results)} results (abs={_tu_abs_round}, seen={len(_tu_seen_across)})")

                # End of tool_use while loop
                if steer_inbox is not None:
                    yield sse({"type": "steer_closed"})
                    from services.steering import flush_unapplied as _flush_steer
                    for _uev in _flush_steer(steer_inbox):
                        yield sse(_uev)
                if plan is None:
                    plan = {"intent": "chat", "chat_response": "".join(_tu_text) or "I couldn't determine what to do."}
                _agentic_plan_set = True
                print(f"[AGENTIC][TOOL_USE] Final: intent={plan.get('intent')} targets={len(plan.get('targets', []))}")

            if not _agentic_plan_set:

                # ReAct loop state — scale limits by file size
                _largest_file_lines = max(
                    (sf_.get("lines", len(sf_.get("content", "").splitlines()))
                     for _, sf_ in symbol_maps_by_name.values()
                     if isinstance(sf_, dict)),
                    default=0,
                )
                if _largest_file_lines > 5000:
                    _REACT_MAX_ROUNDS = 8
                    _REACT_BUDGET = 8000
                elif _largest_file_lines > 1000:
                    _REACT_MAX_ROUNDS = 6
                    _REACT_BUDGET = 5000
                else:
                    _REACT_MAX_ROUNDS = 4
                    _REACT_BUDGET = 2500

                _react_round = 0
                _react_searched_terms = []
                _react_accumulated = ""
                _react_budget_lines = 0
                # ── Progress-based round extension ──
                # A round that surfaces never-before-seen code locations is
                # "productive" and gets refunded (doesn't count against the
                # cap). Bounded by an absolute hard ceiling on total rounds.
                _react_abs_round = 0
                _REACT_HARD_CEILING = 16
                _react_seen_across = set()

                # Seed from session cache (previous search rounds in this session)
                _react_cache_key = "{}::{}".format(
                    session_id or "",
                    ":".join(sorted(symbol_maps_by_name.keys()))
                )
                if _react_cache_key in _react_grep_cache:
                    _react_accumulated = _react_grep_cache[_react_cache_key]
                    _react_budget_lines = _react_accumulated.count("\n")

                while _react_round < _REACT_MAX_ROUNDS:
                    _react_round += 1
                    _react_abs_round += 1

                    # Build context for this round (base + accumulated search results)
                    _react_context = context_msg
                    if _react_accumulated:
                        _react_context += (
                            "\n\n=== SEARCH RESULTS (from {} search round(s)) ===\n{}".format(
                                _react_round - 1, _react_accumulated
                            )
                        )
                    if _react_searched_terms:
                        _react_context += (
                            "\n\nALREADY SEARCHED TERMS (do NOT request again): {}".format(
                                ", ".join(_react_searched_terms)
                            )
                        )
                    if _react_round >= _REACT_MAX_ROUNDS:
                        _react_context += (
                            "\n\n[SEARCH BUDGET EXHAUSTED] You MUST now return "
                            "'edit', 'chat', or 'needs_clarification'. "
                            "No more search rounds. Plan with what you have."
                        )

                    # Build user content for Claude (images use different format)
                    if image_files:
                        _CLAUDE_VISION_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
                        user_content = [{"type": "text", "text": _react_context}]
                        for img_sf in image_files:
                            img_data = img_sf["content"]
                            _fname = img_sf.get("filename", "unknown")
                            if img_data.startswith("data:"):
                                parts = img_data.split(",", 1)
                                media_type = parts[0].split(":")[1].split(";")[0]
                                b64_data = parts[1]
                            else:
                                ext = Path(img_sf["filename"]).suffix.lower().lstrip(".")
                                mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg",
                                            "png": "image/png", "webp": "image/webp",
                                            "gif": "image/gif"}
                                media_type = mime_map.get(ext, "image/png")
                                b64_data = img_data
                            logger.info(
                                f"[pipeline:smart] Vision block: file={_fname!r} media_type={media_type!r} "
                                f"b64_len={len(b64_data)} data_url_valid={img_data.startswith('data:')}"
                            )
                            if media_type not in _CLAUDE_VISION_TYPES:
                                logger.warning(
                                    f"[pipeline:smart] Unsupported media type {media_type!r} for {_fname!r} — skipping vision block"
                                )
                                continue
                            # Annotate image with new/unchanged/modified status
                            _rv_fs = _smart_file_statuses.get(_fname, {})
                            _rv_badge = _file_status_badge(_rv_fs.get("status", "")) if _rv_fs else ""
                            if _rv_badge:
                                user_content.append({
                                    "type": "text",
                                    "text": f"[Image: {_fname} — {_rv_badge}]",
                                })
                            user_content.append({
                                "type": "image",
                                "source": {"type": "base64", "media_type": media_type,
                                           "data": b64_data}
                            })
                    else:
                        user_content = _react_context

                    thinking_chunks = []
                    response_text_chunks = []
                    claude_failed = False

                    # -- Retry loop: up to 3 attempts for transient 500/529 errors --
                    _claude_attempt = 0
                    _claude_retry_delay = 10
                    while _claude_attempt < 3:
                        _claude_attempt += 1
                        thinking_chunks = []
                        response_text_chunks = []
                        try:
                            async with aclient.messages.stream(
                                model=arch_model,
                                max_tokens=_max_output_tokens(arch_model),
                                **_get_thinking_kwargs(arch_model, 10000),
                                **_get_effort_kwargs(arch_model),
                                system=_architect_system,
                                messages=_arch_history_msgs + [{"role": "user",
                                                                "content": user_content}],
                            ) as astream:
                                current_block = None
                                async for event in astream:
                                    if event.type == "content_block_start":
                                        current_block = getattr(event.content_block,
                                                                'type', None)
                                        if current_block == "thinking":
                                            yield sse({"type": "thinking_start",
                                                       "content": ""})
                                    elif event.type == "content_block_delta":
                                        if hasattr(event.delta, 'thinking'):
                                            yield sse({"type": "thinking",
                                                       "content": event.delta.thinking})
                                            thinking_chunks.append(event.delta.thinking)
                                        elif hasattr(event.delta, 'text'):
                                            response_text_chunks.append(event.delta.text)
                                    elif event.type == "content_block_stop":
                                        if current_block == "thinking":
                                            yield sse({"type": "thinking_end",
                                                       "content": ""})
                            break  # success: exit retry loop
                        except Exception as claude_err:
                            err_str = str(claude_err)
                            err_low = err_str.lower()
                            _is_transient = (
                                "500" in err_str or "529" in err_str
                                or "overloaded" in err_low
                                or "internal_server_error" in err_low
                            )
                            if _is_transient and _claude_attempt < 3:
                                yield sse({"type": "progress",
                                           "content": f"AI service busy (attempt {_claude_attempt}/3) -- retrying in {_claude_retry_delay}s..."})
                                await asyncio.sleep(_claude_retry_delay)
                                _claude_retry_delay = min(_claude_retry_delay * 2, 60)
                                continue  # retry
                            if image_files and ("image" in err_low or "unsupported" in err_low):
                                yield sse({"type": "progress",
                                           "content": "Images failed -- retrying text-only..."})
                                thinking_chunks = []
                                response_text_chunks = []
                                try:
                                    async with aclient.messages.stream(
                                        model=arch_model,
                                        max_tokens=_max_output_tokens(arch_model),
                                        **_get_thinking_kwargs(arch_model, 10000),
                                        **_get_effort_kwargs(arch_model),
                                        system=_architect_system,
                                        messages=_arch_history_msgs + [{"role": "user",
                                                                        "content": _react_context}],
                                    ) as astream:
                                        current_block = None
                                        async for event in astream:
                                            if event.type == "content_block_start":
                                                current_block = getattr(event.content_block,
                                                                        'type', None)
                                                if current_block == "thinking":
                                                    yield sse({"type": "thinking_start",
                                                               "content": ""})
                                            elif event.type == "content_block_delta":
                                                if hasattr(event.delta, 'thinking'):
                                                    yield sse({"type": "thinking",
                                                               "content": event.delta.thinking})
                                                    thinking_chunks.append(event.delta.thinking)
                                                elif hasattr(event.delta, 'text'):
                                                    response_text_chunks.append(event.delta.text)
                                            elif event.type == "content_block_stop":
                                                if current_block == "thinking":
                                                    yield sse({"type": "thinking_end",
                                                               "content": ""})
                                except Exception:
                                    raise
                                break  # text-only succeeded
                            else:
                                raise

                    raw_text = "".join(response_text_chunks)
                    # Claude might wrap JSON in markdown fences
                    stripped = raw_text.strip()
                    if stripped.startswith("```"):
                        fence_lines = stripped.split("\n")
                        # Remove first line (```json) and last line (```)
                        if fence_lines[-1].strip() == "```":
                            raw_text = "\n".join(fence_lines[1:-1])
                        else:
                            raw_text = "\n".join(fence_lines[1:])

                    # Robust JSON parsing -- Claude may not always produce perfect JSON
                    try:
                        plan = json.loads(raw_text)
                    except json.JSONDecodeError:
                        # Attempt 2: repair literal control chars inside string values
                        # (Claude sometimes writes actual newlines inside a JSON string value)
                        try:
                            plan = json.loads(_repair_json(raw_text))
                        except json.JSONDecodeError:
                            # Attempt 3: extract JSON object from surrounding text
                            _brace_start = raw_text.find('{')
                            _brace_end = raw_text.rfind('}')
                            json_match = (raw_text[_brace_start:_brace_end + 1]
                                          if _brace_start >= 0 and _brace_end > _brace_start
                                          else None)
                            if json_match:
                                try:
                                    plan = json.loads(json_match)
                                except json.JSONDecodeError:
                                    try:
                                        plan = json.loads(_repair_json(json_match))
                                    except json.JSONDecodeError:
                                        # Last resort: treat entire response as chat
                                        # Note: raw_text here IS the JSON string from Claude —
                                        # streaming it directly would show the user raw JSON.
                                        # Instead, try to salvage chat_response with a targeted search.
                                        import re as _re_fallback
                                        _cr_search = _re_fallback.search(
                                            r'"chat_response"\s*:\s*"((?:[^"\\]|\\.)*)"',
                                            raw_text, _re_fallback.DOTALL
                                        )
                                        if _cr_search:
                                            _salvaged = _cr_search.group(1).replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
                                            plan = {"intent": "chat", "chat_response": _salvaged}
                                        else:
                                            plan = {"intent": "chat", "chat_response": raw_text}
                            else:
                                # No JSON found at all -- Claude gave a plain text answer
                                plan = {"intent": "chat", "chat_response": raw_text}

                    # -- ReAct: check if Claude wants to search for more context --
                    _this_intent = plan.get("intent", "chat")
                    if _this_intent != "search":
                        break  # Got a real plan (edit/chat/needs_clarification) -- exit ReAct loop

                    # -- Handle search round --
                    _search_terms = plan.get("search_terms", [])
                    _search_reason = plan.get("reasoning", "gathering more context")
                    _new_terms = [
                        t for t in _search_terms
                        if t.lower() not in {s.lower() for s in _react_searched_terms}
                    ]

                    if not _new_terms:
                        # All requested terms already searched -- force clarification
                        plan = {
                            "intent": "needs_clarification",
                            "questions": ["Could you paste a small snippet of the code you want to change, or tell me the exact element ID or function name?"],
                            "clarification_response": (
                                "I've searched through the file thoroughly but couldn't pinpoint "
                                "the exact code. Could you paste a small snippet of the element "
                                "you want to change, or give me the exact ID or function name? "
                                "That will let me find it directly."
                            )
                        }
                        break

                    if _react_budget_lines < _REACT_BUDGET:
                        yield sse({"type": "progress", "content":
                                   "Searching for: {} (round {}/{})...".format(
                                       ", ".join(_new_terms[:3]), _react_round, _REACT_MAX_ROUNDS
                                   )})

                        _round_hits = []
                        _seen_sym_paths = set()

                        for _fname_r, (_smap_r, _sf_r) in symbol_maps_by_name.items():
                            _fcontent_r = _sf_r.get("content", "") if isinstance(_sf_r, dict) else ""
                            if not _fcontent_r:
                                continue
                            _file_lines_r = _fcontent_r.splitlines()

                            # Pass 1: exact AST symbol name match — most precise
                            if _smap_r:
                                for _term_r in _new_terms:
                                    _term_lower = _term_r.lower()
                                    for _sym_r in _smap_r.symbols:
                                        if (_sym_r.name.lower() == _term_lower
                                                or _sym_r.full_path.lower() == _term_lower):
                                            _sym_lines = _sym_r.code.splitlines()
                                            _sym_numbered = "\n".join(
                                                f"{_sym_r.start_line + j:5d}: {_sym_lines[j]}"
                                                for j in range(len(_sym_lines))
                                            )
                                            _label = (
                                                f"SYMBOL MATCH [{_fname_r} :: {_sym_r.full_path} "
                                                f"({_sym_r.symbol_type.value}, "
                                                f"L{_sym_r.start_line}–{_sym_r.end_line})]"
                                            )
                                            _path_key = f"{_fname_r}::{_sym_r.full_path}"
                                            if _path_key not in _seen_sym_paths:
                                                _seen_sym_paths.add(_path_key)
                                                _round_hits.append((_fname_r, _label, _sym_numbered))
                                            break

                            # Pass 2: keyword grep, expanded to enclosing AST symbol
                            for _term_r in _new_terms:
                                _tl = _term_r.lower()
                                for _li, _ln in enumerate(_file_lines_r):
                                    if _tl not in _ln.lower():
                                        continue
                                    _lineno_r = _li + 1
                                    _enc = None
                                    if _smap_r:
                                        _best_size = float("inf")
                                        for _sym_r in _smap_r.symbols:
                                            if _sym_r.start_line <= _lineno_r <= _sym_r.end_line:
                                                _sz = _sym_r.end_line - _sym_r.start_line
                                                if _sz < _best_size:
                                                    _best_size = _sz
                                                    _enc = _sym_r
                                    if _enc:
                                        _path_key = f"{_fname_r}::{_enc.full_path}"
                                        if _path_key not in _seen_sym_paths:
                                            _seen_sym_paths.add(_path_key)
                                            _enc_lines = _enc.code.splitlines()
                                            _enc_numbered = "\n".join(
                                                f"{_enc.start_line + j:5d}: {_enc_lines[j]}"
                                                for j in range(len(_enc_lines))
                                            )
                                            _label = (
                                                f"GREP MATCH ('{_term_r}') [{_fname_r} :: "
                                                f"{_enc.full_path} ({_enc.symbol_type.value}, "
                                                f"L{_enc.start_line}–{_enc.end_line})]"
                                            )
                                            _round_hits.append((_fname_r, _label, _enc_numbered))
                                    else:
                                        _path_key = f"{_fname_r}::L{_lineno_r}"
                                        if _path_key not in _seen_sym_paths:
                                            _seen_sym_paths.add(_path_key)
                                            _ws = max(0, _li - 15)
                                            _we = min(len(_file_lines_r), _li + 16)
                                            _raw = "\n".join(
                                                f"{_ws + j + 1:5d}: {_file_lines_r[_ws + j]}"
                                                for j in range(_we - _ws)
                                            )
                                            _label = f"GREP MATCH ('{_term_r}') [{_fname_r} L{_lineno_r}]"
                                            _round_hits.append((_fname_r, _label, _raw))
                                    break

                        _round_text = ""
                        for _rh_fname, _rh_label, _rh_code in _round_hits:
                            _block = f"\n{_rh_label}:\n{_rh_code}"
                            _round_text += _block
                            _react_budget_lines += _block.count("\n")
                            if _react_budget_lines >= _REACT_BUDGET:
                                break
                        if _round_text:
                            _react_accumulated += _round_text

                        _react_searched_terms.extend(_new_terms)

                        if _round_hits:
                            _hit_names = ", ".join(
                                h[1].split("::")[1].split("(")[0].strip()
                                if "::" in h[1] else h[1]
                                for h in _round_hits[:3]
                            )
                            yield sse({"type": "progress", "content":
                                       f"Found: {_hit_names}"
                                       + (f" +{len(_round_hits)-3} more" if len(_round_hits) > 3 else "")})
                        elif _react_round > 1:
                            yield sse({"type": "progress", "content":
                                       "Round {}: no matches for: {}".format(
                                           _react_round, ", ".join(_new_terms[:3])
                                       )})

                        _react_grep_cache[_react_cache_key] = _react_accumulated

                        # ── Progress-based round extension ──
                        # Labels are deterministic (file + symbol path + line
                        # range), so they identify code locations across rounds.
                        try:
                            _new_locations = [
                                _h[1] for _h in _round_hits
                                if _h[1] not in _react_seen_across
                            ]
                            for _h in _round_hits:
                                _react_seen_across.add(_h[1])
                            if _react_abs_round == _REACT_HARD_CEILING:
                                # Absolute ceiling reached: grant exactly one
                                # final forced-planning round, then exit.
                                _react_round = _REACT_MAX_ROUNDS - 1
                                _dlog("react_hard_ceiling",
                                      session_id=session_id, user_id=user_id,
                                      abs_round=_react_abs_round,
                                      max_rounds=_REACT_MAX_ROUNDS)
                            elif _new_locations and _react_abs_round < _REACT_HARD_CEILING:
                                # Productive round — refund it so it doesn't
                                # count against the round cap.
                                _react_round -= 1
                                _dlog("react_round_productive_extension",
                                      session_id=session_id, user_id=user_id,
                                      abs_round=_react_abs_round,
                                      counted_round=_react_round,
                                      new_locations=len(_new_locations))
                            elif not _new_locations:
                                _dlog("react_round_stalled",
                                      session_id=session_id, user_id=user_id,
                                      abs_round=_react_abs_round,
                                      counted_round=_react_round,
                                      terms=_new_terms[:5])
                        except Exception as _ext_exc:
                            # Extension is best-effort — never break the loop.
                            _dlog("react_extension_error",
                                  session_id=session_id, user_id=user_id,
                                  error=str(_ext_exc),
                                  error_type=type(_ext_exc).__name__)

                    # If budget was exceeded, the warning is injected at top of next round;
                    # the loop naturally exits when _react_round hits _REACT_MAX_ROUNDS.

                # End of ReAct while loop -- plan is now set to a non-search intent
        elif _is_gemini_model(arch_model):
            # ── Gemini Architect — native thinking, 1M context window ──
            yield sse({"type": "progress", "content": "Sending to Gemini Architect..."})
            if HAS_GOOGLE_GENAI:
                gemini_key = _get_gemini_key(user_id)
                gclient = _google_genai.Client(api_key=gemini_key)
                thinking_cfg = _google_types.ThinkingConfig(thinking_budget=12000) if _supports_thinking(arch_model) else None
                gcfg = _google_types.GenerateContentConfig(
                    system_instruction=_architect_system,
                    thinking_config=thinking_cfg,
                    response_mime_type="application/json",
                )
                gemini_arch_msgs = (
                    [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                     for m in _arch_history_msgs if m["role"] != "system"]
                    + [{"role": "user", "parts": [{"text": context_msg}]}]
                )
                thinking_chunks = []
                response_text_chunks = []
                in_thinking = False
                async for gchunk in _gemini_metered(await gclient.aio.models.generate_content_stream(
                    model=arch_model, contents=gemini_arch_msgs, config=gcfg
                ), arch_model):
                    for gpart in (gchunk.candidates or [{}])[0].content.parts if (gchunk.candidates and gchunk.candidates[0].content) else []:
                        is_thought = getattr(gpart, "thought", False)
                        if is_thought:
                            if not in_thinking:
                                yield sse({"type": "thinking_start", "content": ""})
                                in_thinking = True
                            if gpart.text:
                                yield sse({"type": "thinking", "content": gpart.text})
                                thinking_chunks.append(gpart.text)
                        else:
                            if in_thinking:
                                yield sse({"type": "thinking_end", "content": ""})
                                in_thinking = False
                            if gpart.text:
                                response_text_chunks.append(gpart.text)
                if in_thinking:
                    yield sse({"type": "thinking_end", "content": ""})
                raw_gemini = "".join(response_text_chunks).strip()
                # Strip markdown code fences if Gemini wrapped response
                if raw_gemini.startswith("```"):
                    raw_gemini = re.sub(r"^```[a-z]*\n?", "", raw_gemini).rstrip("`").strip()
                plan = json.loads(raw_gemini)
            else:
                # Fallback: OpenAI-compat endpoint
                gclient_oai = _get_client_for_model(arch_model, user_id, session_id=session_id)
                arch_msgs_oai = [
                    {"role": "system", "content": _architect_system},
                    {"role": "user", "content": context_msg},
                ]
                # For reasoning models, force low effort for architect planning
                _fb_base = arch_model.split(":")[0].lower()
                _fb_extra = {}
                if _fb_base in NO_TEMPERATURE_MODELS and _fb_base in REASONING_EFFORT_MODELS:
                    _fb_extra["reasoning_effort"] = "low"
                _dlog("oai_fallback_architect_call",
                      model=arch_model, is_reasoning=_fb_base in NO_TEMPERATURE_MODELS,
                      reasoning_effort=_fb_extra.get("reasoning_effort", "<default>"),
                      session_id=session_id, user_id=user_id)
                _fb_start = time.time()
                try:
                    resp_oai = await asyncio.wait_for(
                        asyncio.to_thread(
                            lambda: _chat_create(gclient_oai, model=arch_model, messages=arch_msgs_oai,
                                                temperature=0.3, response_format={"type": "json_object"},
                                                **_fb_extra)
                        ),
                        timeout=120
                    )
                except asyncio.TimeoutError:
                    _dlog("oai_fallback_architect_timeout",
                          model=arch_model, elapsed=round(time.time() - _fb_start, 1),
                          session_id=session_id, user_id=user_id)
                    yield sse({"type": "error", "content": f"The model timed out after 120s. Please try again or switch models."})
                    return
                _dlog("oai_fallback_architect_ok",
                      model=arch_model, elapsed_s=round(time.time() - _fb_start, 1),
                      session_id=session_id, user_id=user_id)
                plan = json.loads(resp_oai.choices[0].message.content)
        else:
            # ── OpenAI / Grok Architect with Tool-Use ReAct Loop ───────────
            # Mirrors Claude's structured tool-use loop: GPT calls
            # search_codebase/request_file tools for context gathering
            # and submit_plan for the final plan.
            # Uses AGENTIC_TOOLS_V2_OPENAI for structured tool calls.
            # NOTE (Grok): this final else (non-Claude, non-Gemini) fires for a
            # `grok-*` `arch_model`, so route Grok to xAI's endpoint; GPT path
            # is byte-identical.
            if _is_grok_model(arch_model):
                _dlog("smart_architect_grok_client", session_id=session_id,
                      model=arch_model, user_id=user_id)
                client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
            else:
                client = _get_client(user_id)

            _oai_architect_system = _architect_system

            # Import once; failure degrades gracefully
            try:
                from services.architect_search_tools import execute_architect_search_tool
                _dlog("oai_architect_search_tools_import_ok", session_id=session_id)
            except Exception as _e_ast_imp:
                execute_architect_search_tool = None
                _dlog("oai_architect_search_tools_import_failed",
                      error=str(_e_ast_imp), session_id=session_id)

            # Scale rounds by file size (same logic as Claude path)
            _largest_file_lines_oai = max(
                (len(sf.get("content", "").split("\n")) for _, (_, sf) in symbol_maps_by_name.items()),
                default=0
            )
            if _largest_file_lines_oai > 5000:
                _OAI_REACT_MAX = 10
            elif _largest_file_lines_oai > 2000:
                _OAI_REACT_MAX = 8
            else:
                _OAI_REACT_MAX = 6

            _oai_round = 0
            _oai_searched_terms = set()
            _oai_abs_round = 0
            _OAI_HARD_CEILING = 20
            _oai_extra_searched = set()
            _oai_seen_across = set()
            plan = None

            # Build initial messages (with images if present)
            if image_files:
                _oai_user_content = [{"type": "text", "text": context_msg}]
                for img_sf in image_files:
                    img_data = img_sf["content"]
                    _oai_fname = img_sf.get("filename", "unknown")
                    if not img_data.startswith("data:"):
                        ext = Path(img_sf["filename"]).suffix.lower().lstrip(".")
                        mime_map = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                                    "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp"}
                        mime = mime_map.get(ext, "image/png")
                        img_data = f"data:{mime};base64,{img_data}"
                    _oai_ifs = _smart_file_statuses.get(_oai_fname, {})
                    _oai_ibadge = _file_status_badge(_oai_ifs.get("status", "")) if _oai_ifs else ""
                    if _oai_ibadge:
                        _oai_user_content.append({
                            "type": "text",
                            "text": f"[Image: {_oai_fname} — {_oai_ibadge}]",
                        })
                    _oai_user_content.append({
                        "type": "image_url",
                        "image_url": {"url": img_data}
                    })
                _oai_messages = [
                    {"role": "system", "content": _oai_architect_system},
                ] + _arch_history_msgs + [
                    {"role": "user", "content": _oai_user_content}
                ]
            else:
                _oai_messages = [
                    {"role": "system", "content": _oai_architect_system},
                ] + _arch_history_msgs + [
                    {"role": "user", "content": context_msg}
                ]

            # Reasoning models need special kwargs
            _arch_base = arch_model.split(":")[0].lower()
            _is_reasoning = _arch_base in NO_TEMPERATURE_MODELS
            _oai_arch_extra_kwargs = {}
            if _is_reasoning and _arch_base in REASONING_EFFORT_MODELS:
                _oai_arch_extra_kwargs["reasoning_effort"] = "low"

            _OAI_ARCH_TIMEOUT = 120
            start_time = time.time()

            if steer_inbox is not None:
                yield sse({"type": "steer_ready"})
            while _oai_round < _OAI_REACT_MAX:
                _oai_round += 1
                _oai_abs_round += 1
                if _oai_round > 1 and steer_inbox is not None:
                    from services.steering import apply_steer_at_boundary as _apply_steer
                    _oai_messages, _steer_evs = _apply_steer(
                        _oai_messages, steer_inbox, session_id or "")
                    for _sev in _steer_evs:
                        yield sse(_sev)
                print(f"[OAI_TOOL_USE] Round {_oai_round}/{_OAI_REACT_MAX} (abs={_oai_abs_round})")

                # Inject budget warning on final round
                if _oai_round == _OAI_REACT_MAX:
                    _oai_messages.append({
                        "role": "user",
                        "content": (
                            "[SEARCH BUDGET EXHAUSTED] You MUST call submit_plan now. "
                            "No more search_codebase, request_file, find_callers, "
                            "find_usages, or get_lines calls. "
                            "Plan with the context you have."
                        )
                    })

                _round_label = f" (search round {_oai_round}/{_OAI_REACT_MAX})" if _oai_round > 1 else ""
                if _oai_round > 1:
                    elapsed = int(time.time() - start_time)
                    yield sse({"type": "progress", "content": f"Architect thinking{_round_label}... ({elapsed}s)"})

                _dlog("oai_tool_use_call_setup",
                      model=arch_model, is_reasoning=_is_reasoning,
                      reasoning_effort=_oai_arch_extra_kwargs.get("reasoning_effort", "<default>"),
                      react_round=_oai_round, has_images=bool(image_files),
                      msg_count=len(_oai_messages),
                      session_id=session_id, user_id=user_id)

                async def _call_architect_oai_tu(msgs):
                    _call_kwargs = {
                        "model": arch_model,
                        "messages": msgs,
                        "tools": AGENTIC_TOOLS_V2_OPENAI,
                    }
                    if not _is_reasoning:
                        _call_kwargs["temperature"] = 0.3
                    _call_kwargs.update(_oai_arch_extra_kwargs)
                    return await asyncio.to_thread(
                        lambda: _chat_create(client, **_call_kwargs)
                    )

                arch_task = asyncio.create_task(_call_architect_oai_tu(_oai_messages))
                start_time = time.time()
                tick = 0
                while not arch_task.done():
                    await asyncio.sleep(1)
                    tick += 1
                    elapsed = int(time.time() - start_time)
                    if tick % 3 == 0:
                        yield sse({"type": "progress", "content": f"Architect thinking{_round_label}... ({elapsed}s)"})
                    if elapsed >= _OAI_ARCH_TIMEOUT and not arch_task.done():
                        arch_task.cancel()
                        _dlog("oai_tool_use_timeout",
                              model=arch_model, elapsed=elapsed,
                              timeout=_OAI_ARCH_TIMEOUT,
                              react_round=_oai_round,
                              session_id=session_id, user_id=user_id)
                        yield sse({"type": "progress", "content": f"⚠️ {arch_model} took too long ({elapsed}s). Try again or switch models."})
                        yield sse({"type": "error", "content": f"The model timed out after {elapsed}s. Please try again or switch to a different model."})
                        return

                try:
                    response = arch_task.result()
                    _arch_elapsed = round(time.time() - start_time, 1)
                    _arch_usage = getattr(response, "usage", None)
                    _dlog("oai_tool_use_response_ok",
                          model=arch_model, elapsed_s=_arch_elapsed,
                          react_round=_oai_round,
                          prompt_tokens=getattr(_arch_usage, "prompt_tokens", None) if _arch_usage else None,
                          completion_tokens=getattr(_arch_usage, "completion_tokens", None) if _arch_usage else None,
                          has_tool_calls=bool(response.choices[0].message.tool_calls),
                          session_id=session_id, user_id=user_id)
                except asyncio.CancelledError:
                    return
                except Exception as _oai_tu_err:
                    _arch_elapsed = round(time.time() - start_time, 1)
                    err_str = str(_oai_tu_err).lower()
                    _dlog("oai_tool_use_error",
                          model=arch_model, elapsed_s=_arch_elapsed,
                          error=str(_oai_tu_err)[:500], error_type=type(_oai_tu_err).__name__,
                          react_round=_oai_round, has_images=bool(image_files),
                          session_id=session_id, user_id=user_id)
                    if image_files and ("image" in err_str or "unsupported" in err_str or "invalid" in err_str):
                        yield sse({"type": "progress", "content": "⚠️ Images couldn't be read — falling back to text-only..."})
                        _oai_messages = [
                            {"role": "system", "content": _oai_architect_system},
                        ] + _arch_history_msgs + [
                            {"role": "user", "content": context_msg}
                        ]
                        continue
                    raise

                _oai_msg = response.choices[0].message
                _oai_tool_calls = _oai_msg.tool_calls or []

                # ── Check for submit_plan ──
                _oai_submit = None
                for _otc in _oai_tool_calls:
                    if _otc.function.name == "submit_plan":
                        try:
                            _oai_submit = json.loads(_otc.function.arguments)
                        except json.JSONDecodeError:
                            _dlog("oai_tool_use_submit_plan_json_error",
                                  raw=_otc.function.arguments[:200],
                                  session_id=session_id, round=_oai_round)
                        break

                if _oai_submit is not None:
                    plan = _oai_submit
                    plan.setdefault("intent", "edit" if plan.get("targets") else "chat")
                    print(f"[OAI_TOOL_USE] Plan submitted: intent={plan.get('intent')} targets={len(plan.get('targets', []))} round={_oai_round}")
                    break

                # ── No tool calls → text fallback ──
                if not _oai_tool_calls:
                    _oai_raw = (_oai_msg.content or "").strip()
                    print(f"[OAI_TOOL_USE] No tools, text fallback ({len(_oai_raw)} chars)")
                    if _oai_raw.startswith("```"):
                        _fl = _oai_raw.split("\n")
                        if _fl[-1].strip() == "```":
                            _oai_raw = "\n".join(_fl[1:-1])
                        else:
                            _oai_raw = "\n".join(_fl[1:])
                    try:
                        plan = json.loads(_oai_raw)
                    except json.JSONDecodeError:
                        try:
                            plan = json.loads(_repair_json(_oai_raw))
                        except json.JSONDecodeError:
                            _bs = _oai_raw.find("{")
                            _be = _oai_raw.rfind("}")
                            if _bs >= 0 and _be > _bs:
                                try:
                                    plan = json.loads(_oai_raw[_bs:_be + 1])
                                except json.JSONDecodeError:
                                    plan = {"intent": "chat", "chat_response": _oai_raw}
                            else:
                                plan = {"intent": "chat", "chat_response": _oai_raw}
                    break

                # ── Execute tool calls ──
                # Add assistant message with tool calls to conversation
                _oai_asst_msg = {"role": "assistant", "content": _oai_msg.content or None}
                _oai_asst_msg["tool_calls"] = [
                    {
                        "id": _otc.id,
                        "type": "function",
                        "function": {
                            "name": _otc.function.name,
                            "arguments": _otc.function.arguments,
                        }
                    }
                    for _otc in _oai_tool_calls
                ]
                _oai_messages.append(_oai_asst_msg)

                _oai_round_locs = set()
                _oai_known_tools = {
                    "search_codebase", "request_file",
                    "find_callers", "find_usages", "get_lines",
                    "list_prs", "get_pr_diff", "get_pr_comments",
                    "list_issues", "get_issue_comments", "diff_branches",
                    "list_files", "read_file", "search_code", "push_files",
                    "push_session_file", "check_deploy",
                    "create_spreadsheet",
                }

                for _otc in _oai_tool_calls:
                    _otc_name = _otc.function.name
                    _otc_parse_failed = False
                    _otc_parse_err_msg = ""
                    try:
                        _otc_input = json.loads(_otc.function.arguments) if _otc.function.arguments else {}
                    except json.JSONDecodeError as _otc_pe:
                        # Bug class (verified via OpenAI community + industry reports on
                        # tool-call argument failures): silently substituting {} here let
                        # branches below run on empty input and return misleading success-ish
                        # text (e.g. search_codebase's "already searched" message) even though
                        # nothing was actually searched — the model never learns its JSON was
                        # bad and can wander for rounds believing it already has data it
                        # doesn't. Skip dispatch entirely and tell the model explicitly.
                        _otc_input = {}
                        _otc_parse_failed = True
                        _otc_parse_err_msg = str(_otc_pe)[:200]
                        _dlog("oai_tool_use_args_json_error", tool=_otc_name,
                              raw=_otc.function.arguments[:200], session_id=session_id,
                              round=_oai_round, error=_otc_parse_err_msg)

                    _otc_result = ""

                    if _otc_parse_failed:
                        # Include the model's own broken output (truncated) rather than just
                        # the parser's error text. Per OpenAI community reports and structured-
                        # output best-practice write-ups, showing the exact malformed snippet
                        # (not a schema restatement — the model already has the tool schema
                        # from the tools array) is what lets the model spot its own specific
                        # escaping/truncation mistake instead of blindly repeating it.
                        _otc_raw_snippet = (_otc.function.arguments or "")[:300]
                        _otc_result = (
                            f"[ERROR] Arguments for '{_otc_name}' were not valid JSON: {_otc_parse_err_msg}\n"
                            f"Your call was: {_otc_raw_snippet}\n"
                            f"Re-call '{_otc_name}' with corrected, properly escaped JSON arguments — this call did not run."
                        )

                    elif _otc_name == "search_codebase":
                        _s_terms = _otc_input.get("terms", [])
                        _s_new = [t for t in _s_terms if t.lower() not in {s.lower() for s in _oai_searched_terms}]
                        if not _s_new:
                            _otc_result = "All requested terms already searched. Call submit_plan with what you have."
                        else:
                            yield sse({"type": "progress", "content":
                                       f"Searching for: {', '.join(_s_new[:3])} (round {_oai_round}/{_OAI_REACT_MAX})..."})
                            _s_hits = []
                            _s_seen = set()
                            for _s_fn, (_s_sm, _s_sf) in symbol_maps_by_name.items():
                                _s_ct = _s_sf.get("content", "") if isinstance(_s_sf, dict) else ""
                                if not _s_ct:
                                    continue
                                _s_lns = _s_ct.splitlines()
                                # Pass 1: AST symbol name match
                                if _s_sm:
                                    for _s_t in _s_new:
                                        _s_tl = _s_t.lower()
                                        for _s_sym in _s_sm.symbols:
                                            if _s_sym.name.lower() == _s_tl or _s_sym.full_path.lower() == _s_tl:
                                                _sk = f"{_s_fn}::{_s_sym.full_path}"
                                                if _sk not in _s_seen:
                                                    _s_seen.add(_sk)
                                                    _sl = _s_sym.code.splitlines()
                                                    _sn = "\n".join(
                                                        f"{_s_sym.start_line + j:5d}: {_sl[j]}"
                                                        for j in range(len(_sl))
                                                    )
                                                    _s_hits.append(
                                                        f"SYMBOL MATCH [{_s_fn} :: {_s_sym.full_path} "
                                                        f"({_s_sym.symbol_type.value}, L{_s_sym.start_line}–{_s_sym.end_line})]:\n{_sn}"
                                                    )
                                                break
                                # Pass 2: keyword grep with enclosing symbol
                                for _s_t in _s_new:
                                    _s_tl = _s_t.lower()
                                    for _s_li, _s_ln in enumerate(_s_lns):
                                        if _s_tl not in _s_ln.lower():
                                            continue
                                        _s_lineno = _s_li + 1
                                        _s_enc = None
                                        if _s_sm:
                                            _s_bsz = float("inf")
                                            for _s_sym in _s_sm.symbols:
                                                if _s_sym.start_line <= _s_lineno <= _s_sym.end_line:
                                                    _sz = _s_sym.end_line - _s_sym.start_line
                                                    if _sz < _s_bsz:
                                                        _s_bsz = _sz
                                                        _s_enc = _s_sym
                                        if _s_enc:
                                            _sk = f"{_s_fn}::{_s_enc.full_path}"
                                            if _sk not in _s_seen:
                                                _s_seen.add(_sk)
                                                _el = _s_enc.code.splitlines()
                                                _en = "\n".join(
                                                    f"{_s_enc.start_line + j:5d}: {_el[j]}"
                                                    for j in range(len(_el))
                                                )
                                                _s_hits.append(
                                                    f"GREP MATCH ('{_s_t}') [{_s_fn} :: {_s_enc.full_path} "
                                                    f"({_s_enc.symbol_type.value}, L{_s_enc.start_line}–{_s_enc.end_line})]:\n{_en}"
                                                )
                                        else:
                                            _sk = f"{_s_fn}::L{_s_lineno}"
                                            if _sk not in _s_seen:
                                                _s_seen.add(_sk)
                                                _ws = max(0, _s_li - 15)
                                                _we = min(len(_s_lns), _s_li + 16)
                                                _sr = "\n".join(
                                                    f"{_ws + j + 1:5d}: {_s_lns[_ws + j]}"
                                                    for j in range(_we - _ws)
                                                )
                                                _s_hits.append(f"GREP MATCH ('{_s_t}') [{_s_fn} L{_s_lineno}]:\n{_sr}")
                                        break
                            _oai_searched_terms.update(_s_new)
                            _oai_round_locs.update(_s_seen)
                            _otc_result = "\n\n".join(_s_hits) if _s_hits else "No matches found for: " + ", ".join(_s_new)
                            if _s_hits:
                                _hp = ", ".join(
                                    h.split("::")[1].split("(")[0].strip() if "::" in h else h[:40]
                                    for h in _s_hits[:3]
                                )
                                yield sse({"type": "progress", "content":
                                           f"Found: {_hp}"
                                           + (f" +{len(_s_hits)-3} more" if len(_s_hits) > 3 else "")})

                    elif _otc_name == "request_file":
                        _rf_name = _otc_input.get("filename", "")
                        _rf_match = None
                        for _rf_fn in symbol_maps_by_name:
                            if _rf_fn == _rf_name or _rf_fn.endswith(_rf_name) or _rf_name.endswith(_rf_fn):
                                _rf_match = _rf_fn
                                break
                        if _rf_match:
                            _, _rf_sf = symbol_maps_by_name[_rf_match]
                            _rf_ct = _rf_sf.get("content", "") if isinstance(_rf_sf, dict) else ""
                            _rf_lns = _rf_ct.splitlines()
                            _rf_num = "\n".join(f"{i+1:5d}: {l}" for i, l in enumerate(_rf_lns))
                            _otc_result = f"FILE: {_rf_match} ({len(_rf_lns)} lines)\n{_rf_num}"
                            yield sse({"type": "progress", "content": f"Loaded: {_rf_match} ({len(_rf_lns)} lines)"})
                        else:
                            _otc_result = f"File '{_rf_name}' not found. Available: {', '.join(symbol_maps_by_name.keys())}"

                    elif _otc_name in ("find_callers", "find_usages", "get_lines"):
                        _dlog("oai_tu_extra_search_tool_call", tool_name=_otc_name,
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        _es_key = f"{_otc_name}:{sorted(_otc_input.items())}"
                        if _es_key in _oai_extra_searched:
                            _otc_result = "Already requested — call submit_plan with what you have."
                        elif execute_architect_search_tool is None:
                            _otc_result = f"[{_otc_name} unavailable — module failed to load]"
                        else:
                            _oai_extra_searched.add(_es_key)
                            _es_label = _otc_input.get("name") or _otc_input.get("filename", "")
                            yield sse({"type": "progress", "content":
                                       f"{_otc_name.replace('_', ' ').title()}: {_es_label}..."})
                            _otc_result = execute_architect_search_tool(
                                _otc_name, _otc_input, symbol_maps_by_name, dlog=_dlog
                            )

                    elif _otc_name == "push_files":
                        _dlog("oai_tu_push_files_blocked",
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        _otc_result = (
                            "[BLOCKED] push_files is not allowed during the search/planning phase. "
                            "Include changes in submit_plan with intent='edit'."
                        )

                    elif _otc_name == "push_session_file":
                        _dlog("oai_tu_push_session_file_call",
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        try:
                            from services.github_natural_tag import push_session_file_from_db
                            _psf_parsed = {"tool": "push_session_file", "args": _otc_input}
                            _otc_result = push_session_file_from_db(
                                _psf_parsed, user_id, session_id, dlog=_dlog)
                        except Exception as _psf_err:
                            _otc_result = f"[push_session_file failed: {_psf_err}]"

                    elif _otc_name == "check_deploy":
                        _dlog("oai_tu_check_deploy_call",
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        try:
                            from services.deploy_status import check_deploy_status
                            _otc_result = check_deploy_status(user_id, _otc_input, dlog=_dlog)
                        except Exception as _cd_err:
                            _otc_result = f"[check_deploy failed: {_cd_err}]"
                        yield sse({"type": "progress", "content": "Checked deploy status"})

                    elif _otc_name == "create_spreadsheet":
                        _dlog("oai_tu_create_spreadsheet_call",
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        try:
                            from services.datalab.config import datalab_enabled
                            if not datalab_enabled():
                                _otc_result = "[create_spreadsheet unavailable — DataLab is not enabled]"
                            else:
                                _cs_filename = _otc_input.get("filename", "output.csv")
                                _cs_columns = _otc_input.get("columns", [])
                                _cs_rows = _otc_input.get("rows", [])
                                _cs_sheet = _otc_input.get("sheet_name", "Sheet1")
                                _cs_ext = _cs_filename.rsplit(".", 1)[-1].lower() if "." in _cs_filename else "csv"
                                _cs_kind = "csv" if _cs_ext in ("csv", "tsv") else "excel"
                                from services.datalab import persist as _dl_persist
                                _cs_desc = _dl_persist.persist_result(
                                    session_id=session_id, source_file_id="",
                                    source_filename=_cs_filename, source_kind=_cs_kind,
                                    source_delimiter=",", columns=_cs_columns, rows=_cs_rows,
                                    transform_sql="", origin="generated", sheet_name=_cs_sheet,
                                )
                                _otc_result = (
                                    f"✅ Created {_cs_desc['filename']} "
                                    f"({_cs_desc['row_count']} rows × {_cs_desc['column_count']} columns)"
                                )
                                yield sse({"type": "progress", "content":
                                           f"Created: {_cs_desc['filename']} ({_cs_desc['row_count']} rows)"})
                        except Exception as _cs_err:
                            _otc_result = f"[create_spreadsheet failed: {_cs_err}]"

                    elif _otc_name in ("list_prs", "get_pr_diff", "get_pr_comments", "list_issues", "get_issue_comments", "diff_branches", "list_files", "read_file", "search_code"):
                        _dlog("oai_tu_github_context_tool_call", tool_name=_otc_name,
                              tool_input=_otc_input, session_id=session_id, round=_oai_round)
                        try:
                            from services.github_context_tools import execute_github_context_tool
                        except Exception as _e_gh_imp:
                            execute_github_context_tool = None
                        if execute_github_context_tool is None:
                            _otc_result = f"[{_otc_name} unavailable — module failed to load]"
                        else:
                            yield sse({"type": "progress", "content":
                                       f"GitHub: {_otc_name.replace('_', ' ')}..."})
                            _otc_result = execute_github_context_tool(
                                _otc_name, _otc_input, user_id, dlog=_dlog, session_id=session_id
                            )
                            # P7: Register read_file result as session file
                            if _otc_name == "read_file" and _otc_result and not _otc_result.startswith("["):
                                try:
                                    from services.github_natural_tag import fetch_and_register_github_file
                                    _rf_parsed = {"tool": "read_file", "args": _otc_input}
                                    _rf_entry = fetch_and_register_github_file(
                                        _rf_parsed, user_id, session_id, dlog=_dlog)
                                    if _rf_entry and _rf_entry.get("content"):
                                        _rf_fname = _rf_entry["filename"]
                                        try:
                                            _rf_smap = parser.parse(_rf_entry["content"], _rf_fname)
                                            symbol_maps_by_name[_rf_fname] = (_rf_smap, _rf_entry)
                                        except Exception:
                                            symbol_maps_by_name[_rf_fname] = (None, _rf_entry)
                                        _oai_searched_terms.clear()
                                        _oai_round_locs.add(f"{_rf_fname}::REGISTERED")
                                        _otc_result += (
                                            f"\n\n[NOTE: '{_rf_fname}' is now loaded and EDITABLE + SEARCHABLE.]"
                                        )
                                except Exception:
                                    pass

                    else:
                        _otc_result = f"[Unknown tool: {_otc_name}]"
                        _dlog("oai_tu_unknown_tool", tool_name=_otc_name,
                              session_id=session_id, round=_oai_round)

                    # Add tool result to conversation (OpenAI format)
                    _oai_messages.append({
                        "role": "tool",
                        "tool_call_id": _otc.id,
                        "content": str(_otc_result)[:16000],
                    })

                # ── Adaptive round extension (mirrors Claude path) ──
                try:
                    _oai_new_locs = [
                        loc for loc in _oai_round_locs
                        if loc not in _oai_seen_across
                    ]
                    for loc in _oai_round_locs:
                        _oai_seen_across.add(loc)
                    if _oai_abs_round >= _OAI_HARD_CEILING:
                        _oai_round = _OAI_REACT_MAX - 1
                        _dlog("oai_tu_hard_ceiling",
                              session_id=session_id, abs_round=_oai_abs_round,
                              max_rounds=_OAI_REACT_MAX)
                    elif _oai_new_locs and _oai_abs_round < _OAI_HARD_CEILING:
                        _oai_round -= 1
                        _dlog("oai_tu_round_productive_extension",
                              session_id=session_id, abs_round=_oai_abs_round,
                              counted_round=_oai_round,
                              new_locations=len(_oai_new_locs))
                    elif not _oai_new_locs:
                        _dlog("oai_tu_round_stalled",
                              session_id=session_id, abs_round=_oai_abs_round,
                              counted_round=_oai_round)
                except Exception as _oai_ext_err:
                    _dlog("oai_tu_extension_error",
                          session_id=session_id, error=str(_oai_ext_err))

                print(f"[OAI_TOOL_USE] Round {_oai_round} done (abs={_oai_abs_round}, seen={len(_oai_seen_across)})")

            # End of OpenAI tool-use while loop
            if steer_inbox is not None:
                yield sse({"type": "steer_closed"})
                from services.steering import flush_unapplied as _flush_steer
                for _uev in _flush_steer(steer_inbox):
                    yield sse(_uev)
            if plan is None:
                plan = {"intent": "chat", "chat_response": "I couldn't determine what to do."}
            _oai_intent = plan.get("intent", "unknown")
            print(f"[OAI_TOOL_USE] Final: intent={_oai_intent} targets={len(plan.get('targets', []))}")

        intent = plan.get("intent", "chat")
        compliance.set_intent(intent)
        compliance.mark("architect_routing", ran=True, output_summary=f"intent={intent}")
        if intent == "edit":
            compliance.mark("import_check", ran=True,
                            output_summary="Architect scanned imports per SMART_ARCHITECT_SYSTEM prompt")
        else:
            compliance.mark("import_check", ran=False, reason=f"not_applicable: intent={intent}")

        # ── NEEDS CLARIFICATION: Architect doesn't have enough info to plan ──
        # Stream the clarification questions back as tokens.
        # On the next turn, conversation history carries the Q&A context
        # Safety: if 'search' intent leaked through any path, degrade gracefully.
        # Claude and OpenAI now have proper ReAct loops; this is a last-resort guard.
        if intent == "search":
            intent = "needs_clarification"
            plan.setdefault("clarification_response",
                "I searched the file but need a bit more context. "
                "Could you paste the function or element name you'd like to change?")
            compliance.set_intent(intent)


        if intent == "needs_clarification":
            clarification_response = plan.get(
                "clarification_response",
                "I need a bit more info before I start. " +
                " ".join(plan.get("questions", ["Could you clarify what you'd like?"]))
            )
            yield sse({"type": "progress", "content": "Scoping your request..."})
            words = clarification_response.split(" ")
            buffer = []
            for word in words:
                buffer.append(word)
                if len(buffer) >= 4:
                    yield sse({"type": "token", "content": " ".join(buffer) + " "})
                    buffer = []
                    await asyncio.sleep(0.008)
            if buffer:
                yield sse({"type": "token", "content": " ".join(buffer)})
            compliance.save()
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        if intent == "chat":
            chat_resp = plan.get("chat_response", "I analyzed your files. Here's what I found:\n\n" + plan.get("reasoning", ""))
            yield sse({"type": "progress", "content": "Generating response..."})
            # Stream word-by-word for nice UX
            words = chat_resp.split(" ")
            buffer = []
            for word in words:
                buffer.append(word)
                if len(buffer) >= 4:
                    yield sse({"type": "token", "content": " ".join(buffer) + " "})
                    buffer = []
                    await asyncio.sleep(0.008)
            if buffer:
                yield sse({"type": "token", "content": " ".join(buffer)})
            compliance.save()
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        # ── CREATE intent — Claude writes brand-new files ──────────────────
        if intent == "create":
            compliance.set_intent("create")
            new_file_specs = plan.get("new_files", [])
            if not new_file_specs:
                # Malformed plan — fall back to clarification
                yield sse({"type": "token", "content": "I understood you want to create something new, but couldn't determine the file details. Could you describe what the file should do?"})
                compliance.save()
                yield sse({"type": "done", "content": "", "model": _model_used})
                return

            # Build codebase context for the file creator
            _creator_context = _build_codebase_context_for_creator(symbol_maps_by_name)
            created_files = []

            for _spec in new_file_specs:
                _fname = _spec.get("filename", "new_file.ts")
                yield sse({"type": "progress", "content": f"✍️ Creating {_fname}..."})
                try:
                    _file_result = await run_file_creator(
                        file_spec=_spec,
                        codebase_context=_creator_context,
                        user_id=user_id,
                    )
                    # Run QA on the created file
                    try:
                        _create_qa = await _run_qa_for_new_file(
                            file_result=_file_result,
                            codebase_context=_creator_context,
                            user_id=user_id,
                        )
                        _file_result["qa_result"] = _create_qa
                        _qa_icon = {"safe": "✅", "warning": "⚠️", "blocked": "🚫"}.get(
                            _create_qa.get("verdict", "safe"), "✅"
                        )
                        yield sse({"type": "progress", "content": (
                            f"{_qa_icon} {_fname} ready "
                            f"({len(_file_result.get('content','').splitlines())} lines) "
                            f"— QA {_create_qa.get('summary', '')}"
                        )})
                    except Exception as _cqe:
                        yield sse({"type": "progress", "content": f"✅ {_fname} ready ({len(_file_result.get('content','').splitlines())} lines)"})
                        print(f"[QA_CREATE] Skipped: {_cqe}")
                    created_files.append(_file_result)
                except Exception as _cfe:
                    yield sse({"type": "progress", "content": f"⚠️ Could not create {_fname}: {_cfe}"})

            if not created_files:
                yield sse({"type": "token", "content": "File creation failed. Try being more specific about what the file should contain."})
                compliance.save()
                yield sse({"type": "done", "content": "", "model": _model_used})
                return

            compliance.mark("file_creation", ran=True,
                            output_summary=f"{len(created_files)} file(s) created")

            create_result = {
                "intent": "create",
                "summary": plan.get("summary", f"Created {len(created_files)} new file(s)"),
                "reasoning": plan.get("reasoning", ""),
                "new_files": created_files,
                "risks": plan.get("risks", []),
                "changes_by_file": {},   # required by SmartResult schema; empty for pure create
                "skipped_changes": [],
            }

            # If Architect also planned edits to existing files (mixed create+edit),
            # run the surgical pipeline for those targets too
            _create_targets = plan.get("targets", [])
            if _create_targets:
                yield sse({"type": "progress", "content": f"Updating {len(_create_targets)} existing file(s)..."})
                plan["targets"] = _create_targets
                plan["intent"] = "edit"
                compliance.set_intent("edit")
                _pending_create_result = create_result
            else:
                compliance.save()
                result_json = json.dumps(create_result)
                yield sse({"type": "smart_result", "model": _model_used, "content": result_json})
                yield sse({"type": "done", "content": "", "model": _model_used})
                return

        else:
            _pending_create_result = None

        # CODE EDIT intent — run surgical pipeline
        targets = plan.get("targets", [])
        if not targets:
            # No targets identified — fall back to chat
            fallback = f"I can see what you want to change, but I'm having trouble pinpointing the exact code to edit.\n\n**What I understood:** {plan.get('reasoning', '')}\n\nCould you be a bit more specific? For example: *\"In LoginPage.tsx, change the background color of the header\"*"
            for word in fallback.split(" "):
                yield sse({"type": "token", "content": word + " "})
                await asyncio.sleep(0.005)
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        yield sse({"type": "progress", "content": f"Plan ready: {len(targets)} change(s) identified"})
        yield sse({"type": "progress", "content": "Surgeon writing code..."})

        # Build cross-file context for QA agent (symbol summaries of ALL session files)
        _qa_other_context_parts = []
        for _fn, (_sm, _sf) in symbol_maps_by_name.items():
            if _sm is None:
                continue
            _syms_brief = [f"  {s.full_path} ({s.end_line - s.start_line + 1}L)" for s in _sm.symbols[:20]]
            _qa_other_context_parts.append(f"FILE: {_fn}\n" + "\n".join(_syms_brief))
        _qa_other_context = "\n\n".join(_qa_other_context_parts)

        # Text-search assist: redirect mis-targeted symbols
        # Extract quoted text manually (avoids 're' module scoping issues)
        _used_focus_lines = set()  # prevent multiple targets from collapsing to same line
        _quoted_texts = []
        for _qc in ["'", '"']:
            _rest = user_request
            while _qc in _rest:
                _start = _rest.index(_qc)
                _after = _rest[_start + 1:]
                if _qc in _after:
                    _end = _after.index(_qc)
                    _quoted = _after[:_end]
                    if len(_quoted) >= 3:
                        _quoted_texts.append(_quoted)
                    _rest = _after[_end + 1:]
                else:
                    break
        for qi, target in enumerate(targets):
            if not _quoted_texts:
                break
            target_filename = target.get("filename", "")
            # Find the file and its symbol map
            _smap_match = None
            _sf_match = None
            for fn in symbol_maps_by_name:
                if fn == target_filename or fn.endswith(target_filename) or target_filename.endswith(fn):
                    _smap_match, _sf_match = symbol_maps_by_name[fn]
                    break
            if not _smap_match or not _sf_match:
                continue
            _file_content = _sf_match.get("content", "") if isinstance(_sf_match, dict) else ""
            if not _file_content:
                continue
            _file_lines = _file_content.splitlines()
            sp = target.get("symbol_path", "")

            # FIX v3.2.1: If Architect provided an exact target_line (from ReAct search results),
            # use it directly to create a focused window. Skip text-search fallback entirely.
            # This prevents label text at wrong line from hijacking the edit target.
            _tl_direct = target.get("target_line")
            if _tl_direct:
                try:
                    _tl_int = int(_tl_direct)
                    if 1 <= _tl_int <= len(_file_lines) and _tl_int not in _used_focus_lines:
                        _tl_total = len(_file_lines)
                        _tl_ws = max(1, _tl_int - 100)
                        _tl_we = min(_tl_total, _tl_int + 100)
                        _tl_vcode = "\n".join(_file_lines[_tl_ws - 1:_tl_we])
                        _tl_vname = "_focused_L{}".format(_tl_int)
                        from models.schemas import SymbolInfo as _SI_tl, SymbolType as _ST_tl
                        _tl_vsym = _SI_tl(
                            name=_tl_vname, symbol_type=_ST_tl.VARIABLE,
                            start_line=_tl_ws, end_line=_tl_we,
                            parent=None, indentation=0, code=_tl_vcode,
                            signature="target_line window around line {}".format(_tl_int)
                        )
                        _smap_match.symbols.append(_tl_vsym)
                        targets[qi]["symbol_path"] = _tl_vname
                        _used_focus_lines.add(_tl_int)
                        continue  # skip text-search fallback — direct line target is authoritative
                except (ValueError, TypeError):
                    pass  # invalid target_line — fall through to text-search fallback

            # Find the targeted symbol
            _tsym = None
            for sym in _smap_match.symbols:
                if sym.full_path == sp or sym.name == sp:
                    _tsym = sym
                    break
            if not _tsym:
                continue
            # Check if any quoted text is missing from the targeted symbol
            for qt in _quoted_texts:
                if len(qt) < 3:
                    continue
                if qt.lower() in _tsym.code.lower():
                    # Text IS in the symbol, but if symbol is large (>50 lines),
                    # create a focused window around the text line for better Surgeon accuracy
                    _tsym_size = _tsym.end_line - _tsym.start_line + 1
                    if _tsym_size > 50:
                        # FIX v3.2.1: Search WITHIN the targeted symbol's own line range.
                        # The old code scanned from line 1 and found the first occurrence
                        # globally (e.g. a label 500 lines BEFORE the actual input element),
                        # creating _focused_L8834 instead of _focused_L9318.
                        _tline_inner = None
                        _sym_lo = _tsym.start_line - 1  # 0-indexed
                        _sym_hi = min(_tsym.end_line, len(_file_lines))
                        for li_off in range(_sym_lo, _sym_hi):
                            candidate_line = _tsym.start_line + (li_off - _sym_lo)
                            if (qt.lower() in _file_lines[li_off].lower()
                                    and candidate_line not in _used_focus_lines):
                                _tline_inner = candidate_line
                                break
                        # Fallback: if not found within symbol (rare edge case), try global
                        if _tline_inner is None:
                            for li, line in enumerate(_file_lines, 1):
                                if qt.lower() in line.lower() and li not in _used_focus_lines:
                                    _tline_inner = li
                                    break
                        if _tline_inner:
                            _used_focus_lines.add(_tline_inner)
                            total = len(_file_lines)
                            ws = max(1, _tline_inner - SYMBOL_FOCUS_WINDOW // 4)
                            we = min(total, _tline_inner + SYMBOL_FOCUS_WINDOW // 4)
                            vcode = "\n".join(_file_lines[ws - 1:we])
                            vname = f"_focused_L{_tline_inner}"
                            from models.schemas import SymbolInfo as _SI2, SymbolType as _ST2
                            vsym = _SI2(name=vname, symbol_type=_ST2.VARIABLE, start_line=ws, end_line=we,
                                       parent=None, indentation=0, code=vcode,
                                       signature=f"focused window around line {_tline_inner}")
                            _smap_match.symbols.append(vsym)
                            targets[qi]["symbol_path"] = vname
                    continue  # Text is in the symbol — no redirect needed (or already redirected)
                # Find where the text actually is — skip lines already used by other targets
                # (prevents multi-target edits from all collapsing to the same location)
                _tline = None
                for li, line in enumerate(_file_lines, 1):
                    if qt.lower() in line.lower() and li not in _used_focus_lines:
                        _tline = li
                        break
                if _tline is None:
                    continue
                # Find narrowest symbol containing that line
                _best = None
                _best_size = float("inf")
                for sym in _smap_match.symbols:
                    if sym.start_line <= _tline <= sym.end_line:
                        sz = sym.end_line - sym.start_line
                        if sz < _best_size:
                            _best_size = sz
                            _best = sym
                if _best and _best.full_path != sp:
                    _used_focus_lines.add(_tline)
                    targets[qi]["symbol_path"] = _best.full_path
                elif not _best:
                    # Create virtual window
                    _used_focus_lines.add(_tline)
                    total = len(_file_lines)
                    ws = max(1, _tline - TEXT_SEARCH_WINDOW)
                    we = min(total, _tline + TEXT_SEARCH_WINDOW)
                    vcode = "\n".join(_file_lines[ws - 1:we])
                    vname = f"_text_region_L{_tline}"
                    from models.schemas import SymbolInfo as _SI, SymbolType as _ST
                    vsym = _SI(name=vname, symbol_type=_ST.VARIABLE, start_line=ws, end_line=we,
                               parent=None, indentation=0, code=vcode, signature=f"text region around line {_tline}")
                    _smap_match.symbols.append(vsym)
                    targets[qi]["symbol_path"] = vname

        changes_by_file = {}
        _parse_skipped = []  # files skipped because smap is None (not parsed as code)

        for i, target in enumerate(targets):
            target_filename = target.get("filename", "")

            # Find matching file (exact or suffix match)
            matched_name = None
            if target_filename in symbol_maps_by_name:
                matched_name = target_filename
            else:
                for fn in symbol_maps_by_name:
                    if fn.endswith(target_filename) or target_filename.endswith(fn):
                        matched_name = fn
                        break

            if not matched_name:
                continue

            smap, sf = symbol_maps_by_name[matched_name]
            if smap is None:
                _parse_skipped.append(matched_name)
                continue

            yield sse({"type": "progress", "content": f"Surgeon: {matched_name} → {target.get('symbol_path', '?')} ({i+1}/{len(targets)})"})

            symbol_path = target.get("symbol_path", "")
            ct_str = target.get("change_type", "modify")

            # Find symbol in map
            symbol = None
            for sym in smap.symbols:
                if sym.full_path == symbol_path or sym.name == symbol_path:
                    symbol = sym
                    break

            # v3.11.1: Containment validation for dict-based targets (run_pipeline_stream path)
            # If the found symbol doesn't contain target_line, use the one that does.
            _tline_cv = target.get("target_line")
            if _tline_cv and symbol is not None:
                if not (symbol.start_line <= _tline_cv <= symbol.end_line):
                    _cv_containing = next(
                        (s for s in smap.symbols if s.start_line <= _tline_cv <= s.end_line),
                        None
                    )
                    if _cv_containing:
                        print(
                            f"[PIPELINE] v3.11.1 containment fix: '{symbol_path}' "
                            f"(L{symbol.start_line}–{symbol.end_line}) does not contain "
                            f"target_line {_tline_cv} → '{_cv_containing.full_path}' "
                            f"(L{_cv_containing.start_line}–{_cv_containing.end_line})"
                        )
                        symbol = _cv_containing

            ct = ChangeType(ct_str) if ct_str in ("modify", "add", "delete", "refactor") else ChangeType.MODIFY

            if symbol is None and ct == ChangeType.ADD:
                parent_name = ".".join(symbol_path.split(".")[:-1])
                if parent_name:
                    symbol = next(
                        (s for s in smap.symbols if s.full_path == parent_name or s.name == parent_name),
                        None
                    )
                if symbol is None and smap.symbols:
                    # Fall back to first class or last function
                    symbol = next((s for s in smap.symbols if s.symbol_type.value == "class"), smap.symbols[0])

            if symbol is None:
                # Fuzzy fallback: try partial name match (e.g. Architect said "LeftPanel" but
                # TSX only has "LoginPage" — find any symbol whose name contains the requested
                # name as a substring, or whose range contains the target_line if provided)
                _tline_fb = target.get("target_line")
                if _tline_fb:
                    symbol = next(
                        (s for s in smap.symbols
                         if s.start_line <= _tline_fb <= s.end_line),
                        None
                    )
                if symbol is None:
                    # Partial name match
                    sp_lower = symbol_path.lower().split(".")[-1]
                    symbol = next(
                        (s for s in smap.symbols
                         if sp_lower in s.full_path.lower() or s.full_path.lower() in sp_lower),
                        None
                    )
                if symbol is None and smap.symbols:
                    # Last resort: use the largest symbol (most likely the main component)
                    symbol = max(smap.symbols, key=lambda s: s.end_line - s.start_line)
                    print(f"[PIPELINE] symbol '{symbol_path}' not found — falling back to largest symbol '{symbol.full_path}'")
                if symbol is None:
                    continue

            change_target = ChangeTarget(
                symbol_path=symbol_path,
                change_type=ct,
                description=target.get("description", ""),
                new_logic=target.get("new_logic", ""),
                dependencies=[],
                confidence=target.get("confidence", 7),
                import_changes=target.get("import_changes", []),
                context_needs=target.get("context_needs", []),
                surgeon_context=target.get("surgeon_context", []),
                target_line=target.get("target_line"),  # v3.11.2: pass through for deterministic delete
            )

            # ── Oversized symbol guardrail ──
            # If symbol is >500 lines, try to find a more specific child symbol.
            #
            # v3.11.0: tightened heuristic. Previously a child <100 lines got +3
            # for being small, so any tiny irrelevant subcomponent (e.g. StatPill)
            # could win against the actual edit target with best_score=3 from
            # smallness alone. That misrouted the Surgeon to code that didn't
            # contain the tokens the plan asked for, and it emitted the empty
            # "already correct" block, producing the "no changes whatsoever" QA.
            #
            # New rules:
            #   - A child must meet MIN_NARROW_SCORE on keyword match alone.
            #     Smallness no longer counts toward the threshold — it only
            #     breaks ties between otherwise-qualifying candidates.
            #   - If the architect supplied target_line, a child whose range
            #     contains that line is decisively preferred (large bonus).
            #   - "redesign / restyle / rewrite" descriptions skip narrowing
            #     entirely: those changes are component-wide by definition.
            symbol_size = symbol.end_line - symbol.start_line + 1
            _original_symbol_size = symbol_size  # v3.12: save before any narrowing
            MIN_NARROW_SCORE = 10  # one name-match (+10) or two code-matches (+5+5)
            _REDESIGN_KEYWORDS = ("redesign", "restyle", "rewrite", "modernize",
                                  "overhaul", "revamp", "refactor",
                                  "full redesign", "complete redesign", "entire panel",
                                  "whole panel", "new design", "fresh design")
            _desc_combined = (target.get("description", "") + " "
                              + target.get("new_logic", "")).lower()
            _is_redesign = any(k in _desc_combined for k in _REDESIGN_KEYWORDS)
            _target_line_hint = target.get("target_line")
            try:
                _target_line_hint = int(_target_line_hint) if _target_line_hint else None
            except (ValueError, TypeError):
                _target_line_hint = None

            if symbol_size > 500 and not _is_redesign:
                # Look for child symbols within this symbol's range
                child_candidates = [
                    s for s in smap.symbols
                    if s.start_line >= symbol.start_line
                    and s.end_line <= symbol.end_line
                    and s.full_path != symbol.full_path
                    and (s.end_line - s.start_line + 1) < symbol_size
                ]
                # Try to find a child that matches the target description
                desc_lower = _desc_combined
                best_child = None
                best_score = 0
                for child in child_candidates:
                    child_size = child.end_line - child.start_line + 1
                    if child_size > 500:
                        continue  # Skip huge children too
                    # Score by keyword match in symbol name/code only — NOT by size.
                    score = 0
                    child_name_lower = child.full_path.lower()
                    for keyword in desc_lower.split():
                        if len(keyword) > 3 and keyword in child_name_lower:
                            score += 10
                        if len(keyword) > 3 and keyword in child.code[:500].lower():
                            score += 5
                    # Architect target_line containment is decisive
                    if (_target_line_hint is not None
                            and child.start_line <= _target_line_hint <= child.end_line):
                        score += 25
                    # Below threshold → not a real match, don't narrow into it
                    if score < MIN_NARROW_SCORE:
                        continue
                    # Tie-break by smallness (more surgical) only after threshold passes
                    if score > best_score or (score == best_score and best_child
                                              and child_size < (best_child.end_line - best_child.start_line + 1)):
                        best_score = score
                        best_child = child
                if best_child:
                    yield sse({"type": "progress", "content": f"Narrowing: {symbol.full_path} ({symbol_size}L) → {best_child.full_path} ({best_child.end_line - best_child.start_line + 1}L) [score={best_score}]"})
                    symbol = best_child
                elif symbol_size > 1000:
                    # No good child found — create a focused window (±100 lines around midpoint of description keywords)
                    # Use the target description to estimate where the change is needed
                    all_lines = sf["content"].splitlines()
                    search_terms = [w for w in desc_lower.split() if len(w) > 3]
                    best_line = symbol.start_line + symbol_size // 2  # default: middle
                    for li in range(symbol.start_line - 1, min(symbol.end_line, len(all_lines))):
                        line_lower = all_lines[li].lower() if li < len(all_lines) else ""
                        if any(term in line_lower for term in search_terms):
                            best_line = li + 1
                            break
                    window_start = max(symbol.start_line, best_line - SYMBOL_FOCUS_WINDOW)
                    window_end = min(symbol.end_line, best_line + SYMBOL_FOCUS_WINDOW)
                    windowed_code = "\n".join(all_lines[window_start - 1:window_end])
                    from models.schemas import SymbolInfo as _SI, SymbolType as _ST
                    symbol = _SI(
                        name=f"{symbol.name}_window",
                        symbol_type=symbol.symbol_type,
                        start_line=window_start,
                        end_line=window_end,
                        parent=symbol.parent,
                        indentation=symbol.indentation,
                        code=windowed_code,
                        signature=f"Focused window L{window_start}-{window_end} of {symbol.full_path}",
                    )
                    yield sse({"type": "progress", "content": f"Focused window: L{window_start}-{window_end} ({window_end - window_start + 1} lines)"})
            elif symbol_size > 500 and _is_redesign:
                # Redesign-class request: don't narrow — the Surgeon needs the whole component.
                yield sse({"type": "progress", "content": f"Redesign mode: keeping full symbol {symbol.full_path} ({symbol_size}L), narrowing skipped"})

            # ── Size-based routing: large rewrites or redesigns → Claude direct ─
            # When the Surgeon is Claude and the target symbol is large (>300L) or
            # is a redesign-class request, skip SEARCH/REPLACE entirely. Claude
            # receives the full file and outputs a complete new file via tool_use.
            # This eliminates the focused-window truncation problem for multi-region
            # rewrites that span 800+ lines across 4+ non-contiguous blocks.
            _surg_model_route = get_setting("surgeon_model", "claude-sonnet-5")
            _symbol_size_route = symbol.end_line - symbol.start_line + 1
            # v3.12: use original (pre-narrowing) size — narrowing must not defeat routing
            _use_direct_rewrite = (
                (_is_redesign or _original_symbol_size > 250)
            )

            _dr_new_code = None
            _dr_confidence = None
            _dr_surg_notes = None
            _dr_operations = None
            _dr_diff = None
            _dr_qa_result = None
            _dr_effective_original = None
            _dr_full_after_lint = None

            if _use_direct_rewrite:
                yield sse({"type": "progress", "content": f"Full-file rewrite: {_surg_model_route} writing complete {matched_name} ({_symbol_size_route}L symbol)..."})
                _dr_ok = False
                try:
                    if _is_claude_model(_surg_model_route):
                        _dr = await _run_claude_direct_rewrite(
                            file_content=sf["content"],
                            filename=matched_name,
                            change_description=change_target.description,
                            new_logic=change_target.new_logic,
                            architect_plan=plan,
                            anthropic_key=_get_anthropic_key(user_id),
                            model=_surg_model_route,
                        )
                    else:
                        _dr = await _run_gpt_direct_rewrite(
                            file_content=sf["content"],
                            filename=matched_name,
                            change_description=change_target.description,
                            new_logic=change_target.new_logic,
                            architect_plan=plan,
                            user_id=user_id,
                            model=_surg_model_route,
                        )
                    _dr_new_code = _dr["new_file_content"]
                    _dr_confidence = _dr.get("confidence", 8)
                    _dr_surg_notes = _dr.get("notes", [])
                    _dr_operations = [{"find": sf["content"], "replace": _dr_new_code}]
                    _dr_diff = _make_diff(sf["content"], _dr_new_code, matched_name)
                    _dr_effective_original = sf["content"]
                    _dr_full_after_lint = _dr_new_code
                    _dr_ok = True
                except Exception as _dr_exc:
                    _dr_err_msg = str(_dr_exc)[:160]
                    print(f"[DIRECT_REWRITE] Failed: {_dr_exc} — falling back to Surgeon")
                    _dlog("direct_rewrite_failed",
                          session_id=session_id,
                          error_type=type(_dr_exc).__name__,
                          error=str(_dr_exc)[:300],
                          user_id=user_id)
                    yield sse({"type": "progress", "content": f"⚠️ Direct rewrite failed ({type(_dr_exc).__name__}: {_dr_err_msg}) — falling back to Surgeon"})
                    _use_direct_rewrite = False

                if _dr_ok:
                    _dr_qa_result = await run_qa_agent(
                        original_code=sf["content"],
                        new_code=_dr_new_code,
                        change_description=change_target.description,
                        new_logic=change_target.new_logic,
                        symbol_path=symbol_path,
                        filename=matched_name,
                        other_files_context="",
                        session_id=session_id or "",
                        user_id=user_id,
                        architect_risks=plan.get("risks", []),
                        targeted_context="",
                    )
                    _dr_qa_icon = {"safe": "✅", "warning": "⚠️", "blocked": "🚫", "skipped": "⏭"}.get(
                        _dr_qa_result.get("verdict", "skipped"), "⏭"
                    )
                    yield sse({"type": "progress", "content": f"QA {_dr_qa_icon} {_dr_qa_result.get('summary', '')} (score: {_dr_qa_result.get('qa_score', '?')})"})
                    compliance.mark("qa_review", ran=True,
                                    output_summary=f"direct-rewrite QA: {_dr_qa_result.get('verdict', 'skipped')}")

                    # ── Assemble SurgicalChange and skip Surgeon ──────────────
                    from models.schemas import SurgicalOperation as _SO_DR
                    _dr_ops = [_SO_DR(find=op.get("find",""), replace=op.get("replace","")) for op in _dr_operations]
                    _dr_change = SurgicalChange(
                        id=str(uuid.uuid4()),
                        symbol=symbol,
                        original_code=_dr_effective_original,
                        new_code=_dr_new_code,
                        diff=_dr_diff,
                        confidence=_dr_confidence,
                        description=target.get("description", ""),
                        applied=False,
                        surgeon_notes=_dr_surg_notes or [],
                        qa_result=_dr_qa_result,
                        operations=_dr_ops,
                    )
                    if matched_name not in changes_by_file:
                        changes_by_file[matched_name] = {"file": sf, "changes": []}
                    changes_by_file[matched_name]["changes"].append(_dr_change)
                    continue  # skip Surgeon retry loop for this target

            # ── v3.10.0: Resolve Claude's surgeon_context before Surgeon runs ─
            # v3.11.0: resolution moved INSIDE the retry loop so QA-flagged
            # identifiers can be added on retry. The architect's plan only
            # knows what it knew at planning time; if QA later reports
            # "you missed scanColor, badgeBg, …", we resolve those symbols
            # too and inject them on the next attempt.
            try:
                from services.context_resolver import (
                    resolve_context_requests as _resolve_ctx,
                    describe_requests as _describe_ctx,
                )
                _have_resolver = True
            except Exception as _ctx_imp_exc:
                print(f"[CONTEXT_RESOLVER] Import failed: {_ctx_imp_exc}")
                _have_resolver = False

            def _build_surgeon_context_for_attempt(
                base_requests: list,
                qa_verdict: dict,
            ) -> str:
                """Resolve architect's surgeon_context plus QA-derived symbol/grep
                requests mined from the previous QA verdict's text fields."""
                if not _have_resolver:
                    return ""
                _reqs = list(base_requests or [])
                if qa_verdict:
                    import re as _re_local
                    _qa_text_parts = [
                        qa_verdict.get("summary", "") or "",
                        qa_verdict.get("plan_deviation", "") or "",
                    ]
                    for _qk in ("import_issues", "type_errors", "logic_errors", "downstream_risks"):
                        _qa_text_parts.extend(str(x) for x in (qa_verdict.get(_qk) or []))
                    for _rv in (qa_verdict.get("risk_verdicts") or []):
                        if isinstance(_rv, dict):
                            _qa_text_parts.append(str(_rv.get("reason", "") or ""))
                            _qa_text_parts.append(str(_rv.get("risk", "") or ""))
                    _qa_text = " ".join(_qa_text_parts)
                    # Identifier-shaped tokens: camelCase, PascalCase, SNAKE_CASE.
                    # Length ≥ 4 avoids matching English noise like "the", "and".
                    _ident_re = _re_local.compile(
                        r"\b(?:[A-Z][A-Z0-9_]{3,}|[a-z][a-zA-Z0-9]{3,}|[A-Z][a-zA-Z0-9]{3,})\b"
                    )
                    # Stopwords likely to slip through — common QA-verdict English.
                    _STOP = {
                        "true", "false", "null", "none", "this", "that", "with", "from",
                        "into", "have", "been", "were", "will", "would", "should", "could",
                        "missing", "missed", "added", "added.", "removed", "change", "changes",
                        "changed", "expected", "actual", "should.", "code", "file", "files",
                        "symbol", "symbols", "function", "functions", "method", "methods",
                        "value", "values", "field", "fields", "property", "properties",
                    }
                    _seen_idents: set = set()
                    for _tok in _ident_re.findall(_qa_text):
                        _tl = _tok.lower()
                        if _tl in _STOP or _tl in _seen_idents:
                            continue
                        _seen_idents.add(_tl)
                        _reqs.append({"type": "symbol", "name": _tok})
                        _reqs.append({"type": "grep",   "pattern": _tok})
                        if len(_seen_idents) >= 8:  # cap to protect context window
                            break
                if not _reqs:
                    return ""
                try:
                    return _resolve_ctx(
                        requests=_reqs,
                        symbol_maps_by_name=symbol_maps_by_name,
                        requesting_file=matched_name,
                    ) or ""
                except Exception as _resolve_exc:
                    print(f"[CONTEXT_RESOLVER] Resolve failed: {_resolve_exc}")
                    return ""

            # ── Surgeon retry loop (linter + QA feedback) ───────────────────
            _linter_feedback_for_retry: list = []
            _qa_feedback_for_retry: dict = {}       # QA verdict injected on semantic retry
            _full_after_lint: str = ""
            _MAX_SURGEON_ATTEMPTS = 3               # +1 for QA semantic retry
            _surgeon_context_reqs = change_target.surgeon_context
            _original_symbol_code = symbol.code     # preserve for v3.11.0 fix (a)

            for _surgeon_attempt in range(_MAX_SURGEON_ATTEMPTS):
                # Re-resolve context every attempt; expands with QA-flagged symbols on retry.
                _resolved_surgeon_ctx = _build_surgeon_context_for_attempt(
                    _surgeon_context_reqs, _qa_feedback_for_retry,
                )
                if _surgeon_context_reqs or _qa_feedback_for_retry:
                    if _resolved_surgeon_ctx:
                        _n = len(_resolved_surgeon_ctx.splitlines())
                        _label = " (with QA-flagged symbols)" if _qa_feedback_for_retry else ""
                        try:
                            _desc = _describe_ctx(_surgeon_context_reqs) if _have_resolver else "context"
                        except Exception:
                            _desc = "context"
                        yield sse({"type": "progress", "content": f"📦 Resolving Surgeon context{_label}: {_desc}"})
                        yield sse({"type": "progress", "content": f"✅ Surgeon context ready ({_n} lines injected)"})
                    elif _surgeon_context_reqs:
                        yield sse({"type": "progress", "content": "⚠️ surgeon_context items not found — proceeding without them"})

                new_code, confidence, _surg_notes, _needed_imports, _operations = run_surgeon(
                    symbol, change_target, sf["content"], user_id=user_id,
                    extra_context=_resolved_surgeon_ctx,
                    linter_feedback=_linter_feedback_for_retry if _linter_feedback_for_retry else None,
                    qa_feedback=_qa_feedback_for_retry if _qa_feedback_for_retry else None,
                    forbid_noop=bool(_qa_feedback_for_retry) or ct == ChangeType.DELETE,
                )
                _is_changed = new_code.rstrip() != symbol.code.rstrip()
                _attempt_label = f" (attempt {_surgeon_attempt+1})" if _surgeon_attempt > 0 else ""
                print(f"[PIPELINE] attempt={_surgeon_attempt+1} {len(_operations)} ops, changed={_is_changed}, new={len(new_code)}, orig={len(symbol.code)}")
                diff = _make_diff(_original_symbol_code, new_code, symbol_path)

                # ── QA Agent ──────────────────────────────────────────────────
                _other_ctx_for_qa = "\n\n".join(
                    p for p in _qa_other_context_parts
                    if not p.startswith(f"FILE: {matched_name}")
                )
                _effective_original = getattr(symbol, "_file_window_original", None) or symbol.code

                # Build targeted context: actual callers/usages of the changed symbol.
                # This replaces the generic other_files_context truncation with precise,
                # relevant code that the QA agent can reason about directly.
                _targeted_qa_ctx = ""
                try:
                    from services.context_resolver import resolve_context_requests as _resolve_for_qa
                    _sym_name = symbol.name if symbol and symbol.name else ""
                    if _sym_name:
                        _targeted_qa_ctx = _resolve_for_qa(
                            requests=[
                                {"type": "callers", "name": _sym_name},
                                {"type": "usages",  "name": _sym_name},
                            ],
                            symbol_maps_by_name=symbol_maps_by_name,
                            requesting_file=matched_name,
                        )
                except Exception as _tqe:
                    print(f"[QA_CONTEXT] Skipped: {_tqe}")

                # Build context for QA about other changes in this same request
                _same_run_ctx = ""
                if len(targets) > 1:
                    _other_summaries = []
                    for _oj, _ot in enumerate(targets):
                        if _oj != i and getattr(_ot, "description", ""):
                            _ot_sym = getattr(_ot, "symbol_path", "unknown")
                            _other_summaries.append(
                                f"  \u2022 [{_ot_sym} in {matched_name}] {_ot.description}"
                            )
                    if _other_summaries:
                        _same_run_ctx = "\n".join(_other_summaries[:6])

                _qa_result = await run_qa_agent(
                    original_code=_effective_original,
                    new_code=new_code,
                    change_description=change_target.description,
                    new_logic=change_target.new_logic,
                    symbol_path=symbol_path,
                    filename=matched_name,
                    other_files_context=_other_ctx_for_qa,
                    session_id=session_id or "",
                    user_id=user_id,
                    architect_risks=plan.get("risks", []),
                    targeted_context=_targeted_qa_ctx,
                    qa_feedback=_qa_feedback_for_retry if _qa_feedback_for_retry else None,
                    same_run_context=_same_run_ctx,
                )
                _qa_icon = {"safe": "✅", "warning": "⚠️", "blocked": "🚫", "skipped": "⏭"}.get(
                    _qa_result.get("verdict", "skipped"), "⏭"
                )
                yield sse({"type": "progress", "content": f"QA {_qa_icon} {_qa_result.get('summary', '')} (score: {_qa_result.get('qa_score', '?')}){_attempt_label}"})
                _qa_ran = _qa_result.get("status") not in ("timeout", "error")
                compliance.mark("qa_review", ran=_qa_ran,
                                reason=(None if _qa_ran else _qa_result.get("status")),
                                output_summary=f"verdict={_qa_result.get('verdict')} score={_qa_result.get('qa_score')}")

                # ── Tree-sitter syntax check ───────────────────────────────────
                try:
                    from services.syntax_validator import validate_syntax as _validate_syntax
                    from services.syntax_validator import count_errors as _count_errors
                    _orig_err_count = _count_errors(sf["content"], matched_name)
                    _full_after_ops = sf["content"]
                    for _sop in _operations:
                        _sfind = _sop.get("find", "")
                        _srepl = _sop.get("replace", "")
                        if _sfind and _sfind in _full_after_ops:
                            _full_after_ops = _full_after_ops.replace(_sfind, _srepl, 1)
                    _new_err_count = _count_errors(_full_after_ops, matched_name)
                    if _new_err_count > _orig_err_count:
                        _syntax_errors = _validate_syntax(_full_after_ops, matched_name)
                        yield sse({"type": "progress", "content": f"🔴 Compile check: {_syntax_errors[0]['message']} (line {_syntax_errors[0]['line']})"})
                        if not isinstance(_qa_result.get("risk_verdicts"), list):
                            _qa_result["risk_verdicts"] = []
                        for _serr in _syntax_errors:
                            _qa_result["risk_verdicts"].append({
                                "risk": _serr["message"],
                                "status": "blocked",
                                "reason": f"Compile error at line {_serr['line']}: {_serr['detail']}",
                            })
                        _qa_result["verdict"] = "blocked"
                        _qa_result["summary"] = f"Syntax error — {_syntax_errors[0]['message']}"
                        if (_qa_result.get("qa_score") or 10) > 3:
                            _qa_result["qa_score"] = 3
                    elif _new_err_count == 0 and _orig_err_count == 0:
                        yield sse({"type": "progress", "content": "✅ Compile check passed"})
                    else:
                        yield sse({"type": "progress", "content": f"⏭ Compile check skipped (file has {_orig_err_count} pre-existing issues)"})
                except Exception as _sv_exc:
                    print(f"[SYNTAX_VALIDATOR] Skipped: {_sv_exc}")

                # ── pyflakes / tsc linting ────────────────────────────────────
                _linter_introduced_errors: list = []
                try:
                    from services.linter_validator import (
                        count_linter_errors as _count_lint,
                        validate_linters as _validate_lint,
                        linter_tool_name as _lint_tool_name,
                    )
                    _lint_tool = _lint_tool_name(matched_name)
                    _lint_orig_count = _count_lint(sf["content"], matched_name)
                    _full_after_lint = sf["content"]
                    for _lop in _operations:
                        _lfind = _lop.get("find", "")
                        _lrepl = _lop.get("replace", "")
                        if _lfind and _lfind in _full_after_lint:
                            _full_after_lint = _full_after_lint.replace(_lfind, _lrepl, 1)
                    _lint_new_count = _count_lint(_full_after_lint, matched_name)
                    if _lint_new_count > 0:
                        # Absolute check: ANY TS errors in output → attempt Claude auto-fix first
                        _linter_introduced_errors = _validate_lint(_full_after_lint, matched_name)
                        yield sse({"type": "progress", "content": f"🔧 {_lint_tool}: {_lint_new_count} error(s) — asking Claude to auto-fix..."})
                        # ── Lint self-heal: up to 3 Claude attempts ───────────
                        _lint_fixed = False
                        _MAX_LINT_ATTEMPTS = 3
                        _lint_surg_model = get_setting("surgeon_model", "claude-sonnet-5")
                        _lint_use_claude = _is_claude_model(_lint_surg_model)
                        if _lint_use_claude:
                            _lint_fix_client = AsyncAnthropic(api_key=_get_anthropic_key(user_id))
                        else:
                            # NOTE (Grok): `_lint_surg_model` is user-selectable
                            # (`get_setting("surgeon_model", ...)`); this non-Claude
                            # branch fires for a `grok-*` id, so route Grok to xAI's
                            # endpoint; GPT path is byte-identical.
                            if _is_grok_model(_lint_surg_model):
                                _dlog("lint_fix_grok_client", session_id=session_id,
                                      model=_lint_surg_model, user_id=user_id)
                                _lint_fix_oai_client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
                            else:
                                _lint_fix_oai_client = _get_client(user_id)
                        _dlog("lint_fix_model_route", model=_lint_surg_model,
                              use_claude=_lint_use_claude, user_id=user_id)
                        _lint_working = _full_after_lint          # updated each attempt
                        _lint_remaining = _linter_introduced_errors  # refreshed each attempt
                        # Improvement #3: collect every applied fix so a clean pass
                        # can ship them in _operations/new_code (not just report them).
                        _lint_shipped_fixes: list = []
                        for _lint_attempt in range(_MAX_LINT_ATTEMPTS):
                            try:
                                _lint_err_lines = "\n".join(
                                    f"  {e.get('file',matched_name)}({e['line']},{e.get('col',1)}): error {e.get('code','TS0000')}: {e['message']}"
                                    for e in _lint_remaining
                                )
                                _attempt_label = f"attempt {_lint_attempt+1}/{_MAX_LINT_ATTEMPTS}"
                                yield sse({"type": "progress", "content": f"🔧 Lint auto-fix {_attempt_label}: {len(_lint_remaining)} error(s) → {_lint_surg_model}..."})
                                _lint_user_msg = (
                                            f"You are a TypeScript lint fixer. This is attempt {_lint_attempt+1} of {_MAX_LINT_ATTEMPTS}.\n"
                                            f"Fix EVERY listed error in `{matched_name}`. There are {len(_lint_remaining)} errors remaining.\n\n"
                                            f"Rules:\n"
                                            f"- TS6133 (declared but never read): delete the ENTIRE line — the full import statement or the full const/let/var declaration. Do not leave a blank import {{}} line.\n"
                                            f"- TS2305 / TS2307 (module not found): fix the import path or remove if unused.\n"
                                            f"- TS2304 (cannot find name): add the correct import or remove the reference if unused.\n"
                                            f"- TS2345 / TS2322 (type mismatch): cast or coerce the value to the expected type.\n"
                                            f"- Do NOT comment out lines. Do NOT change logic, JSX, hooks, types, or business rules.\n"
                                            f"- `find` must match the file EXACTLY — copy the line character-for-character including leading spaces/tabs.\n"
                                            f"- `replace` must be empty string \"\" to delete a line, NOT whitespace.\n"
                                            f"- Return exactly one fix object per error. All {len(_lint_remaining)} errors must be addressed.\n\n"
                                            f"Errors to fix (line, column, TS code, message):\n{_lint_err_lines}\n\n"
                                            f"Current file content (this is the LIVE file — use exact text from here for your `find` strings):\n```typescript\n{_lint_working}\n```"
                                        )
                                # Branch: Claude tool_use vs OpenAI tool_calls
                                _lint_fixes_list = []
                                if _lint_use_claude:
                                    _dlog("lint_fix_call_config",
                                          model=_lint_surg_model,
                                          wrapper="safe_claude_call",
                                          session_id=session_id, user_id=user_id)
                                    _lint_tools = [{
                                            "name": "fix_lint_errors",
                                            "description": "Return SEARCH/REPLACE pairs to eliminate TypeScript lint errors. Each find must match the file exactly.",
                                            "input_schema": {
                                                "type": "object",
                                                "properties": {
                                                    "fixes": {
                                                        "type": "array",
                                                        "items": {
                                                            "type": "object",
                                                            "properties": {
                                                                "find": {"type": "string", "description": "Exact text to remove or replace (must match file exactly, including indentation)"},
                                                                "replace": {"type": "string", "description": "Replacement text — use empty string \"\" to delete the line entirely"}
                                                            },
                                                            "required": ["find", "replace"]
                                                        }
                                                    }
                                                },
                                                "required": ["fixes"]
                                            }
                                        }]
                                    _lint_tc_kw = _claude_tool_choice_kwargs(
                                        _lint_surg_model, "fix_lint_errors", _lint_tools)
                                    _lint_tool_hint = (
                                        "\n\nReturn your fixes by calling the fix_lint_errors tool. Do not reply with plain text."
                                        if _lint_tc_kw["tool_choice"]["type"] == "auto" else ""
                                    )
                                    _lint_fix_resp = await _safe_claude_call(
                                        _lint_fix_client,
                                        model=_lint_surg_model,
                                        desired_text_tokens=8192,
                                        thinking_budget=4000,
                                        retry_on_starve=True,
                                        messages=[{"role": "user", "content": _lint_user_msg + _lint_tool_hint}],
                                        **_lint_tc_kw,
                                    )
                                    for _lblock in _lint_fix_resp.content:
                                        if hasattr(_lblock, "type") and _lblock.type == "tool_use":
                                            _lint_fixes_list = (_lblock.input or {}).get("fixes", [])
                                else:
                                    # GPT / OpenAI path — same tool schema, OpenAI format
                                    _lint_fix_resp_oai = _chat_create(
                                        _lint_fix_oai_client, _lint_surg_model,
                                        messages=[
                                            {"role": "system", "content": "You are a TypeScript lint fixer. Return fixes using the fix_lint_errors tool."},
                                            {"role": "user", "content": _lint_user_msg},
                                        ],
                                        tools=[{
                                            "type": "function",
                                            "function": {
                                                "name": "fix_lint_errors",
                                                "description": "Return SEARCH/REPLACE pairs to eliminate TypeScript lint errors.",
                                                "parameters": {
                                                    "type": "object",
                                                    "properties": {
                                                        "fixes": {
                                                            "type": "array",
                                                            "items": {
                                                                "type": "object",
                                                                "properties": {
                                                                    "find": {"type": "string", "description": "Exact text to remove or replace"},
                                                                    "replace": {"type": "string", "description": "Replacement text"}
                                                                },
                                                                "required": ["find", "replace"]
                                                            }
                                                        }
                                                    },
                                                    "required": ["fixes"]
                                                }
                                            }
                                        }],
                                        tool_choice={"type": "function", "function": {"name": "fix_lint_errors"}},
                                    )
                                    for _tc in (_lint_fix_resp_oai.choices[0].message.tool_calls or []):
                                        try:
                                            import json as _json_lint
                                            _lint_fixes_list = _json_lint.loads(_tc.function.arguments).get("fixes", [])
                                        except Exception:
                                            _dlog("lint_fix_oai_parse_error", session_id=session_id,
                                                  raw=str(getattr(_tc.function, "arguments", ""))[:300])
                                    _dlog("lint_fix_oai_response", session_id=session_id,
                                          fixes_count=len(_lint_fixes_list), model=_lint_surg_model)

                                # Apply fixes (unified path for both providers)
                                _lint_patched = _lint_working
                                _fixes_applied = 0
                                for _lfix in _lint_fixes_list:
                                    _lf = _lfix.get("find", "")
                                    _lr = _lfix.get("replace", "")
                                    if _lf and _lf in _lint_patched:
                                        _lint_patched = _lint_patched.replace(_lf, _lr, 1)
                                        _fixes_applied += 1
                                        _lint_shipped_fixes.append({"find": _lf, "replace": _lr})
                                        _dlog("lint_fix_applied", session_id=session_id,
                                              file=matched_name, attempt=_lint_attempt + 1,
                                              find_preview=_lf[:80], replace_preview=_lr[:80])
                                # Re-run linter on patched content to get fresh error list
                                _lint_retry_count = _count_lint(_lint_patched, matched_name)
                                _lint_working = _lint_patched  # always advance, even if errors remain
                                if _lint_retry_count == 0:
                                    _full_after_lint = _lint_working
                                    _linter_introduced_errors = []
                                    _lint_fixed = True
                                    # Improvement #3: ship the applied fixes — append them to
                                    # _operations (applied sequentially after the surgeon's ops,
                                    # same order they were derived) and replay them into new_code
                                    # so the diff card shows what actually gets delivered.
                                    try:
                                        _lint_replayed = 0
                                        for _lsf in _lint_shipped_fixes:
                                            _operations.append({"find": _lsf["find"], "replace": _lsf["replace"]})
                                            if _lsf["find"] in new_code:
                                                new_code = new_code.replace(_lsf["find"], _lsf["replace"], 1)
                                                _lint_replayed += 1
                                        if _lint_replayed:
                                            diff = _make_diff(_original_symbol_code, new_code, symbol_path)
                                        _dlog("lint_fixes_shipped", session_id=session_id,
                                              file=matched_name, symbol=symbol_path,
                                              fixes_shipped=len(_lint_shipped_fixes),
                                              replayed_into_symbol=_lint_replayed,
                                              diff_recomputed=bool(_lint_replayed))
                                    except Exception as _lsf_exc:
                                        _dlog("lint_fixes_ship_error", session_id=session_id,
                                              file=matched_name, error=str(_lsf_exc)[:300])
                                    yield sse({"type": "progress", "content": f"✅ {_lint_tool} clean (auto-fixed {_lint_new_count} error(s) in {_lint_attempt+1} attempt(s))"})
                                    break
                                else:
                                    # Refresh error list for next attempt so Claude sees only what remains
                                    _lint_remaining = _validate_lint(_lint_working, matched_name)
                                    yield sse({"type": "progress", "content": f"⚠️ {_lint_tool}: {_lint_retry_count} error(s) remain after {_attempt_label} ({_fixes_applied} fix(es) applied)"})
                            except Exception as _lint_fix_exc:
                                yield sse({"type": "progress", "content": f"⚠️ Lint auto-fix exception ({_attempt_label}): {_lint_fix_exc}"})
                                break  # don't retry on unexpected error
                        # Hard-fail if errors remain after fix attempt
                        if not _lint_fixed:
                            yield sse({"type": "progress", "content": f"🔴 {_lint_tool}: {_linter_introduced_errors[0]['message']} (line {_linter_introduced_errors[0]['line']})"})
                            if not isinstance(_qa_result.get("risk_verdicts"), list):
                                _qa_result["risk_verdicts"] = []
                            for _lerr in _linter_introduced_errors:
                                _qa_result["risk_verdicts"].append({
                                    "risk": _lerr["message"],
                                    "status": "blocked",
                                    "reason": f"{_lint_tool} error — {_lerr['detail']}",
                                })
                            _qa_result["verdict"] = "blocked"
                            _qa_result["summary"] = f"{_lint_tool} error — {_linter_introduced_errors[0]['message']}"
                            if (_qa_result.get("qa_score") or 10) > 3:
                                _qa_result["qa_score"] = 3
                    elif _lint_new_count == 0:
                        yield sse({"type": "progress", "content": f"✅ {_lint_tool} clean"})
                except Exception as _lint_exc:
                    print(f"[LINTER_VALIDATOR] Skipped: {_lint_exc}")

                # ── Auto-run tests ────────────────────────────────────────────
                # Run after linter so we test the post-linter version of the code.
                # Only runs if test files are detected in the session.
                try:
                    _test_files_map = {
                        _tfname: _tfsf.get("content", "")
                        for _tfname, (_tfsmap, _tfsf) in symbol_maps_by_name.items()
                        if isinstance(_tfsf, dict)
                    }
                    # Substitute the Surgeon's patched content for the changed file
                    _test_files_map[matched_name] = _full_after_lint or sf.get("content", "")
                    _test_result = await _run_tests_inline(_test_files_map, session_id or "")
                    if _test_result.get("verdict") not in ("skipped", "unknown"):
                        _t_emoji = "✅" if _test_result["verdict"] == "passed" else "🔴"
                        _t_fw = _test_result.get("framework", "tests")
                        yield sse({"type": "progress", "content": (
                            f"{_t_emoji} {_t_fw}: {_test_result.get('passed', 0)} passed"
                            + (f", {_test_result['failed']} failed" if _test_result.get('failed') else "")
                        )})
                        _qa_result["test_results"] = _test_result
                        if _test_result["verdict"] == "failed" and _test_result.get("failed", 0) > 0:
                            if not isinstance(_qa_result.get("risk_verdicts"), list):
                                _qa_result["risk_verdicts"] = []
                            _qa_result["risk_verdicts"].append({
                                "risk": f"{_test_result['failed']} test(s) failing",
                                "status": "blocked",
                                "reason": f"Tests broke after this change ({_test_result['framework']})"
                            })
                            _qa_result["verdict"] = "blocked"
                            _qa_result["summary"] = f"{_test_result['failed']} test(s) failing after this change"
                            if (_qa_result.get("qa_score") or 10) > 4:
                                _qa_result["qa_score"] = 4
                except Exception as _test_exc:
                    print(f"[TEST_RUNNER] Skipped: {_test_exc}")

                # ── Retry decision ─────────────────────────────────────────────
                # Priority 1: linter compile errors (most precise, fastest to fix)
                _can_retry_lint = (
                    bool(_linter_introduced_errors)
                    and _surgeon_attempt < _MAX_SURGEON_ATTEMPTS - 1
                    and not _linter_feedback_for_retry
                )
                # Priority 2: QA semantic block (score ≤4, not already a QA retry,
                #             and linter didn't catch it first)
                _can_retry_qa = (
                    not _can_retry_lint
                    and _qa_result.get("verdict") == "blocked"
                    and (_qa_result.get("qa_score") or 10) <= 7
                    and not _qa_feedback_for_retry
                    and _surgeon_attempt < _MAX_SURGEON_ATTEMPTS - 1
                )
                if _can_retry_lint:
                    _linter_feedback_for_retry = _linter_introduced_errors
                    yield sse({"type": "progress", "content": f"🔁 Surgeon retry ({_surgeon_attempt+2}/{_MAX_SURGEON_ATTEMPTS}): fixing {len(_linter_introduced_errors)} compile error(s)..."})
                    continue
                elif _can_retry_qa:
                    _qa_feedback_for_retry = _qa_result
                    _qa_summary = _qa_result.get("summary", "QA blocked")[:80]
                    yield sse({"type": "progress", "content": f"🔁 Surgeon retry ({_surgeon_attempt+2}/{_MAX_SURGEON_ATTEMPTS}): QA feedback — {_qa_summary}"})
                    continue

                break  # clean pass, warning, or max attempts reached
            # ── end Surgeon retry loop ─────────────────────────────────────────

            # v3.4.0: operations-based apply (search-and-replace)
            from models.schemas import SurgicalOperation as _SO
            _ops = [_SO(find=op.get("find",""), replace=op.get("replace","")) for op in _operations] if _operations else []

            change = SurgicalChange(
                id=str(uuid.uuid4()),
                symbol=symbol,
                original_code=_effective_original,
                new_code=new_code,
                diff=diff,
                confidence=confidence,
                description=target.get("description", ""),
                applied=False,
                surgeon_notes=_surg_notes if _surg_notes else [],
                qa_result=_qa_result,
                operations=_ops,
            )

            if matched_name not in changes_by_file:
                changes_by_file[matched_name] = {"file": sf, "changes": []}
            changes_by_file[matched_name]["changes"].append(change)

        # ── Mark confidence_gate ──
        _all_changes_flat = [c for d in changes_by_file.values() for c in d["changes"]] if changes_by_file else []
        _low_conf = [c for c in _all_changes_flat if c.confidence < 7]
        compliance.mark("confidence_gate", ran=True,
                        output_summary=f"{len(_low_conf)} low-confidence changes flagged out of {len(_all_changes_flat)}")

        # ── Filter out empty changes (0 diff = Architect was wrong about that file) ──
        def _has_real_diff(c):
            """Check both code difference AND diff output for actual changes."""
            # Code is identical after stripping → definitely empty
            if c.original_code.rstrip() == c.new_code.rstrip():
                return False
            # Code differs but diff has no +/- lines → whitespace-only change, suppress
            if c.diff:
                diff_lines = c.diff.split("\n")
                has_adds = any(l.startswith("+") and not l.startswith("+++") for l in diff_lines)
                has_removes = any(l.startswith("-") and not l.startswith("---") for l in diff_lines)
                if not has_adds and not has_removes:
                    return False
            return True

        skipped_changes = []
        for fname in list(changes_by_file.keys()):
            all_c = changes_by_file[fname]["changes"]
            real_changes = [c for c in all_c if _has_real_diff(c)]
            ghost_changes = [c for c in all_c if not _has_real_diff(c)]
            for c in ghost_changes:
                reason = "already_matches" if c.original_code.rstrip() == c.new_code.rstrip() else "no_visible_diff"
                skipped_changes.append({
                    "filename": fname,
                    "symbol": c.symbol.full_path if c.symbol else "unknown",
                    "reason": reason,
                })
                if reason == "no_visible_diff":
                    # this is NOT a confirmed "already correct"; it is UNVERIFIED and needs manual review.
                    import logging as _logging
                    _logging.warning(
                        "[SurgicalAI] UNVERIFIED symbol '%s' in '%s': Surgeon produced non-identical "
                        "code but diff has no +/- lines. Manual inspection required. "
                        "Likely cause: confirmation bias — Surgeon matched a nearby pattern instead "
                        "of verifying the exact function definition.",
                        c.symbol.full_path if c.symbol else "unknown", fname
                    )
                _dlog("ghost_diff_suppressed",
                      session_id=session_id,
                      user_id=user_id,
                      filename=fname,
                      symbol=c.symbol.full_path if c.symbol else "unknown",
                      reason=reason,
                      original_code=c.original_code,
                      original_code_len=len(c.original_code),
                      new_code=c.new_code,
                      new_code_len=len(c.new_code),
                      codes_identical=c.original_code.rstrip() == c.new_code.rstrip())
            if not real_changes:
                del changes_by_file[fname]
            else:
                changes_by_file[fname]["changes"] = real_changes

        if not changes_by_file:
            # If this was a mixed create+edit and edits produced no changes,
            # still emit the create result
            if _pending_create_result:
                compliance.save()
                yield sse({"type": "smart_result", "model": _model_used, "content": json.dumps(_pending_create_result)})
                yield sse({"type": "done", "content": "", "model": _model_used})
                return

            # Build a helpful message depending on what happened
            if skipped_changes:
                sym_names = ", ".join(f"`{s['symbol']}`" for s in skipped_changes[:3])
                fallback = (
                    f"I looked at {sym_names} but it already matches what you're asking for "
                    f"— no lines would actually change.\n\n"
                    f"**If that's not right**, try quoting the exact text you want changed. "
                    f"For example: *\"Change the line that says `tax_rate=0.08` to `0.10`\"*"
                )
            elif _parse_skipped:
                file_names = ", ".join(f"**{f}**" for f in set(_parse_skipped[:3]))
                fallback = (
                    f"I couldn't read the code structure of {file_names}. "
                    f"The file may have been uploaded as a data file rather than code.\n\n"
                    f"**Try re-uploading** — make sure it's a plain text source file (.py, .js, .ts, etc). "
                    f"If it's a large project, try uploading just the specific file you want to edit."
                )
            else:
                fallback = (
                    "I understood what you want, but couldn't locate the right spot in your code to make that change.\n\n"
                    "**Try being more specific** — for example:\n"
                    "- *\"In `calculate_price`, change `0.08` to `0.10`\"*\n"
                    "- *\"Find the line with `tax_rate` and change the default value\"*\n\n"
                    "You can also ask me to explain the file structure first."
                )
            for word in fallback.split(" "):
                yield sse({"type": "token", "content": word + " "})
            yield sse({"type": "done", "content": "", "model": _model_used})
            return

        result = {
            "intent": "edit",
            "summary": plan.get("summary", ""),
            "reasoning": plan.get("reasoning", ""),
            "risks": plan.get("risks", []),
            "skipped_changes": skipped_changes,
            "changes_by_file": {
                fname: {
                    "filename": fname,
                    "file_id": data["file"]["id"],
                    "changes": [c.model_dump() for c in data["changes"]],
                }
                for fname, data in changes_by_file.items()
            },
        }

        # Mixed create+edit: merge created files into the result
        if _pending_create_result:
            result["intent"] = "create"
            result["new_files"] = _pending_create_result.get("new_files", [])

        # ── Mark diff_validate + finalize compliance ──
        compliance.mark("diff_validate", ran=True,
                        output_summary=f"{len(skipped_changes)} ghost diffs suppressed")

        _missing = compliance.missing_steps()
        if _missing:
            yield sse({"type": "progress", "content": f"⚠️ Compliance gap: {', '.join(_missing)} — flagged for review"})

        compliance.save()

        # Attach audit trail to result
        result["run_id"] = run_id
        result["compliance"] = compliance.to_dict()

        yield sse({"type": "smart_result", "model": _model_used, "content": json.dumps(result)})
        yield sse({"type": "done", "content": "", "model": _model_used})

    except Exception as e:
        import traceback
        _dlog("pipeline_top_level_error",
              session_id=session_id,
              error_type=type(e).__name__,
              error=str(e)[:500],
              traceback=traceback.format_exc()[-800:],
              user_id=user_id)
        try:
            compliance.mark("pipeline_error", ran=False, reason=str(e)[:200])
            compliance.save()
        except Exception:
            pass
        yield f"data: {json.dumps({'type': 'error', 'content': str(e)})}\n\n"
