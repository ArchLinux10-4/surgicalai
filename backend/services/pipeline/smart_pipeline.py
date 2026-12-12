"""services.pipeline.smart_pipeline: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import os as _os
import httpx
import json
import re
import time
import uuid
from database import get_setting
from services.model_roles import model_for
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
    _safe_claude_call_refusal_fallback,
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
    from services.model_roles import model_for
    surg_model = model or get_setting("surgeon_model", model_for("surgeon"))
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
                                    _corr_resp = await _safe_claude_call_refusal_fallback(
                                        AsyncAnthropic(api_key=anthropic_key),
                                        model=model_for("qa_correction"),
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
                                  model=model_for("qa_correction"),
                                  wrapper="safe_claude_call",
                                  session_id=session_id, user_id=user_id)
                            _retry_resp = await _safe_claude_call_refusal_fallback(
                                AsyncAnthropic(api_key=anthropic_key),
                                model=model_for("qa_correction"),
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

