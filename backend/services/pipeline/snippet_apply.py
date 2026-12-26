"""services.pipeline.snippet_apply: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

from services.model_context import fit
import difflib
import json
import re
from typing import Optional
from .common import (
    _dlog,
)

def _compute_target_element(original: str, new_code: str):
    """
    Compute the minimal changed lines between original and new_code.
    Returns (target_element, replacement) — the exact lines being replaced.
    These are stored on SurgicalChange and used by apply_change() as the
    primary match target, avoiding full-window overlap errors.
    """
    if not new_code:
        # DELETE: target is the full original
        return original, ""

    orig_lines = original.splitlines(keepends=True)
    new_lines = new_code.splitlines(keepends=True)

    # Find first differing line from top
    top = 0
    while top < len(orig_lines) and top < len(new_lines):
        if orig_lines[top] != new_lines[top]:
            break
        top += 1

    # If no diff found at all, return None (no-op)
    if top >= len(orig_lines) and top >= len(new_lines):
        return None, None

    # Find first differing line from bottom
    bot_orig = len(orig_lines) - 1
    bot_new = len(new_lines) - 1
    while bot_orig > top and bot_new > top:
        if orig_lines[bot_orig] != new_lines[bot_new]:
            break
        bot_orig -= 1
        bot_new -= 1

    # Add ±2 lines of context around the core diff for reliable matching
    ctx = 2
    slice_start = max(0, top - ctx)
    slice_end_orig = min(len(orig_lines), bot_orig + 1 + ctx)
    slice_end_new = min(len(new_lines), bot_new + 1 + ctx)

    target_element = "".join(orig_lines[slice_start:slice_end_orig]).rstrip()
    replacement = "".join(new_lines[slice_start:slice_end_new]).rstrip()

    # Safety: if target_element is too short (< 2 lines) or too generic,
    # return the full original to avoid false matches
    if len(target_element.splitlines()) < 2:
        return original.rstrip(), new_code.rstrip()

    return target_element, replacement


def _make_diff(original: str, new_code: str, symbol_path: str) -> str:
    """Generate unified diff string between original and new code.

    BUG FIX (missing-diff-card): difflib.unified_diff() is called with
    lineterm="" so the ---/+++/@@ header lines come back with NO trailing
    newline. The old code fed it keepends=True content lines (which DO keep
    their own trailing "\n", except for a line that is genuinely the last
    line of the string) and then joined everything with "".join(diff).

    That combination glues the three header lines directly onto the first
    body line with zero separators between them. It's invisible for
    ordinary multi-line diffs, because the first body line is a "-"/"+"
    line that still gets its own real content on the same physical line —
    but for a SINGLE-LINE symbol (very common: one-line arrow functions,
    one-line const/type declarations, etc.), the original/new text has no
    embedded newline at all, so the ENTIRE diff — headers plus the sole
    "-old" and "+new" lines — collapses onto one single line of text with
    no "\n" anywhere in it:

        "--- x (original)+++ x (modified)@@ -1 +1 @@-old line+new line"

    Every consumer of this string (frontend InlineDiffCard's ghost-diff
    filter, diffLineCounts, parseDiffRows, and the server-side
    `_has_real_diff` ghost-diff filter) does `diff.split("\n")` and then
    checks each resulting line for a "+"/"-" prefix that isn't "+++"/"---".
    Collapsed onto one line, that combined string starts with "---", so it
    is misclassified as a header-only/no-op diff and the whole change gets
    silently dropped as a "ghost diff" — the pipeline reports success
    (smart_result_emitted fires) but no diff card ever renders, and in the
    legacy pipeline path the change is deleted from changes_by_file before
    it is even emitted. Proven against real session logs
    (surgical_debug_35a98c4c.jsonl, surgical_debug_e3f0e267.jsonl):
    every dropped edit was a `symbol_lines: 1` single-line symbol.

    Fix: use splitlines() (no keepends) for the input, so every yielded
    diff line — headers and content alike — comes back with no embedded
    terminator, then join them ourselves with a single "\n". This
    guarantees exactly one newline between every line regardless of
    whether the source strings end in a newline, for both single-line and
    multi-line diffs.
    """
    orig_lines = original.splitlines()
    new_lines = new_code.splitlines()
    diff = difflib.unified_diff(
        orig_lines, new_lines,
        fromfile=f"{symbol_path} (original)",
        tofile=f"{symbol_path} (modified)",
        lineterm=""
    )
    return "\n".join(diff)


# ---------------------------------------------------------------------------
# Helper: _apply_snippet_to_symbol  (SNIPPET / targeted edit support)
# ---------------------------------------------------------------------------

def _apply_snippet_to_symbol(
    symbol_code: str, old_code: str, new_code: str, lang_hint: str = "",
):
    """
    Reconstruct a full symbol body from a *targeted* edit.

    Instead of forcing Claude to re-emit an entire (possibly 900+ line) symbol,
    a surgical_edit may supply a small ``old_code`` snippet and its ``new_code``
    replacement. We splice that change into the *complete* original symbol code
    so every downstream stage (diff, QA, structural QA, retry loop, apply) keeps
    operating on the full before/after symbol exactly as it does today.

    Matching strategy (most precise first):
      1. Exact, unique verbatim match of old_code inside symbol_code.
      2. Whitespace-tolerant match (trailing whitespace per line ignored),
         still requiring a single unambiguous location.
      3. Line-number-prefix strip — if Claude copied numbered search output
         (e.g. "  736: <div>"), strip the "NNN: " prefix and retry (1) & (2).

    After a successful match, ``_finalize_snippet_apply`` enforces the
    structural invariant (session aa1584f4): delimiter parity, no superseded
    closer left in the unmatched tail, post-splice structure not worse than
    the original. Violations either promote to a full-symbol ``new_code``
    (when ``_fragment_reason`` allows) or reject with an explicit reason.

    Returns (full_new_code, ok, reason).
      ok=True  -> full_new_code is the complete new symbol body.
      ok=False -> reason explains why (not found / ambiguous / structural) for a correction round.
    """
    if not old_code:
        return None, False, "no old_code provided"
    if not symbol_code:
        return None, False, "empty symbol"

    matched_old = old_code

    def _done(raw_result: str, matched: str, why: str):
        # Late-bound so AST-isolated extracts (test_lf2_fix) that only pull
        # ``_apply_snippet_to_symbol`` still work; production module always
        # has ``_finalize_snippet_apply`` defined below.
        finalize = globals().get("_finalize_snippet_apply")
        if finalize is None:
            return raw_result, True, why
        return finalize(symbol_code, matched, new_code, raw_result, why, lang_hint)

    # 1. Exact verbatim
    cnt = symbol_code.count(old_code)
    if cnt == 1:
        raw = symbol_code.replace(old_code, new_code, 1)
        return _done(raw, matched_old, "exact")
    if cnt > 1:
        return None, False, (
            f"old_code appears {cnt} times in the symbol — it is ambiguous. "
            f"Include a few more surrounding lines so it matches exactly one place."
        )

    # 3. Strip line-number prefixes Claude may have copied from search output.
    def _strip_lineno(block: str) -> str:
        out = []
        any_stripped = False
        for ln in block.splitlines():
            m = re.match(r'^\s*\d+:\s?(.*)$', ln)
            if m:
                out.append(m.group(1))
                any_stripped = True
            else:
                out.append(ln)
        return "\n".join(out) if any_stripped else block

    stripped_old = _strip_lineno(old_code)
    if stripped_old != old_code:
        c2 = symbol_code.count(stripped_old)
        if c2 == 1:
            matched_old = stripped_old
            raw = symbol_code.replace(stripped_old, new_code, 1)
            return _done(raw, matched_old, "exact-after-strip")
        if c2 > 1:
            return None, False, "old_code (after stripping line numbers) is ambiguous"
        old_code = stripped_old  # fall through to whitespace-tolerant below
        matched_old = stripped_old

    # 2. Whitespace-tolerant match (tabs→spaces + trailing whitespace per line).
    def _norm(s: str) -> str:
        return "\n".join(line.expandtabs(4).rstrip() for line in s.splitlines())

    norm_sym = _norm(symbol_code)
    norm_old = _norm(old_code)
    if norm_old and norm_sym.count(norm_old) == 1:
        # Locate the matching region in the ORIGINAL (un-normalised) symbol so we
        # preserve exact indentation and trailing whitespace outside the edit.
        sym_lines = symbol_code.splitlines(keepends=True)
        old_line_count = len(norm_old.split("\n"))
        target_norm = norm_old.split("\n")
        for i in range(0, len(sym_lines) - old_line_count + 1):
            window = [sym_lines[i + k].expandtabs(4).rstrip("\n").rstrip("\r").rstrip()
                      for k in range(old_line_count)]
            if window == target_norm:
                before = "".join(sym_lines[:i])
                after = "".join(sym_lines[i + old_line_count:])
                # Verbatim matched span in the original symbol (for invariant).
                matched_old = "".join(sym_lines[i:i + old_line_count])
                rebuilt = before + new_code
                if after and not rebuilt.endswith("\n") and not after.startswith("\n"):
                    rebuilt += "\n"
                rebuilt += after
                return _done(rebuilt, matched_old, "whitespace-tolerant")

    return None, False, (
        "old_code was not found verbatim in the target symbol. Copy the exact lines "
        "(no line-number prefix) from the file/search results you were shown."
    )


def _locate_snippet_in_text(text: str, old_code: str):
    """
    Locate ``old_code`` inside ``text`` and return the EXACT verbatim substring
    of ``text`` that it matched — suitable for a mechanical find/replace op.

    Session 0183c92e fix: QA corrections are symbol-scoped, so a correction
    that fixes the file's import line (the single most common QA fix) could
    never splice — the import line lives outside the target symbol. This
    helper lets the correction loop fall back to a whole-file match and store
    the fix as a file-level operation.

    Same matching ladder as _apply_snippet_to_symbol, and equally strict:
      1. Exact, unique verbatim match.
      2. Line-number-prefix strip ("NNN: ") then retry.
      3. Whitespace-tolerant (tabs→spaces, trailing ws ignored), unique match —
         returns the ORIGINAL bytes of the matched region.

    Returns (verbatim_old, ok, reason).
    """
    if not old_code:
        return None, False, "no old_code provided"
    if not text:
        return None, False, "empty file content"

    def _try_exact(needle: str):
        cnt = text.count(needle)
        if cnt == 1:
            return needle, True, "exact"
        if cnt > 1:
            return None, False, f"snippet appears {cnt} times in the file — ambiguous"
        return None, None, "not found"

    res, ok, reason = _try_exact(old_code)
    if ok is not None:
        return res, ok, reason

    # Strip line-number prefixes Claude may have copied from search output.
    _stripped_lines = []
    _any_stripped = False
    for _ln in old_code.splitlines():
        _m = re.match(r'^\s*\d+:\s?(.*)$', _ln)
        if _m:
            _stripped_lines.append(_m.group(1))
            _any_stripped = True
        else:
            _stripped_lines.append(_ln)
    if _any_stripped:
        stripped_old = "\n".join(_stripped_lines)
        res, ok, reason = _try_exact(stripped_old)
        if ok is not None:
            return res, ok, reason
        old_code = stripped_old

    # Whitespace-tolerant line match — return the original bytes of the region.
    def _norm_line(s: str) -> str:
        return s.expandtabs(4).rstrip()

    target = [_norm_line(l) for l in old_code.splitlines()]
    if not target:
        return None, False, "old_code is blank"
    text_lines = text.splitlines(keepends=True)
    n_t = len(target)
    matches = []
    for i in range(0, len(text_lines) - n_t + 1):
        window = [_norm_line(text_lines[i + k].rstrip("\n").rstrip("\r")) for k in range(n_t)]
        if window == target:
            matches.append(i)
    if len(matches) == 1:
        i = matches[0]
        region = "".join(text_lines[i:i + n_t])
        # Trim the trailing newline so find/replace does not eat the separator.
        if region.endswith("\n"):
            region = region[:-1]
            if region.endswith("\r"):
                region = region[:-1]
        return region, True, "whitespace-tolerant"
    if len(matches) > 1:
        return None, False, f"snippet matches {len(matches)} locations in the file — ambiguous"
    return None, False, "snippet not found anywhere in the file"


# ---------------------------------------------------------------------------
# Helper: _filter_correction_edits  (correction-round duplicate guard)
# ---------------------------------------------------------------------------
# Purpose: after a correction round, drop TRUE duplicate edits — ones whose
# (filename, symbol) was ALREADY successfully resolved earlier in this
# session — while keeping every legitimate retarget. The correction prompt
# explicitly tells the model to re-anchor an unresolved edit to a DIFFERENT,
# real symbol name; checking the new edit against the ORIGINAL unresolved
# name (instead of against symbols already resolved) silently discarded every
# correctly-retargeted edit. That was the "couldn't safely apply" bug traced
# in session 9687de0e (PublicHome.jsx / MenuIcon import, confirmed via
# surgical_debug_9687de0e.jsonl events 27-30). Fix: compare against
# resolved_raw_keys (symbols already applied), not still-unresolved symbols.
def _filter_correction_edits(raw_edits: list, resolved_raw_keys: set,
                              session_id: str = "", user_id=None,
                              skip_event: str = "correction_edit_skipped_already_resolved"):
    """Return (kept_raw_edits, skipped_count). Logs a _dlog per dropped edit."""
    kept = []
    skipped = 0
    for raw in (raw_edits or []):
        try:
            parsed = json.loads(raw)
            key = (parsed.get("filename", ""), parsed.get("symbol", ""))
            if key not in resolved_raw_keys:
                kept.append(raw)
            else:
                skipped += 1
                _dlog(skip_event,
                      session_id=session_id,
                      filename=parsed.get("filename", ""),
                      symbol=parsed.get("symbol", ""),
                      user_id=user_id)
        except Exception:
            # Unparseable edit — keep it; downstream parsing will handle/report it.
            kept.append(raw)
    return kept, skipped


# ---------------------------------------------------------------------------
# Helper: _mw_window_content_loss  (GPT multi-window correction size guard)
# ---------------------------------------------------------------------------
# Purpose: GPT's multi-window QA-correction path used to splice ANY returned
# window into the running code unconditionally, with no check on whether the
# returned window was drastically shorter than the window it was meant to
# replace. Proven in trace surgical_debug_8773a043.jsonl (PublicHome, window
# idx 3): GPT was asked for a corrected 41-line window and returned only 4
# lines; the splice accepted it anyway (correction_multi_window_splice_done:
# line_delta=-37), gutting JSX that QA then flagged as unrecoverable and that
# a second correction round could never fully restore. This helper is the
# pure decision function for whether a returned window's line count
# represents unacceptable content loss and should be rejected (not spliced)
# rather than silently accepted. Only used by the GPT multi-window path —
# does not touch Claude's path or the single-pass path.
def _mw_window_content_loss(expected_lines: int, corrected_lines: int,
                             min_window_size: int = 8,
                             max_loss_ratio: float = 0.40) -> bool:
    """
    Return True if a corrected window lost more than ``max_loss_ratio`` of its
    expected line count and should be REJECTED (not spliced in).

    Small windows (< ``min_window_size`` expected lines) are exempt — trivial
    one/two-line edits legitimately shrink or grow without indicating
    content loss, and the ratio math is noisy at that scale.
    """
    if expected_lines < min_window_size:
        return False
    if expected_lines <= 0:
        return False
    loss_ratio = (expected_lines - corrected_lines) / expected_lines
    return loss_ratio > max_loss_ratio


# ---------------------------------------------------------------------------
# Helper: _mw_window_content_duplication  (multi-window duplicate-block guard)
# ---------------------------------------------------------------------------
# Purpose: _mw_window_content_loss (above) only rejects windows that came
# back TOO SHORT. It has no symmetric check for a window that comes back
# too LONG because the model duplicated a chunk of its own output — proven
# live in session 29fba21b (Dashboard.jsx, window_idx=3): window 2222-2281
# expected 60 lines, the model returned 83 (+23, +38%), and the splice
# accepted it unconditionally because no guard existed for "too long."  The
# very next QA retry round flagged that exact region: "severely corrupted
# ... duplicated and scrambled content blocks" (qa_retry_blocked_indices,
# retry_round=1, idx=0). This helper detects that failure mode directly —
# a repeated contiguous block of lines inside the SAME corrected window —
# rather than guessing from a line-count ratio alone, so it catches the
# actual duplication QA reports without needing to tune a threshold against
# legitimate large (non-duplicated) expansions such as the real (44, 48)
# and (114, 115) grows already covered by the loss-guard's own test suite.
def _mw_window_content_duplication(corrected_lines: list, min_repeat_len: int = 4,
                                    min_repeat_char_len: int = 8,
                                    reference_lines: list = None,
                                    exemptions_out: list = None):
    """
    Return a short description string if ``corrected_lines`` contains a
    contiguous run of >= ``min_repeat_len`` non-blank lines that appears
    more than once, else ``None``.

    Blank lines are ignored when building each candidate block (so an
    inserted blank line between two identical-looking sections can't hide
    a duplicate), but at least one line in the repeated block must have
    >= ``min_repeat_char_len`` stripped characters — this filters out
    trivial repeats like chains of closing brackets (`)`, `}`, `};`) that
    legitimately recur in normal code and are not the corruption signature
    reported by QA.

    ── Boilerplate exemption (``reference_lines``) ────────────────────────
    Proven live: session 497169c1, DataStarvationModal.jsx, window_idx=2
    (the ``defaultQuantity`` gridRow, 42 expected lines). QA correctly asked
    the corrector to add a second sibling number field (min + max). The ONLY
    correct edit necessarily emits the MUI ``<TextField>`` opener twice:

        <TextField
        size="small"
        type="number"
        label={

    That exact 4-line block already occurs 4x verbatim in the UNTOUCHED
    source (every sibling field opens identically), so it is legitimate
    codebase boilerplate — NOT the model duplicating its own output. Without
    this exemption the guard vetoed the objectively-correct edit 4/4 times
    across 2 user sessions (retry_round 0 AND 1, both sessions), an
    unwinnable trap no retry could ever escape.

    When ``reference_lines`` (the original pre-edit source) is supplied, any
    candidate block that ALREADY appears >= 2 times there is treated as a
    naturally recurring structural pattern for this file and is skipped
    rather than flagged. A genuine corruption block (the model repeating a
    DISTINCTIVE chunk of its own output — e.g. session 29fba21b) appears at
    most once in the original, so it is NOT exempted and is still rejected.
    Real duplication of a whole field is likewise still caught, because the
    field's distinctive lines (label text, value/handler identifiers) do not
    recur in the original and form non-exempt repeated blocks of their own.

    Detected exemptions are appended to ``exemptions_out`` (when provided) so
    the call site can ``_dlog`` them for troubleshooting.
    """
    norm = [l.strip() for l in corrected_lines]
    nonblank_idx = [i for i, l in enumerate(norm) if l]
    if len(nonblank_idx) < min_repeat_len * 2:
        return None  # window too small for a meaningful duplicate block

    # Build the set of blocks that legitimately recur in the ORIGINAL source.
    _boiler = set()
    if reference_lines:
        _rnb = [l.strip() for l in reference_lines if l.strip()]
        _rcount = {}
        for i in range(len(_rnb) - min_repeat_len + 1):
            _blk = tuple(_rnb[i:i + min_repeat_len])
            _rcount[_blk] = _rcount.get(_blk, 0) + 1
        _boiler = {b for b, n in _rcount.items() if n >= 2}

    seen = {}
    for start in range(len(nonblank_idx) - min_repeat_len + 1):
        idxs = nonblank_idx[start:start + min_repeat_len]
        block = tuple(norm[i] for i in idxs)
        if block in seen:
            if any(len(b) >= min_repeat_char_len for b in block):
                if block in _boiler:
                    # Legitimate recurring codebase boilerplate — not
                    # model-introduced corruption. Record and keep scanning
                    # for a genuinely novel duplicate elsewhere in the window.
                    if exemptions_out is not None:
                        exemptions_out.append({
                            "first_line": seen[block] + 1,
                            "repeat_line": idxs[0] + 1,
                            "block": list(block),
                        })
                    continue
                prev_start = seen[block]
                return (
                    f"corrected window contains a repeated {min_repeat_len}-line "
                    f"block (first at window line {prev_start + 1}, repeated at "
                    f"window line {idxs[0] + 1})"
                )
        else:
            seen[block] = idxs[0]
    return None


# ---------------------------------------------------------------------------
# Helper: _mw_window_content_gain  (multi-window content-gain size guard)
# ---------------------------------------------------------------------------
# Purpose: coarse backstop alongside _mw_window_content_duplication above.
# Duplication detection catches the *specific* corruption signature QA
# reported; this ratio check catches any other degenerate over-length
# window (e.g. hallucinated extra content that isn't a literal repeated
# block) without being tripped by legitimate larger rewrites. Threshold is
# deliberately generous (75%) — real legitimate grows observed in
# production traces top out around +9% (44->48) and +2% (41->42); the
# real bug case was +38% (60->83). 75% gives wide margin above both.
def _mw_window_content_gain(expected_lines: int, corrected_lines: int,
                             min_window_size: int = 8,
                             max_gain_ratio: float = 0.75) -> bool:
    """
    Return True if a corrected window grew by more than ``max_gain_ratio``
    of its expected line count and should be REJECTED (not spliced in).

    Small windows (< ``min_window_size`` expected lines) are exempt for the
    same reason as ``_mw_window_content_loss`` — trivial edits legitimately
    grow without indicating a problem, and the ratio math is noisy at that
    scale.
    """
    if expected_lines < min_window_size:
        return False
    if expected_lines <= 0:
        return False
    gain_ratio = (corrected_lines - expected_lines) / expected_lines
    return gain_ratio > max_gain_ratio


# ---------------------------------------------------------------------------
# Helper: _locate_snippet_fuzzy  (Claude last-ditch content-anchor rescue)
# ---------------------------------------------------------------------------
# Purpose: a final, OPT-IN-ONLY safety net for the rare case where Claude's
# old_code snippet has minor unintended drift (re-wrapped line, a dropped/added
# trailing comment, a re-indent) and therefore fails BOTH exact match and the
# whitespace-tolerant match in _locate_snippet_in_text. This is an ADD-ON tier
# that runs only after those two have already failed — it never replaces them
# and never runs for models other than Claude (call sites gate on
# `_natural_use_claude`). It is intentionally conservative: it only ever
# returns ok=True when the best-scoring window is both a strong match AND
# unambiguously better than every other candidate window, so a low-confidence
# or ambiguous case falls straight through to the existing correction loop
# unchanged — exactly like today, with zero new failure modes.
MAX_FUZZY_SCAN_LINES = 3000  # safety valve — skip fuzzy scan on huge texts


def _locate_snippet_fuzzy(text: str, old_code: str,
                           min_ratio: float = 0.85, min_margin: float = 0.08):
    """
    Find the contiguous line range in ``text`` most similar to ``old_code``
    using difflib, for use ONLY after exact/whitespace-tolerant matching has
    already failed.

    Safety gates (both required to accept a match):
      1. best_ratio >= min_ratio (default 0.85 — a high bar, not a loose
         fuzzy match).
      2. best_ratio beats the second-best candidate window by >= min_margin
         (default 0.08) — refuses to guess between look-alike regions.

    Returns:
        (matched_text, start_idx, end_idx, ok, reason, diagnostics)
        start_idx/end_idx are 0-based inclusive line indices into
        text.splitlines(); diagnostics carries best_ratio/second_best_ratio/
        windows_scanned for logging. On ok=False, matched_text/start_idx/
        end_idx are None/-1/-1.
    """
    diagnostics = {"best_ratio": 0.0, "second_best_ratio": 0.0, "windows_scanned": 0}
    if not old_code or not text:
        return None, -1, -1, False, "no old_code or empty text", diagnostics

    target_lines = old_code.splitlines()
    n_t = len(target_lines)
    if n_t == 0:
        return None, -1, -1, False, "old_code is blank", diagnostics

    text_lines = text.splitlines()
    n_text = len(text_lines)
    if n_text < n_t:
        return None, -1, -1, False, "old_code has more lines than target text", diagnostics
    if n_text > MAX_FUZZY_SCAN_LINES:
        return None, -1, -1, False, (
            f"text_too_large_for_fuzzy_scan: {n_text} lines exceeds cap "
            f"of {MAX_FUZZY_SCAN_LINES}"
        ), diagnostics

    target_joined = "\n".join(_l.strip() for _l in target_lines)
    best_ratio = -1.0
    best_idx = -1
    second_best_ratio = -1.0
    windows_scanned = 0

    for i in range(0, n_text - n_t + 1):
        window_joined = "\n".join(_l.strip() for _l in text_lines[i:i + n_t])
        ratio = difflib.SequenceMatcher(None, target_joined, window_joined).ratio()
        windows_scanned += 1
        if ratio > best_ratio:
            second_best_ratio = best_ratio
            best_ratio = ratio
            best_idx = i
        elif ratio > second_best_ratio:
            second_best_ratio = ratio

    diagnostics["best_ratio"] = round(best_ratio, 4)
    diagnostics["second_best_ratio"] = round(second_best_ratio, 4) if second_best_ratio >= 0 else 0.0
    diagnostics["windows_scanned"] = windows_scanned

    if best_idx < 0:
        return None, -1, -1, False, "no candidate windows", diagnostics
    if best_ratio < min_ratio:
        return None, -1, -1, False, (
            f"best_ratio {best_ratio:.3f} below threshold {min_ratio}"
        ), diagnostics

    margin = best_ratio - max(second_best_ratio, 0.0)
    if margin < min_margin:
        return None, -1, -1, False, (
            f"ambiguous: best {best_ratio:.3f} vs second-best "
            f"{second_best_ratio:.3f} (margin {margin:.3f} < {min_margin})"
        ), diagnostics

    end_idx = best_idx + n_t - 1
    matched_text = "\n".join(text_lines[best_idx:end_idx + 1])
    return matched_text, best_idx, end_idx, True, f"fuzzy_match:ratio={best_ratio:.3f}", diagnostics


def _apply_fuzzy_splice(text: str, start_idx: int, end_idx: int, new_code: str) -> str:
    """
    Replace 0-based inclusive line range [start_idx, end_idx] in ``text``
    with ``new_code``. Companion splice function for _locate_snippet_fuzzy —
    operates on the SAME line indices that function returns, so there is no
    re-derivation of position (no second chance to get an off-by-one wrong).
    """
    lines = text.splitlines(keepends=True)
    before = "".join(lines[:start_idx])
    after = "".join(lines[end_idx + 1:])
    replacement = new_code
    if replacement and not replacement.endswith("\n"):
        replacement += "\n"
    return before + replacement + after


# ---------------------------------------------------------------------------
# Helper: line-splice content-loss guard (session 3d9da3fd_round3)
# ---------------------------------------------------------------------------
# Proven: model emitted edit_start_line=1693 / edit_end_line=1822 (130-line
# span) with an ~8-line new_code (useState block). plan_chain_update preferred
# line_splice over a correct old_code match and deleted ~122 lines of the
# symbol (file 123665→119144 chars). Reuse _mw_window_content_loss thresholds
# so line-splice and multi-window correction share one definition of "too much
# content lost".
#
# Exception (session 3d9da3fd_round9): Opus correctly targeted a stale duplicate
# function at L2029–2046 for deletion (empty / comment-only new_code). The
# round3 guard rejected it as content loss three times. Allow bounded
# intentional deletes whose new_code is empty or delete-residue only — still
# refuse round3's "130 lines → 8 lines of real code" gutting shape.

# Max span (lines) an intentional empty/residue delete may remove. Round9 was
# 18–20; keep headroom without allowing a 130-line gut.
INTENTIONAL_DELETE_MAX_SPAN = 80


def _new_code_is_delete_residue(new_code: str) -> bool:
    """True when ``new_code`` is empty or only blank/comment/brace glue.

    Round9 attempt 1: ``new_code=""``.
    Round9 attempt 2: only a ``// ─── JD title extractor`` header.
    Round9 attempt 3: ``}`` + blank + section comment.
    Round3 gutting: real ``const [..] = useState`` lines → False.
    """
    if not (new_code or "").strip():
        return True
    for line in (new_code or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if (
            s.startswith("//")
            or s.startswith("#")
            or s.startswith("/*")
            or s.startswith("*")
            or s.startswith("<!--")
        ):
            continue
        # Lone structural glue sometimes left when deleting a mid-file block.
        if s in {"{", "}", "};", ")", "];", "},"}:
            continue
        return False
    return True


def _is_intentional_line_deletion(
    span_lines: int,
    new_code: str,
    max_span: int = INTENTIONAL_DELETE_MAX_SPAN,
) -> bool:
    """True when a line-splice is a bounded intentional delete, not a gut.

    Requires:
      * span in 1..max_span (round9 ~20; refuses empty 130-line wipes)
      * new_code empty or delete-residue only (no real replacement code)
    """
    try:
        span = int(span_lines)
    except (TypeError, ValueError):
        return False
    if span < 1 or span > int(max_span):
        return False
    return _new_code_is_delete_residue(new_code)


# A shorter replacement is still safe when it visibly is the same block: it
# opens and closes on the same lines and leaves bracket nesting as it was.
# Session d5a49d0b: GPT rewrote a 49-line JSX expression in 20-24 lines and the
# 40% rule refused it on every attempt.
ANCHORED_REWRITE_MAX_SPAN = 80
ANCHORED_REWRITE_MIN_KEEP = 0.40
_OMITTED_CODE_RE = re.compile(
    r"^\s*(?:\.\.\.|…)\s*$"
    r"|(?://|/\*|#|<!--).*(?:\.\.\.|…|\brest of\b|\bunchanged\b|\bexisting\b"
    r"|\bsame as before\b|\bremains?\b|\bomitted\b|\bprevious code\b)",
    re.IGNORECASE | re.MULTILINE,
)


def _is_anchored_rewrite(old_block: str, new_code: str) -> bool:
    """True when ``new_code`` is a tighter rewrite of exactly ``old_block``."""
    old = [ln.strip() for ln in (old_block or "").splitlines()]
    new = [ln.strip() for ln in (new_code or "").splitlines()]
    old_text = [ln for ln in old if ln]
    new_text = [ln for ln in new if ln]
    if not old_text or not new_text:
        return False
    if len(old) > ANCHORED_REWRITE_MAX_SPAN or len(new) < len(old) * ANCHORED_REWRITE_MIN_KEEP:
        return False
    if old_text[0] != new_text[0] or not any(c.isalnum() for c in old_text[0]):
        return False
    if old_text[-1] != new_text[-1]:
        return False
    if _OMITTED_CODE_RE.search(new_code):
        return False
    return all(
        old_block.count(a) - old_block.count(b) == new_code.count(a) - new_code.count(b)
        for a, b in (("(", ")"), ("[", "]"), ("{", "}"))
    )


def _line_splice_would_lose_content(span_lines: int, new_code: str,
                                    old_block: Optional[str] = None) -> bool:
    """True when replacing ``span_lines`` with ``new_code`` would gut content.

    Delegates to ``_mw_window_content_loss`` (max_loss_ratio=0.40,
    min_window_size=8) so thresholds stay in one place — except for bounded
    intentional deletions (round9), which are allowed.
    """
    if _is_intentional_line_deletion(span_lines, new_code):
        return False
    new_lines = len((new_code or "").splitlines()) if new_code else 0
    if not _mw_window_content_loss(span_lines, new_lines):
        return False
    return not (old_block and _is_anchored_rewrite(old_block, new_code))


def _plan_chain_splice_method(
    span_lines: int,
    new_code: str,
    old_code: Optional[str],
    file_content: str,
    old_block: Optional[str] = None,
) -> str:
    """Decide how plan_chain_update should apply a line-targeted edit.

    Returns one of:
      * ``"line_splice"`` — span size is compatible with new_code, or new_code
        is an anchored rewrite of ``old_block`` and no old_code matches
      * ``"old_code_fallback"`` — span would lose content, but old_code matches
      * ``"refuse"`` — span would lose content and no usable old_code

    Pure decision helper so the round3 shape is unit-testable without the
    full plan-execute loop.
    """
    if not _line_splice_would_lose_content(span_lines, new_code):
        return "line_splice"
    if old_code and file_content and old_code in file_content:
        return "old_code_fallback"
    if old_block and not _line_splice_would_lose_content(span_lines, new_code, old_block):
        return "line_splice"
    return "refuse"


def should_defer_no_fixes_for_collapse(
    collapse_hint: dict,
    bonus_used: bool,
    retry_round: int,
    max_retries: int,
) -> bool:
    """True when zero-fixes on the final normal round must CONTINUE (not break)
    so the bonus brace-collapse round can run.

    Proven unreachable without this (3d9da3fd_round3): hint recorded on round 1,
    then qa_retry_no_fixes_breaking exited before bonus round 2.
    """
    if retry_round < max_retries - 1:
        return False
    if bonus_used:
        return False
    return bool(any(collapse_hint.values()) if collapse_hint else False)


# ---------------------------------------------------------------------------
# Helper: _apply_snippet_by_lines  (Option B — line-number targeted edit)
# ---------------------------------------------------------------------------

def _apply_snippet_by_lines(
    symbol_code: str,
    symbol_start_line: int,
    edit_start_line: int,
    edit_end_line: int,
    new_code: str,
):
    """
    Replace lines edit_start_line..edit_end_line (1-indexed ABSOLUTE file line
    numbers) with new_code, spliced into the symbol that starts at
    symbol_start_line.

    This is Option B for targeted edits — zero string matching.  Claude reads
    the line numbers shown in search results / symbol listings and emits
    ``edit_start_line`` / ``edit_end_line`` instead of an ``old_code`` snippet.
    The pipeline extracts the exact bytes by index, so tabs-vs-spaces and any
    other whitespace representation differences are completely irrelevant.

    Returns (full_new_code, ok, reason).
      ok=True  -> full_new_code is the complete new symbol body.
      ok=False -> reason explains the bounds error.
    """
    if not symbol_code:
        return None, False, "empty symbol"

    lines = symbol_code.splitlines(keepends=True)
    n = len(lines)

    # Convert absolute file line numbers to 0-based indices within the symbol.
    rel_start = edit_start_line - symbol_start_line   # 0-based, inclusive
    rel_end   = edit_end_line   - symbol_start_line   # 0-based, inclusive

    # ── Off-by-one clamp ──────────────────────────────────────────
    # LLMs commonly include the trailing blank line immediately after
    # a symbol's closing brace/bracket.  When rel_end is exactly one
    # past the last valid index (rel_end == n), clamp it rather than
    # rejecting.  This is safe because the blank line is cosmetic and
    # the replacement new_code controls its own trailing whitespace.
    _clamped = False
    if rel_end == n and rel_start >= 0 and rel_start < n:
        rel_end = n - 1
        _clamped = True

    if rel_start < 0 or rel_end >= n or rel_start > rel_end:
        return None, False, (
            f"edit_start_line={edit_start_line}, edit_end_line={edit_end_line} "
            f"is out of bounds for symbol at file lines "
            f"{symbol_start_line}–{symbol_start_line + n - 1}. "
            f"Check the line numbers from the search results."
        )

    # ── Content-loss guard (session 3d9da3fd_round3) ──────────────
    # Reject a splice that would replace a large span with a tiny
    # new_code (e.g. 130 lines → 8). Callers fall back to old_code
    # matching or refuse rather than gutting the symbol.
    # Round9: bounded empty/comment-only deletes are intentional and
    # pass via _is_intentional_line_deletion inside the helper.
    span_lines = rel_end - rel_start + 1
    old_block = "".join(lines[rel_start:rel_end + 1])
    if _line_splice_would_lose_content(span_lines, new_code, old_block):
        new_lines = len((new_code or "").splitlines()) if new_code else 0
        _dlog(
            "line_splice_content_loss_rejected",
            edit_start_line=edit_start_line,
            edit_end_line=edit_end_line,
            span_lines=span_lines,
            new_code_lines=new_lines,
            note="line-number splice would delete too much content vs new_code — "
                 "refusing; caller should fall back to old_code or leave unchanged",
        )
        return None, False, (
            f"line_splice_content_loss:span={span_lines},new={new_lines}"
        )
    elif _is_intentional_line_deletion(span_lines, new_code):
        new_lines = len((new_code or "").splitlines()) if new_code else 0
        _dlog(
            "line_splice_intentional_delete_allowed",
            edit_start_line=edit_start_line,
            edit_end_line=edit_end_line,
            span_lines=span_lines,
            new_code_lines=new_lines,
            note="bounded empty/residue new_code treated as intentional delete "
                 "(session 3d9da3fd_round9); round3 gutting shapes still rejected",
        )

    before = "".join(lines[:rel_start])
    after  = "".join(lines[rel_end + 1:])

    replacement = new_code
    if replacement and not replacement.endswith("\n"):
        replacement += "\n"

    full_new = before + replacement + after
    _clamp_tag = ",clamped" if _clamped else ""
    return full_new, True, f"line-number-splice:{edit_start_line}-{edit_end_line}{_clamp_tag}"


def should_try_path_l_linesplice(
    *,
    accepted,
    has_new_code: bool,
    has_old_code: bool,
    has_edit_lines: bool,
    has_winfo: bool,
    windowed_attempted: bool,
) -> bool:
    """True when Path L (edit_start/end_line splice) should run.

    Runs on the classic un-windowed path, AND as a fallthrough when Path W
    was attempted but did not accept — so a surgical edit_start_line payload
    is not discarded after a full-window fragment reject (3d9da3fd_round6).
    """
    if accepted is not None:
        return False
    if not has_new_code or has_old_code or not has_edit_lines:
        return False
    return (not has_winfo) or windowed_attempted


def _apply_correction_line_splice(
    symbol_code: str,
    symbol_start_line: int,
    edit_start_line: int,
    edit_end_line: int,
    new_code: str,
    *,
    prefer_symbol_relative: bool = False,
):
    """Apply a correction ``edit_start_line``/``edit_end_line`` splice.

    Windowed correction prompts number lines in *symbol-relative* space
    (line 1 = first line of the symbol). Non-windowed / resolution prompts
    use *absolute file* line numbers. Models emit either, so we try both
    interpretations: the preferred numbering first, then the other.

    Proven necessary (session 3d9da3fd_round6): after full-symbol collapse,
    Sonnet returned a valid 6-line surgical edit with ``edit_start_line`` /
    ``edit_end_line`` matching the window numbering. Path W fragment-rejected
    the 6-line payload as a full-window replacement, and Path L was gated off
    because ``_winfo`` was set — discarding the heal. Falling through to this
    helper with ``prefer_symbol_relative=True`` lands the surgical fix.

    Returns ``(full_new_code, ok, reason, numbering_mode)``.
    """
    attempts = []
    if prefer_symbol_relative:
        attempts.append(("symbol_relative", 1))
        if (symbol_start_line or 1) != 1:
            attempts.append(("absolute_file", symbol_start_line or 1))
    else:
        attempts.append(("absolute_file", symbol_start_line or 1))
        if (symbol_start_line or 1) != 1:
            attempts.append(("symbol_relative", 1))

    last_reason = "no_attempts"
    for mode, start in attempts:
        full, ok, reason = _apply_snippet_by_lines(
            symbol_code, start, edit_start_line, edit_end_line, new_code
        )
        if ok:
            return full, True, reason, mode
        last_reason = reason
    return None, False, last_reason, attempts[-1][0] if attempts else "none"


# ---------------------------------------------------------------------------
# Helper: _number_lines  (prepend 1-indexed line numbers to code)
# ---------------------------------------------------------------------------

def _number_lines(code: str) -> str:
    """Prepend 1-indexed line numbers to code for correction context.

    Example output:
        1: .sai-hero {
        2:   background: var(--bg1);
        3: }
    """
    lines = code.split('\n')
    width = len(str(len(lines)))
    return '\n'.join(f"{i+1:>{width}}: {line}" for i, line in enumerate(lines))


# ---------------------------------------------------------------------------
# Helper: _find_changed_window  (focused diff window for correction)
# ---------------------------------------------------------------------------

def _find_changed_window(original_code: str, edited_code: str, context_lines: int = 20):
    """Diff original vs edited code, return a focused window around changes.

    Returns a dict with window boundaries and formatted code for the
    correction prompt.  Returns ``None`` when the two strings are identical.

    The window is extracted from the EDITED (broken) version, since that is
    what the correction model will fix.  A corresponding window from the
    ORIGINAL is included for reference.

    Returns None if codes are identical or on any internal error (caller
    must handle gracefully).
    """
    try:
        if not original_code or not edited_code:
            _dlog("find_changed_window_empty_input",
                  original_len=len(original_code) if original_code else 0,
                  edited_len=len(edited_code) if edited_code else 0)
            return None

        orig_lines = original_code.splitlines()
        edit_lines = edited_code.splitlines()

        if not orig_lines or not edit_lines:
            _dlog("find_changed_window_no_lines",
                  orig_line_count=len(orig_lines),
                  edit_line_count=len(edit_lines))
            return None

        sm = difflib.SequenceMatcher(None, orig_lines, edit_lines)
        changed_in_edit = set()   # 0-indexed lines in edited version that differ
        changed_in_orig = set()   # 0-indexed lines in original that differ

        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "equal":
                for j in range(j1, j2):
                    changed_in_edit.add(j)
                for i in range(i1, i2):
                    changed_in_orig.add(i)

        if not changed_in_edit and not changed_in_orig:
            _dlog("find_changed_window_identical",
                  orig_lines=len(orig_lines),
                  edit_lines=len(edit_lines))
            return None

        # ── Window in the edited (broken) version ──
        if changed_in_edit:
            edit_first = min(changed_in_edit)
            edit_last  = max(changed_in_edit)
        else:
            # Pure deletion — anchor at the deletion point
            edit_first = min(changed_in_orig) if changed_in_orig else 0
            edit_last  = edit_first

        ws = max(0, edit_first - context_lines)
        we = min(len(edit_lines) - 1, edit_last + context_lines)

        # Safety: ensure valid range
        if ws > we or we >= len(edit_lines):
            _dlog("find_changed_window_bad_range",
                  ws=ws, we=we, edit_lines=len(edit_lines),
                  edit_first=edit_first, edit_last=edit_last,
                  context_lines=context_lines)
            return None

        window_lines = edit_lines[ws : we + 1]
        numbered_broken = "\n".join(
            f"{ws + i + 1:4d} | {line}" for i, line in enumerate(window_lines)
        )

        # ── Corresponding window in the original ──
        if changed_in_orig:
            orig_first = min(changed_in_orig)
            orig_last  = max(changed_in_orig)
            ows = max(0, orig_first - context_lines)
            owe = min(len(orig_lines) - 1, orig_last + context_lines)
            orig_window = orig_lines[ows : owe + 1]
            numbered_original = "\n".join(
                f"{ows + i + 1:4d} | {line}" for i, line in enumerate(orig_window)
            )
        else:
            numbered_original = "(no lines changed in original)"
            ows, owe = ws, we

        _changed_edit_count = len(changed_in_edit)
        _changed_orig_count = len(changed_in_orig)
        _window_line_count = we - ws + 1

        _dlog("find_changed_window_result",
              orig_lines=len(orig_lines),
              edit_lines=len(edit_lines),
              changed_in_edit=_changed_edit_count,
              changed_in_orig=_changed_orig_count,
              edit_first_changed=edit_first,
              edit_last_changed=edit_last,
              window_start_0=ws,
              window_end_0=we,
              window_line_count=_window_line_count,
              context_lines=context_lines,
              compression_ratio=f"{_window_line_count}/{len(edit_lines)} = {_window_line_count/max(len(edit_lines),1)*100:.0f}%")

        return {
            "window_start": ws,           # 0-indexed in edited_code
            "window_end": we,             # 0-indexed in edited_code (inclusive)
            "numbered_broken": numbered_broken,
            "numbered_original": numbered_original,
            "window_line_count": _window_line_count,
            "total_edit_lines": len(edit_lines),
            "total_orig_lines": len(orig_lines),
            "changed_line_count": _changed_edit_count,
        }
    except Exception as _fcw_exc:
        _dlog("find_changed_window_error",
              error=str(_fcw_exc),
              error_type=type(_fcw_exc).__name__,
              original_len=len(original_code) if original_code else 0,
              edited_len=len(edited_code) if edited_code else 0)
        return None


# ---------------------------------------------------------------------------
# Helper: _find_changed_windows  (multi-cluster windowed diff for scattered edits)
# ---------------------------------------------------------------------------

def _find_changed_windows(original_code: str, edited_code: str, context_lines: int = 20, merge_gap: int = None):
    """Diff original vs edited code, return focused windows around change clusters.

    Unlike _find_changed_window (singular) which always returns ONE window
    spanning all changes, this clusters scattered changes into SEPARATE windows
    when they're far apart.  Two changes at lines 50 and 1900 of a 2000-line
    symbol produce two ~60-line windows instead of one 1870-line mega-window.

    merge_gap: minimum gap between consecutive changed lines to split into
               separate clusters.  Default = 2 * context_lines (so context
               zones of adjacent clusters don't overlap).

    Returns a list of window dicts (same fields as _find_changed_window, plus
    cluster_index and total_clusters).
    Empty list on identical codes or internal error.
    """
    if merge_gap is None:
        merge_gap = context_lines * 2

    try:
        if not original_code or not edited_code:
            _dlog("find_changed_windows_empty_input",
                  original_len=len(original_code) if original_code else 0,
                  edited_len=len(edited_code) if edited_code else 0)
            return []

        orig_lines = original_code.splitlines()
        edit_lines = edited_code.splitlines()

        if not orig_lines or not edit_lines:
            _dlog("find_changed_windows_no_lines",
                  orig_count=len(orig_lines), edit_count=len(edit_lines))
            return []

        sm = difflib.SequenceMatcher(None, orig_lines, edit_lines)
        opcodes = sm.get_opcodes()

        # Collect change regions with BOTH edit-space and orig-space coords
        change_regions = []  # [(edit_start, edit_end, orig_start, orig_end)]
        for tag, i1, i2, j1, j2 in opcodes:
            if tag != "equal":
                # j = edited, i = original; use inclusive end indices
                change_regions.append((
                    j1, max(j1, j2 - 1),   # edit range (inclusive)
                    i1, max(i1, i2 - 1),    # orig range (inclusive)
                ))

        if not change_regions:
            _dlog("find_changed_windows_identical",
                  orig_lines=len(orig_lines), edit_lines=len(edit_lines))
            return []

        # ── Cluster change regions by gap in edit-space ──
        clusters = [[change_regions[0]]]
        for region in change_regions[1:]:
            prev_end = clusters[-1][-1][1]  # edit_end of last region in cluster
            gap = region[0] - prev_end
            if gap > merge_gap:
                clusters.append([region])
            else:
                clusters[-1].append(region)

        _dlog("find_changed_windows_clustering",
              total_change_regions=len(change_regions),
              merge_gap=merge_gap,
              cluster_count=len(clusters),
              cluster_sizes=[len(c) for c in clusters])

        # ── Build window dicts from clusters ──
        windows = []
        for ci, cluster in enumerate(clusters):
            e_first = min(r[0] for r in cluster)
            e_last  = max(r[1] for r in cluster)
            o_first = min(r[2] for r in cluster)
            o_last  = max(r[3] for r in cluster)

            # Window with context in edited version
            ws = max(0, e_first - context_lines)
            we = min(len(edit_lines) - 1, e_last + context_lines)

            if ws > we:
                _dlog("find_changed_windows_bad_edit_range",
                      ci=ci, ws=ws, we=we, e_first=e_first, e_last=e_last)
                continue

            window_lines = edit_lines[ws:we + 1]
            numbered_broken = "\n".join(
                f"{ws + i + 1:4d} | {line}" for i, line in enumerate(window_lines)
            )

            # Corresponding window in original version
            ows = max(0, o_first - context_lines)
            owe = min(len(orig_lines) - 1, o_last + context_lines)

            if ows <= owe and owe < len(orig_lines):
                orig_window = orig_lines[ows:owe + 1]
                numbered_original = "\n".join(
                    f"{ows + i + 1:4d} | {line}" for i, line in enumerate(orig_window)
                )
            else:
                numbered_original = "(no corresponding original lines)"
                ows, owe = ws, we

            wl = we - ws + 1
            _changed_count = sum(r[1] - r[0] + 1 for r in cluster)

            windows.append({
                "window_start": ws,           # 0-indexed in edited_code
                "window_end": we,             # 0-indexed in edited_code (inclusive)
                "numbered_broken": numbered_broken,
                "numbered_original": numbered_original,
                "window_line_count": wl,
                "total_edit_lines": len(edit_lines),
                "total_orig_lines": len(orig_lines),
                "changed_line_count": _changed_count,
                "cluster_index": ci,
                "total_clusters": len(clusters),
            })

        _total_wl = sum(w["window_line_count"] for w in windows)
        _dlog("find_changed_windows_result",
              orig_lines=len(orig_lines),
              edit_lines=len(edit_lines),
              total_change_regions=len(change_regions),
              cluster_count=len(clusters),
              window_count=len(windows),
              merge_gap=merge_gap,
              context_lines=context_lines,
              windows_summary=[{
                  "ci": w["cluster_index"],
                  "ws": w["window_start"] + 1,
                  "we": w["window_end"] + 1,
                  "lines": w["window_line_count"],
                  "changed": w["changed_line_count"],
              } for w in windows],
              total_window_lines=_total_wl,
              compression=f"{_total_wl}/{len(edit_lines)} = {_total_wl/max(len(edit_lines),1)*100:.0f}%")

        return windows

    except Exception as exc:
        _dlog("find_changed_windows_error",
              error=str(exc), error_type=type(exc).__name__,
              original_len=len(original_code) if original_code else 0,
              edited_len=len(edited_code) if edited_code else 0)
        return []


# ---------------------------------------------------------------------------
# Helper: _extract_qa_reference_lines  (find QA-referenced code locations)
# ---------------------------------------------------------------------------

def _extract_local_declared_identifiers(code: str) -> set:
    """Extract locally-declared identifier names from a symbol's OWN source.

    Bug (proven live, session 497169c1-a8f2-40e8-946d-955de85a5368, Grok 4.5
    -- but the mechanism is model-agnostic, affects Claude/GPT/Grok equally):
    the AST-symbol allow-list used by ``_extract_qa_reference_lines`` for
    grounding QA-reference windows (commit b2f5f18) is built ONLY from
    top-level file symbols (``symbol_maps_by_name``). For a large,
    self-contained symbol (e.g. a 1300-line React component or a big route
    handler), QA's blocked-verdict prose almost always names INTERNAL locals
    -- ``handleDiscover``, ``estimatedTotal``, ``handleImpute`` -- which are
    never top-level file symbols, so the allow-list rejects every one of
    them. Live simulation with the session's real QA text and real
    known-symbol set confirmed 9/9 flagged identifiers dropped to zero.
    Result: ``_extract_qa_reference_lines`` returns no QA-reference windows,
    correction stays bounded to the original diff-touched windows (which
    never covered the stale usages because the model's edit never touched
    them), and QA blocks the IDENTICAL verdict every retry round forever
    (proven: 6 rounds, 30+ minutes, same complaint verbatim, retries
    exhausted).

    This extracts declaration-site identifiers from the symbol's OWN code
    (const/let/var incl. destructuring and useState pairs, function/def) so
    those locals are grounded too. Only names that appear at an actual
    declaration site are added -- prose/DOM/style tokens (Box, Dialog,
    overflowX) are never declared this way, so the original garbage-window
    fix (commit b2f5f18) is fully preserved; this only ADDS legitimate local
    symbols the file-level AST could never see.
    """
    names: set = set()
    if not code:
        return names
    # JS/TS: const/let/var NAME = ...
    for m in re.finditer(r'\b(?:const|let|var)\s+(\w+)\s*=', code):
        names.add(m.group(1))
    # JS/TS: array destructure -- const [value, setValue] = useState(...)
    for m in re.finditer(r'\b(?:const|let|var)\s*\[\s*([^\]]{1,200}?)\s*\]\s*=', code):
        for part in m.group(1).split(','):
            part = part.strip().lstrip('.').strip()
            if re.fullmatch(r'\w+', part):
                names.add(part)
    # JS/TS: object destructure -- const { a, b: renamed } = ...
    for m in re.finditer(r'\b(?:const|let|var)\s*\{\s*([^}]{1,400}?)\s*\}\s*=', code):
        for part in m.group(1).split(','):
            part = part.strip()
            part = part.split(':')[-1].strip()   # `a: b` rename -> local name is `b`
            part = part.split('=')[0].strip()     # drop default value
            if re.fullmatch(r'\w+', part):
                names.add(part)
    # JS/TS: named function declarations
    for m in re.finditer(r'\bfunction\s+(\w+)\s*\(', code):
        names.add(m.group(1))
    # Python: def name(
    for m in re.finditer(r'\bdef\s+(\w+)\s*\(', code):
        names.add(m.group(1))
    return names


def _extract_qa_reference_lines(
    qa_dict: dict,
    code: str,
    context_lines: int = 20,
    known_symbols: "Optional[set]" = None,
) -> list:
    """Extract line ranges referenced in QA feedback but not in diff windows.

    QA often identifies issues at locations where code SHOULD HAVE changed but
    DIDN'T (e.g., timed-out plan items left dead code).  Those locations won't
    appear in any diff-based window, so the correction model literally can't
    see the code it needs to fix.

    Proven failure (session 82eb1056, line 542): QA said "update textWrapStyle
    at line ~1830" but the correction window showed lines 1127-1167.  The
    correction model emitted a <search_request> because it couldn't see line
    1830.

    Returns a list of (window_start_0, window_end_0) tuples (0-indexed,
    inclusive) — ready to be turned into correction windows.
    """
    # Collect all text from QA feedback
    texts = []
    for key in ("summary", "plan_deviation"):
        v = qa_dict.get(key)
        if v:
            texts.append(str(v))
    for key in ("import_issues", "type_errors", "logic_errors",
                "downstream_risks", "issues", "risk_verdicts"):
        for item in (qa_dict.get(key) or []):
            if isinstance(item, dict):
                # Flatten dict values
                texts.append(" ".join(str(v) for v in item.values() if v))
            else:
                texts.append(str(item))

    if not texts:
        return []

    all_text = " ".join(texts)
    code_lines = code.splitlines()
    total = len(code_lines)
    if total == 0:
        return []

    raw_ranges = []  # (start_0, end_0)

    # ── 1. Extract explicit line-number references ────────────────────────
    # Match: "line 1830", "line ~1830", "lines 1827-1920", "L1830"
    for m in re.finditer(r'lines?\s*~?\s*(\d+)(?:\s*[-\u2013]\s*(\d+))?', all_text, re.IGNORECASE):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        if 1 <= start <= total:
            s0 = max(0, start - 1 - context_lines)
            e0 = min(total - 1, end - 1 + context_lines)
            raw_ranges.append((s0, e0))
    for m in re.finditer(r'L(\d+)(?:\s*[-\u2013]\s*L?(\d+))?', all_text):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else start
        if 1 <= start <= total:
            s0 = max(0, start - 1 - context_lines)
            e0 = min(total - 1, end - 1 + context_lines)
            raw_ranges.append((s0, e0))

    # ── 2. Extract identifier references (PascalCase/camelCase only) ───────
    # Bug fix: plain r'[a-zA-Z_]\w{4,}' matched English words like "bubble",
    # "dialog", "modal", "table", "typing" — causing 82 matches → 49 lines →
    # 3 giant QA-ref windows covering 65% of file (session d59e51e5).
    # Fix: only match PascalCase (e.g. SuggestTitleDialog) or camelCase
    # (e.g. swallowEscape) — real code identifiers, not prose.
    _camel_or_pascal = re.findall(
        r'\b([A-Z][a-z]+(?:[A-Z][a-z0-9]*)+)\b'  # PascalCase: SuggestTitleDialog
        r'|'
        r'\b([a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+)\b',  # camelCase: swallowEscape
        all_text
    )
    # re.findall with groups returns tuples; flatten and dedupe
    identifiers = set()
    for groups in _camel_or_pascal:
        for g in groups:
            if g and len(g) >= 5:
                identifiers.add(g)

    # ── 2b. Ground identifiers against the AST symbol table (STRUCTURAL) ──
    # Bug (sessions d59e51e5 -> ca544fc4 -> c0df52ac, all models): a regex
    # over English QA prose cannot reliably tell a real code symbol from a
    # generic token. CSS/style prop names ("overflowX", "maxWidth", "margin"),
    # imported components ("Box", "Dialog", "Drawer") and plain English words
    # are all syntactically valid camelCase/PascalCase, so every regex refine-
    # ment just let the next generic token through. Proven: overflowX occurs
    # only 5x in the proving file — BELOW any occurrence threshold — yet is
    # still not a real symbol, so a frequency guard alone cannot fix this.
    #
    # The authoritative answer to "is this a real defined symbol in this file"
    # is the tree-sitter AST symbol table the pipeline already builds
    # (symbol_maps_by_name). When the caller provides that allow-list
    # (known_symbols is not None — including an authoritative EMPTY set for a
    # file that defines no symbols), keep ONLY prose tokens that resolve to a
    # real defined symbol. This eliminates the entire bug class, in every
    # future variant, with zero magic numbers.
    #
    # Backstop: when known_symbols is None (parser unavailable / parse error /
    # a legacy caller that passes no allow-list), fall back to the occurrence-
    # frequency heuristic so we never crash or regress on unparseable files.
    if known_symbols is not None:
        _grounded = {ident for ident in identifiers if ident in known_symbols}
        _rejected = identifiers - _grounded
        _dlog("extract_qa_reference_lines_ast_grounding",
              mode="ast_symbol_allowlist",
              known_symbol_count=len(known_symbols),
              identifiers_before=len(identifiers),
              kept_count=len(_grounded),
              kept_sample=sorted(_grounded)[:20],
              rejected_count=len(_rejected),
              rejected_sample=sorted(_rejected)[:20])
        identifiers = _grounded
    else:
        # Backstop: a genuine symbol reference appears a handful of times;
        # a generic token tends to appear many times. Drop identifiers whose
        # total occurrence count exceeds this threshold. This is a fallback
        # ONLY — the AST allow-list above is the real fix.
        _QA_REF_IDENT_MAX_OCCURRENCES = 10
        _ident_occurrence_counts = {ident: 0 for ident in identifiers}
        for line in code_lines:
            for ident in identifiers:
                if ident in line:
                    _ident_occurrence_counts[ident] += line.count(ident)

        _dropped_common_idents = {
            ident: cnt for ident, cnt in _ident_occurrence_counts.items()
            if cnt > _QA_REF_IDENT_MAX_OCCURRENCES
        }
        if _dropped_common_idents:
            _dlog("extract_qa_reference_lines_common_ident_dropped",
                  mode="frequency_backstop",
                  dropped_count=len(_dropped_common_idents),
                  dropped_sample={k: v for k, v in
                                   sorted(_dropped_common_idents.items(),
                                          key=lambda kv: -kv[1])[:20]},
                  max_occurrences_threshold=_QA_REF_IDENT_MAX_OCCURRENCES,
                  total_identifiers_before=len(identifiers))
            identifiers = {ident for ident in identifiers
                           if ident not in _dropped_common_idents}

    ident_line_indices = set()
    for i, line in enumerate(code_lines):
        for ident in identifiers:
            if ident in line:
                ident_line_indices.add(i)

    # Cluster nearby identifier lines
    if ident_line_indices:
        sorted_lines = sorted(ident_line_indices)
        clusters = [[sorted_lines[0]]]
        for ln in sorted_lines[1:]:
            if ln - clusters[-1][-1] <= context_lines * 2:
                clusters[-1].append(ln)
            else:
                clusters.append([ln])
        for cluster in clusters:
            s0 = max(0, min(cluster) - context_lines)
            e0 = min(total - 1, max(cluster) + context_lines)
            raw_ranges.append((s0, e0))

    if not raw_ranges:
        return []

    # ── 3. Merge overlapping ranges ───────────────────────────────────────
    raw_ranges.sort()
    merged = [list(raw_ranges[0])]
    for s, e in raw_ranges[1:]:
        if s <= merged[-1][1] + context_lines:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    _dlog("extract_qa_reference_lines",
          qa_summary=(qa_dict.get("summary") or "")[:200],
          total_code_lines=total,
          identifiers_found=len(identifiers),
          ident_code_matches=len(ident_line_indices),
          raw_ranges_count=len(raw_ranges),
          merged_count=len(merged),
          merged_ranges=[(s + 1, e + 1) for s, e in merged])

    return [(s, e) for s, e in merged]


def _build_cross_edit_context(change_shells: list, current_idx: int, *, max_chars: int = 2000) -> str:
    """Build a summary of new symbols introduced by sibling edits.

    When correcting edit N, the correction model cannot see what edits 0..N-1
    and N+1..M added.  If edit #1 adds ``process_deep_batch()`` and edit #2
    calls it, the correction model fixing edit #2 has no idea the function
    exists.  This helper extracts function/class/method signatures from every
    *other* edit's ``new_code`` that do NOT appear in the original, giving the
    correction model a compact "what's new from sibling edits" block.

    Returns an empty string when there is nothing useful to inject.
    """
    _sig_re = re.compile(
        r'^[ \t]*((?:async\s+)?def\s+\w+\s*\([^)]*\)|class\s+\w+[^:]*:)',
        re.MULTILINE,
    )
    sibling_sigs: list[str] = []
    total_chars = 0
    for _si, _cs in enumerate(change_shells):
        if _si == current_idx:
            continue
        _new = _cs.get("new_code", "") or ""
        _orig = getattr(_cs.get("symbol"), "code", "") or ""
        if not _new:
            continue
        # Extract signatures present in new_code but NOT in original
        _new_sigs = set(_sig_re.findall(_new))
        _orig_sigs = set(_sig_re.findall(_orig))
        _added = _new_sigs - _orig_sigs
        if not _added:
            continue
        _sym_name = _cs.get("symbol")
        _sym_label = getattr(_sym_name, "name", str(_sym_name)) if _sym_name else f"edit_{_si}"
        for _sig in sorted(_added):
            _line = f"  • [{_sym_label}] {_sig.strip()}"
            if total_chars + len(_line) > max_chars:
                break
            sibling_sigs.append(_line)
            total_chars += len(_line)

    if not sibling_sigs:
        return ""
    return (
        "\n\nNEW SYMBOLS FROM SIBLING EDITS (these exist in the codebase now — "
        "you can call/reference them):\n"
        + "\n".join(sibling_sigs)
        + "\n"
    )


def _augment_windows_with_qa_refs(
    diff_windows: list,
    qa_dict: dict,
    original_code: str,
    edited_code: str,
    context_lines: int = 20,
    known_symbols: "Optional[set]" = None,
) -> list:
    """Add QA-referenced windows to diff-based windows.

    For each QA-referenced line range NOT already covered by a diff window,
    create a new correction window so the model can see and edit that code.

    ``known_symbols`` is the authoritative AST symbol allow-list for the file
    (from ``symbol_maps_by_name``). When provided, QA-referenced windows are
    seeded ONLY by prose tokens that resolve to a real defined symbol — never
    by generic camelCase prose tokens (overflowX, maxWidth, Box, Dialog). When
    None, ``_extract_qa_reference_lines`` falls back to a frequency backstop.

    Returns the augmented window list (may be unchanged if all refs are covered).
    """
    qa_ranges = _extract_qa_reference_lines(
        qa_dict, edited_code, context_lines, known_symbols=known_symbols
    )
    if not qa_ranges:
        return diff_windows

    # Determine which QA ranges are NOT covered by existing diff windows
    def _is_covered(s0, e0):
        for w in diff_windows:
            if w["window_start"] <= s0 and w["window_end"] >= e0:
                return True
        return False

    new_ranges = [(s, e) for s, e in qa_ranges if not _is_covered(s, e)]
    if not new_ranges:
        _dlog("augment_windows_all_covered",
              qa_range_count=len(qa_ranges),
              diff_window_count=len(diff_windows))
        return diff_windows

    # Build window dicts for uncovered QA ranges
    edit_lines = edited_code.splitlines()
    orig_lines = original_code.splitlines()
    extra_windows = []
    for ws, we in new_ranges:
        we = min(we, len(edit_lines) - 1)
        if ws > we:
            continue
        window_lines = edit_lines[ws:we + 1]
        numbered_broken = "\n".join(
            f"{ws + i + 1:4d} | {line}" for i, line in enumerate(window_lines)
        )
        ows = min(ws, len(orig_lines) - 1)
        owe = min(we, len(orig_lines) - 1)
        if ows <= owe and owe < len(orig_lines):
            orig_window = orig_lines[ows:owe + 1]
            numbered_original = "\n".join(
                f"{ows + i + 1:4d} | {line}" for i, line in enumerate(orig_window)
            )
        else:
            numbered_original = "(no corresponding original lines)"
        extra_windows.append({
            "window_start": ws,
            "window_end": we,
            "numbered_broken": numbered_broken,
            "numbered_original": numbered_original,
            "window_line_count": we - ws + 1,
            "total_edit_lines": len(edit_lines),
            "total_orig_lines": len(orig_lines),
            "changed_line_count": 0,
            "cluster_index": -1,  # re-indexed below
            "total_clusters": -1,
            "_source": "qa_reference",
        })

    if not extra_windows:
        return diff_windows

    # Merge all windows, sort by start, re-index
    all_windows = list(diff_windows) + extra_windows
    all_windows.sort(key=lambda w: w["window_start"])

    # Merge overlapping windows
    merged = [all_windows[0]]
    for w in all_windows[1:]:
        prev = merged[-1]
        if w["window_start"] <= prev["window_end"] + context_lines:
            # Merge: accumulate changed_line_count ALWAYS when merging,
            # regardless of whether the window boundary extends.
            # Bug fix: previously this was inside the `if w["window_end"] > ...`
            # block, so a diff window (changed=12) fully contained inside a
            # larger QA-ref window (changed=0) would silently drop its count.
            # (session d59e51e5: diff window 269-366 changed=12 swallowed by
            #  QA-ref window 0-531 changed=0 → merged changed=0)
            prev["changed_line_count"] = prev.get("changed_line_count", 0) + w.get("changed_line_count", 0)
            # Expand previous window boundary if needed
            if w["window_end"] > prev["window_end"]:
                new_we = w["window_end"]
                prev["window_end"] = new_we
                prev["window_line_count"] = new_we - prev["window_start"] + 1
                # Rebuild numbered text for merged window
                ws_m, we_m = prev["window_start"], new_we
                prev["numbered_broken"] = "\n".join(
                    f"{ws_m + i + 1:4d} | {edit_lines[ws_m + i]}"
                    for i in range(we_m - ws_m + 1)
                    if ws_m + i < len(edit_lines)
                )
                ows_m = min(ws_m, len(orig_lines) - 1)
                owe_m = min(we_m, len(orig_lines) - 1)
                if ows_m <= owe_m:
                    prev["numbered_original"] = "\n".join(
                        f"{ows_m + i + 1:4d} | {orig_lines[ows_m + i]}"
                        for i in range(owe_m - ows_m + 1)
                        if ows_m + i < len(orig_lines)
                    )
        else:
            merged.append(w)

    # Re-index clusters
    for ci, w in enumerate(merged):
        w["cluster_index"] = ci
        w["total_clusters"] = len(merged)

    _dlog("augment_windows_with_qa_refs",
          diff_window_count=len(diff_windows),
          qa_range_count=len(qa_ranges),
          uncovered_count=len(new_ranges),
          extra_windows_built=len(extra_windows),
          final_window_count=len(merged),
          final_summary=[{
              "ci": w["cluster_index"],
              "ws": w["window_start"] + 1,
              "we": w["window_end"] + 1,
              "lines": w["window_line_count"],
              "source": w.get("_source", "diff"),
          } for w in merged])

    return merged


# ---------------------------------------------------------------------------
# Helper: _apply_line_targeted_fixes  (line-number correction splice)
# ---------------------------------------------------------------------------

def _apply_line_targeted_fixes(
    symbol_code: str,
    fixes: list,
    session_id: str = "",
    user_id: str = "",
    symbol_name: str = "",
) -> tuple:
    """Apply line-targeted correction fixes to a symbol.

    Each fix in ``fixes`` is a dict with:
        start_line:  first line to replace (1-indexed within the symbol)
        end_line:    last line to replace (1-indexed, inclusive)
        new_code:    replacement code (no line numbers)
        reason:      (optional) explanation for debug logging

    Fixes are applied bottom-up (highest start_line first) so earlier line
    numbers stay valid after each splice.

    Returns (full_new_code, applied_count, skipped_count, details).
        full_new_code  — the reconstructed symbol (or original if 0 applied)
        applied_count  — how many fixes spliced successfully
        skipped_count  — how many were skipped (bounds errors etc.)
        details        — list of per-fix result dicts for logging
    """
    if not symbol_code:
        _dlog("line_fix_empty_symbol",
              session_id=session_id, user_id=user_id,
              symbol=symbol_name)
        return symbol_code, 0, len(fixes), [{"error": "empty symbol"}]

    if not fixes or not isinstance(fixes, list):
        _dlog("line_fix_no_fixes",
              session_id=session_id, user_id=user_id,
              symbol=symbol_name,
              fixes_type=type(fixes).__name__,
              fixes_value=str(fixes)[:200])
        return symbol_code, 0, 0, [{"error": "no fixes provided"}]

    lines = symbol_code.split('\n')
    total_lines = len(lines)

    _dlog("line_fix_start",
          session_id=session_id, user_id=user_id,
          symbol=symbol_name,
          total_symbol_lines=total_lines,
          total_symbol_chars=len(symbol_code),
          fix_count=len(fixes),
          fix_ranges=[(f.get("start_line"), f.get("end_line")) for f in fixes])

    # Validate all fixes BEFORE applying any
    validated = []
    for i, fix in enumerate(fixes):
        start = fix.get("start_line")
        end = fix.get("end_line")
        new_code = fix.get("new_code", "")
        reason = fix.get("reason", "")

        _dlog("line_fix_validate",
              session_id=session_id, user_id=user_id,
              symbol=symbol_name,
              fix_index=i,
              start_line=start,
              end_line=end,
              new_code_len=len(new_code) if new_code else 0,
              new_code_line_count=len(new_code.split('\n')) if new_code else 0,
              reason=reason[:200],
              start_type=type(start).__name__,
              end_type=type(end).__name__)

        # Type coercion — model might return strings
        try:
            start = int(start) if start is not None else None
            end = int(end) if end is not None else None
        except (ValueError, TypeError) as e:
            _dlog("line_fix_type_error",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=i,
                  start_raw=str(fix.get("start_line")),
                  end_raw=str(fix.get("end_line")),
                  error=str(e))
            validated.append({"index": i, "skip": True, "reason": f"type error: {e}"})
            continue

        if start is None or end is None:
            _dlog("line_fix_missing_lines",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=i,
                  start=start, end=end)
            validated.append({"index": i, "skip": True, "reason": "missing start_line or end_line"})
            continue

        if start < 1 or end < 1:
            _dlog("line_fix_negative_lines",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=i,
                  start=start, end=end)
            validated.append({"index": i, "skip": True, "reason": f"line numbers must be >= 1 (got {start}, {end})"})
            continue

        if start > end:
            _dlog("line_fix_inverted_range",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=i,
                  start=start, end=end)
            validated.append({"index": i, "skip": True, "reason": f"start_line ({start}) > end_line ({end})"})
            continue

        if end > total_lines:
            _dlog("line_fix_out_of_bounds",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=i,
                  start=start, end=end,
                  total_lines=total_lines)
            validated.append({"index": i, "skip": True, "reason": f"end_line ({end}) > total lines ({total_lines})"})
            continue

        validated.append({
            "index": i,
            "skip": False,
            "start": start,
            "end": end,
            "new_code": new_code,
            "reason": reason,
        })

    # Check for overlapping ranges (after sorting)
    good_fixes = [v for v in validated if not v.get("skip")]
    good_fixes.sort(key=lambda f: f["start"], reverse=True)  # bottom-up order

    for j in range(len(good_fixes) - 1):
        upper = good_fixes[j]
        lower = good_fixes[j + 1]
        if lower["end"] >= upper["start"]:
            _dlog("line_fix_overlap_detected",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_a_range=(upper["start"], upper["end"]),
                  fix_b_range=(lower["start"], lower["end"]))
            # Skip the later (higher-index) fix to avoid corruption
            upper["skip"] = True
            upper["reason"] = f"overlaps with fix at lines {lower['start']}-{lower['end']}"

    # Apply fixes bottom-up
    applied_count = 0
    skipped_count = 0
    details = []

    for v in good_fixes:
        if v.get("skip"):
            skipped_count += 1
            details.append({"fix_index": v["index"], "status": "skipped", "reason": v.get("reason", "unknown")})
            _dlog("line_fix_skipped",
                  session_id=session_id, user_id=user_id,
                  symbol=symbol_name,
                  fix_index=v["index"],
                  reason=v.get("reason", "unknown"))
            continue

        start_0 = v["start"] - 1  # convert to 0-indexed
        end_0 = v["end"]          # exclusive upper bound (1-indexed end → 0-indexed exclusive)

        old_lines = lines[start_0:end_0]
        old_text = '\n'.join(old_lines)
        new_lines = v["new_code"].split('\n') if v["new_code"] else []

        _dlog("line_fix_applying",
              session_id=session_id, user_id=user_id,
              symbol=symbol_name,
              fix_index=v["index"],
              start_line=v["start"],
              end_line=v["end"],
              old_line_count=len(old_lines),
              new_line_count=len(new_lines),
              old_text_preview=old_text[:300],
              new_text_preview=v["new_code"][:300] if v["new_code"] else "",
              lines_before_splice=len(lines),
              reason=v.get("reason", "")[:200])

        lines[start_0:end_0] = new_lines

        _dlog("line_fix_applied",
              session_id=session_id, user_id=user_id,
              symbol=symbol_name,
              fix_index=v["index"],
              start_line=v["start"],
              end_line=v["end"],
              old_line_count=len(old_lines),
              new_line_count=len(new_lines),
              lines_after_splice=len(lines),
              delta_lines=len(new_lines) - len(old_lines))

        applied_count += 1
        details.append({
            "fix_index": v["index"],
            "status": "applied",
            "start_line": v["start"],
            "end_line": v["end"],
            "old_line_count": len(old_lines),
            "new_line_count": len(new_lines),
        })

    # Also count the originally-skipped (validation failures)
    skipped_count += sum(1 for v in validated if v.get("skip") and v not in good_fixes)

    result_code = '\n'.join(lines)

    _dlog("line_fix_complete",
          session_id=session_id, user_id=user_id,
          symbol=symbol_name,
          original_lines=total_lines,
          original_chars=len(symbol_code),
          result_lines=len(lines),
          result_chars=len(result_code),
          applied_count=applied_count,
          skipped_count=skipped_count,
          details=details)

    return result_code, applied_count, skipped_count, details


def _outside_old_code(symbol_code: str, old_code: str):
    """The symbol text that is NOT old_code (before it, after it), or None.

    None means there is nothing to protect: old_code is not one unambiguous region, or it covers
    the whole symbol.
    """
    if not symbol_code or not old_code or symbol_code.count(old_code) != 1:
        return None
    idx = symbol_code.find(old_code)
    outside = symbol_code[:idx] + "\n" + symbol_code[idx + len(old_code):]
    return outside if outside.strip() else None


def _re_emitted_share(outside: str, old_code: str, new_code: str) -> float:
    """Share of the symbol's unchanged lines that new_code writes out again, as whole lines.

    A real whole-symbol rewrite repeats the rest of the symbol; a replacement for old_code does
    not. Two kinds of line say nothing and are left out: lines of one or two characters (``}``,
    ``)``) match almost any code, and lines that old_code already contains are in any new_code
    that keeps old_code's lines (a function whose branches all end in ``return warnings``).
    """
    in_old = {ln.strip() for ln in (old_code or "").splitlines()}
    wanted = [ln.strip() for ln in outside.splitlines() if ln.strip()]
    distinct = [ln for ln in wanted if len(ln) > 2 and ln not in in_old]
    wanted = distinct or [ln for ln in wanted if len(ln) > 2] or wanted
    if not wanted:
        return 1.0
    have = {ln.strip() for ln in (new_code or "").splitlines()}
    return sum(1 for ln in wanted if ln in have) / len(wanted)


def _ends_like_symbol(symbol_code: str, new_code: str) -> bool:
    """True when new_code closes the way the symbol does, at the same depth.

    "The way the symbol does" is the same last line (``}``, ``</head>``), or a final ``return`` in
    both (a rewrite may return something else). Depth is measured from each text's own first line,
    so an early ``return`` inside an ``if``, deeper than the function's final ``return``, does not
    look like the end of the function.
    """
    def _last_and_depth(code: str):
        lines = [ln for ln in (code or "").splitlines() if ln.strip()]
        if not lines:
            return None
        indent = lambda ln: len(ln) - len(ln.lstrip())
        return lines[-1].strip(), indent(lines[-1]) - indent(lines[0])

    sym, mine = _last_and_depth(symbol_code), _last_and_depth(new_code)
    if sym is None or mine is None or sym[1] != mine[1]:
        return False
    return sym[0] == mine[0] or (
        sym[0].startswith("return") and mine[0].startswith("return")
    )


def _new_code_is_whole_symbol(symbol_code: str, old_code: str, new_code: str, filename: str = "") -> bool:
    """True when new_code re-emits the whole symbol; False when it replaces only old_code.

    Promoting a replacement to "the new symbol" deletes everything after it. Session 73d118c3:
    old_code was the first 271 characters of a 3,280 character function, new_code was those lines
    changed, and the symbol was cut to 457 characters. The old test was a substring check
    (``tail[-1] in new_code``), and a symbol that ends in ``}`` always passed it because a template
    literal in new_code held a ``}``. Two things have to hold for a rewrite:

    * it is self-contained. A whole symbol is balanced. If the symbol is, and new_code is exactly
      as unbalanced as the old_code it replaces, new_code is a fragment.
    * it either closes the way the symbol does (same last line, same depth) or writes the rest of
      the symbol out again. A rewrite may change the tail, but it still ends the function.
    """
    outside = _outside_old_code(symbol_code, old_code)
    if outside is None:
        return True
    sym_net = _bracket_balance_reason(symbol_code, filename, net_only=True)
    if not any(sym_net.values()):
        old_net = _bracket_balance_reason(old_code, filename, net_only=True)
        new_net = _bracket_balance_reason(new_code, filename, net_only=True)
        if any(old_net.values()) and new_net == old_net:
            return False
    return (
        _ends_like_symbol(symbol_code, new_code)
        or _re_emitted_share(outside, old_code, new_code) >= 0.5
    )


_NON_MARKUP_EXT = (".py", ".go", ".rs", ".java", ".rb", ".c", ".cc", ".cpp", ".h",
                   ".hpp", ".cs", ".kt", ".swift", ".sh", ".sql")


def _fragment_reason(symbol_code: str, new_code: str):
    """
    Detect a degenerate "fragment" edit.

    When the model supplies a ``new_code`` with NO ``old_code`` that is clearly
    only PART of a large symbol — much shorter than the symbol AND missing the
    symbol's declaration line — treating it as a full-symbol replacement would
    delete the rest of the symbol (the exact large-file failure mode: a 2-line
    hero snippet replacing an 850-line component).

    Returns a guidance string when the new_code looks degenerate, else ``None``.
    Small symbols are never flagged (cheap and safe to re-emit whole); a genuine
    large refactor that keeps the declaration line is never flagged either.
    """
    sym_lines = symbol_code.splitlines()
    new_lines = new_code.splitlines()
    n_sym = len(sym_lines)
    n_new = len(new_lines)

    # Only guard reasonably large symbols. Small ones are cheap to re-emit fully,
    # and legitimate full rewrites of small symbols can be much shorter.
    if n_sym < 40:
        return None

    # Declaration = first non-empty line of the symbol
    # (e.g. "export function LandingPage() {", "def handler(...):", "class Foo:").
    decl = ""
    for _l in sym_lines:
        if _l.strip():
            decl = _l.strip()
            break

    has_decl = bool(decl) and decl in new_code
    much_smaller = n_new < max(n_sym * 0.5, 25)

    # A legitimate full-symbol edit keeps the declaration line; a fragment drops it.
    if has_decl or not much_smaller:
        return None

    return (
        f"new_code is only {n_new} line(s) but the symbol is {n_sym} line(s) and does not "
        f"include the symbol's declaration line — it looks like a FRAGMENT of the symbol, "
        f"not the whole symbol. Applying it as-is would delete the rest of the symbol."
    )


def _bracket_balance_reason(code: str, filename: str = "", net_only: bool = False) -> Optional[str]:
    """
    Cheap, deterministic brace/paren/bracket balance scan — string/comment
    aware — used to catch a corrupted splice BEFORE it burns a whole tsc
    round-trip + retry round finding out the hard way.

    Proven gap (Gap A, session deb639d1): the windowed-correction splice path
    (``correction_windowed_splice_attempt`` / ``_accepted``) only rejects a
    splice when ``_fragment_reason`` calls it a degenerate fragment (much
    shorter than the symbol AND missing the declaration line). A splice that
    is a DIFFERENT size than the window it replaced (e.g. 109 lines swapped
    in for an expected 47, or 12 lines swapped in for an expected 47) sails
    right through that check — it's neither tiny-relative-to-the-WHOLE-symbol
    nor missing the declaration — and can still leave braces/parens/try-catch
    unbalanced. In the logged trace this happened on BOTH retry rounds of the
    same symbol (``fetchMarketJSearch.js`` / ``route_post_api_market_reprocess_no_match``,
    331 lines): round 0 spliced in 109 lines for a 47-line window
    (``line_delta: 62``) and introduced ``TS1005``/``TS1472``; round 1 spliced
    in 12 lines for the same window (``line_delta: -35``) and introduced
    ``TS1005``/``TS1128`` — both rounds only discovered the corruption via the
    LATER ``tsc_introduced_errors`` check, by which point the retry budget was
    already spent on a doomed splice.

    This scan is a proxy for that same class of failure, checked at splice
    time instead of after a full tsc round-trip. It is intentionally simple
    (bracket-depth + string/comment skipping) — it is not a parser and never
    claims to be; it exists to reject an obviously-corrupted splice earlier and
    for less cost than a full tsc invocation, not to replace tsc.

    Reading code the way a compiler does (session f8f0e6bf, LandingPage.tsx):
    a plain "every quote opens a string" scan reads an apostrophe in JSX copy
    ("If it doesn't match exactly") as the start of a string, swallows the
    code that follows, and flips quote parity for the rest of the symbol. The
    UNTOUCHED 2018-line component then "failed balance", so every heal splice
    on it was rejected no matter what the model wrote. 17 of the 226 compiling
    TS/TSX files in this repo tripped it. So:

    * a ' or " string must close on the SAME line (a lone quote is text);
    * Python triple-quoted strings are read as one string;
    * with a JS/TS ``filename``: an apostrophe right after a word character
      is JSX text, ``#`` is not a comment, and regex literals are skipped.

    Pass ``filename`` when you have it. Without it the scan keeps the
    language-agnostic behaviour (``#`` starts a comment).

    ``net_only=True`` skips validation and returns ``{"(": n, "[": n, "{": n}``
    (openers minus closers, same string/comment rules). Used to compare what a
    splice CHANGED when the surrounding code is one the scan cannot read.

    Returns a guidance string when unbalanced, else ``None``.
    """
    if not code:
        return {"(": 0, "[": 0, "{": 0} if net_only else None

    PAIRS = {")": "(", "]": "[", "}": "{"}
    OPENERS = set(PAIRS.values())
    CLOSERS = set(PAIRS.keys())

    _fn = (filename or "").lower()
    js_like = _fn.endswith((
        ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
        ".vue", ".svelte",
    ))

    stack: list = []
    net = {"(": 0, "[": 0, "{": 0}
    i = 0
    n = len(code)
    in_line_comment = False
    in_block_comment = False
    str_char = None  # active multi-line delimiter (` or a triple quote), or None

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue

        if str_char is not None:
            if ch == "\\":
                i += 2  # skip escaped char
                continue
            if len(str_char) == 3:
                if code.startswith(str_char, i):
                    str_char = None
                    i += 3
                    continue
                i += 1
                continue
            if ch == str_char:
                str_char = None
            i += 1
            continue

        # Not inside a string/comment — decide what to enter/act on.
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "#" and not js_like:
            in_line_comment = True  # Python/shell-style line comment
            i += 1
            continue
        if js_like and ch == "/":
            # Regex literal (``/'/g``, ``/[()]/``): only where a regex can
            # start, and only if it closes on this line.
            k = i - 1
            while k >= 0 and code[k] in " \t":
                k -= 1
            prev = code[k] if k >= 0 else ""
            tail = code[max(0, k - 9):k + 1]
            can_start = (
                prev in ("(", ",", "=", ":", "[", "!", "&", "|", "?", "{", ";")
                or tail.endswith("=>")
                or re.search(r"(?:^|[^\w$])(?:return|typeof|case|void|delete|throw|in|of)$", tail)
                is not None
            )
            if can_start and prev != "":
                j = i + 1
                in_class = False
                closed = False
                while j < n and code[j] != "\n":
                    c2 = code[j]
                    if c2 == "\\":
                        j += 2
                        continue
                    if c2 == "[":
                        in_class = True
                    elif c2 == "]":
                        in_class = False
                    elif c2 == "/" and not in_class:
                        closed = True
                        break
                    j += 1
                if closed:
                    i = j + 1
                    while i < n and code[i].isalpha():
                        i += 1  # flags
                    continue
        if ch in ("'", '"', "`"):
            if ch == "`":
                str_char = ch
                i += 1
                continue
            if not js_like and code.startswith(ch * 3, i):
                str_char = ch * 3
                i += 3
                continue
            if (ch == "'" and js_like and i > 0
                    and (code[i - 1].isalnum() or code[i - 1] in "_$")):
                i += 1  # apostrophe in JSX text ("doesn't"), not a string
                continue
            # A ' or " string must close on this line; otherwise the quote is
            # plain text (JSX copy) and must not swallow the code after it.
            j = i + 1
            closed = False
            while j < n and code[j] != "\n":
                c2 = code[j]
                if c2 == "\\":
                    j += 2
                    continue
                if c2 == ch:
                    closed = True
                    break
                j += 1
            i = j + 1 if closed else i + 1
            continue
        if ch in OPENERS:
            stack.append(ch)
            net[ch] += 1
            i += 1
            continue
        if ch in CLOSERS:
            expected = PAIRS[ch]
            if net_only:
                net[expected] -= 1
                i += 1
                continue
            if not stack:
                return (
                    f"unmatched closing '{ch}' with no open bracket on the stack — "
                    f"the spliced result is structurally unbalanced."
                )
            top = stack.pop()
            if top != expected:
                return (
                    f"mismatched bracket: found closing '{ch}' but the innermost open "
                    f"bracket was '{top}' — the spliced result is structurally unbalanced."
                )
            i += 1
            continue
        i += 1

    if net_only:
        return net
    if stack:
        return (
            f"{len(stack)} unclosed bracket(s) at end of spliced result "
            f"({''.join(stack)}) — the spliced result is structurally unbalanced."
        )
    return None


def _splice_balance_regression_reason(original: str, result: str, filename: str = "") -> Optional[str]:
    """Return a reason only when a splice makes the brackets WORSE than before.

    The heal loop used to ask the absolute question "is the spliced symbol
    balanced?". The scan is a proxy, not a parser, so any construct it cannot
    read in the ORIGINAL code (JSX copy that shows ``return (`` as text, say)
    made EVERY correction on that symbol "unbalanced" — proven on the
    untouched LandingPage component in session f8f0e6bf, where three heal
    rounds all died on it. The right question is the one
    ``_post_splice_structure_reason`` already asks for edits: did the splice
    introduce an imbalance that was not there?

    * result balanced                          -> None
    * original balanced, result is not         -> the result's reason
    * both flagged (the scan cannot read the original): compare the bracket
      NET of just the lines the splice changed. Same net -> the splice left the
      structure alone -> None. Different net -> the result's reason.
    """
    br_res = _bracket_balance_reason(result or "", filename)
    if not br_res:
        return None
    br_orig = _bracket_balance_reason(original or "", filename)
    if not br_orig:
        return br_res
    a = (original or "").split("\n")
    b = (result or "").split("\n")
    head = 0
    limit = min(len(a), len(b))
    while head < limit and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < limit - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    old_mid = "\n".join(a[head:len(a) - tail])
    new_mid = "\n".join(b[head:len(b) - tail])
    same_net = (
        _bracket_balance_reason(old_mid, filename, net_only=True)
        == _bracket_balance_reason(new_mid, filename, net_only=True)
    )
    return None if same_net else br_res


# ---------------------------------------------------------------------------
# Helper: snippet structural invariant (session aa1584f4)
# ---------------------------------------------------------------------------
# ``_apply_snippet_to_symbol`` historically did symbol.replace(old, new, 1) with
# no post-splice check. Short-prefix old_code + complete-shaped new_code left
# the unmatched original tail after </head>/</body> (QA score 1). NATURAL_SYSTEM
# already required old↔new tag-balance; this enforces it in code for every
# successful snippet splice (Option A + correction Path 2 via the apply helper).

_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})


def _is_type_generic(code: str, m) -> bool:
    """True when a ``<name ...>`` match is a TypeScript type argument, not a tag.

    ``useState<QAResult | null>``, ``Record<string, number>`` and ``Array<T>``
    have a ``<`` glued to the identifier or ``)`` before it. A JSX tag follows
    whitespace, ``(``, ``>``, ``{``, ``=>`` or ``&&``. ``<T,>(x) =>`` and
    ``<T extends X>`` are generic parameter lists.
    """
    full = m.group(0)
    if full.startswith("</"):
        return False
    start = m.start()
    if start > 0 and (code[start - 1].isalnum() or code[start - 1] in "_$)]"):
        return True
    name = m.group(1)
    rest = full[1 + len(name):]
    return len(name) <= 2 and name.isupper() and rest.lstrip().startswith((",", "extends "))


def _iter_html_jsx_tag_events(code: str):
    """Yield (kind, name) for HTML/JSX tags. kind in open|close|self."""
    if not code:
        return
    stripped = re.sub(r"<!--.*?-->", "", code, flags=re.DOTALL)
    for m in re.finditer(r"</?([A-Za-z][\w.-]*)\b[^>]*?/?>", stripped):
        full = m.group(0)
        name = m.group(1).lower()
        if _is_type_generic(stripped, m):
            continue
        if full.startswith("</"):
            yield ("close", name)
        elif full.endswith("/>") or name in _VOID_HTML_TAGS:
            yield ("self", name)
        else:
            yield ("open", name)


def _html_jsx_tag_nets(code: str) -> dict:
    """Per-tag open-minus-close nets (self-closing ignored)."""
    nets: dict = {}
    for kind, name in _iter_html_jsx_tag_events(code):
        if kind == "self":
            continue
        nets[name] = nets.get(name, 0) + (1 if kind == "open" else -1)
    return nets


def _html_jsx_closer_counts(code: str) -> dict:
    counts: dict = {}
    for kind, name in _iter_html_jsx_tag_events(code):
        if kind == "close":
            counts[name] = counts.get(name, 0) + 1
    return counts


def _delimiter_parity_reason(old_code: str, new_code: str, lang_hint: str = ""):
    """
    old↔new delimiter parity for braces and HTML/JSX tags.

    Mirrors NATURAL_SYSTEM targeted-edit rule (net tag balance of new_code must
    match old_code) and the Option A brace net-delta guard — in one place.
    Returns a reason string when nets diverge, else None.
    """
    old_code = old_code or ""
    new_code = new_code or ""
    ob = old_code.count("{") - old_code.count("}")
    nb = new_code.count("{") - new_code.count("}")
    if ob != nb:
        return (
            f"delimiter_parity: brace net old={ob} new={nb} — "
            f"old_code/new_code must cover the same region "
            f"(or omit old_code for a full-symbol rewrite)"
        )
    # Angle brackets inside Python/Go/etc. strings are not HTML tags.
    if (lang_hint or "").lower().endswith(_NON_MARKUP_EXT):
        return None
    on = _html_jsx_tag_nets(old_code)
    nn = _html_jsx_tag_nets(new_code)
    for name in sorted(set(on) | set(nn)):
        if on.get(name, 0) != nn.get(name, 0):
            return (
                f"delimiter_parity: tag <{name}> net old={on.get(name, 0)} "
                f"new={nn.get(name, 0)} — old_code/new_code must cover the "
                f"same region (or omit old_code for a full-symbol rewrite)"
            )
    return None


def _superseded_tail_reason(symbol_code: str, old_code: str, new_code: str):
    """
    Reject when new_code closes a region that old_code left open, but the
    unmatched ``after`` tail still holds the original closer (session aa1584f4:
    short-prefix old_code opened <head>, new_code closed </head>, after still
    had </head>).

    Only fires when old_code's net for that delimiter is positive — so a
    balanced mid-symbol insert (e.g. adding a new </section> pair) is allowed.
    """
    if not symbol_code or not old_code or not new_code:
        return None
    if symbol_code.count(old_code) != 1:
        return None
    idx = symbol_code.find(old_code)
    if idx < 0:
        return None
    after = symbol_code[idx + len(old_code):]
    if not after.strip():
        return None

    old_nets = _html_jsx_tag_nets(old_code)
    new_nets = _html_jsx_tag_nets(new_code)
    closers = [
        m.group(1).lower()
        for m in re.finditer(r"</([A-Za-z][\w.-]*)\s*>", new_code)
    ]
    seen = set()
    for c in reversed(closers):
        if c in seen:
            continue
        seen.add(c)
        # Only when new_code closes MORE of this tag than it opens. A balanced element of its own
        # (a new <div>..</div> inside an open <div>) leaves the old closer where it belongs.
        if old_nets.get(c, 0) > 0 and new_nets.get(c, 0) < old_nets.get(c, 0) and re.search(
            rf"</{re.escape(c)}\s*>", after, flags=re.IGNORECASE
        ):
            return (
                f"superseded_tail: new_code closes </{c}> but unmatched "
                f"after still contains </{c}>"
            )

    old_brace_net = old_code.count("{") - old_code.count("}")
    new_brace_net = new_code.count("{") - new_code.count("}")
    if (
        old_brace_net > 0
        # new_code must close a brace old_code left open. One that ends in its own balanced
        # ``{...}`` (an object literal, a template ``${x}``) has not closed the function.
        and new_brace_net < old_brace_net
        and new_code.rstrip().endswith("}")
        and "}" in after
    ):
        return (
            "superseded_tail: new_code closes with '}' but unmatched "
            "after still contains '}'"
        )

    # Prefix + complete-looking new_code (Python / brace-light full-def rewrite).
    prefix = (idx == 0) or (not symbol_code[:idx].strip())
    if prefix and after.strip():
        frag = _fragment_reason(symbol_code, new_code)
        if frag is None:
            return (
                "superseded_tail: prefix old_code left unmatched symbol "
                "tail after complete-looking new_code"
            )
    return None


def _post_splice_structure_reason(symbol_code: str, result: str, filename: str = ""):
    """Reject when the spliced result is structurally worse than the original."""
    if not result:
        return "post_splice_structure: empty result"
    br_sym = _bracket_balance_reason(symbol_code or "", filename)
    br_res = _bracket_balance_reason(result, filename)
    if br_res and not br_sym:
        return f"post_splice_structure: {br_res}"
    # Closer-duplication is handled by ``_superseded_tail_reason`` (requires
    # old_code net > 0). Do not count raw closer inflation here — inserting a
    # new balanced <section>…</section> into a component is legitimate.
    return None


def _finalize_snippet_apply(
    symbol_code: str,
    old_code: str,
    new_code: str,
    result: str,
    match_reason: str,
    lang_hint: str = "",
):
    """
    Post-splice structural gate + gated full-symbol promotion.

    Returns (code, ok, reason) — same contract as ``_apply_snippet_to_symbol``.
    """
    failures = []
    for reason in (
        _delimiter_parity_reason(old_code, new_code, lang_hint),
        _superseded_tail_reason(symbol_code, old_code, new_code),
        _post_splice_structure_reason(symbol_code, result, lang_hint),
    ):
        if reason:
            failures.append(reason)
    if not failures:
        return result, True, match_reason
    whole = _new_code_is_whole_symbol(symbol_code, old_code, new_code, lang_hint)
    only_prefix = (
        len(failures) == 1
        and failures[0].startswith("superseded_tail: prefix old_code")
    )
    if only_prefix and not whole:
        # new_code replaces only old_code; the splice already keeps the tail.
        return result, True, "prefix_splice_kept_tail"
    if not whole:
        return None, False, (
            f"{failures[0]} - promotion refused: new_code does not contain the "
            f"rest of the symbol, so it is not a full replacement"
        )
    frag = _fragment_reason(symbol_code, new_code)
    if frag is None:
        return (
            new_code,
            True,
            f"promoted_full_symbol:{failures[0]}",
        )
    return None, False, (
        f"{failures[0]} — new_code failed full-symbol promotion ({frag})"
    )


def _brace_delta_reason(old_code: str, new_code: str, snip_reason: str = "") -> Optional[str]:
    """Reason text when new_code changes the brace net relative to old_code.

    The resolver applies this after a splice succeeds. It is a plain function so
    the preflight gate can ask the same question before the loop ends.
    """
    if str(snip_reason or "").startswith("promoted_full_symbol"):
        return None
    old_net = (old_code or "").count("{") - (old_code or "").count("}")
    new_net = (new_code or "").count("{") - (new_code or "").count("}")
    if abs(old_net - new_net) < 1:
        return None
    return (
        "brace_imbalance: your old_code had net " + str(old_net) + " braces "
        + "but new_code has net " + str(new_net) + " braces "
        + " \u2014 you likely dropped a closing } or {. "
        + "Copy your old_code closing lines verbatim into new_code."
    )


def _is_structural_refusal(reason: str) -> bool:
    """True for a refusal made by a structure guard, not by a failed match."""
    text = str(reason or "")
    return "promotion refused" in text or "failed full-symbol promotion" in text


def snippet_edit_refusal(symbol_code: str, old_code: str, new_code: str, lang_hint: str = ""):
    """Return (updated, refusal) for one old_code edit against one symbol.

    ``refusal`` is set only when a structure guard rejects an edit whose
    old_code did match. A plain "old_code not found" returns (None, None):
    callers keep their own fallbacks for that case.
    """
    updated, ok, reason = _apply_snippet_to_symbol(symbol_code, old_code, new_code, lang_hint)
    if ok:
        why = _brace_delta_reason(old_code, new_code, reason)
        return (None, why) if why else (updated, None)
    if _is_structural_refusal(reason):
        return None, reason
    return None, None


def compose_symbol_edits(orig_full: str, edits: list, apply_fn):
    """
    Apply a list of symbol edits SEQUENTIALLY onto one file's original content.

    ``edits``: list of ``(idx, proxy)`` where proxy is the change object
    ``apply_fn`` accepts. Returns ``(composed_content, applied_idx_list)``.
    Edits that fail to apply (exception, empty result, or no-op) are skipped
    so one bad anchor never voids its siblings.

    WHY (session 6930f196): validating each symbol edit in isolation against
    the original file manufactured phantom tsc errors whenever the model made
    coordinated sibling edits (e.g. widen a union type + use the new member).
    tsc must judge the composed set — the code that will actually ship.
    """
    composed = orig_full
    applied = []
    for idx, proxy in edits:
        try:
            nxt = apply_fn(composed, proxy)
        except Exception:
            continue
        if nxt and nxt != composed:
            composed = nxt
            applied.append(idx)
    return composed, applied


def _apply_file_level_insertion(change_shells, idx, anchor, insert):
    """
    Path 2c companion-op: queue a pure INSERTION of new line(s) immediately
    after a verbatim, UNIQUE anchor line in the full file (e.g. a new
    ``lazy(() => import(...))`` declaration or import that belongs in the
    file's import/preamble section — OUTSIDE the target symbol).

    This is the INSERTION analogue of Path 2b (``correction_file_level_op_*``,
    session 0183c92e), which only handled REPLACEMENTS of text already present
    verbatim. Proven needed by session e1ee32f5: a QA-blocked ``RouteFallback``
    edit needed two new lazy imports added to the file preamble; the correction
    model had no schema channel to express "this fix must touch code outside
    the symbol", so ``wrong_symbol_reason()`` (correctly) rejected the
    import-only ``new_code`` on every retry and a score-1 card shipped. The
    later manual paste to Sonnet 5 worked only because a separate run re-scoped
    the fix to a synthetic ``_preamble`` symbol wide enough to contain both
    edits. This gives the automated loop that same reach — without weakening
    the ``wrong_symbol_reason`` sibling-corruption guard.

    The insertion is expressed with the EXISTING ``_extra_ops`` plumbing as
    ``{"find": anchor, "replace": anchor + "\\n" + insert}`` — no new op type.

    Safety: the anchor MUST appear exactly once verbatim in the file. Zero or
    more-than-one occurrences → reject and never guess a position.

    Returns ``(fixed: bool, reason: str)``. On success the op is appended to
    ``change_shells[idx]["_extra_ops"]`` and the change diff / same_run note are
    surfaced; ``new_code`` (the symbol body) is left completely untouched.
    """
    if not anchor or not insert:
        return (False, "missing_fields")
    _file_content = change_shells[idx].get("file_content") or ""
    _count = _file_content.count(anchor)
    if _count == 0:
        return (False, "anchor_not_found")
    if _count > 1:
        return (False, f"anchor_ambiguous_{_count}_occurrences")

    # A later round that re-sends a function an earlier round already inserted
    # is a REWRITE of it. Drop the earlier copy first, or both ship and the
    # reviewer keeps blocking on the old one (sandbox S6, two rounds).
    _supersede_correction_insertions(change_shells[idx], _top_level_names(insert))

    _op = {"find": anchor, "replace": anchor + "\n" + insert}
    change_shells[idx].setdefault("_extra_ops", []).append(_op)

    # Surface the companion insertion in the change diff (mirror Path 2b).
    _diff_text = ""
    try:
        _diff_text = (
            "\n"
            + _make_diff(
                anchor, anchor + "\n" + insert,
                f"{change_shells[idx]['symbol'].name} (file-level insertion companion)"
            )
        )
        change_shells[idx]["diff"] = (change_shells[idx].get("diff") or "") + _diff_text
    except Exception:
        _diff_text = ""

    # Make re-QA aware the companion insertion ships with this change (so it
    # does not re-block on the same missing import it just added). The reviewer
    # must read the WHOLE insert: when the builder's fix lives here (e.g. a
    # corrected function), a truncated note hides the fixed line and re-review
    # judges code it cannot see. 8000 chars fits a whole corrected
    # function and is still bounded for prompt size.
    _note_text = ""
    try:
        _note_text = (
            "\n  \u2022 [file-level insertion companion in "
            + f"{change_shells[idx]['filename']}] applied together with this change:\n"
            + "    AFTER ANCHOR: " + anchor[:300].replace("\n", "\n    ") + "\n"
            + "    INSERT:       " + fit(insert, label="the inserted block", budget=60_000, recover="").replace("\n", "\n    ")
        )
        change_shells[idx]["same_run"] = (change_shells[idx].get("same_run") or "") + _note_text
    except Exception:
        _note_text = ""

    # Remember what this insertion added so a later round can replace it.
    change_shells[idx].setdefault("_corr_inserts", []).append({
        "op": _op,
        "names": _top_level_names(insert),
        "diff_text": _diff_text,
        "note_text": _note_text,
    })

    return (True, "ok")


# Top-level definitions only (column 0): a nested helper that happens to share a
# name with another insert's helper must not make them look like the same code.
_TOP_LEVEL_DEF = re.compile(
    r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?"
    r"(?:def|class|function|const|let|var)\s+([A-Za-z_$][\w$]*)",
    re.M,
)


def _top_level_names(code: str) -> set:
    return set(_TOP_LEVEL_DEF.findall(code or ""))


def _supersede_correction_insertions(change_shell: dict, new_names: set, find: str = "") -> list:
    """Remove earlier CORRECTION ops that the new correction rewrites.

    An earlier op is replaced when it defines any of ``new_names`` (an insert
    re-sending the same function) or when it replaced the same ``find`` text
    (a file-level replacement re-targeting the same lines).

    Only ops queued by an earlier correction round are candidates (the original
    edit's own ops are never touched). An insertion with no top-level
    definition, such as an import line, is never replaced: nothing says a new
    insert rewrites it. Returns the removed records.
    """
    if not new_names and not find:
        return []
    removed = []
    keep = []
    for rec in change_shell.get("_corr_inserts") or []:
        if (rec.get("names") and rec["names"] & new_names) or (find and rec.get("find") == find):
            removed.append(rec)
        else:
            keep.append(rec)
    if not removed:
        return []
    for rec in removed:
        ops = change_shell.get("_extra_ops") or []
        change_shell["_extra_ops"] = [o for o in ops if o is not rec["op"]]
        for key, text_key in (("diff", "diff_text"), ("same_run", "note_text")):
            text = rec.get(text_key) or ""
            current = change_shell.get(key) or ""
            if text and text in current:
                change_shell[key] = current.replace(text, "", 1)
    change_shell["_corr_inserts"] = keep
    _dlog("correction_insert_superseded",
          symbol=getattr(change_shell.get("symbol"), "name", ""),
          replaced=[sorted(r.get("names") or []) for r in removed],
          new_names=sorted(new_names))
    return removed
