"""When a QA review sends a change back to the builder, and when it must not be softened.

Session 73d118c3, from the user's debug log:

* Turn 4. `draw` was truncated by a bad splice. The reviewer scored it 5 and named
  the truncation. The heal round "fixed" an unrelated constant, the re-review said
  2 ("same defect"), and the score-regression guard put it back to 5. Then
  `qa_companion_elevation` lifted it 5 -> 8 because a sibling edit in the same file
  scored 9, and the card said "safe". The outcome log said "healed".
* Turn 5. The reviewer gave a clean edit 7 with notes such as "the import is not
  visible, a companion edit probably adds it". 7 is "safe" on the reviewer's own scale
  (prompts.QA_SYSTEM), yet it started a second edit round that changed nothing useful.

Across the QA history readable on this machine, 4 of the 5 reviews scored exactly 7
were caveat-only. The one score-5 review was the real defect.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from qa_heal_harness import ScriptedReviewer, qa_result, run_heal_scenario, surgical_edit  # noqa: E402
from services.pipeline import companion_may_elevate, qa_needs_heal  # noqa: E402


# ── The rules, on the reviews from the real log ─────────────────────────────

CAVEAT_ONLY_7 = qa_result(
    "warning", 7, "Logic is sound, but two things outside this symbol could not be verified.",
    import_issues=["NEW CODE uses `Script`; confirm the import exists. A companion edit likely adds it."],
    downstream_risks=["The exact 3700 assertion depends on splashIntro.mjs exporting 3700."],
)
UNUSED_LOCAL_7 = qa_result(
    "warning", 7, "reviewRisks is destructured but never used.",
    type_errors=["reviewRisks is destructured but never used. May trip noUnusedLocals."],
)
TRUNCATED_5 = qa_result(
    "warning", 5, "NEW CODE ends after glow(...) with no closing brace.",
    plan_deviation="The new code ends after the second glow() call and has no closing brace.",
)


@pytest.mark.parametrize("review, expected", [
    (qa_result("blocked", 2, "x"), True),
    (qa_result("blocked", 9, "x"), True),
    (qa_result("warning", 5, "x"), True),
    (qa_result("warning", 6, "x"), True),
    (CAVEAT_ONLY_7, False),
    (UNUSED_LOCAL_7, True),
    (qa_result("warning", 7, "x", logic_errors=["wrong result"]), True),
    (qa_result("safe", 8, "x"), False),
    (qa_result("safe", 9, "x", downstream_risks=["a caller"]), False),
    ({"verdict": "safe"}, False),
    (None, False),
], ids=["blocked2", "blocked9", "warn5", "warn6", "caveat7", "unused7", "logic7", "safe8", "safe9", "no_score", "none"])
def test_qa_needs_heal(review, expected):
    assert qa_needs_heal(review) is expected


def test_companion_elevation_never_lifts_a_named_defect():
    assert companion_may_elevate(CAVEAT_ONLY_7) is True
    assert companion_may_elevate(TRUNCATED_5) is False, "a plan deviation is a defect"
    assert companion_may_elevate(qa_result("warning", 6, "x", logic_errors=["bad"])) is False
    assert companion_may_elevate(qa_result("warning", 6, "x", type_errors=["bad"])) is False


def test_companion_elevation_never_lifts_a_change_whose_heal_failed():
    assert companion_may_elevate(CAVEAT_ONLY_7, [{"accepted": True}]) is True
    assert companion_may_elevate(CAVEAT_ONLY_7, [{"accepted": False}]) is False
    assert companion_may_elevate(CAVEAT_ONLY_7, [{"accepted": True}, {"accepted": False}]) is False


# ── Through the real pipeline ───────────────────────────────────────────────

TWO_FUNCS = '''def alpha(x):
    return x + 1


def beta(x):
    return x * 2
'''
FILES = [{
    "id": "f-calc", "filename": "calc.py", "content": TWO_FUNCS,
    "language": "python", "file_type": "code",
}]
REQUEST = "Make alpha add two and make beta triple."


def _edits(beta_code: str) -> list:
    """One build-agent turn that edits two functions in the same file."""
    import json

    from qa_heal_harness import _text_events

    blocks = [
        {"filename": "calc.py", "symbol": "alpha", "description": "alpha",
         "new_code": "def alpha(x):\n    return x + 2\n"},
        {"filename": "calc.py", "symbol": "beta", "description": "beta", "new_code": beta_code},
    ]
    return _text_events(
        "\n".join("<surgical_edit>" + json.dumps(b) + "</surgical_edit>" for b in blocks)
    )


def _by_symbol(trace) -> dict:
    out = {}
    for data in (trace.final_card().get("changes_by_file") or {}).values():
        for change in data.get("changes") or []:
            sym = change.get("symbol")
            name = sym.get("name") if isinstance(sym, dict) else sym
            out[name] = change
    return out


@pytest.mark.asyncio
async def test_a_caveat_only_seven_does_not_spend_a_second_edit_round(monkeypatch):
    reviewer = ScriptedReviewer(lambda shown: CAVEAT_ONLY_7)
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=reviewer,
        rounds=[_edits("def beta(x):\n    return x * 3\n")],
    )
    assert len(t.builder_calls) == 1, "no fix call for notes the builder cannot act on"
    assert t.log("qa_heal_outcome") == []
    shown = _by_symbol(t)
    assert shown, t.final_card()
    for change in shown.values():
        qa = change["qa_result"]
        assert qa["qa_score"] == 7 and qa["verdict"] == "warning", "the note stays visible on the card"


@pytest.mark.asyncio
async def test_a_seven_that_names_a_logic_error_still_heals(monkeypatch):
    def rule(shown: str) -> dict:
        if "x * 4" in shown:
            return qa_result("warning", 7, "beta multiplies by 4, not 3.", logic_errors=["wrong factor"])
        return qa_result("safe", 9, "fine")

    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=ScriptedReviewer(rule),
        rounds=[
            _edits("def beta(x):\n    return x * 4\n"),
            surgical_edit(filename="calc.py", symbol="beta", description="fix",
                          new_code="def beta(x):\n    return x * 3\n"),
        ],
    )
    assert len(t.builder_calls) == 2
    (rec,) = t.log("qa_heal_outcome")
    assert rec["outcome"] == "healed"


@pytest.mark.asyncio
async def test_a_sibling_that_passed_does_not_hide_a_defect_the_heal_could_not_fix(monkeypatch):
    def rule(shown: str) -> dict:
        if "TRUNCATED" in shown:
            return qa_result("warning", 5, "beta is cut off.",
                             plan_deviation="beta ends without a return.")
        return qa_result("safe", 9, "fine")

    broken = "def beta(x):\n    # TRUNCATED\n"
    still_broken = "def beta(x):\n    # TRUNCATED again\n"
    t = await run_heal_scenario(
        monkeypatch, request=REQUEST, files=FILES, reviewer=ScriptedReviewer(rule),
        rounds=[
            _edits(broken),
            surgical_edit(filename="calc.py", symbol="beta", description="retry", new_code=still_broken),
        ],
    )
    changes = _by_symbol(t)
    beta = changes["beta"]["qa_result"]
    assert beta["qa_score"] <= 5, beta
    assert "companion-elevated" not in (beta.get("summary") or "")
    assert changes["alpha"]["qa_result"]["qa_score"] == 9
    assert not any(rec["outcome"] in ("healed", "elevated") for rec in t.log("qa_heal_outcome"))
