"""services.pipeline.plan_window: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import re

from services.model_context import fit

# Plan→Execute: never dump a mega-component (session 3a6150e9 FilterSidebar
# 689L / MongoRecordManager 819L) as the full edit context — that produced
# duplicated signatures and truncated bodies. Cap focused windows to this size
# and center on the change-description terms inside the symbol.
PLAN_EXECUTE_MAX_WINDOW = 300


# Extra lines a mega-window may grow by to pull in a declaration that sits
# just outside the term-focused slice (session 3d9da3fd_round7: researchDeep
# at L1804, send() window 1811–2110 — miss by 7 lines → ReferenceError).
PLAN_EXECUTE_DECL_EXPAND_BUDGET = 200


def compiler_context(
    filename: str, description: str, lines: list[str],
    within: tuple[int, int] | None = None,
) -> str:
    """Numbered, disjoint excerpts for this file's retry diagnostics only.

    ``within`` is the 1-based inclusive line range of the step's own symbol. A
    step must not lose sight of its symbol because another step's error sits
    elsewhere in the same file, so locations outside the range are ignored.
    """
    if not filename or "Compiler diagnostics:" not in (description or ""):
        return ""
    path = re.escape(filename.removeprefix("./"))
    locations = re.findall(
        rf"(?m)^[ \t]*(?:\./)?{path}:(\d{{1,9}}):\d+\b", description
    )
    if within is not None:
        locations = [n for n in locations if within[0] <= int(n) <= within[1]]
    targets = sorted({int(n) - 1 for n in locations if 1 <= int(n) <= len(lines)})
    if not targets:
        return ""
    # Share one window budget. Merge neighbouring ranges so an exact anchor
    # never appears twice just because two errors are on adjacent lines.
    width = max(1, PLAN_EXECUTE_MAX_WINDOW // len(targets))
    ranges = []
    for i in targets[:PLAN_EXECUTE_MAX_WINDOW]:
        start = max(0, min(i - width // 2, len(lines) - width))
        end = min(len(lines), start + width)
        if ranges and start <= ranges[-1][1]:
            start = ranges.pop()[0]
        ranges.append((start, end))
    return "\n... [lines omitted] ...\n".join(
        "\n".join(f"{i+1:5d}: {lines[i]}" for i in range(start, end))
        for start, end in ranges
    )


def anchor_phrases(change_description: str) -> list[str]:
    """Quoted multi-word code the step names, normalized (lower case, single spaces).

    ``CREATE TABLE IF NOT EXISTS chat_sessions`` in backticks says exactly which
    statement a part is about. Single words (a name in backticks) are left to the
    term scoring.
    """
    phrases: list[str] = []
    for raw in re.findall(r"`([^`\n]{6,160})`", change_description or ""):
        norm = " ".join(raw.lower().split())
        if len(re.findall(r"[a-z0-9_]+", norm)) < 2 or norm in phrases:
            continue
        phrases.append(norm)
    return phrases


def phrase_anchor_line(lowered_lines: list[str], phrases: list[str], max_hits: int = 3) -> int | None:
    """0-based index of the first line holding a step's quoted phrase, or None.

    Only a phrase that names a few places counts: one that is on many lines
    (``ALTER TABLE chat_sessions ADD COLUMN`` in a migration list) says nothing
    about which one the step means, so the term scoring decides as before.
    """
    squeezed = [" ".join(l.split()) for l in lowered_lines]
    for phrase in phrases:
        # Whole-name match: `CREATE TABLE IF NOT EXISTS chat_sessions` is not
        # `... chat_sessions_new`.
        pat = re.compile(r"(?<![a-z0-9_])" + re.escape(phrase) + r"(?![a-z0-9_])")
        hits = [i for i, l in enumerate(squeezed) if pat.search(l)]
        if 1 <= len(hits) <= max_hits:
            return hits[0]
    return None


def window_text_without_names(part: str, introduced: set) -> str:
    """A follow-up part's text with the names (and code) an earlier edit created removed.

    Those names say where the work WAS. A backticked span holding one is code the
    step is writing, not a place to find, so the whole span goes; the window search
    must not anchor on a half-erased phrase.
    """
    ident = r"[A-Za-z_][A-Za-z0-9_]{2,}"

    def _span(m):
        return "" if any(t in introduced for t in re.findall(ident, m.group(1))) else m.group(0)

    kept = re.sub(r"`([^`\n]*)`", _span, part or "")
    return re.sub(ident, lambda m: "" if m.group(0) in introduced else m.group(0), kept)


def names_introduced_by_edit(raw_json_text: str, file_text: str) -> set[str]:
    """Names an edit created: in its new code, not in its old code, not elsewhere in that text.

    ``file_text`` is the text of the edited symbol after the edit. A line-range edit has no old code, so
    every name in its new code looked new, including ``chat_sessions`` and ``table``
    that the next part needed to find its statement (session 53541a52: the window of
    the Postgres CREATE part lost every anchor and sat 40 lines past the CREATE).
    A name that also appears outside the edit's own text is not a mark of where
    the work was, so it stays searchable.
    """
    import json as _json
    try:
        d = _json.loads(raw_json_text)
        old_code = d.get("old_code") or ""
        new_code = d.get("new_code") or ""
    except Exception:
        return set()
    ident = r"[A-Za-z_][A-Za-z0-9_]{2,}"
    new_names = set(re.findall(ident, new_code)) - set(re.findall(ident, old_code))
    if new_names and new_code and new_code in (file_text or ""):
        outside = file_text.replace(new_code, "", 1)
        new_names -= set(re.findall(ident, outside))
    return new_names


def compute_plan_execute_window(
    file_lines: list,
    symbol_start: int,
    symbol_end: int,
    change_description: str = "",
    max_window: int = PLAN_EXECUTE_MAX_WINDOW,
    edge_padding: int = 50,
) -> dict:
    """Compute a plan-execute display window for one symbol.

    Returns ``{ws, we, reason, capped, symbol_lines, center_line, terms,
    term_hit}`` where ``ws``/``we`` are 0-indexed inclusive start / exclusive
    end into ``file_lines``.

    Small symbols (≤ max_window lines): full symbol + edge_padding (legacy).
    Mega symbols: ≤ max_window lines centered on the densest match of
    ``change_description`` terms inside the symbol span.
    """
    total = len(file_lines or [])
    try:
        ss = max(1, int(symbol_start))
        se = max(ss, int(symbol_end))
    except (TypeError, ValueError):
        ss, se = 1, max(1, total)
    symbol_lines = se - ss + 1
    out = {
        "ws": 0,
        "we": total,
        "reason": "full_file_fallback",
        "capped": False,
        "symbol_lines": symbol_lines,
        "center_line": ss + symbol_lines // 2,
        "terms": [],
        "term_hit": False,
        "phrase_anchored": False,
    }
    if total <= 0:
        return out

    # Legacy small-symbol path: whole symbol + pad.
    if symbol_lines <= max_window:
        ws = max(0, ss - 1 - edge_padding)
        we = min(total, se + edge_padding)
        out.update(
            ws=ws, we=we, reason="full_symbol", capped=False,
            center_line=ss + symbol_lines // 2,
        )
        return out

    # Mega-symbol: score lines inside the symbol by description terms.
    terms = []
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", change_description or ""):
        tl = tok.lower()
        if tl not in {
            "the", "and", "for", "add", "with", "from", "into", "that", "this",
            "file", "code", "edit", "change", "update", "function", "const",
            "return", "true", "false", "null", "undefined", "async", "await",
        } and tl not in terms:
            terms.append(tl)

    best_line = ss + symbol_lines // 2  # 1-indexed default: middle of symbol
    term_hit = False
    phrase_anchored = False
    if terms:
        # Prefer densest local cluster via a sliding 40-line score inside symbol.
        span = min(40, max(1, symbol_lines))
        scores = [0.0] * symbol_lines
        lowered = []
        for i, abs_i in enumerate(range(ss - 1, min(se, total))):
            if i >= symbol_lines:
                break
            lowered.append((file_lines[abs_i] if abs_i < total else "").lower())
        # A term that is on one line says where the step is. A term that is
        # on a hundred lines ("section", "claude" in a landing page) says
        # nothing, but used to outvote the one that mattered (session
        # f8f0e6bf: the window sat at the densest run of "claude"/"section"
        # and missed both `MultiAgentShowcase` and the nav). Weight each
        # term by 1/sqrt(lines it appears on).
        weight = {}
        for t in terms:
            df = sum(1 for ll in lowered if t in ll)
            weight[t] = (1.0 / (df ** 0.5)) if df else 0.0
        for i, ll in enumerate(lowered):
            scores[i] = sum(weight[t] for t in terms if t in ll)
        if any(scores):
            term_hit = True
            cur = sum(scores[:span])
            best_score = cur
            best_off = 0
            for i in range(1, symbol_lines - span + 1):
                cur = cur - scores[i - 1] + scores[i + span - 1]
                if cur > best_score:
                    best_score = cur
                    best_off = i
            best_line = ss + best_off + span // 2
        # A statement the step quotes outright beats the densest cluster of its
        # words: a migration list full of ``ALTER TABLE chat_sessions`` outvoted
        # the one ``CREATE TABLE IF NOT EXISTS chat_sessions`` the part was about.
        anchor_off = phrase_anchor_line(lowered, anchor_phrases(change_description))
        if anchor_off is not None:
            best_line = ss + anchor_off
            term_hit = True
            phrase_anchored = True

    half = max_window // 2
    center0 = best_line - 1  # 0-indexed
    ws = max(0, center0 - half)
    we = min(total, ws + max_window)
    # Re-anchor if we hit EOF early
    if we - ws < max_window:
        ws = max(0, we - max_window)
    # Prefer staying near the symbol when possible
    sym_ws = max(0, ss - 1)
    sym_we = min(total, se)
    if we <= sym_ws or ws >= sym_we:
        # Center fell outside (shouldn't) — clamp to symbol start
        ws = sym_ws
        we = min(total, ws + max_window)
    out.update(
        ws=ws, we=we, reason="mega_symbol_term_focus", capped=True,
        center_line=best_line, terms=terms[:12], term_hit=term_hit,
        phrase_anchored=phrase_anchored,
    )
    return out


def _description_idents(change_description: str) -> list[str]:
    """Camel/snake identifiers from a plan-item description (preserve case)."""
    skip = {
        "the", "and", "for", "add", "with", "from", "into", "that", "this",
        "file", "code", "edit", "change", "update", "function", "const",
        "return", "true", "false", "null", "undefined", "async", "await",
        "when", "then", "after", "before", "near", "other", "existing",
        "extend", "accept", "param", "forward", "request", "body", "state",
        "alongside", "reset", "pass", "through", "flag", "array", "avoid",
        "stale", "closure", "signature", "compute", "explicit", "value",
        "survives", "wizard", "race", "mirroring", "pattern", "toggle",
        "switch", "info", "tooltip", "using", "classes", "standard", "mode",
    }
    out: list[str] = []
    seen = set()
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", change_description or ""):
        if tok.lower() in skip:
            continue
        # Prefer real identifiers (camelCase / snake / Pascal), not prose.
        if not re.search(r"[A-Z_]", tok[1:]) and tok[0].islower() and "_" not in tok:
            # all-lowercase single word like "send" — keep short known API names
            if tok.lower() not in {"send", "fetch", "map", "set"}:
                continue
        key = tok.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tok)
    return out


def _camel_token_permutations(ident: str) -> list[str]:
    """Reorder camelCase tokens: deepResearch → researchDeep (round7 mismatch)."""
    if not ident or "_" in ident:
        return []
    parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+", ident)
    if len(parts) < 2 or len(parts) > 4:
        return []
    from itertools import permutations
    out: list[str] = []
    seen = {ident}
    for perm in permutations(parts):
        cand = "".join(
            (p.lower() if i == 0 else (p[:1].upper() + p[1:].lower()))
            for i, p in enumerate(perm)
        )
        if cand in seen:
            continue
        seen.add(cand)
        out.append(cand)
    return out


def _find_decl_lines_in_symbol(
    file_lines: list,
    symbol_start: int,
    symbol_end: int,
    ident: str,
) -> list[int]:
    """1-indexed file lines inside the symbol that declare ``ident``.

    Matches React/JS declaration shapes proven in round7:
      const [researchDeep, setResearchDeep] = useState(...)
      const researchDeep = ...
      function researchDeep(...)
    """
    if not ident or not file_lines:
        return []
    ss = max(1, int(symbol_start))
    se = min(len(file_lines), max(ss, int(symbol_end)))
    # word-bound declaration patterns
    pats = [
        re.compile(rf"\bconst\s*\[\s*{re.escape(ident)}\s*,"),
        re.compile(rf"\b(?:const|let|var)\s+{re.escape(ident)}\s*="),
        re.compile(rf"\bfunction\s+{re.escape(ident)}\s*\("),
        re.compile(rf"\b{re.escape(ident)}\s*=\s*useCallback\b"),
        re.compile(rf"\b{re.escape(ident)}\s*=\s*useMemo\b"),
        re.compile(rf"\b{re.escape(ident)}\s*=\s*useState\b"),
    ]
    hits = []
    for abs_i in range(ss - 1, se):
        line = file_lines[abs_i]
        if any(p.search(line) for p in pats):
            hits.append(abs_i + 1)  # 1-indexed
    return hits


def expand_plan_execute_window_for_declarations(
    file_lines: list,
    window: dict,
    symbol_start: int,
    symbol_end: int,
    change_description: str = "",
    expand_budget: int = PLAN_EXECUTE_DECL_EXPAND_BUDGET,
) -> dict:
    """Expand a capped mega-window so declaration sites stay reachable.

    Proven failure (surgical_debug_3d9da3fd_round7.jsonl + Desktop/New files):
      * Plan item 1 added ``const [researchDeep, ...] = useState(false)`` at
        file L1804 (right after ``researchSourceInput``).
      * Plan item "Extend send() … forward deepResearch in the request body"
        opened a 300-line mega-window at L1811–2110 — **7 lines below** the
        new declaration.
      * Description named the API field ``deepResearch`` while state was
        ``researchDeep``; without fuzzy token reorder the decl was invisible.
      * The model invented undeclared ``deepResearch`` → QA score 2
        (ReferenceError). Auto-correction then failed to heal.

    Only expands when the window is already capped. Grows toward each missing
    declaration by at most ``expand_budget`` total extra lines (never a full
    symbol dump). Returns a new dict; never mutates ``window``.
    """
    if not window or not window.get("capped"):
        return dict(window or {})
    total = len(file_lines or [])
    if total <= 0:
        return dict(window)

    ws = int(window["ws"])
    we = int(window["we"])
    try:
        ss = max(1, int(symbol_start))
        se = max(ss, int(symbol_end))
    except (TypeError, ValueError):
        return dict(window)

    sym_ws = max(0, ss - 1)
    sym_we = min(total, se)
    idents = _description_idents(change_description)
    # setResearchDeep → researchDeep
    extra: list[str] = []
    for tok in re.findall(r"\bset([A-Z][A-Za-z0-9_]*)\b", change_description or ""):
        cand = tok[0].lower() + tok[1:] if tok else ""
        if cand and cand.lower() not in {i.lower() for i in idents}:
            extra.append(cand)
    # deepResearch → also try researchDeep (exact round7 name mismatch)
    for ident in list(idents) + list(extra):
        for alt in _camel_token_permutations(ident):
            if alt.lower() not in {i.lower() for i in idents} and alt.lower() not in {
                e.lower() for e in extra
            }:
                extra.append(alt)
    idents = idents + extra

    pulled: list[dict] = []
    seen_lines: set[int] = set()
    for ident in idents:
        for decl_1 in _find_decl_lines_in_symbol(file_lines, ss, se, ident):
            if decl_1 in seen_lines:
                continue
            decl0 = decl_1 - 1
            if ws <= decl0 < we:
                continue  # already visible
            if not (sym_ws <= decl0 < sym_we):
                continue
            seen_lines.add(decl_1)
            pulled.append({"ident": ident, "line": decl_1})
            # Expand toward the declaration with a small pad.
            pad = 5
            if decl0 < ws:
                ws = max(sym_ws, decl0 - pad)
            else:
                we = min(sym_we, decl0 + 1 + pad)

    if not pulled:
        return dict(window)

    # Enforce expand budget: if we grew too far, shrink from the side opposite
    # the primary (first) pulled declaration while keeping all pulled lines.
    base_size = int(window["we"]) - int(window["ws"])
    new_size = we - ws
    max_size = base_size + max(0, int(expand_budget))
    if new_size > max_size:
        # Keep every pulled decl; trim from the far edge.
        must_lo = min(p["line"] - 1 for p in pulled)
        must_hi = max(p["line"] - 1 for p in pulled) + 1
        # Prefer keeping original center when possible.
        center0 = int(window.get("center_line", (ws + we) // 2 + 1)) - 1
        # Start from must-range, grow toward center up to max_size.
        ws = must_lo
        we = must_hi
        # Expand toward center / original window until budget filled.
        while (we - ws) < max_size and (ws > sym_ws or we < sym_we):
            grew = False
            if center0 < ws and ws > sym_ws and (we - ws) < max_size:
                ws -= 1
                grew = True
            if center0 >= we and we < sym_we and (we - ws) < max_size:
                we += 1
                grew = True
            if not grew:
                # Fill remaining budget from either edge.
                if ws > sym_ws and (we - ws) < max_size:
                    ws -= 1
                    grew = True
                if we < sym_we and (we - ws) < max_size:
                    we += 1
                    grew = True
            if not grew:
                break
        ws = max(sym_ws, ws)
        we = min(sym_we, we)

    out = dict(window)
    out.update(
        ws=ws,
        we=we,
        reason="mega_symbol_term_focus_decl_expanded",
        decl_expand_pulled=pulled,
        decl_expand_lines=we - ws,
    )
    return out


# ── Plan-step follow-up (parts of one step the single window could not reach) ──
#
# Session f8f0e6bf (Landing page "supported models" section). Plan step 2 read:
# "After `MultiAgentShowcase`, render the ... section. Add Models links to desktop
# and mobile navigation using `closeMobileMenu` ...". Those are four places in one
# 2000-line component, ~1000 lines apart. The step runs as ONE focused window and
# ONE <surgical_edit>, so the model added the array it could see (next to
# `closeMobileMenu`), the step was logged ``plan_execute_success``, and the JSX
# that reads the array was never written. QA then called it partial, and the heal
# loop cannot invent a section nobody wrote.
#
# A cheap judge call decides whether the step's edit covered everything the step
# names. Anything left becomes its own single-window pass, centred on that part.

PLAN_FOLLOWUP_MAX_PARTS = 3
# A step the editor declined as one block may name more places than a follow-up judge lists.
PLAN_DECOMPOSE_MAX_PARTS = 6


def plan_step_excerpt(plan_text: str, filename: str, symbol_name: str, max_chars: int = 2400) -> str:
    """The saved plan's own paragraph(s) for one step, or ``""`` when none is found.

    The Build's per-step description is a condensed paraphrase of the plan; it drops the names
    the plan chose (the plan says ``onSessionTitleSaved``, the paraphrase says "an optional
    title-saved callback", and a split step then invented ``onTitleSaved``). The plan text is
    the authority for names, so a split step's judge reads it.
    """
    if not plan_text or not filename or not symbol_name:
        return ""
    blocks = re.split(r"\n(?=\s*(?:\d+[.)]\s|[-*]\s|#{1,6}\s))", plan_text)
    sym = f"`{symbol_name}`"
    sym_json = re.compile(r'"symbol"\s*:\s*"' + re.escape(symbol_name) + '"')
    picked = [b.strip() for b in blocks if filename in b and (sym in b or sym_json.search(b))]
    if not picked:
        return ""
    out = "\n".join(picked)
    return out if len(out) <= max_chars else out[:max_chars].rstrip() + " ..."


def symbol_outline(content: str, start_line: int, end_line: int,
                   max_entries: int = 800, max_chars: int = 24000) -> str:
    """The direct members of one symbol: ``line: text`` for each line at the body's first indent.

    A step split into single-place edits is only as good as the names its parts carry: the
    editor's window is placed by the identifiers a part names. A judge that has not seen the
    file writes "the session-list reader" and the window lands somewhere else (session
    7ece0955, step ``api``: three parts came back "the excerpt omits the reader"). This lists
    the members as written, so each part can cite one exactly. Language-neutral: it reads
    indentation only, so an object literal, a class and a function body all work.
    """
    lines = (content or "").splitlines()
    try:
        ss = max(1, int(start_line))
        se = min(len(lines), int(end_line))
    except (TypeError, ValueError):
        return ""
    body = [(n, lines[n - 1]) for n in range(ss + 1, se + 1)]

    def _indent(text: str) -> int:
        return len(text) - len(text.lstrip(" \t"))

    def _skip(text: str) -> bool:
        t = text.strip()
        return (not t) or t[0] in "})]" or t.startswith(("//", "/*", "*", "#"))

    kept = [(n, t) for n, t in body if not _skip(t)]
    if not kept:
        return ""
    # The members' indent is the smallest one that recurs, so one oddly dedented line (a
    # wrapped argument list, a stray label) does not hide every real member.
    counts: dict = {}
    for _n, t in kept:
        counts[_indent(t)] = counts.get(_indent(t), 0) + 1
    recurring = sorted(i for i, c in counts.items() if c >= 2)
    base = recurring[0] if recurring else min(counts)
    deeper = [i for i in recurring if i > base]

    def _render(indents: set) -> tuple:
        out: list = []
        used = 0
        for n, t in kept:
            if _indent(t) not in indents:
                continue
            entry = f"{n}: {t.strip()[:100]}"
            if len(out) >= max_entries or used + len(entry) > max_chars:
                return out, False
            out.append(entry)
            used += len(entry) + 1
        return out, True

    # Two levels (a group and the members inside it) when they fit; otherwise the groups
    # alone, so every part of the symbol stays covered rather than the tail being cut off.
    out, whole = _render({base, deeper[0]}) if deeper else _render({base})
    if not whole and deeper:
        out, whole = _render({base})
    if not whole:
        out.append("...")
    return "\n".join(out)


def parse_plan_followup_verdict(text: str, max_parts: int = PLAN_FOLLOWUP_MAX_PARTS) -> list:
    """Parts of the step the judge says are still undone. ``[]`` means done.

    Reads the first JSON object in ``text``. Anything unreadable counts as
    "complete": a judge that cannot answer must never trigger extra edits.
    """
    import json as _json

    if not text:
        return []
    start = text.find("{")
    if start == -1:
        return []
    obj = None
    try:
        obj, _end = _json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return []
    if not isinstance(obj, dict) or obj.get("complete") is not False:
        return []
    out: list = []
    for item in obj.get("remaining") or []:
        what = item.get("what") if isinstance(item, dict) else item
        if isinstance(what, str) and what.strip() and what.strip() not in out:
            out.append(what.strip())
        if len(out) >= max_parts:
            break
    return out


def apply_plan_edit_to_content(raw: str, content: str):
    """Apply one plan-step edit (old_code -> new_code) to the running file text.

    Returns ``(new_content, parsed_edit)``; ``new_content`` is ``None`` when the
    edit cannot be applied by exact text match. Follow-up passes only use this
    exact-match form, so a miss means "drop the block", never "guess".
    """
    import json as _json

    try:
        parsed = _json.loads(raw)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(parsed, dict):
        return None, None
    old = parsed.get("old_code")
    new = parsed.get("new_code")
    if not isinstance(old, str) or not old or not isinstance(new, str):
        return None, parsed
    if old not in (content or ""):
        return None, parsed
    return content.replace(old, new, 1), parsed


_REFUSAL_KEYS = frozenset({
    "filename", "symbol", "description", "new_code", "old_code", "reason", "explanation", "notes",
})


def parse_plan_step_refusal(raw) -> str:
    """Why the editor declined to write an edit, or ``""`` when ``raw`` is anything else.

    A refusal is a block that names the file and says why but carries no change at all:
    no ``new_code``, no ``old_code``, no line range, no operations. Session 7ece0955: the
    step "append a callback to both smart-stream forms ... add cancellation to the session
    readers" came back as ``{"description": "No edit applied. This change requires separate
    edits ...", "new_code": ""}``. Any key that could carry a change (line numbers,
    ``operations``, file-level anchors ...) makes the block an edit, so a deletion or a
    structured edit is never mistaken for a refusal. Only strict JSON is read: a block
    that does not parse is left to the normal malformed-edit path.
    """
    import json as _json

    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        obj = _json.loads(raw.strip())
    except ValueError:
        return ""
    if not isinstance(obj, dict) or not set(obj) <= _REFUSAL_KEYS:
        return ""
    if obj.get("new_code") or obj.get("old_code"):
        return ""
    for key in ("description", "reason", "explanation", "notes"):
        text = obj.get(key)
        if isinstance(text, str) and text.strip():
            return text.strip()
    return ""


# ── Imports a windowed step cannot see (session d5a49d0b) ────────────────────
# A step in a large file is shown a window around its symbol, not the imports,
# so it could neither check nor add one and the Build type check held it.

_SCRIPT_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_IMPORT_START_RE = re.compile(r"""^import(?=[\s{*'"])""")
_IMPORT_END_RE = re.compile(
    r"""(?:\bfrom|^import)\s*(['"])[^'"\n]+\1\s*;?\s*(?://.*)?$""")


def _leading_imports(lines: list) -> list:
    """``(start, end)`` line spans of the static imports that open a script file."""
    spans, i, in_comment = [], 0, False
    while i < len(lines):
        text = lines[i].strip()
        if in_comment:
            in_comment = "*/" not in text
            i += 1
        elif text.startswith("/*"):
            in_comment = "*/" not in text
            i += 1
        elif not text or text.startswith("//") or re.match(r"""^['"]use \w+['"];?$""", text):
            i += 1
        elif _IMPORT_START_RE.match(lines[i]):
            end = next((j + 1 for j in range(i, min(i + 60, len(lines)))
                        if _IMPORT_END_RE.search(lines[j].rstrip())), None)
            if end is None:
                break
            spans.append((i, end))
            i = end
        else:
            break
    return spans


def _bound_names(statement: str) -> set:
    clause = re.match(r"^import\s+(?:type\s+)?(.*?)\s*\bfrom\b", statement, re.DOTALL)
    if not clause:
        return set()
    body = re.sub(r"//[^\n]*|/\*.*?\*/", "", clause.group(1), flags=re.DOTALL)
    names = set()
    for piece in re.split(r"[{},]", body):
        words = piece.split()
        if words:
            names.add(words[-1])
    return names


def step_import_context(filename: str, content: str, first_shown_line: int) -> str:
    """Prompt section showing the imports above the window, or ``""``."""
    lines = content.split("\n")
    spans = _leading_imports(lines) if filename.lower().endswith(_SCRIPT_EXTENSIONS) else []
    if not spans or first_shown_line <= spans[0][0]:
        return ""
    shown = "\n".join(line for start, end in spans for line in lines[start:end])
    return (
        "FILE IMPORTS (read-only, from the top of the file; not part of your edit):\n"
        f"```\n{fit(shown, label='the imports', budget=60_000)}\n```\n"
        "If your change uses a name these imports do not provide, add an \"add_imports\" "
        "string field to the JSON with the complete import statement(s), one per line. "
        "They are inserted after the last import for you. Never put an import in new_code.\n\n"
    )


def import_companion_op(filename: str, content: str, add_imports, queued: set) -> dict | None:
    """A find/replace that inserts ``add_imports`` after the file's last import.

    Anything that is not purely import statements is refused whole. A statement
    whose names are already imported (or queued by an earlier edit) is skipped.
    """
    if not isinstance(add_imports, str) or not filename.lower().endswith(_SCRIPT_EXTENSIONS):
        return None
    wanted = add_imports.strip().split("\n")
    spans = _leading_imports(wanted)
    covered = {i for start, end in spans for i in range(start, end)}
    if not spans or any(line.strip() and i not in covered for i, line in enumerate(wanted)):
        return None
    lines = content.split("\n")
    existing = _leading_imports(lines)
    if not existing:
        return None
    have = set()
    for start, end in existing:
        have |= _bound_names("\n".join(lines[start:end]))
    new = []
    for start, end in spans:
        statement = "\n".join(wanted[start:end])
        names = _bound_names(statement)
        keys = {(filename, name) for name in names} or {(filename, statement)}
        if (names and names <= have) or keys <= queued or statement in content:
            continue
        queued |= keys
        new.append(statement)
    if not new:
        return None
    start, end = existing[-1]
    while start > 0 and content.count("\n".join(lines[start:end])) > 1:
        start -= 1
    anchor = "\n".join(lines[start:end])
    if content.count(anchor) != 1:
        return None
    return {"find": anchor, "replace": anchor + "\n" + "\n".join(new)}
