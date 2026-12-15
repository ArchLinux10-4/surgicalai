"""Write gate: block a new syntax error, allow an already-broken file."""

def test_check_write_cases():
    from services.write_gate import check_write

    assert check_write("a.py", "x = 1\n", "def f(:\n")
    assert check_write("a.py", "def f(:\n", "def f(:\n  pass") is None
    assert check_write("a.py", "x = 1\n", "y = undefined_name\n") is None
    assert check_write("a.json", '{"a": 1}\n', "{")
    # Default write_gate_js is shadow: report via syntax_notes, do not hold.
    assert check_write("a.ts", "const x = 1\n", "const =\n") is None


def test_dangling_block_is_a_syntax_error():
    from services.write_gate import check_write

    ok = "def build():\n    if repo_enabled:\n        return []\n    return tools\n"
    broken = "def build():\n    if repo_enabled:\n"
    assert check_write("x.py", ok, broken)


def test_syntax_reason_is_retryable_and_not_a_concurrent_edit():
    from services.build_supervisor import APPLY_FAIL_REASON, _drop_held_changes, _fail_reason
    from services.plan_artifact import compute_plan_coverage, is_retryable_reason

    reason = _fail_reason({
        "code": "syntax_check_failed",
        "detail": "x.py line 1 SyntaxError: invalid syntax",
    })
    assert reason != APPLY_FAIL_REASON
    assert is_retryable_reason(reason)
    assert is_retryable_reason("Not written: it would leave a syntax error (x).")

    parsed = {
        "changes_by_file": {
            "a.py": {
                "filename": "a.py",
                "changes": [{"id": "c1", "symbol": {"name": "f"}}],
            },
        },
    }
    apply_out = {"failed": [{
        "change_id": "c1", "filename": "a.py", "symbol": "f",
        "code": "syntax_check_failed", "detail": "bad",
    }]}
    _drop_held_changes(parsed, apply_out)
    parsed["skipped_changes"] = [{
        "filename": "a.py", "symbol": "f", "reason": reason,
    }]
    cov = compute_plan_coverage(
        [{"filename": "a.py", "symbol": "f"}],
        parsed,
    )
    assert {"filename": "a.py", "symbol": "f"} not in cov["covered"]
    assert cov["pending"]
