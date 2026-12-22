"""Emit-time dry run: only the proven contradictory class is blocked."""
from models.schemas import SurgicalChange
from services.emit_simulation import block_for_conflict, simulate_emit

LINE = "import { a, b, c } from './x'"
FILE = "import React from 'react'\n" + LINE + "\nexport const k = 1\n"


def _change(ops, old, new):
    return SurgicalChange(
        id="c1", description="d", diff="", original_code=old, new_code=new, operations=ops,
        symbol={"name": "imports", "symbol_type": "variable", "start_line": 2, "end_line": 2, "code": old},
    )


def test_clean_change_simulates_ok_and_returns_result():
    ch = _change([{"find": LINE, "replace": "import { a } from './x'"}], LINE, "import { a } from './x'")
    sim = simulate_emit(ch, "f.ts", FILE)
    assert sim["ok"] and "import { a } from './x'" in sim["after"]
    assert ch.applied is False  # the original is never touched


def test_contradictory_operations_report_atomic_failure_and_block():
    ops = [
        {"find": "import { a, b", "replace": "import { a"},
        {"find": "import { a, b, c } from './nowhere'", "replace": "x"},
    ]
    ch = _change(ops, LINE, "import { a } from './x'")
    sim = simulate_emit(ch, "f.ts", FILE)
    assert not sim["ok"] and sim["atomic"]
    block_for_conflict(ch)
    qa = ch.qa_result
    assert qa.verdict == "blocked" and qa.hard_blocked and qa.machine_verified
    assert "apply_conflict" in qa.block_sources


def test_no_source_text_is_skipped_not_failed():
    ch = _change([{"find": LINE, "replace": "x"}], LINE, "x")
    assert simulate_emit(ch, "f.ts", None)["skipped"]
