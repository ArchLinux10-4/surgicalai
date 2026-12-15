"""
Regression test: the QA-retry correction applier must honor the
edit_start_line/edit_end_line + new_code format, not just old_code/new_code
snippets and full-symbol replacement.

Root cause (fixed): Claude's correction prompt explicitly allows THREE
response shapes for a fix: (1) windowed new_code (large symbols only),
(2) old_code + new_code (verbatim snippet match), (3) plain
edit_start_line/edit_end_line + new_code (absolute file line numbers --
the SAME "Option B" format already supported end-to-end on the main
resolution path via `_apply_snippet_by_lines`, see services/pipeline.py
~line 4432 and its call site ~line 17674). Before this fix, the
QA-retry correction applier only read `new_code` and `old_code` out of
the parsed correction JSON -- it silently ignored edit_start_line/
edit_end_line entirely. A correction using shape (3) fell straight
through to the full-symbol-replacement path (Path 3), which correctly
fragment-rejected the small snippet as "too small to be the whole
symbol" and the legitimate fix was discarded.

Evidence: session 29fba21b -- ExportDropdown.jsx correction round 1
returned edit_start_line/edit_end_line/new_code, was fragment-rejected
(`qa_retry_correction_fragment_rejected`), and the broken
duplicate-propTypes file shipped anyway (`verdict: blocked, score: 2`,
advisory-only ship). A later re-run of the identical prompt happened to
get old_code/new_code back instead, which Path 2 handled, and the fix
shipped (`score: 9`). Same bug, pure luck of response format.

Contract under test: the correction applier must extract
edit_start_line/edit_end_line from the parsed correction, and must call
_apply_snippet_by_lines for the un-windowed case BEFORE falling through
to the full-replacement fragment check.
"""
from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import ast
import pathlib

# _SRC_PATH migrated — use pipeline_source()
_SRC = pipeline_source()


def test_corrected_edit_start_end_line_are_extracted_from_parsed_correction():
    assert 'corrected_edit_start_line = edit_data.get("edit_start_line")' in _SRC, (
        "correction applier must extract edit_start_line out of the parsed "
        "correction JSON (it previously only read new_code/old_code)"
    )
    assert 'corrected_edit_end_line   = edit_data.get("edit_end_line")' in _SRC, (
        "correction applier must extract edit_end_line out of the parsed "
        "correction JSON (it previously only read new_code/old_code)"
    )


# The correction applier in natural_pipeline wires Path L through the pure
# helpers `should_try_path_l_linesplice` (gate) and `_apply_correction_line_splice`
# (a thin wrapper over `_apply_snippet_by_lines`). Gate/helper behavior is also
# covered in test_path_l_windowed_fallthrough.py; here we pin that the
# QA-retry correction applier actually USES them, in the right order, with the
# fragment safety net.

from services.pipeline import (  # noqa: E402
    _apply_correction_line_splice,
    should_try_path_l_linesplice,
)


def _call_name(node):
    if isinstance(node, ast.Call):
        f = node.func
        return getattr(f, "id", None) or getattr(f, "attr", None)
    return None


def _path_l_if():
    """The `if should_try_path_l_linesplice(...):` block in the correction applier."""
    hits = [
        n for n in ast.walk(ast.parse(_SRC))
        if isinstance(n, ast.If) and _call_name(n.test) == "should_try_path_l_linesplice"
    ]
    assert len(hits) == 1, f"expected exactly one Path L gate in the pipeline, found {len(hits)}"
    return hits[0]


def _calls_in(node, name):
    return [n for n in ast.walk(node) if _call_name(n) == name]


def test_linesplice_path_calls_line_splice_helper_with_symbol_start():
    blk = _path_l_if()
    calls = _calls_in(blk, "_apply_correction_line_splice")
    assert len(calls) == 1, "Path L must apply the splice via _apply_correction_line_splice"
    arg_srcs = [ast.unparse(a) for a in calls[0].args]
    # (symbol code, symbol's absolute start line, start, end, new_code)
    assert arg_srcs[0] == "_sym_code"
    assert arg_srcs[1] == "_sym_abs_start"
    assert arg_srcs[-1] == "corrected_code"
    # The symbol's absolute start line must come from the real symbol.
    assigns = [
        n for n in ast.walk(blk)
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "_sym_abs_start" for t in n.targets)
    ]
    assert assigns and "start_line" in ast.unparse(assigns[0].value)


def test_line_splice_helper_delegates_to_apply_snippet_by_lines():
    # Real behavior: absolute file numbering with a symbol starting at line 10.
    sym = "function f() {\n  a();\n  b();\n  c();\n}\n"
    full, ok, reason, mode = _apply_correction_line_splice(sym, 10, 12, 12, "  B();\n")
    assert ok and mode == "absolute_file"
    assert full == "function f() {\n  a();\n  B();\n  c();\n}\n"
    assert reason.startswith("line-number-splice:12-12")


def test_linesplice_path_is_gated_to_unwindowed_corrections_only():
    # The applier must feed the gate the facts that make it un-windowed-only,
    # and the gate itself must enforce the documented contract.
    blk = _path_l_if()
    kw = {k.arg: ast.unparse(k.value) for k in blk.test.keywords}
    assert kw["accepted"] == "accepted"
    assert kw["has_new_code"] == "bool(corrected_code)"
    assert kw["has_old_code"] == "bool(corrected_old)"
    assert "corrected_edit_start_line" in kw["has_edit_lines"]
    assert "corrected_edit_end_line" in kw["has_edit_lines"]
    assert kw["windowed_attempted"] == "_windowed_path_attempted"
    base = dict(accepted=None, has_new_code=True, has_old_code=False,
                has_edit_lines=True, has_winfo=False, windowed_attempted=False)
    assert should_try_path_l_linesplice(**base) is True
    assert should_try_path_l_linesplice(**{**base, "accepted": "x"}) is False
    assert should_try_path_l_linesplice(**{**base, "has_old_code": True}) is False
    assert should_try_path_l_linesplice(**{**base, "has_edit_lines": False}) is False
    assert should_try_path_l_linesplice(**{**base, "has_winfo": True}) is False


def test_linesplice_path_appears_before_path_2_old_code_splice():
    ls_idx = _SRC.index("# ── Path L: edit_start_line/edit_end_line splice")
    path2_idx = _SRC.index("# ── Path 2: old_code/new_code snippet splice (fallback) ──")
    assert ls_idx < path2_idx, (
        "Path L (line-splice) must be attempted before Path 2 falls through "
        "to old_code/new_code matching, per the documented priority order"
    )
    # And the gate statement itself sits between the two markers.
    gate_src = _SRC[ls_idx:path2_idx]
    assert "should_try_path_l_linesplice(" in gate_src


def test_linesplice_path_fragment_checks_its_result_before_accepting():
    # The spliced result must still go through _fragment_reason before
    # being accepted -- a valid-looking line range against a stale/mismatched
    # symbol snapshot could still produce garbage.
    blk = _path_l_if()
    accept_sites = [
        n for n in ast.walk(blk)
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "accepted" for t in n.targets)
    ]
    assert len(accept_sites) == 1, "Path L must have exactly one acceptance site"
    frag_calls = _calls_in(blk, "_fragment_reason")
    assert len(frag_calls) == 1
    assert [ast.unparse(a) for a in frag_calls[0].args] == ["_sym_code", "_ls_full"]
    frag_var = next(
        n.targets[0].id for n in ast.walk(blk)
        if isinstance(n, ast.Assign) and n.value is frag_calls[0]
    )
    # The acceptance must be guarded by `if <frag_var> is None:`.
    guards = [
        n for n in ast.walk(blk)
        if isinstance(n, ast.If) and ast.unparse(n.test) == f"{frag_var} is None"
        and accept_sites[0] in list(ast.walk(n))
    ]
    assert guards, "accepted = <spliced result> must only run when the fragment check passes"


def test_linesplice_path_falls_through_on_bounds_failure_not_raise():
    # Real behavior: out-of-bounds lines make the helper report failure (None, False)
    # instead of raising or returning garbage...
    sym = "function f() {\n  a();\n}\n"
    full, ok, reason, _mode = _apply_correction_line_splice(sym, 1, 500, 501, "x\n")
    assert full is None and ok is False and reason
    # ...and the applier logs it without accepting: the only `accepted = ...`
    # in the Path L block is behind the `_ls_ok` / fragment checks.
    blk = _path_l_if()
    assert any(
        isinstance(n, ast.Constant) and n.value == "correction_linesplice_bounds_failed"
        for n in ast.walk(blk)
    )
    ok_guards = [
        n for n in ast.walk(blk)
        if isinstance(n, ast.If) and ast.unparse(n.test) == "_ls_ok"
    ]
    assert ok_guards, "Path L must branch on the helper's ok flag"
    assert ok_guards[0].orelse, "the not-ok branch must log and fall through"
    assert not any(
        isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "accepted" for t in n.targets)
        for st in ok_guards[0].orelse for n in ast.walk(st)
    ), "bounds failure must not accept anything"
    assert not any(isinstance(n, ast.Raise) for n in ast.walk(blk)), (
        "Path L must fall through to Path 2/3 on failure, not raise"
    )


def test_pipeline_module_still_parses():
    # Byte-level sanity: the whole file must still be valid Python after
    # this surgical insertion.
    ast.parse(_SRC)
