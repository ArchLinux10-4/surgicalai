"""check_summary: failing-line extraction and the run note."""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.check_summary import (  # noqa: E402
    MAX_FAIL_LINES, MAX_LINE_CHARS, MAX_NOTE_CHARS, describe_run, failure_lines,
)

PYTEST = """\
============ FAILURES ============
_____ test_add _____
    def test_add():
>       assert add(1, 2) == 4
E       assert 3 == 4
tests/test_math.py:4: AssertionError
=========== short test summary info ===========
FAILED tests/test_math.py::test_add - assert 3 == 4
1 failed, 9 passed in 0.12s
"""

JEST = """\
 FAIL  src/a.test.ts
  ● adds numbers
    expect(received).toBe(expected)
Tests: 1 failed, 4 passed, 5 total
"""

TSC = "src/a.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
ESLINT = "/p/a.js\n  12:5  error  'x' is defined but never used  no-unused-vars\n✖ 1 problem (1 error, 0 warnings)\n"
GO = "--- FAIL: TestAdd (0.00s)\n    add_test.go:9: got 3 want 4\nFAIL\n"
CARGO = "error[E0308]: mismatched types\ntest tests::add ... FAILED\n"


def test_pytest_failures_found():
    lines = failure_lines(PYTEST)
    assert "FAILED tests/test_math.py::test_add - assert 3 == 4" in lines
    assert any(ln.startswith("E ") for ln in lines)
    assert not any("passed in" in ln for ln in lines)


def test_other_runners_found():
    assert any("FAIL" in ln for ln in failure_lines(JEST))
    assert any("●" in ln for ln in failure_lines(JEST))
    assert failure_lines(TSC) and "TS2322" in failure_lines(TSC)[0]
    assert any("no-unused-vars" in ln for ln in failure_lines(ESLINT))
    assert any("--- FAIL" in ln for ln in failure_lines(GO))
    assert len(failure_lines(CARGO)) == 2


def test_failure_lines_are_deduped_and_capped():
    many = "\n".join(f"FAILED test_{i}" for i in range(100))
    assert len(failure_lines(many)) == MAX_FAIL_LINES
    assert failure_lines("FAILED x\nFAILED x\n") == ["FAILED x"]
    long_line = "FAILED " + "x" * 1000
    assert len(failure_lines(long_line)[0]) == MAX_LINE_CHARS


def test_passing_run_note_has_no_failure_block():
    note = describe_run(seq=2, exited=True, exit_code=0, duration_s=3.21, timeout_s=120, plain="ok\n9 passed\n")
    assert "finished with exit code 0 in 3.2s" in note
    assert "Failing lines" not in note
    assert "9 passed" in note


def test_failing_run_note_has_exit_code_and_failures():
    note = describe_run(seq=1, exited=True, exit_code=1, duration_s=41.2, timeout_s=120, plain=PYTEST)
    assert "FAILED with exit code 1 in 41.2s" in note
    assert "Failing lines:" in note
    assert "FAILED tests/test_math.py::test_add" in note
    assert "Untrusted process output" in note


def test_failing_run_without_known_pattern_still_shows_tail():
    note = describe_run(seq=1, exited=True, exit_code=2, duration_s=1, timeout_s=120, plain="boom\nbad thing\n")
    assert "exit code 2" in note
    assert "Failing lines" not in note
    assert "bad thing" in note


def test_timeout_note_says_still_running():
    note = describe_run(seq=3, exited=False, exit_code=None, duration_s=120, timeout_s=120, plain="step 1\nstep 2\n")
    assert "still running after 120.0s" in note
    assert "Read #3" in note
    assert "step 2" in note


def test_note_is_capped():
    plain = "\n".join(f"FAILED {'y' * 150} {i}" for i in range(500))
    note = describe_run(seq=1, exited=True, exit_code=1, duration_s=1, timeout_s=120, plain=plain, truncated=True)
    assert len(note) <= MAX_NOTE_CHARS


def test_negative_exit_code_is_a_failure():
    note = describe_run(seq=1, exited=True, exit_code=-9, duration_s=1, timeout_s=120, plain="")
    assert "FAILED with exit code -9" in note
