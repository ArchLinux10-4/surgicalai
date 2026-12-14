"""A plan step that names several places in one big symbol gets all of them.

Session f8f0e6bf (Landing page "supported models" section, gpt-6.2-sol).
Plan step 2 was "After `MultiAgentShowcase`, render the ... section. Add Models
links to desktop and mobile navigation using `closeMobileMenu` ...": four places
in one 2000-line component. The step ran as ONE 300-line window and ONE edit.

  1. The window was placed by the densest run of generic words ("claude",
     "section"), 600 lines from both `MultiAgentShowcase` and the nav.
  2. The symbol map was the ORIGINAL file's, though step 1 had already grown the
     file by 39 lines, so every window was off by that much.
  3. The model wrote the only place it could see (a data array), the step was
     logged ``plan_execute_success``, and the JSX that reads the array was never
     written. QA: "explicitly partial". The heal loop cannot write a section
     nobody wrote.

Real ``run_natural_pipeline_stream`` for the loop tests; only the models are
scripted.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import pipeline  # noqa: E402
from services.pipeline.plan_window import (  # noqa: E402
    apply_plan_edit_to_content,
    compute_plan_execute_window,
    parse_plan_followup_verdict,
)
from services.plan_artifact import (  # noqa: E402
    forced_edit_plan_from_run,
    persist_plan_from_assistant_text,
)
from tests.loop_harness import _run, _text_events  # noqa: E402


# ── window placement ────────────────────────────────────────────────────────

def _big_component():
    """700-line symbol. "section" is on every 5th line; two rare anchors."""
    body = []
    for i in range(700):
        body.append(f"  const x{i} = 'section {i}';" if i % 5 == 0 else f"  const y{i} = {i};")
    body[120] = "  const closeMobileMenu = () => setOpen(false);"
    body[560] = "  <MultiAgentShowcase />"
    return ["function Big() {"] + body + ["}"]


def test_a_rare_named_anchor_beats_a_crowd_of_generic_words():
    lines = _big_component()
    desc = "After `MultiAgentShowcase`, render the section"
    win = compute_plan_execute_window(lines, 1, len(lines), desc)
    anchor_line = 562  # 1-based
    assert win["ws"] < anchor_line <= win["we"], win


def test_each_part_of_a_step_finds_its_own_site():
    lines = _big_component()
    a = compute_plan_execute_window(lines, 1, len(lines), "Render it after `MultiAgentShowcase`")
    b = compute_plan_execute_window(lines, 1, len(lines), "Call `closeMobileMenu` from the link")
    assert a["ws"] < 562 <= a["we"]
    assert b["ws"] < 122 <= b["we"]


def test_small_symbol_window_is_unchanged():
    lines = [f"line {i}" for i in range(100)]
    win = compute_plan_execute_window(lines, 10, 60, "anything")
    assert win["reason"] == "full_symbol" and win["capped"] is False


# ── the pure helpers ────────────────────────────────────────────────────────

def test_verdict_complete_means_no_followup():
    assert parse_plan_followup_verdict('{"complete": true}') == []


@pytest.mark.parametrize("text", ["", "no json here", "{broken", '{"remaining": ["x"]}', "[]"])
def test_a_judge_that_cannot_answer_never_triggers_edits(text):
    assert parse_plan_followup_verdict(text) == []


def test_verdict_lists_remaining_parts_capped_and_deduped():
    text = 'Sure.\n{"complete": false, "remaining": [{"what": "A"}, {"what": "A"}, {"what": "B"}, {"what": "C"}, {"what": "D"}]}'
    assert parse_plan_followup_verdict(text) == ["A", "B", "C"]


def test_apply_plan_edit_exact_match_only():
    raw = json.dumps({"old_code": "a = 1", "new_code": "a = 2"})
    assert apply_plan_edit_to_content(raw, "x\na = 1\ny")[0] == "x\na = 2\ny"
    assert apply_plan_edit_to_content(raw, "x\ny")[0] is None
    assert apply_plan_edit_to_content(json.dumps({"new_code": "z"}), "x")[0] is None
    assert apply_plan_edit_to_content("not json", "x")[0] is None


# ── the real loop ───────────────────────────────────────────────────────────

SRC_LINES = ["def big():"]
for _i in range(700):
    SRC_LINES.append(f"    v{_i} = {_i}")
SRC_LINES[40] = "    marker_a = 1  # SITE_A"
SRC_LINES[600] = "    marker_b = 2  # SITE_B"
SRC = "\n".join(SRC_LINES) + "\n    return v0\n"

DESC = "Add `alpha_flag` next to `SITE_A` and read it next to `SITE_B`"

PLAN = f"""Do both.

```implementation_plan
{{"steps": [
  {{"filename": "big.py", "symbol": "big", "description": "{DESC}"}}
]}}
```
"""

FILES = [{"id": "f-big", "filename": "big.py", "content": SRC, "language": "python", "file_type": "code"}]


def _edit(old, new, description="edit"):
    return _text_events("<surgical_edit>" + json.dumps({
        "filename": "big.py", "symbol": "big", "description": description,
        "old_code": old, "new_code": new,
    }) + "</surgical_edit>")


def _verdict(obj):
    return _text_events(json.dumps(obj))


def _first_edit():
    return _edit("    marker_a = 1  # SITE_A", "    marker_a = 1  # SITE_A\n    alpha_flag = True")


def _second_edit():
    return _edit("    marker_b = 2  # SITE_B", "    marker_b = 2  # SITE_B\n    use(alpha_flag)")


REMAINING = {"complete": False, "remaining": [{"what": "Read `alpha_flag` next to `SITE_B`"}]}


async def _safe_qa(**_kw):
    return {
        "verdict": "safe", "qa_score": 9, "summary": "ok", "import_issues": [],
        "downstream_risks": [], "type_errors": [], "plan_deviation": "", "risk_verdicts": [],
    }


@pytest.fixture()
def plan_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "followup.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (sid, "t", "user-a"))
        conn.commit()
    return sid


def _run_plan(monkeypatch, plan_db, rounds, settings=None):
    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    ev = persist_plan_from_assistant_text(plan_db, PLAN)
    steps = forced_edit_plan_from_run(plan_db, ev["run_id"])
    logs: list = []
    st = {"qa_enabled": "0", "qa_auto_fix_rounds": "0"}
    st.update(settings or {})
    client, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.", rounds,
        logs=logs, session_files=[dict(f) for f in FILES], session_id=plan_db,
        user_id="user-a", forced_edit_plan=steps, plan_run_id=ev["run_id"], settings=st,
    ))
    return client, events, logs


def _card_code(events) -> str:
    cards = [json.loads(e["content"]) for e in events if e.get("type") == "smart_result"]
    assert cards, [e.get("type") for e in events]
    out = []
    for fd in cards[-1]["changes_by_file"].values():
        for ch in fd["changes"]:
            out.append(ch.get("new_code") or "")
            for op in ch.get("operations") or []:
                out.append(str(op.get("replace") or op.get("new_code") or ""))
    return "\n".join(out)


def _names(logs):
    return [n for n, _ in logs]


def test_the_part_the_first_edit_missed_is_written_and_reaches_the_card(monkeypatch, plan_db):
    client, events, logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict(REMAINING), _second_edit()])

    code = _card_code(events)
    assert "alpha_flag = True" in code
    assert "use(alpha_flag)" in code, "the second site was never edited"
    assert "plan_followup_applied" in _names(logs)
    assert len(client.messages.calls) == 3  # step, judge, one follow-up pass


def test_the_follow_up_window_is_placed_at_the_missed_site(monkeypatch, plan_db):
    client, _events, _logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict(REMAINING), _second_edit()])

    shown = json.dumps(client.messages.calls[2]["messages"])
    assert "SITE_B" in shown
    assert "# SITE_A" not in shown or "alpha_flag = True" in shown  # file shown is the running one


def test_a_complete_step_costs_one_judge_call_and_nothing_else(monkeypatch, plan_db):
    client, events, logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict({"complete": True})])

    assert len(client.messages.calls) == 2
    assert "plan_followup_applied" not in _names(logs)
    assert "alpha_flag = True" in _card_code(events)


def test_a_failed_follow_up_pass_leaves_the_first_edit_intact(monkeypatch, plan_db):
    # Follow-up edit's old_code is not in the file: dropped, never guessed.
    bad = _edit("    this line does not exist", "    nope")
    _client, events, logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict(REMAINING), bad])

    assert "plan_followup_not_applicable" in _names(logs)
    code = _card_code(events)
    assert "alpha_flag = True" in code
    assert "nope" not in code


def test_kill_switch_restores_one_window_one_block(monkeypatch, plan_db):
    client, _events, logs = _run_plan(
        monkeypatch, plan_db, [_first_edit()], settings={"plan_step_followup": "false"})

    assert len(client.messages.calls) == 1
    assert "plan_followup_verdict" not in _names(logs)


def test_the_symbol_map_is_refreshed_after_an_earlier_step_grew_the_file(monkeypatch, plan_db):
    # Two steps, two symbols, one file. Step 1 grows the file, so step 2's
    # symbol (further down) must be located in the running text, not the original.
    # (Two steps on the SAME big symbol are merged into one pass elsewhere.)
    two = SRC + "\n\ndef big2():\n" + "\n".join(f"    w{i} = {i}" for i in range(400)) + "\n    marker_c = 3  # SITE_C\n    return w0\n"
    plan = """Do both.

```implementation_plan
{"steps": [
  {"filename": "big.py", "symbol": "big", "description": "Add `alpha_flag` next to `SITE_A`"},
  {"filename": "big.py", "symbol": "big2", "description": "Use it next to `SITE_C`"}
]}
```
"""
    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    ev = persist_plan_from_assistant_text(plan_db, plan)
    steps = forced_edit_plan_from_run(plan_db, ev["run_id"])
    second = _text_events("<surgical_edit>" + json.dumps({
        "filename": "big.py", "symbol": "big2", "description": "use",
        "old_code": "    marker_c = 3  # SITE_C", "new_code": "    marker_c = 3  # SITE_C\n    use(alpha_flag)",
    }) + "</surgical_edit>")
    logs: list = []
    asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.",
        [_first_edit(), _verdict({"complete": True}), second, _verdict({"complete": True})],
        logs=logs, session_files=[{**FILES[0], "content": two}], session_id=plan_db,
        user_id="user-a", forced_edit_plan=steps, plan_run_id=ev["run_id"],
        settings={"qa_enabled": "0", "qa_auto_fix_rounds": "0"},
    ))
    refreshed = [kw for n, kw in logs if n == "plan_symbol_map_refreshed"]
    assert len(refreshed) == 1, [n for n in _names(logs) if "plan" in n]
    assert refreshed[0]["running_lines"] == refreshed[0]["original_lines"] + 1
