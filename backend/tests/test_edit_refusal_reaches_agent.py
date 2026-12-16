"""A refused edit must reach the agent that wrote it, and a dropped edit must be visible.

Session 73d118c3, the turns after "Find the deployment readme file and follow
the steps". The agent rebuilt a truncated `draw` function from `git diff` and
sent the repair as old_code/new_code. Four things went wrong:

1. The preflight gate called the same splice helper as the resolver, got a
   refusal (brace parity), dropped the reason, fell back to a raw text replace
   and reported "all clear". The agent never learned the edit would be refused.
2. After the loop the resolver refused it, and the retry went to a different
   model with a "symbols don't exist" prompt that did not contain the edit.
   It answered that it could not rebuild the code and produced nothing.
3. The agent had already told the user the fix was ready, so the user was
   told to apply an edit that no longer existed.
4. The partial-result card rendered nothing for a dropped edit.

The fixture below has the same shape as the real file: a function inside a
template literal, truncated after its first statements and running straight
into the code that follows it. A line-range version of the same repair, run
against the real file, made the failing test pass.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.ast_parser import ASTParser  # noqa: E402
from services.pipeline import (  # noqa: E402
    _build_symbol_correction,
    _brace_delta_reason,
    snippet_edit_refusal,
)
from services.plan_artifact import plain_skip_reason  # noqa: E402
from services.preflight import apply_edits_to_text, decide_preflight, parse_edit_block, run_preflight  # noqa: E402

FILENAME = "splash.mjs"

# `draw` opens a brace and never closes it: the next line is already `finish`.
BROKEN = (
    "export function introScript() {\n"
    "  return `(function(){\n"
    "const g=document.getElementById('c').getContext('2d');\n"
    "function draw(elapsed){\n"
    "const t=elapsed;\n"
    "g.setTransform(1,0,0,1,0,0);g.fillRect(0,0,9,9);let fold=t*2;glow(0,0,235,.13*fold);\n"
    "let done=false;function finish(){if(done)return;done=true;draw(1);status.classList.add('on')}\n"
    "Promise.all(img.map(i=>i.decode())).then(()=>{\n"
    "  finish();\n"
    "}).catch(finish);\n"
    "})();`\n"
    "}\n"
)
OLD = (
    "g.setTransform(1,0,0,1,0,0);g.fillRect(0,0,9,9);let fold=t*2;glow(0,0,235,.13*fold);\n"
    "let done=false;function finish(){if(done)return;done=true;draw(1);status.classList.add('on')}"
)
NEW = (
    "g.setTransform(1,0,0,1,0,0);g.fillRect(0,0,9,9);let fold=t*2;glow(0,0,235,.13*fold);\n"
    "g.fillText('SurgicalAI',0,0);\n"
    "}\n"
    "let done=false;function finish(){if(done)return;done=true;draw(1);status.classList.add('on')}"
)


def _maps():
    return {FILENAME: (ASTParser().parse(BROKEN, FILENAME), None)}


def _old_code_edit() -> str:
    return json.dumps({"filename": FILENAME, "symbol": "draw", "description": "repair",
                       "old_code": OLD, "new_code": NEW})


def test_the_repair_is_refused_by_the_resolver_helper():
    symbol = _maps()[FILENAME][0].symbols[0]
    updated, refusal = snippet_edit_refusal(symbol.code, OLD, NEW, FILENAME)
    assert updated is None
    assert refusal and "delimiter_parity" in refusal


def test_the_gate_tells_the_agent_instead_of_passing_the_edit():
    report = run_preflight([_old_code_edit()], [], _maps(), {FILENAME: BROKEN}, {})
    assert [p["check"] for p in report["problems"]] == ["edit_refused"]
    message = report["problems"][0]["message"]
    assert "delimiter_parity" in message
    assert "edit_start_line" in message and "edit_end_line" in message
    assert "lines 6-7" in message, "the agent should be given the absolute lines of its old_code"
    assert "NOT applied" in report["text"]


def test_enforce_mode_rejects_the_refused_block_so_the_agent_can_resend():
    raw = _old_code_edit()
    report = run_preflight([raw], [], _maps(), {FILENAME: BROKEN}, {})
    decision = decide_preflight(
        report, mode="enforce", rounds=0, over_budget=False, wants_edit=True,
        edit_blocks=[raw], new_files=[], stash={},
    )
    assert decision["action"] == "reject"
    assert decision["edit_blocks"] == []
    assert decision["dropped"] == [raw]


def test_the_line_range_resend_is_accepted():
    """The remedy the gate names must work."""
    edit = json.dumps({"filename": FILENAME, "symbol": "draw", "description": "repair",
                       "edit_start_line": 6, "edit_end_line": 7, "new_code": NEW})
    report = run_preflight([edit], [], _maps(), {FILENAME: BROKEN}, {})
    assert report["problems"] == []
    text, applied, skipped = apply_edits_to_text(
        BROKEN, [parse_edit_block(edit)], _maps(), FILENAME)
    assert applied and not skipped
    assert "g.fillText('SurgicalAI',0,0);\n}\nlet done=false" in text


def test_a_plain_anchor_miss_is_still_not_a_gate_failure():
    """Only structure refusals are reported. A failed match keeps its old behaviour."""
    edit = json.dumps({"filename": FILENAME, "symbol": "draw", "description": "x",
                       "old_code": "this text is not in the file", "new_code": "y"})
    report = run_preflight([edit], [], _maps(), {FILENAME: BROKEN}, {})
    assert report["problems"] == []
    assert report["skipped"]


def test_the_brace_guard_is_one_rule_for_the_gate_and_the_resolver():
    """The resolver's post-splice brace check now lives in one function."""
    reason = _brace_delta_reason("a {\n", "a {\n}\n}\n", "")
    assert reason and reason.startswith("brace_imbalance: your old_code had net 1")
    assert _brace_delta_reason("a {\n", "a {\n}\n}\n", "promoted_full_symbol:x") is None
    assert _brace_delta_reason("a {\n}\n", "b {\n}\n", "") is None


# ── The retry prompt ─────────────────────────────────────────────────────────

def _refused_item():
    symbol = _maps()[FILENAME][0].symbols[0]
    return {
        "filename": FILENAME, "symbol": "draw", "old_code": OLD, "new_code": NEW,
        "_snippet_reason": "delimiter_parity: brace net old=0 new=-1",
        "_symbol_code": symbol.code, "_symbol_start": symbol.start_line,
    }


def test_retry_prompt_shows_the_rejected_edit_and_does_not_say_symbols_are_missing():
    prompt = _build_symbol_correction([_refused_item()], {FILENAME: (_maps()[FILENAME][0], None)})
    assert "don't exist" not in prompt
    assert "The symbols exist" in prompt
    assert "YOUR REJECTED new_code" in prompt
    assert "g.fillText('SurgicalAI',0,0);" in prompt
    assert "YOUR REJECTED old_code" in prompt
    assert "Do not ask the user to confirm and do not request tools" in prompt


def test_retry_prompt_for_a_missing_symbol_is_unchanged():
    item = {"filename": FILENAME, "symbol": "nope", "new_code": "x", "old_code": ""}
    prompt = _build_symbol_correction([item], {FILENAME: (_maps()[FILENAME][0], None)})
    assert prompt.startswith("Some of the symbols you referenced don't exist")
    assert "YOUR REJECTED" not in prompt


def test_a_huge_rejected_edit_is_clipped():
    item = _refused_item()
    item["new_code"] = "x = 1\n" * 20000
    prompt = _build_symbol_correction([item], {FILENAME: (_maps()[FILENAME][0], None)})
    assert "[clipped]" in prompt
    assert len(prompt) < 60000


# ── What the user is told ────────────────────────────────────────────────────

def test_dropped_edit_reasons_are_plain_and_say_nothing_is_waiting():
    for code in ("correction_no_edit_produced", "correction_failed", "edit_anchor_unmatched"):
        text = plain_skip_reason({"filename": "splashIntro.mjs", "symbol": "draw", "reason": code})
        assert code not in text, f"raw internal code leaked for {code}"
        assert "`draw`" in text and "splashIntro.mjs" in text
        assert "nothing to apply" in text.lower()
