"""
Regression guard for the natural-pipeline QA false-positive.

Root cause (fixed): run_natural_pipeline_stream's first QA round passed the
WHOLE intermediate file as `original_code` while `new_code` was a single
symbol. QA's completeness check (#1) then reported every other symbol as
"dropped", blocking correct surgical edits at 1-2/10.

Contract under test (scoped to the natural pipeline): every run_qa_agent(...)
call inside run_natural_pipeline_stream must pass a SYMBOL-LEVEL value as
original_code (it must reference `symbol`), so it stays apples-to-apples with
new_code (always a single symbol on this path). We also assert the dead
whole-file intermediate machinery is gone so it cannot be re-wired into the bug.

Other QA call sites are intentionally out of scope: the smart pipeline's
direct-rewrite path legitimately compares full-file vs full-file.
"""
from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import ast
import pathlib

# PIPELINE migrated — use pipeline_source()


def _natural_fn(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and \
                node.name == "run_natural_pipeline_stream":
            return node
    raise AssertionError("run_natural_pipeline_stream not found")


def _arg_source(call, name, src):
    for kw in call.keywords:
        if kw.arg == name:
            return ast.get_source_segment(src, kw.value)
    return None


def _natural_qa_calls():
    src = pipeline_source()
    tree = ast.parse(src)
    fn = _natural_fn(tree)
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            fname = getattr(f, "id", None) or getattr(f, "attr", None)
            if fname == "run_qa_agent":
                out.append((node, _arg_source(node, "original_code", src)))
    return out


def _is_scoped_qa_original(orig: str) -> bool:
    """Either the per-change `["qa_original_content"]` snapshot, or a direct
    `<...symbol...>.code` value (e.g. `change_shells[idx]["symbol"].code`)."""
    o = (orig or "").replace(" ", "")
    return o.endswith('["qa_original_content"]') or ("symbol" in o and o.endswith(".code"))


def test_natural_pipeline_qa_calls_are_symbol_level():
    """Every QA call must receive the per-change `qa_original_content` snapshot
    (never a raw whole-file value), and that snapshot must be symbol-scoped
    whenever the symbol's own text is still verbatim in the file.

    History: the original fix (585a06d) deleted the whole-file intermediate
    snapshot machinery outright. 4a2e403 deliberately reintroduced
    `qa_original_content` -- scoped to `symbol.code` when verbatim, whole
    intermediate file only when a prior same-run change already rewrote that
    span (cross-change ordering). So the contract is no longer "the name must
    not exist", it is "QA never sees an unscoped whole file when it could see
    the symbol"."""
    src = pipeline_source()
    calls = _natural_qa_calls()
    # First round + retry round = at least two QA call sites.
    assert len(calls) >= 2, f"expected >=2 run_qa_agent calls, found {len(calls)}"
    for node, orig in calls:
        assert orig is not None, f"run_qa_agent at line {node.lineno} missing original_code"
        assert _is_scoped_qa_original(orig), (
            f"run_qa_agent at line {node.lineno} passes original_code={orig!r}; it "
            "must be the scoped change_shells[...]['qa_original_content'] snapshot "
            "or the symbol's own .code, not a raw whole-file value (would falsely flag every other symbol as dropped)"
        )
        for forbidden in ("_intermediate", "file_content"):
            assert forbidden not in orig, (
                f"run_qa_agent at line {node.lineno} uses whole-file original_code ({forbidden!r})"
            )

    # The snapshot's only possible values: the symbol (guarded by "still verbatim
    # in the file") or, as the documented fallback, the intermediate file.
    fn = _natural_fn(ast.parse(src))
    assigns = [
        n for n in ast.walk(fn)
        if isinstance(n, ast.Assign)
        and any(getattr(t, "id", None) == "qa_original_content" for t in n.targets)
    ]
    assert sorted(ast.unparse(a.value) for a in assigns) == ["_qa_intermediate", "symbol.code"]
    scoped = next(a for a in assigns if ast.unparse(a.value) == "symbol.code")
    guard = next(
        n for n in ast.walk(fn)
        if isinstance(n, ast.If) and scoped in n.body
    )
    assert ast.unparse(guard.test) == "symbol.code and symbol.code in _qa_intermediate", (
        "symbol-scoped QA snapshot must be used whenever the symbol is still verbatim in the file"
    )


if __name__ == "__main__":
    test_natural_pipeline_qa_calls_are_symbol_level()
    print("ALL TESTS PASSED")
