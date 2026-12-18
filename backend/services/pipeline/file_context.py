"""services.pipeline.file_context: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import re
from .common import (
    LARGE_FILE_WINDOW,
    _dlog,
)
from .file_manifest import (
    _FILE_LISTED_ONLY,
    _FILE_MODIFIED,
    _FILE_UNCHANGED,
    _file_status_badge,
    _mark_files_full_shown,
)
from .file_requests import (
    _parse_filereq_content,
    file_not_found_message,
    resolve_chat_file,
)

# -- ReAct agentic search: per-session grep cache ----------------------------
# Keyed by session_cache_key -> accumulated grep text from prior search rounds.
# Avoids re-scanning large files on follow-up edits in the same session.
_react_grep_cache: dict = {}


def _extract_search_terms(user_request: str) -> list:
    """
    Extract likely code identifiers, CSS selectors, and quoted strings
    from a plain-English user request.  Used to grep large files before
    Architect sees them so hidden symbols can still be found.
    """
    terms = []
    # 1. Quoted strings (user is naming something specific)
    quoted = re.findall(r'["\']([^"\'"]{3,})["\']\s', user_request + " ")
    terms.extend(q.strip() for q in quoted if q.strip())
    # 2. CSS selectors: .className  #idName
    css = re.findall(r'[.#][a-zA-Z][a-zA-Z0-9_-]+', user_request)
    terms.extend(css)
    # 3. camelCase / PascalCase — high signal (has uppercase after first char)
    camel = re.findall(r'\b[a-z][a-z0-9]*(?:[A-Z][a-z0-9]+)+\b', user_request)
    terms.extend(camel)
    # 4. snake_case — high signal (has underscore)
    snake = re.findall(r'\b[a-z][a-z0-9]+(?:_[a-z0-9]+)+\b', user_request)
    terms.extend(snake)
    # 5. Long plain words (7+ chars) — lower noise than short words
    _STOPS = {
        'function', 'section', 'element', 'replace', 'rename', 'remove',
        'without', 'between', 'current', 'default', 'created', 'returns',
        'content', 'background', 'updating', 'changed', 'looking', 'showing',
    }
    long_words = re.findall(r'\b[a-zA-Z]{7,}\b', user_request)
    terms.extend(w for w in long_words if w.lower() not in _STOPS)
    # deduplicate while preserving order, cap at 10 terms
    seen = set()
    result = []
    for t in terms:
        tl = t.lower()
        if tl not in seen and len(tl) >= 3:
            seen.add(tl)
            result.append(t)
        if len(result) >= 10:
            break
    return result


def _grep_relevant_sections(
    user_request: str,
    file_name: str,
    file_content: str,
    window: int = 50,
    max_lines: int = 180,
    extra_terms: list | None = None,
) -> str:
    """
    Search *file_content* for terms extracted from *user_request*.
    Returns a formatted string of up to 5 relevant code sections with
    line numbers, capped at *max_lines* total.  Empty string if nothing found.

    This is injected into the Architect prompt for large files (>60 symbols)
    so the Architect can locate code that fell outside the symbol map cap.

    extra_terms: additional terms to search for (e.g. from conversation history answers).
    HTML-aware: for .html/.htm files, automatically adds structural form terms
    (<input, type=, <select, etc.) when user mentions form UI words.
    """
    terms = _extract_search_terms(user_request)
    if extra_terms:
        for et in extra_terms:
            if et and et.lower() not in {t.lower() for t in terms}:
                terms.append(et)

    # Short-word fallback — _extract_search_terms only catches 7+ char words.
    # "Claude", "Opus", "Sonnet", "model", "GPT" are all < 7 chars and get missed.
    # Same fallback as _build_natural_file_context (line ~6794).
    _STOP_SHORT_GREP = {"the", "a", "an", "is", "it", "in", "on", "to", "fix", "bug",
                        "add", "make", "get", "set", "and", "for", "not", "are", "was",
                        "new", "old", "use", "run", "put", "all", "can", "has", "had",
                        "did", "do", "so", "up", "if", "or", "no", "be", "we", "my"}
    for word in re.findall(r"\b[a-zA-Z]{3,6}\b", user_request):
        wl = word.lower()
        if wl not in _STOP_SHORT_GREP and wl not in {t.lower() for t in terms}:
            terms.append(word)

    if not terms:
        return ""

    # ── HTML-aware enhancements ──────────────────────────────────────────────
    _is_html = file_name.lower().endswith((".html", ".htm"))
    if _is_html:
        # Bigger window for HTML — label and input often 50-100 lines apart in DOM
        window = max(window, 100)
        max_lines = max(max_lines, 300)
        # When user mentions form UI words, also grep for structural HTML tags
        _form_ui_words = {
            "field", "input", "form", "select", "button", "date", "text", "checkbox",
            "radio", "dropdown", "picker", "calendar", "entry", "box", "control",
            "widget", "click", "fill", "type", "enter", "placeholder",
        }
        _req_words = set(user_request.lower().split())
        if _req_words & _form_ui_words:
            _html_structural = ['<input', '<select', '<textarea', 'type="date"',
                                 'type="text"', 'onchange', 'oninput', 'value=']
            for ht in _html_structural:
                if ht.lower() not in {t.lower() for t in terms}:
                    terms.append(ht)

    lines = file_content.splitlines()
    matched_lines: set = set()

    for term in terms:
        tl = term.lower()
        for i, line in enumerate(lines):
            if tl in line.lower():
                start = max(0, i - window)
                end = min(len(lines), i + window + 1)
                for j in range(start, end):
                    matched_lines.add(j)

    if not matched_lines:
        return ""

    # Group into contiguous sections (gap > 10 lines = new section)
    sorted_lns = sorted(matched_lines)
    sections = []
    sec_start = sorted_lns[0]
    prev = sorted_lns[0]
    for ln in sorted_lns[1:]:
        if ln > prev + 10:
            sections.append((sec_start, prev))
            sec_start = ln
        prev = ln
    sections.append((sec_start, prev))

    # Keep top 5 largest sections (up from 3), re-sort by position
    sections = sorted(sections, key=lambda s: s[1] - s[0], reverse=True)[:5]
    sections = sorted(sections, key=lambda s: s[0])

    output_parts = []
    total = 0
    for s_start, s_end in sections:
        if total >= max_lines:
            break
        budget = min(s_end - s_start + 1, max_lines - total)
        s_end = s_start + budget - 1
        chunk = "\n".join(
            f"{s_start + 1 + j:5d}: {lines[s_start + j]}"
            for j in range(s_end - s_start + 1)
        )
        output_parts.append(f"Lines {s_start + 1}–{s_end + 1}:\n{chunk}")
        total += s_end - s_start + 1

    if not output_parts:
        return ""

    from services.limits import MAX_SEARCH_TERMS as _search_cap
    matched_terms = ", ".join(f'"{t}"' for t in terms[:_search_cap])
    header = (
        f"\nKEYWORD MATCH IN {file_name} "
        f"(searched for: {matched_terms}):\n"
    )
    return header + "\n\n".join(output_parts)


# ---------------------------------------------------------------------------
# Helper: _resolve_search_terms
# ---------------------------------------------------------------------------

def _resolve_search_terms(terms: list, symbol_map, file_content: str) -> list:
    """
    Given a list of search terms (symbol names or text strings), return a list
    of dicts with resolved code snippets.

    Each result dict:
      {"term": str, "found": bool, "code": str, "start_line": int, "end_line": int}
    """
    results = []
    content_lines = file_content.splitlines()
    symbols = getattr(symbol_map, "symbols", []) or []

    for term in terms:
        # 1. Exact AST symbol lookup
        matched_sym = None
        for sym in symbols:
            if getattr(sym, "name", None) == term or getattr(sym, "full_path", None) == term:
                matched_sym = sym
                break

        if matched_sym is not None:
            results.append({
                "term": term,
                "found": True,
                "code": getattr(matched_sym, "code", ""),
                "start_line": getattr(matched_sym, "start_line", 0),
                "end_line": getattr(matched_sym, "end_line", 0),
            })
            continue

        # 2. Grep fallback — case-insensitive search
        match_line_idx = None
        term_lower = term.lower()
        for idx, line in enumerate(content_lines):
            if term_lower in line.lower():
                match_line_idx = idx
                break

        if match_line_idx is not None:
            start_idx = max(0, match_line_idx - 30)
            end_idx = min(len(content_lines), match_line_idx + 31)
            snippet = "\n".join(content_lines[start_idx:end_idx])
            results.append({
                "term": term,
                "found": True,
                "code": snippet,
                "start_line": start_idx + 1,  # 1-indexed
                "end_line": end_idx,
            })
            continue

        # 3. Not found
        results.append({"term": term, "found": False, "code": "", "start_line": 0, "end_line": 0})

    return results


def _build_creator_user_msg(file_spec: dict, codebase_context: str) -> str:
    return f"""CODEBASE CONTEXT (patterns to follow exactly):
{codebase_context}

FILE SPEC:
Filename: {file_spec.get("filename", "")}
Description: {file_spec.get("description", "")}
Based on: {file_spec.get("based_on", "patterns visible in the codebase context")}
Content guidance: {file_spec.get("content_guidance", "")}

Write the complete file now. Return only JSON."""


def _build_codebase_context_for_creator(symbol_maps_by_name: dict) -> str:
    """
    Build a rich context string for the file creator.
    Includes: full imports block + top-level symbol signatures from each file.
    This gives Claude enough to match patterns without flooding the context.
    """
    parts = []
    for fname, (smap, sf) in symbol_maps_by_name.items():
        if not isinstance(sf, dict):
            continue
        content = sf.get("content", "")
        if not content:
            continue

        lines = content.splitlines()
        section = [f"FILE: {fname}"]

        # Full import block (first 40 lines usually covers all imports)
        import_lines = []
        for ln in lines[:50]:
            stripped = ln.strip()
            if stripped.startswith(("import ", "from ", "require(")):
                import_lines.append(ln)
            elif import_lines and not stripped:
                pass  # blank line within imports
            elif import_lines:
                break
        if import_lines:
            section.append("IMPORTS:\n" + "\n".join(import_lines))

        # Symbol signatures (not full code — keeps context tight)
        if smap:
            sigs = []
            for sym in smap.symbols[:30]:
                size = sym.end_line - sym.start_line + 1
                sig = sym.signature or sym.code.splitlines()[0] if sym.code else sym.name
                sig_short = sig[:120].replace("\n", " ").strip()
                sigs.append(f"  [{sym.symbol_type.value}] {sym.full_path} (L{sym.start_line}–{sym.end_line}, {size}L)  {sig_short}")
            if sigs:
                section.append("SYMBOLS:\n" + "\n".join(sigs))

        parts.append("\n".join(section))

    return "\n\n" + ("─" * 60) + "\n\n".join(parts) if parts else "(no uploaded files)"


# ── Inject comprehensive quality rules into single-pass prompt ────────────
# _CODE_QUALITY_SECTION covers CSS, React, TypeScript, state, error handling,
# and structural integrity — same rules the agentic architect gets.


def _score_symbol_relevance(sym, terms: list) -> int:
    """
    Score a symbol's relevance to a set of search terms.
    Higher = more relevant. Used to rank which symbols to show Claude upfront.
    """
    score = 0
    nm_lower = (getattr(sym, "name", "") or "").lower()
    fp_lower = (getattr(sym, "full_path", "") or "").lower()
    code_lower = (getattr(sym, "code", "") or "").lower()

    for term in terms:
        tl = term.lower()
        if not tl:
            continue
        # Exact name match — highest signal
        if tl == nm_lower or tl == fp_lower:
            score += 20
        # Name contains term or vice-versa
        elif tl in nm_lower or nm_lower in tl:
            score += 10
        elif tl in fp_lower or fp_lower in tl:
            score += 8
        # Token overlap (split camelCase/snake_case)
        nm_tokens = set(re.sub(r'([A-Z])', r'_\1', nm_lower).replace('-', '_').split('_'))
        t_tokens = set(re.sub(r'([A-Z])', r'_\1', tl).replace('-', '_').split('_'))
        overlap = nm_tokens & t_tokens - {'', 'the', 'a', 'an', 'is', 'of', 'in', 'to'}
        score += len(overlap) * 5
        # Code body contains term
        if tl in code_lower:
            score += 2

    # Prefer smaller symbols (more precise targets)
    size = getattr(sym, "end_line", 0) - getattr(sym, "start_line", 0) + 1
    if size < 30:
        score += 3
    elif size < 100:
        score += 1

    return score


def _smart_code_context(fname: str, content: str, smap, user_request: str,
                        max_code_lines: int = 300) -> str:
    """
    Pick the most relevant symbols for a file and return their FULL code,
    not grep window snippets. Claude gets complete functions, not partial code.

    Strategy:
    1. Score every symbol by relevance to user_request
    2. Show full code for top-scoring symbols up to max_code_lines
    3. Fall back to first-pass grep if scoring finds nothing
    """
    if not smap or not smap.symbols:
        return ""

    terms = _extract_search_terms(user_request)

    # Also add any short words from the request that aren't stop words
    # (catches "tax", "bug", "wrong" that _extract_search_terms skips as <7 chars)
    _STOP = {'the', 'a', 'an', 'is', 'it', 'in', 'on', 'to', 'fix', 'bug',
             'add', 'make', 'get', 'set', 'and', 'for', 'not', 'are', 'was',
             'has', 'had', 'but', 'can', 'all', 'any'}
    for word in re.findall(r'\b[a-zA-Z]{3,6}\b', user_request):
        wl = word.lower()
        if wl not in _STOP and wl not in {t.lower() for t in terms}:
            terms.append(word)

    if not terms:
        # No extractable terms — show the first few symbols' full code
        terms = []

    # Score all symbols
    scored = [(
        _score_symbol_relevance(sym, terms),
        sym.end_line - sym.start_line + 1,  # size (tiebreak: smaller first)
        sym
    ) for sym in smap.symbols]

    # Sort: highest score first, then smallest size
    scored.sort(key=lambda x: (-x[0], x[1]))

    # Build output: full code for top symbols, up to max_code_lines
    parts = []
    total = 0
    shown = set()

    for score, size, sym in scored:
        if score == 0 and parts:
            break  # Nothing relevant beyond this
        if total >= max_code_lines:
            break
        if sym.full_path in shown:
            continue

        sym_code_lines = (sym.code or "").splitlines()
        sym_size = len(sym_code_lines)

        # Skip if adding this would massively overflow; but always show at least 1
        if parts and total + sym_size > max_code_lines + 50:
            continue

        shown.add(sym.full_path)
        numbered = "\n".join(
            f"{sym.start_line + i:5d}: {sym_code_lines[i]}"
            for i in range(min(sym_size, max_code_lines - total))
        )
        truncated = sym_size > (max_code_lines - total)
        suffix = f"\n  ... [{sym_size - (max_code_lines - total)} lines truncated]" if truncated else ""
        parts.append(
            f"[{sym.symbol_type.value}] {sym.full_path} "
            f"(L{sym.start_line}–{sym.end_line}):\n{numbered}{suffix}"
        )
        total += min(sym_size, max_code_lines - total)

    if not parts:
        return ""

    return (
        f"\nRELEVANT CODE IN {fname} "
        f"(showing {len(parts)} of {len(smap.symbols)} symbols by relevance):\n\n"
        + "\n\n".join(parts)
    )


def _build_focused_window(
    fname: str, content: str, smap, user_request: str,
    window_size: int = 300,
    session_id: str = "", user_id: str = "",
) -> str:
    """
    Tasklet-style windowed context for large files.

    Instead of dumping the entire file (which causes model output truncation
    on files >500 lines), show a focused window around the most relevant
    section with absolute line numbers.  The model can then make precise
    edits using edit_start_line / edit_end_line — zero string-matching risk.

    Strategy:
      1. Extract search terms from user_request
      2. Score every line by term matches
      3. Find the densest cluster via sliding window
      4. Show that window with line numbers + summary of what's outside
      5. Fall back to symbol-based centering, then first lines

    The model can always use <search_request> to see other parts of the file.
    """
    lines = content.splitlines()
    total = len(lines)

    if total <= window_size:
        # File fits in window — show everything with line numbers
        numbered = "\n".join(f"{i+1:5d}: {line}" for i, line in enumerate(lines))
        _dlog("focused_window_full",
              session_id=session_id, user_id=user_id,
              filename=fname, total_lines=total,
              reason="file_fits_in_window")
        return numbered

    # ── Extract search terms ─────────────────────────────────────────────
    terms = _extract_search_terms(user_request)
    _STOP = {'the', 'a', 'an', 'is', 'it', 'in', 'on', 'to', 'fix', 'bug',
             'add', 'make', 'get', 'set', 'and', 'for', 'not', 'are', 'was',
             'has', 'had', 'but', 'can', 'all', 'any', 'new', 'use'}
    for word in re.findall(r'\b[a-zA-Z]{3,6}\b', user_request):
        wl = word.lower()
        if wl not in _STOP and wl not in {t.lower() for t in terms}:
            terms.append(word)

    # ── Score every line by term matches ──────────────────────────────────
    line_scores = [0] * total
    if terms:
        for i, line in enumerate(lines):
            ll = line.lower()
            for term in terms:
                if term.lower() in ll:
                    line_scores[i] += 1

    # ── Find densest cluster via sliding window ──────────────────────────
    best_score = 0
    best_start = 0
    window_reason = "default_start"

    if terms and any(s > 0 for s in line_scores):
        current = sum(line_scores[:window_size])
        best_score = current
        for i in range(1, total - window_size + 1):
            current = current - line_scores[i - 1] + line_scores[i + window_size - 1]
            if current > best_score:
                best_score = current
                best_start = i
        window_reason = "term_cluster"

    # If no term matches, try to center on most relevant symbol
    if best_score == 0 and smap and hasattr(smap, 'symbols') and smap.symbols:
        scored_syms = []
        for sym in smap.symbols:
            sc = _score_symbol_relevance(sym, terms) if terms else 0
            scored_syms.append((sc, sym))
        scored_syms.sort(key=lambda x: -x[0])

        if scored_syms and scored_syms[0][0] > 0:
            target = scored_syms[0][1]
            center = (target.start_line + target.end_line) // 2
            best_start = max(0, center - window_size // 2)
            window_reason = f"symbol:{target.full_path}"
        else:
            # No relevance signal — show first portion (imports/setup at top
            # provides orientation for the model)
            best_start = 0
            window_reason = "no_signal_start"

    ws = best_start
    we = min(total, ws + window_size)

    # ── Build output with line numbers ────────────────────────────────────
    parts = []
    if ws > 0:
        parts.append(f"... [{ws} lines above — use <search_request> to view] ...\n")

    numbered = "\n".join(f"{i+1:5d}: {lines[i]}" for i in range(ws, we))
    parts.append(numbered)

    if we < total:
        parts.append(f"\n... [{total - we} lines below — use <search_request> to view] ...")

    _dlog("focused_window_built",
          session_id=session_id, user_id=user_id,
          filename=fname, total_lines=total,
          window_start=ws + 1, window_end=we,
          window_size_actual=we - ws,
          window_reason=window_reason,
          terms_used=terms[:10],
          best_score=best_score)

    return "\n".join(parts)


def _fuzzy_find_symbol(smap, symbol_name: str):
    """
    Comprehensive symbol finder — tries 6 strategies before giving up.
    Returns (symbol, method_description) or (None, None).

    Strategies (in order of confidence):
    1. Exact full_path match
    2. Exact name match
    3. Case-insensitive match
    4. Substring containment (either direction)
    5. Token overlap (splits camelCase/snake_case and finds shared tokens)
    6. Character-set similarity (shared chars ratio ≥ 0.70)
    """
    if not smap or not smap.symbols or not symbol_name:
        return None, None

    sn = symbol_name
    sn_lower = sn.lower()

    # 1. Exact full_path
    for s in smap.symbols:
        if getattr(s, "full_path", "") == sn:
            return s, "exact"

    # 2. Exact name
    for s in smap.symbols:
        if getattr(s, "name", "") == sn:
            return s, "exact_name"

    # 3. Case-insensitive
    for s in smap.symbols:
        if getattr(s, "full_path", "").lower() == sn_lower:
            return s, "case_insensitive"
        if getattr(s, "name", "").lower() == sn_lower:
            return s, "case_insensitive"

    # 4. Substring containment (prefer smallest match = most specific)
    sub_candidates = []
    for s in smap.symbols:
        fp = getattr(s, "full_path", "").lower()
        nm = getattr(s, "name", "").lower()
        size = getattr(s, "end_line", 0) - getattr(s, "start_line", 0)
        if sn_lower in fp or sn_lower in nm:
            sub_candidates.append((size, s, "substring_in_symbol"))
        elif fp in sn_lower or nm in sn_lower:
            sub_candidates.append((size, s, "symbol_in_request"))
    if sub_candidates:
        sub_candidates.sort(key=lambda x: x[0])
        _, sym, method = sub_candidates[0]
        return sym, method

    # 5. Token overlap — split camelCase/snake_case into tokens, score shared tokens
    def _tokens(name: str) -> set:
        # Split on capital letters and underscores
        parts = re.sub(r'([A-Z])', r'_\1', name).replace('-', '_').lower().split('_')
        return {p for p in parts if len(p) >= 3}

    sn_tokens = _tokens(sn)
    if sn_tokens:
        token_candidates = []
        for s in smap.symbols:
            nm = getattr(s, "name", "")
            sym_tokens = _tokens(nm)
            overlap = sn_tokens & sym_tokens
            if overlap:
                size = getattr(s, "end_line", 0) - getattr(s, "start_line", 0)
                token_candidates.append((len(overlap), -size, s))
        if token_candidates:
            token_candidates.sort(key=lambda x: (-x[0], x[1]))
            _, _, sym = token_candidates[0]
            return sym, "token_overlap"

    # 6. Character-set similarity ≥ 70%
    sn_chars = set(sn_lower)
    best_ratio = 0.0
    best_sym = None
    for s in smap.symbols:
        nm = getattr(s, "name", "").lower()
        if len(nm) < 3:
            continue
        shared = len(sn_chars & set(nm))
        ratio = shared / max(len(sn_lower), len(nm))
        if ratio > best_ratio:
            best_ratio = ratio
            best_sym = s
    if best_sym and best_ratio >= 0.70:
        return best_sym, f"char_similarity({best_ratio:.0%})"

    return None, None


_REJECTED_EDIT_CLIP = 24000


def _clip_rejected(text: str) -> str:
    """Indent and bound a rejected edit so one huge block cannot flood the prompt."""
    body = text if len(text) <= _REJECTED_EDIT_CLIP else text[:_REJECTED_EDIT_CLIP] + "\n... [clipped]"
    return "\n".join("   | " + line for line in body.splitlines())


def _build_symbol_correction(
    unresolved: list,
    symbol_maps_by_name: dict,
) -> str:
    """
    Build a correction message for Claude when it referenced symbols that don't exist.
    Shows the actual available symbols with full code so Claude can revise precisely.

    unresolved: list of dicts with keys: filename, symbol, new_code, description
    """
    from services.agent_tool_spec import new_symbol_rule as _new_symbol_rule
    # When every item failed on a guard (the symbol exists, the edit was refused)
    # the "symbols don't exist" header is wrong and sends the model hunting for
    # names. Real session 73d118c3: `draw` existed, the edit was refused on brace
    # parity, and the retry model answered that it could not find the code.
    _all_refusals = bool(unresolved) and all(i.get("_snippet_reason") for i in unresolved)
    if _all_refusals:
        parts = [
            "These edits could not be applied. The symbols exist. Each edit is shown "
            "below exactly as you sent it, with the reason it was refused:\n"
        ]
    else:
        parts = [
            "Some of the symbols you referenced don't exist in the files. "
            "Here are the ACTUAL symbols available — please revise your edits to use these exact names:\n"
        ]

    for item in unresolved:
        filename = item.get("filename", "")
        bad_name = item.get("symbol", "")
        smap, _ = symbol_maps_by_name.get(filename, (None, None))
        _known = False
        if smap and getattr(smap, "symbols", None):
            _known = any(
                bad_name and bad_name in (getattr(s, "name", ""), getattr(s, "full_path", ""))
                for s in smap.symbols
            )
        if not item.get("_snippet_reason") and not _known:
            parts.append(
                f"\n`{bad_name}` is not in {filename}. "
                + _new_symbol_rule()
                + (
                    " Your old_code can stay when it is a line copied exactly from the file."
                    if (item.get("old_code") or "").strip()
                    else ""
                )
            )

        # Snippet edits: the symbol exists, but the supplied old_code did not
        # match. Guide Claude to fix the targeted snippet rather than telling it
        # the symbol is missing.
        snippet_reason = item.get("_snippet_reason")
        if snippet_reason:
            parts.append(
                f"\n❌ Targeted edit on symbol '{bad_name}' in {filename} could not be applied: "
                f"{snippet_reason}\n"
                f"   Fix it by EITHER (in order of preference):\n"
                f"   • BEST: use \"edit_start_line\" + \"edit_end_line\" (absolute file line numbers "
                f"from the listing below) — zero whitespace issues, never fails; OR\n"
                f"   • providing an \"old_code\" snippet copied verbatim (no line-number prefix) "
                f"from the symbol below, that matches exactly one location, with its \"new_code\" replacement; OR\n"
                f"   • emitting the COMPLETE symbol in \"new_code\" with no \"old_code\"."
            )
            # The retry runs in a fresh call that did not see the agent's tool
            # turns. Without the rejected edit it has to rebuild the code from
            # nothing, and it gives up. Show the edit so it can be resent.
            _rej_new = (item.get("new_code") or "").strip("\n")
            if _rej_new:
                _rej_old = (item.get("old_code") or "").strip("\n")
                if _rej_old:
                    parts.append(
                        f"\n   YOUR REJECTED old_code:\n{_clip_rejected(_rej_old)}"
                    )
                parts.append(
                    f"\n   YOUR REJECTED new_code (resend this with the fix — do not rewrite it "
                    f"from scratch):\n{_clip_rejected(_rej_new)}"
                )
            # Show the ACTUAL current symbol so the model anchors to ground truth
            # instead of re-guessing lines it never saw (the large-file drop bug).
            _sym_code = item.get("_symbol_code") or ""
            if _sym_code:
                _sc_lines = _sym_code.splitlines()
                _sc_start = item.get("_symbol_start", 1) or 1
                # Always show full symbol — no head/tail truncation.
                # Truncation was the root cause of repeated anchor misses:
                # Claude invented anchors for the omitted middle it never saw.
                # Tasklet model: see everything, copy exact text, splice targeted edit.
                numbered = "\n".join(
                    f"   {_sc_start + i:5d}: {_sc_lines[i]}" for i in range(len(_sc_lines))
                )
                parts.append(
                    f"\n   ACTUAL current content of '{bad_name}' "
                    f"(line numbers are ABSOLUTE file lines — use them for edit_start_line/edit_end_line):\n{numbered}"
                )
                if len(_sc_lines) > 100:
                    parts.append(
                        f"\n   ✏️  TARGETED EDIT REQUIRED — this symbol is {len(_sc_lines)} lines."
                        f" DO NOT re-emit the entire symbol.\n"
                        f"   PREFERRED — use line-number targeting (no whitespace drift):\n"
                        f"     \"edit_start_line\": first line number of the region to replace (from the listing above)\n"
                        f"     \"edit_end_line\": last line number of the region to replace (inclusive)\n"
                        f"     \"new_code\": the replacement lines\n"
                        f"   ALTERNATIVE — use string-based targeting:\n"
                        f"     \"old_code\": an EXACT verbatim snippet (≥3 lines) from the content above\n"
                        f"     \"new_code\": only the replacement for that snippet\n"
                        f"   The server splices it in — everything else is preserved automatically.\n"
                        f"   ❌ Do NOT emit a <search_request>. The full symbol is shown above."
                    )
                    parts.append(
                        f"\n   ACTUAL current content of '{bad_name}' "
                        f"(line numbers are ABSOLUTE — use for edit_start_line/edit_end_line):\n{numbered}"
                    )
            else:
                parts.append(
                    "   Re-emit the COMPLETE symbol code in new_code with no old_code field."
                )
            continue

        parts.append(f"\n❌ Symbol '{bad_name}' in {filename} — NOT FOUND.")

        if not smap or not smap.symbols:
            parts.append(f"   (Could not read symbol map for {filename})")
            continue

        # Find the 3 best candidates using token overlap + char similarity
        def _tokens(name: str) -> set:
            p = re.sub(r'([A-Z])', r'_\1', name).replace('-', '_').lower().split('_')
            return {x for x in p if len(x) >= 3}

        sn_tokens = _tokens(bad_name)
        sn_chars = set(bad_name.lower())

        scored = []
        for s in smap.symbols:
            nm = getattr(s, "name", "") or ""
            sym_tokens = _tokens(nm)
            token_score = len(sn_tokens & sym_tokens) * 3
            char_score = len(sn_chars & set(nm.lower())) / max(len(bad_name), len(nm), 1)
            total = token_score + char_score
            scored.append((total, s))
        scored.sort(key=lambda x: -x[0])
        candidates = [s for _, s in scored[:3]]

        parts.append(f"   Closest real symbols:")
        for cand in candidates:
            code_lines = (cand.code or "").splitlines()
            # Show up to 60 lines of the candidate
            preview_lines = code_lines[:60]
            truncated = len(code_lines) > 60
            numbered = "\n".join(
                f"   {cand.start_line + i:5d}: {preview_lines[i]}"
                for i in range(len(preview_lines))
            )
            suffix = f"\n   ... [{len(code_lines)-60} more lines]" if truncated else ""
            parts.append(
                f"\n   [{cand.symbol_type.value}] {cand.full_path} "
                f"(L{cand.start_line}–{cand.end_line}):\n{numbered}{suffix}"
            )

    if _all_refusals:
        parts.append(
            "\n\nReply now with the corrected <surgical_edit> block(s). Everything you need "
            "is above. Do not ask the user to confirm and do not request tools: send the edit. "
            "If the region you are replacing is bigger than the lines your old_code covered, "
            "use edit_start_line and edit_end_line from the listing above and leave old_code out."
        )
    else:
        parts.append(
            "\n\nPlease rewrite your <surgical_edit> blocks using the EXACT symbol names shown above. "
            "Make sure new_code is the complete replacement for the symbol you choose."
        )
    return "\n".join(parts)


def _score_file_relevance(
    sf: dict,
    smap,
    user_request: str,
    terms: list,
) -> int:
    """
    Score a single file's relevance to user_request.
    Higher = more relevant → gets full context.
    Lower  = less relevant → gets lean index only.

    Signals used (in rough priority order):
      1. Filename contains a request term           (+15 per term)
      2. File extension matches request domain      (+10)
      3. Symbol name exact match to term            (+20 per match)
      4. Symbol token overlap with terms            (+8 per overlap)
      5. Imports reference a term                   (+6 per match)
      6. File was recently modified (updated_at)    (+5)
      7. Small file bonus (cheap to include)        (+3)
    """
    score = 0
    fname = sf.get("filename", "").lower()
    fname_base = re.sub(r"\.[^.]+$", "", fname.split("/")[-1])  # stem only
    symbols = getattr(smap, "symbols", []) if smap else []
    imports = getattr(smap, "imports", []) if smap else []
    lines   = sf.get("lines", 0)

    _STOP = {"the", "a", "an", "is", "it", "in", "on", "to", "fix", "bug",
              "add", "make", "get", "set", "and", "for", "not", "are", "was",
              "has", "had", "but", "can", "all", "any", "new", "use", "from",
              "with", "that", "this", "will", "should", "need", "want"}

    def _tok(name: str) -> set:
        parts = re.sub(r"([A-Z])", r"_\1", name).replace("-", "_").lower().split("_")
        return {p for p in parts if len(p) >= 3 and p not in _STOP}

    req_tokens = _tok(user_request)

    for term in terms:
        tl = term.lower()
        if not tl or tl in _STOP:
            continue

        # 1. Filename match
        if tl == fname_base:
            score += 15
        elif tl in fname:
            score += 10

        # 3+4. Symbol matches
        for sym in symbols:
            nm = (getattr(sym, "name", "") or "").lower()
            fp = (getattr(sym, "full_path", "") or "").lower()
            if tl == nm or tl == fp:
                score += 20
            elif tl in nm or tl in fp:
                score += 8
            else:
                overlap = req_tokens & _tok(nm)
                if overlap:
                    score += len(overlap) * 4

        # 5. Import matches
        for imp in imports:
            if tl in imp.lower():
                score += 6

    # 2. Extension bonus — request mentions React/component/page → .tsx/.jsx scores higher
    ext = fname.rsplit(".", 1)[-1] if "." in fname else ""
    req_lower = user_request.lower()
    if ext in ("tsx", "jsx") and any(w in req_lower for w in
            ("component", "page", "button", "form", "modal", "ui", "style", "render")):
        score += 10
    if ext == "py" and any(w in req_lower for w in
            ("api", "route", "endpoint", "server", "backend", "function", "service")):
        score += 10
    if ext in ("css", "scss", "sass") and any(w in req_lower for w in
            ("style", "color", "layout", "design", "ui", "look", "theme")):
        score += 10

    # 6. Recency bonus
    updated = sf.get("updated_at") or sf.get("created_at") or ""
    if updated:
        score += 5  # any recently-in-session file gets a small bump

    # 7. Small file bonus — cheap to include, may be relevant glue code
    if lines <= 100:
        score += 3
    elif lines <= 300:
        score += 1

    return score


def _build_natural_file_context(
    session_files: list,
    symbol_maps_by_name: dict,
    user_request: str,
    project_memory: str = None,
    session_summary: str = "",
    full_context_limit: int = 8,
    session_id: str = "",
    user_id: str = "",
    file_statuses: dict = None,
    mark_shown: bool = True,
) -> str:
    """
    Build the file context string for the natural pipeline.

    Two-tier approach for projects with many files:

    TIER 1 — Full context (top `full_context_limit` files by relevance score):
      - Full symbol index + FULL CODE for most relevant symbols
      - Claude can edit these directly

    TIER 2 — Lean index (remaining files):
      - Filename + symbol names + line ranges only (~3 lines per symbol)
      - Zero code shown — keeps tokens low
      - Claude can request any of these via <search_request> and get full code instantly

    For small projects (≤ full_context_limit files) every file gets Tier 1.
    This ensures "fix login button" doesn't flood Claude with 47 irrelevant files.
    """
    parts = []

    if project_memory:
        parts.append(f"PROJECT MEMORY:\n{project_memory}\n")

    if session_summary:
        parts.append(f"EARLIER CONVERSATION (compacted):\n{session_summary}\n")

    if not session_files:
        return ("\n".join(parts) if parts else ""), set(), set()

    # ── Score every file for relevance ───────────────────────────────────
    terms = _extract_search_terms(user_request)
    # Also add short meaningful words _extract_search_terms skips
    _STOP_SHORT = {"the", "a", "an", "is", "it", "in", "on", "to", "fix", "bug",
                   "add", "make", "get", "set", "and", "for", "not", "are", "was"}
    for word in re.findall(r"\b[a-zA-Z]{3,6}\b", user_request):
        wl = word.lower()
        if wl not in _STOP_SHORT and wl not in {t.lower() for t in terms}:
            terms.append(word)

    scored_files = []
    for sf in session_files:
        fname = sf["filename"]
        smap, _ = symbol_maps_by_name.get(fname, (None, sf))
        score = _score_file_relevance(sf, smap, user_request, terms)
        scored_files.append((score, sf))

    # Sort by score descending, stable (preserves upload order for ties)
    scored_files.sort(key=lambda x: -x[0])

    # Partition into full-context vs lean-index tiers.
    # Rules:
    #   - Always include at least 3 files in Tier 1 (never leave Claude with nothing)
    #   - Include up to full_context_limit files that have score > 0
    #   - Score-0 files only get Tier 1 if we haven't reached the minimum of 3
    MIN_TIER1 = 3
    positively_scored = [(sc, sf) for sc, sf in scored_files if sc > 0]
    zero_scored       = [(sc, sf) for sc, sf in scored_files if sc == 0]

    # Fill Tier 1: scored files first, up to the limit
    tier1_scored = [sf for _, sf in positively_scored[:full_context_limit]]
    # If we haven't hit MIN_TIER1, pad with zero-scored files
    if len(tier1_scored) < MIN_TIER1:
        pad_needed = MIN_TIER1 - len(tier1_scored)
        tier1_scored += [sf for _, sf in zero_scored[:pad_needed]]

    tier1 = tier1_scored
    tier1_names = {sf["filename"] for sf in tier1}
    tier2 = [sf for sf in session_files if sf["filename"] not in tier1_names]

    # Keep original upload order within each tier (more intuitive for user)
    original_order = {sf["filename"]: i for i, sf in enumerate(session_files)}
    tier1.sort(key=lambda sf: original_order.get(sf["filename"], 999))
    tier2.sort(key=lambda sf: original_order.get(sf["filename"], 999))

    # ── Bug fix, session 71737af0 ──────────────────────────────────────────
    # Root cause (proven from log): a file uploaded N turns ago that has
    # NEVER once made it into Tier 1 (always demoted to the Tier 2 lean
    # index — filename + line count only, zero code shown) was still
    # getting the _FILE_UNCHANGED "📎 already reviewed" badge purely from
    # byte-hash history. The steering note below then told the model NOT
    # to re-request/re-analyze it. Result: the model believed it had
    # already seen a file it had literally never seen a single line of,
    # and never emitted <file_request> for it — "no edits produced" with
    # the model itself reporting (correctly) that it never received the
    # file's content despite needing it.
    #
    # Fix: only a Tier 2 file whose full content was ACTUALLY rendered in
    # Tier 1 on some past turn (`ever_full_shown`, persisted in
    # session_file_manifest) is allowed to keep the "already reviewed"
    # framing. Every other Tier 2 file — regardless of byte-unchanged
    # status — is reclassified to `_FILE_LISTED_ONLY` for THIS render only
    # (the real classification in `file_statuses` is untouched, so future
    # turns still see accurate history).
    if file_statuses:
        for fname, fs in file_statuses.items():
            if fname in tier1_names:
                fs["effective_status"] = fs.get("status")
            elif fs.get("status") in (_FILE_UNCHANGED, _FILE_MODIFIED) and not fs.get("ever_full_shown"):
                fs["effective_status"] = _FILE_LISTED_ONLY
                _dlog("file_badge_downgraded_never_shown",
                      session_id=session_id, filename=fname,
                      original_status=fs.get("status"))
            else:
                fs["effective_status"] = fs.get("status")

    # ── Render Tier 1: full context ───────────────────────────────────────
    parts.append("━━━ UPLOADED FILES ━━━\n")

    # One-time steering line — only appears when at least one file/image is
    # not brand-new this turn (MODIFIED or UNCHANGED badge present below).
    # Fixes: Claude treating hours/days-old screenshots or files as if just
    # uploaded. Badges alone are a label with no behavioral instruction;
    # this tells Claude explicitly how to act on them. Matches Anthropic's
    # own guidance (timestamps as a relevance proxy) and the fix requested
    # in Claude Code issue #55063 for stale-attachment re-narration.
    #
    # Uses effective_status (not raw status) so a never-actually-shown
    # Tier 2 file can't trigger a "you've already seen this" instruction —
    # see the bug-fix block above.
    if file_statuses and any(
        fs.get("effective_status", fs.get("status")) in (_FILE_UNCHANGED, _FILE_MODIFIED)
        for fs in file_statuses.values()
    ):
        parts.append(
            "📌 Some files/images below are marked UNCHANGED or MODIFIED — you have already "
            "seen them in this conversation (elapsed time shown in each badge). Treat them as "
            "already-reviewed prior context, NOT as new uploads: do not re-describe or "
            "re-analyze unchanged content from scratch, and do not reference them as if the "
            "user just attached them this turn unless the current message says otherwise. "
            "Only NEW-badged files are actually new this turn.\n"
        )

    if tier2:
        parts.append(
            f"ℹ️  {len(session_files)} files total. Showing full context for the "
            f"{len(tier1)} most relevant. The other {len(tier2)} are listed below as "
            f"lean indexes — use <file_request> (by name) or <search_request> (by keyword) to fetch their code.\n"
        )

    # Tier-1 files that were rendered as EXCERPT ONLY (grep window for large
    # files, or truncated preview for symbol-less files) — NOT full content.
    # The file_request guard must NOT tell the model these are "already fully
    # loaded"; it must let the request fall through so the handler can serve
    # the complete file once.  (Small code files ≤ LARGE_FILE_WINDOW and data
    # files are genuinely full and stay out of this set.)
    tier1_excerpt_only: set = set()

    def _render_full(sf: dict) -> str:
        fname      = sf["filename"]
        content    = sf.get("content", "")
        file_type  = sf.get("file_type", "code")
        lines_count = sf.get("lines", len(content.splitlines()))

        # File status badge (new / modified / unchanged) + real elapsed time
        _fs = file_statuses.get(fname, {}) if file_statuses else {}
        _badge = _file_status_badge(_fs.get("status", ""), _fs.get("elapsed", "")) if _fs else ""
        _badge_suffix = f"  {_badge}" if _badge else ""

        if file_type == "image":
            return (
                f"FILE: {fname} [IMAGE — attached as vision block below]{_badge_suffix}\n"
            )
        from services.ask_file_images import image_payload
        if image_payload(content):
            return f'FILE: {fname} [Image data, not source text. Reattach as an image for vision.]\n'

        if file_type in ("pdf", "csv", "excel", "text"):
            # Data files (csv/excel) are already row-capped (200 rows) in
            # _parse_excel_to_markdown — show full markdown so Claude can
            # actually work with the data.  PDF/text stay more conservative.
            _data_limit = 60_000 if file_type in ("csv", "excel") else 8_000
            preview = content[:_data_limit] + (f"\n...[{len(content)-_data_limit} more chars not shown]" if len(content) > _data_limit else "")
            return (
                f"FILE: {fname} [{file_type.upper()} — FULLY LOADED]{_badge_suffix}\n"
                f"⚠️ This data is already fully loaded below. Do NOT use <file_request> for this file — analyze it directly.\n"
                f"CONTENT:\n{preview}\n"
            )

        smap, _ = symbol_maps_by_name.get(fname, (None, sf))

        if smap and smap.symbols:
            sym_lines = []
            for s in smap.symbols:
                size = s.end_line - s.start_line + 1
                flag = " ⚠️LARGE" if size > 300 else ""
                sym_lines.append(
                    f"  [{s.symbol_type.value}] {s.full_path:<45} "
                    f"L{s.start_line}–{s.end_line}  ({size}L){flag}"
                )
            sym_index = "\n".join(sym_lines)
            header = (
                f"FILE: {fname} ({lines_count} lines){_badge_suffix}\n"
                f"SYMBOL INDEX (use these EXACT names in surgical_edit):\n{sym_index}\n"
            )
            if lines_count <= LARGE_FILE_WINDOW:
                # Small-to-medium file — show full content (no truncation risk)
                header += f"\nFULL CONTENT:\n```\n{content}\n```\n"
            else:
                # Large file — Tasklet-style: grep for relevant terms, show
                # compact snippets with line numbers.  No pre-selected window.
                # Claude uses <search_request> to explore further — exactly
                # like Tasklet: structure → grep → read → edit.
                _grep_sections = _grep_relevant_sections(
                    user_request, fname, content,
                    window=3, max_lines=150,
                )
                if _grep_sections:
                    header += (
                        f"\n⚠️ LARGE FILE ({lines_count} lines) — showing grep results for your request.\n"
                        f"You MUST use <search_request> to view full context before editing.\n"
                        f"Use edit_start_line/edit_end_line for precise edits.\n\n"
                        f"KEYWORD MATCHES:\n```\n{_grep_sections}\n```\n"
                    )
                else:
                    header += (
                        f"\n⚠️ LARGE FILE ({lines_count} lines) — no keyword matches found.\n"
                        f"You MUST use <search_request> with specific terms from the user\'s request "
                        f"(e.g. actual text, variable names, function names) to find the code to edit.\n"
                        f"NEVER guess or invent code you haven\'t seen.\n"
                    )
                tier1_excerpt_only.add(fname)
                _dlog("natural_large_file_context",
                      session_id=session_id, user_id=user_id,
                      filename=fname, total_lines=lines_count,
                      grep_found=bool(_grep_sections),
                      grep_chars=len(_grep_sections) if _grep_sections else 0)
            return header
        else:
            if len(content) > 1500:
                tier1_excerpt_only.add(fname)
            preview = content[:1500] + (f"\n...[{len(content)-1500} chars]" if len(content) > 1500 else "")
            return f"FILE: {fname} ({lines_count} lines){_badge_suffix}\nCONTENT:\n```\n{preview}\n```\n"

    def _render_lean(sf: dict) -> str:
        fname       = sf["filename"]
        file_type   = sf.get("file_type", "code")
        lines_count = sf.get("lines", sf.get("content", "") and len(sf["content"].splitlines()) or 0)

        # File status badge + real elapsed time — uses effective_status
        # (bug fix, session 71737af0) so a Tier 2 file that has never once
        # had its full content shown can't be badged "already reviewed".
        _fs = file_statuses.get(fname, {}) if file_statuses else {}
        _badge = _file_status_badge(_fs.get("effective_status", _fs.get("status", "")), _fs.get("elapsed", "")) if _fs else ""
        _badge_suffix = f"  {_badge}" if _badge else ""

        if file_type in ("image", "pdf", "csv", "excel", "text"):
            return f"  {fname} [{file_type.upper()}, {lines_count}L]{_badge_suffix} — use <file_request> to view"

        smap, _ = symbol_maps_by_name.get(fname, (None, sf))
        symbols  = getattr(smap, "symbols", []) if smap else []

        if symbols:
            sym_names = ", ".join(
                s.full_path or s.name
                for s in symbols[:20]
            )
            suffix = f" +{len(symbols)-20} more" if len(symbols) > 20 else ""
            return f"  {fname} ({lines_count}L, {len(symbols)} symbols){_badge_suffix} — {sym_names}{suffix}"
        else:
            return f"  {fname} ({lines_count}L){_badge_suffix}"

    for sf in tier1:
        parts.append(_render_full(sf))

    # Persist which files genuinely had FULL content rendered this turn —
    # excludes grep-excerpt/truncated-preview files (tier1_excerpt_only),
    # which only got a partial window, not the complete file. This is what
    # `ever_full_shown` means and what the bug-fix block above reads on
    # future turns. Bug fix, session 71737af0.
    _genuinely_full_this_turn = tier1_names - tier1_excerpt_only
    if mark_shown and _genuinely_full_this_turn:
        _mark_files_full_shown(session_id, sorted(_genuinely_full_this_turn))

    # ── Render Tier 2: lean index ─────────────────────────────────────────
    if tier2:
        parts.append(
            "\n━━━ OTHER UPLOADED FILES (lean index) ━━━\n"
            "Use <file_request> with exact filename, or <search_request> with keyword/symbol to fetch code.\n"
        )
        for sf in tier2:
            parts.append(_render_lean(sf))

    return "\n".join(parts), tier1_names, tier1_excerpt_only


def _fetch_requested_files_context(text: str, file_content_lookup_stream: dict) -> str:
    """Parse a <file_request> tag in `text` and build a context block with the
    actual file contents (fuzzy filename fallback included) — mirrors the
    established file_request handling already used in the QA-retry ReAct
    loop (see the `_fr_match`/`_fr_names` handling around
    ``qa_retry_correction_search_executed``).

    Proven bug (session e3f0e267): the symbol-correction round's
    <search_request> follow-up had no handler at all for a model reply of
    <file_request> instead of an edit block. The request was silently
    ignored, `pending_edits` stayed empty, and both unresolved edits
    vanished with resolved_count=0 AND skipped_count=0 — no skip message,
    no error, no trace. This helper lets the correction round actually
    fulfill the request instead of giving up.
    """
    m = re.search(r'<file_request>\s*(.*?)\s*</file_request>', text, re.DOTALL)
    if not m:
        return ""
    names = _parse_filereq_content(m.group(1))
    parts = []
    for fn in names[:5]:
        fn, content, cands = resolve_chat_file(fn, file_content_lookup_stream)
        if content:
            parts.append(
                f"FILE: {fn} ({len(content.splitlines())} lines)\n"
                f"```\n{content}\n```"
            )
        else:
            parts.append(file_not_found_message(fn, cands, False))
    return "\n\n".join(parts)


def _resolve_search_multifile(
    terms: list,
    symbol_maps_by_name: dict,
    file_content_lookup: dict,
) -> str:
    """
    Resolve search terms across ALL session files.
    For each term tries: exact AST symbol name → case-insensitive → grep with enclosing symbol.
    Returns a formatted string ready to inject into Claude's context.
    """
    if not terms:
        return ""

    result_parts = []
    seen_paths: set = set()
    # Absolute line ranges already printed per symbol. A later hit inside one of
    # them is not printed again, but it IS a hit: reporting it as "NOT FOUND"
    # made the agent distrust the whole search (session 5f3fb45a).
    shown_ranges: dict = {}

    from services.limits import MAX_SEARCH_TERMS as _search_cap
    # Per term, across all attached files. The old code stopped at the first
    # match because an uncapped generic term once returned 2.27 MB. A count,
    # plus the character cap at the end, bounds it without pretending that
    # one hit is the whole answer.
    _MATCHES_PER_TERM = 12
    _MATCHES_PER_FILE = 3
    for term in terms[:_search_cap]:  # cap to avoid context explosion
        term_lower = term.lower()
        term_hits = 0
        term_seen_above = False

        for fname, (smap, _sf) in symbol_maps_by_name.items():
            file_hits = 0
            # Images are stored as a raw base64 data-URL, not source text
            # (see routers/session_files.py _normalize_image_for_claude).
            # That URL has no newlines, so it collapses into one giant
            # "line" and a rare-but-legal substring match dumps the entire
            # multi-MB blob as a "snippet" (proven: 2.27M-char blowup from
            # matching "FAQ" inside base64 noise). Grep is meaningless
            # against binary data — skip it here. Images remain fully
            # available via <file_request> for direct fetch by name.
            file_content = file_content_lookup.get(fname, "")
            from services.ask_file_images import image_payload
            if image_payload(file_content, _sf):
                continue
            if not file_content:
                continue
            content_lines = file_content.splitlines()
            symbols = getattr(smap, "symbols", []) if smap else []

            # 1. Exact AST name match
            for sym in symbols:
                nm = getattr(sym, "name", "") or ""
                fp = getattr(sym, "full_path", "") or ""
                if nm == term or fp == term or nm.lower() == term_lower or fp.lower() == term_lower:
                    path_key = f"{fname}::{fp}"
                    if path_key in seen_paths:
                        continue
                    seen_paths.add(path_key)
                    code = getattr(sym, "code", "") or ""
                    code_lines = code.splitlines()
                    # Show up to 400 lines of the symbol. For very large symbols,
                    # the model should grep for a string near the region it wants
                    # so it gets a window centred on that line (see grep path).
                    _SYM_CAP = 400
                    shown = code_lines[:_SYM_CAP]
                    trunc = (
                        f"\n  ... [{len(code_lines)-_SYM_CAP} more lines — to see a deeper "
                        f"region, search for a string literal near it to get a focused window]"
                        if len(code_lines) > _SYM_CAP else ""
                    )
                    numbered = "\n".join(
                        f"{sym.start_line + i:5d}: {shown[i]}"
                        for i in range(len(shown))
                    )
                    result_parts.append(
                        f"SYMBOL MATCH [{fname} :: {fp} "
                        f"({sym.symbol_type.value}, L{sym.start_line}–{sym.end_line})]:\n"
                        f"{numbered}{trunc}"
                    )
                    shown_ranges.setdefault(path_key, []).append(
                        (sym.start_line, sym.start_line + len(shown) - 1)
                    )
                    term_hits += 1
                    file_hits += 1
                    if file_hits >= _MATCHES_PER_FILE or term_hits >= _MATCHES_PER_TERM:
                        break

            if term_hits >= _MATCHES_PER_TERM:
                break
            if file_hits:
                continue  # a symbol match stands in for grep in this file

            # 2. Grep — find line containing term, expand to enclosing symbol
            raw_shown_to = -1
            for line_idx, line in enumerate(content_lines):
                if term_lower not in line.lower():
                    continue
                lineno = line_idx + 1

                # Find the narrowest enclosing symbol
                best_sym = None
                best_size = float("inf")
                for sym in symbols:
                    if sym.start_line <= lineno <= sym.end_line:
                        sz = sym.end_line - sym.start_line
                        if sz < best_size:
                            best_size, best_sym = sz, sym

                if best_sym:
                    # Keyed by symbol, not line: each hit prints up to 181 lines of
                    # its symbol, so a line key would repeat the same window.
                    path_key = f"{fname}::{best_sym.full_path}"
                    if any(lo_ <= lineno <= hi_ for lo_, hi_ in shown_ranges.get(path_key, ())):
                        term_seen_above = True
                        continue  # this line is inside text already printed above
                    seen_paths.add(path_key)
                    code = getattr(best_sym, "code", "") or ""
                    code_lines_s = code.splitlines()
                    # Window the symbol AROUND the matched line (not from its
                    # start). For large symbols this is what lets the model see
                    # the exact region it searched for — e.g. a return block deep
                    # inside a 900-line component — so it can write a targeted edit.
                    _WIN = 90  # lines of context on each side of the match
                    match_idx = (lineno - best_sym.start_line)  # 0-based index within symbol
                    lo = max(0, match_idx - _WIN)
                    hi = min(len(code_lines_s), match_idx + _WIN + 1)
                    shown = code_lines_s[lo:hi]
                    shown_ranges.setdefault(path_key, []).append(
                        (best_sym.start_line + lo, best_sym.start_line + hi - 1)
                    )
                    pre = f"  ... [{lo} earlier line(s) in this symbol]\n" if lo > 0 else ""
                    post = f"\n  ... [{len(code_lines_s)-hi} later line(s) in this symbol]" if hi < len(code_lines_s) else ""
                    numbered = "\n".join(
                        f"{best_sym.start_line + lo + i:5d}: {shown[i]}"
                        for i in range(len(shown))
                    )
                    result_parts.append(
                        f"GREP MATCH ('{term}') [{fname} :: {best_sym.full_path} "
                        f"({best_sym.symbol_type.value}, L{best_sym.start_line}–{best_sym.end_line}), "
                        f"match at L{lineno}]:\n{pre}{numbered}{post}"
                    )
                else:
                    # No enclosing symbol — show ±40 lines of raw context
                    if line_idx <= raw_shown_to:
                        continue  # already inside the previous window
                    raw_shown_to = line_idx + 40
                    start = max(0, line_idx - 40)
                    end = min(len(content_lines), line_idx + 41)
                    snippet = "\n".join(
                        f"{start + i + 1:5d}: {content_lines[start + i]}"
                        for i in range(end - start)
                    )
                    result_parts.append(
                        f"GREP MATCH ('{term}') [{fname} L{lineno}]:\n{snippet}"
                    )
                term_hits += 1
                file_hits += 1
                if file_hits >= _MATCHES_PER_FILE or term_hits >= _MATCHES_PER_TERM:
                    break

            # A generic term matched file after file once produced 2,271,172
            # characters in a real trace. The per-term count stops the scan;
            # the character cap below is the structural backstop.
            if term_hits >= _MATCHES_PER_TERM:
                break

        if not term_hits and term_seen_above:
            result_parts.append(
                f"FOUND: '{term}' — every match is inside an excerpt printed above."
            )
        elif not term_hits:
            result_parts.append(f"NOT FOUND: '{term}' — not in any uploaded file.")

    if not result_parts:
        return ""

    # Defense-in-depth: even with the break-fix above, a single term could
    # still return one very large symbol/snippet. Structurally cap the total
    # returned size so a search can never blow the model's context budget,
    # regardless of upload size or content — this must hold true no matter
    # how large future uploads get.
    _MAX_SEARCH_RESULT_CHARS = 120_000
    kept_parts: list = []
    total_chars = 0
    omitted = 0
    for part in result_parts:
        if kept_parts and total_chars + len(part) > _MAX_SEARCH_RESULT_CHARS:
            omitted += 1
            continue
        kept_parts.append(part)
        total_chars += len(part)

    body = "\n\n".join(kept_parts)
    if omitted:
        body += (
            f"\n\n... [search results truncated, {omitted} more match(es) omitted — "
            f"narrow your search terms or use <file_request> for the exact file]"
        )

    return (
        "\n\n=== SEARCH RESULTS ===\n"
        + body
        + "\n=== END SEARCH RESULTS ===\n"
    )
