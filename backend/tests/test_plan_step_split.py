"""A plan step that names several places gets all of them, on every provider.

Session 7ece0955 (26-step Build, GPT executor). Step 9 named five places in one big
symbol. The editor answered with a block that said "No edit applied. This change requires
separate edits ... please allow multiple replacement hunks" and wrote nothing. The Build
held the step as unwritable, twice.

  1. The only multi-place mechanism (``_plan_step_followups``) was Claude-only
     (``aclient is not None``). A GPT or Grok executor got one window and one block.
  2. The mechanism started only AFTER a first edit applied, so a refusal got nothing.

These tests run the real ``run_natural_pipeline_stream`` with only the models scripted.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import types
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import pipeline  # noqa: E402
from services.pipeline.plan_window import (  # noqa: E402
    PLAN_DECOMPOSE_MAX_PARTS,
    parse_plan_followup_verdict,
    parse_plan_step_refusal,
)
from services.plan_artifact import (  # noqa: E402
    forced_edit_plan_from_run,
    persist_plan_from_assistant_text,
)
from tests.loop_harness import _FakeOAIClient, _run, _text_events  # noqa: E402


# ── the pure helpers ───────────────────────────────────────────────────────

REFUSAL = {
    "filename": "big.py", "symbol": "big",
    "description": "No edit applied. This change requires separate edits to the reader and the parser.",
    "new_code": "",
}


def test_a_block_that_says_why_and_changes_nothing_is_a_refusal():
    assert parse_plan_step_refusal(json.dumps(REFUSAL)).startswith("No edit applied.")


@pytest.mark.parametrize("block", [
    {**REFUSAL, "new_code": "x = 1"},                                        # has code
    {**REFUSAL, "old_code": "a = 1"},                                        # an anchored deletion
    {**REFUSAL, "edit_start_line": 4, "edit_end_line": 4},                   # a line-range deletion
    {**REFUSAL, "operations": [{"find": "a", "replace": ""}]},               # structured edit
    {**REFUSAL, "file_level_anchor": "import os", "file_level_insert": "x"}, # file-level insert
    {**REFUSAL, "description": ""},                                          # says nothing
    {"filename": "big.py", "symbol": "big", "new_code": ""},                 # no reason either
])
def test_anything_that_could_carry_a_change_is_never_a_refusal(block):
    assert parse_plan_step_refusal(json.dumps(block)) == ""


@pytest.mark.parametrize("raw", [None, "", "   ", "not json", "[1, 2]", '{"description": "x", "new_code": ""',
                                 "<filename>a</filename><description>no</description>"])
def test_unreadable_blocks_are_left_to_the_normal_path(raw):
    assert parse_plan_step_refusal(raw) == ""


def test_a_declined_step_may_list_more_places_than_a_completeness_check():
    text = json.dumps({"complete": False, "remaining": [{"what": f"part {i}"} for i in range(9)]})
    assert len(parse_plan_followup_verdict(text)) == 3
    assert len(parse_plan_followup_verdict(text, max_parts=PLAN_DECOMPOSE_MAX_PARTS)) == PLAN_DECOMPOSE_MAX_PARTS == 6


# ── fixtures: one 700-line symbol with two sites ───────────────────────────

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

PART_A = "Add `alpha_flag` next to `SITE_A`"
PART_B = "Read `alpha_flag` next to `SITE_B`"
EDIT_A = {"filename": "big.py", "symbol": "big", "description": "a",
          "old_code": "    marker_a = 1  # SITE_A", "new_code": "    marker_a = 1  # SITE_A\n    alpha_flag = True"}
EDIT_B = {"filename": "big.py", "symbol": "big", "description": "b",
          "old_code": "    marker_b = 2  # SITE_B", "new_code": "    marker_b = 2  # SITE_B\n    use(alpha_flag)"}
EDIT_BAD = {"filename": "big.py", "symbol": "big", "description": "x",
            "old_code": "    this line does not exist", "new_code": "    nope"}


def _block(obj) -> str:
    return "<surgical_edit>" + json.dumps(obj) + "</surgical_edit>"


def _parts(*what) -> str:
    return json.dumps({"complete": False, "remaining": [{"what": w} for w in what]})


COMPLETE = json.dumps({"complete": True})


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
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "split.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (sid, "t", "user-a"))
        conn.commit()
    return sid


def _plan_args(monkeypatch, plan_db, settings):
    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    ev = persist_plan_from_assistant_text(plan_db, PLAN)
    steps = forced_edit_plan_from_run(plan_db, ev["run_id"])
    st = {"qa_enabled": "0", "qa_auto_fix_rounds": "0", "stream_plan_edits": "false"}
    st.update(settings or {})
    return dict(
        session_files=[dict(f) for f in FILES], session_id=plan_db, user_id="user-a",
        forced_edit_plan=steps, plan_run_id=ev["run_id"], settings=st,
    )


def _run_claude(monkeypatch, plan_db, texts, settings=None, request="Implement the attached implementation_plan steps exactly."):
    logs: list = []
    args = _plan_args(monkeypatch, plan_db, settings)
    client, events = asyncio.run(_run(
        monkeypatch, request,
        [_text_events(t) for t in texts], logs=logs, **args))
    return client.messages.calls, events, logs


class _Scripted:
    """Stands in for the OpenAI/Grok chat call. Records each (system, user) it is asked."""

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls: list = []

    def __call__(self, client, model=None, messages=None, **kw):
        self.calls.append({"model": model, "messages": messages})
        if not self.texts:
            raise AssertionError("the provider was called again after the scripted replies")
        text = self.texts.pop(0)
        finish = "stop"
        if isinstance(text, tuple):  # (text, finish_reason)
            text, finish = text
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text), finish_reason=finish)],
            usage=None,
        )


def _run_gpt(monkeypatch, plan_db, texts, settings=None, family="gpt"):
    logs: list = []
    args = _plan_args(monkeypatch, plan_db, settings)
    script = _Scripted(texts)
    monkeypatch.setattr(pipeline, "_chat_create", script)
    client, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.", [],
        family=family, client=_FakeOAIClient([]), has_anthropic_key=False, logs=logs, **args))
    return script.calls, events, logs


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


def _card(events) -> dict:
    return [json.loads(e["content"]) for e in events if e.get("type") == "smart_result"][-1]


def _names(logs):
    return [n for n, _ in logs]


# ── Claude: a declined step is split, every part reaches the card ──────────

def test_a_declined_step_is_split_into_single_place_edits(monkeypatch, plan_db):
    calls, events, logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code
    assert _card(events).get("unapplied_parts") in (None, [])
    assert len(calls) == 5  # step, split judge, part A, part B, completeness look
    assert "plan_decompose_done" in _names(logs)


def _model_too_small_for_the_symbol(monkeypatch):
    """Windows are the fallback now: used only when the symbol cannot fit."""
    monkeypatch.setattr("services.pipeline.natural_pipeline.budget_chars", lambda *a, **k: 1000)


def test_each_part_is_shown_the_site_it_names_and_asked_for_anchored_text(monkeypatch, plan_db):
    _model_too_small_for_the_symbol(monkeypatch)
    calls, _events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    first_part = calls[2]["messages"][0]["content"]
    second_part = calls[3]["messages"][0]["content"]
    # The window is placed by the site each part names: part A shows SITE_A's line (line 41 of
    # the file) and not SITE_B's; part B shows SITE_B's line, and at 602, not 601, because
    # part A already added a line above it, so it was shown the RUNNING file.
    assert "   41:     marker_a = 1  # SITE_A" in first_part
    assert "marker_b = 2  # SITE_B" not in first_part
    assert "  602:     marker_b = 2  # SITE_B" in second_part
    assert "marker_a = 1  # SITE_A" not in second_part
    assert "Do NOT use edit_start_line" in calls[2]["system"]


def test_the_split_judge_is_told_what_the_editor_said(monkeypatch, plan_db):
    calls, _events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    asked = json.dumps(calls[1]["messages"])
    assert "requires separate edits" in asked and DESC in asked


def test_a_part_that_cannot_be_applied_is_reported_and_the_others_still_ship(monkeypatch, plan_db):
    _calls, events, logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_BAD), _block(EDIT_B), COMPLETE])

    assert "use(alpha_flag)" in _card_code(events)
    assert _card(events)["unapplied_parts"] == [{"filename": "big.py", "symbol": "big", "part": PART_A}]
    assert "plan_decompose_part_not_applicable" in _names(logs)


# When the split cannot help, the refusal goes the way it always went: the resolver rejects the
# empty block, one correction call is made, and the step is held. The last scripted reply below
# is that correction call, which answers with nothing usable.
NOTHING = "I cannot do this."


def test_when_no_part_applies_the_step_is_held_exactly_as_before(monkeypatch, plan_db):
    calls, events, logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_BAD), _block(EDIT_BAD), NOTHING])

    assert len(calls) == 5  # step, split judge, two failed parts, the usual correction
    assert not _card(events).get("changes_by_file")
    assert "was not changed" in _card(events)["summary"]
    assert _names(logs).count("plan_decompose_part_not_applicable") == 2


def test_a_judge_that_lists_nothing_leaves_the_step_held_without_part_calls(monkeypatch, plan_db):
    calls, events, _logs = _run_claude(monkeypatch, plan_db, [_block(REFUSAL), COMPLETE, NOTHING])

    assert len(calls) == 3  # step, split judge, the usual correction: no part was attempted
    assert not _card(events).get("changes_by_file")


def test_the_kill_switch_restores_one_block_per_step(monkeypatch, plan_db):
    calls, events, logs = _run_claude(
        monkeypatch, plan_db, [_block(REFUSAL), NOTHING], settings={"plan_step_decompose": "false"})

    assert len(calls) == 2  # step and the usual correction
    assert not _card(events).get("changes_by_file")
    assert "plan_decompose_verdict" not in _names(logs)
    assert "correction_prompt_sent" in _names(logs)


def test_the_follow_up_kill_switch_also_stops_the_split(monkeypatch, plan_db):
    calls, _events, logs = _run_claude(
        monkeypatch, plan_db, [_block(REFUSAL), NOTHING], settings={"plan_step_followup": "false"})

    assert len(calls) == 2
    assert "plan_decompose_verdict" not in _names(logs)


def test_a_real_edit_never_goes_through_the_split(monkeypatch, plan_db):
    calls, events, logs = _run_claude(monkeypatch, plan_db, [_block(EDIT_A), COMPLETE])

    assert len(calls) == 2  # step, completeness look: nothing else
    assert "plan_decompose_verdict" not in _names(logs)
    assert "alpha_flag = True" in _card_code(events)


def test_a_step_with_more_places_than_one_look_lists_is_finished_by_a_second_look(monkeypatch, plan_db):
    edit_c = {**EDIT_B, "old_code": "    v10 = 10", "new_code": "    v10 = 10\n    third_site()"}
    _calls, events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B),
        _parts("Call `third_site` near `v10`"), _block(edit_c)])

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code and "third_site()" in code


# ── GPT / Grok: the same mechanism, which they never had ───────────────────

def test_a_gpt_only_user_gets_the_split_too(monkeypatch, plan_db):
    calls, events, logs = _run_gpt(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code
    assert len(calls) == 5
    assert "plan_decompose_done" in _names(logs)


def test_a_gpt_part_sees_the_same_windowed_anchored_prompt_as_claude(monkeypatch, plan_db):
    _model_too_small_for_the_symbol(monkeypatch)
    calls, _events, _logs = _run_gpt(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    part_a = calls[2]["messages"]
    system, user = part_a[0]["content"], part_a[1]["content"]
    assert "Do NOT use edit_start_line" in system
    assert "this is part of the file" in user
    assert "   41:     marker_a = 1  # SITE_A" in user
    assert "marker_b = 2  # SITE_B" not in user, "the window should sit on the site the part names"


def test_a_gpt_step_the_first_edit_only_half_did_is_finished(monkeypatch, plan_db):
    # Before: aclient is None, so no completeness look and no second edit.
    calls, events, _logs = _run_gpt(monkeypatch, plan_db, [
        _block(EDIT_A), _parts(PART_B), _block(EDIT_B)])

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code
    assert len(calls) == 3


def test_a_complete_gpt_step_costs_one_extra_judge_call(monkeypatch, plan_db):
    calls, events, _logs = _run_gpt(monkeypatch, plan_db, [_block(EDIT_A), COMPLETE])

    assert len(calls) == 2
    assert "alpha_flag = True" in _card_code(events)


def test_gpt_kill_switch_restores_one_call_per_step(monkeypatch, plan_db):
    calls, _events, _logs = _run_gpt(
        monkeypatch, plan_db, [_block(EDIT_A)], settings={"plan_step_followup": "false"})

    assert len(calls) == 1


def test_a_declined_gpt_step_with_no_usable_part_is_held(monkeypatch, plan_db):
    _calls, events, _logs = _run_gpt(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A), _block(EDIT_BAD)])

    assert not _card(events).get("changes_by_file")


def test_a_grok_user_gets_the_split_too(monkeypatch, plan_db):
    calls, events, _logs = _run_gpt(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE], family="grok")

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code
    assert len(calls) == 5


# ── the shared prompt builder is the Claude executor's, unchanged ──────────

def test_the_shared_prompt_is_what_the_claude_executor_sends():
    from services.ast_parser import ASTParser
    from services.pipeline.natural_pipeline import _build_single_edit_prompt, _execute_single_edit

    sent: dict = {}

    class _Ctx:
        def __init__(self, kw):
            sent.update(kw)

        async def __aenter__(self):
            raise RuntimeError("stop after the request is captured")

        async def __aexit__(self, *a):
            return False

    client = types.SimpleNamespace(messages=types.SimpleNamespace(stream=lambda **kw: _Ctx(kw)))
    smap = ASTParser().parse(SRC, "big.py")
    asyncio.run(_execute_single_edit(
        client, "claude-x", "big.py", "big", PART_B, SRC, smap, "do it", "sid", "uid",
        max_wait_s=5, window_description=PART_B, anchored_only=True))
    system, user = _build_single_edit_prompt(
        "big.py", "big", PART_B, SRC, smap, "do it", "sid", "uid",
        window_description=PART_B, anchored_only=True)
    assert sent["system"] == system and sent["messages"][0]["content"] == user


# ── Parts a split step already listed are never lost with the follow-up pass ──

def _small_map():
    import services.pipeline.natural_pipeline as _np
    src = "def tiny():\n    a = 1\n    return a\n"
    return src, _np.parser.parse(src, "tiny.py")


def test_preset_parts_run_on_a_small_symbol_even_when_the_small_judge_is_off(monkeypatch):
    import services.pipeline.natural_pipeline as np_
    src, smap = _small_map()
    monkeypatch.setattr(np_, "get_setting", lambda k, d=None: "false" if k == "plan_step_followup_small" else d)
    seen = []

    async def fake_part(*_a, **kw):
        seen.append(kw["description"])
        return json.dumps({"filename": "tiny.py", "symbol": "tiny", "description": "p",
                           "old_code": "    a = 1", "new_code": "    a = 2"})

    monkeypatch.setattr(np_, "_plan_part_edit", fake_part)
    unapplied: list = []
    extra, new, status = asyncio.run(np_._plan_step_followups(
        None, "m", filename="tiny.py", symbol_name="tiny", description="d",
        first_raw="{}", content=src, symbol_map=smap, user_request="u", chain_seq=1,
        unapplied=unapplied, arch_model="gpt-5.6-terra", preset_parts=["Change `a`"], rounds=1))
    assert len(seen) == 1 and len(extra) == 1 and "a = 2" in new and unapplied == []


def test_preset_parts_are_reported_when_the_symbol_cannot_be_found(monkeypatch):
    import services.pipeline.natural_pipeline as np_
    src, smap = _small_map()
    unapplied: list = []
    extra, new, status = asyncio.run(np_._plan_step_followups(
        None, "m", filename="tiny.py", symbol_name="nope", description="d",
        first_raw="{}", content=src, symbol_map=smap, user_request="u", chain_seq=1,
        unapplied=unapplied, arch_model="gpt-5.6-terra", preset_parts=["P1", "P2"], rounds=2))
    assert extra == [] and new == src and unapplied == ["P1", "P2"]


# ── A reply cut off at the output limit is a step too big for one block ────

CUT_OFF = ('<surgical_edit>{"filename": "big.py", "symbol": "big", "old_code": "    marker_a = 1', "length")


def test_a_gpt_edit_cut_off_at_the_output_limit_is_split_like_a_declined_step(monkeypatch, plan_db):
    # Session 7ece0955 rerun: the editor started one giant block and hit the output cap three
    # times (finish_reason=length). That is not "the model wrote nothing".
    calls, events, logs = _run_gpt(monkeypatch, plan_db, [
        CUT_OFF, _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code
    assert _card(events).get("unapplied_parts") in (None, [])
    assert "plan_decompose_done" in _names(logs)
    assert "refusal" in json.dumps(calls[1]["messages"]).lower() or "cut off" in json.dumps(calls[1]["messages"])


def test_a_grok_edit_cut_off_at_the_output_limit_is_split_too(monkeypatch, plan_db):
    calls, events, _logs = _run_gpt(monkeypatch, plan_db, [
        CUT_OFF, _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE], family="grok")

    code = _card_code(events)
    assert "alpha_flag = True" in code and "use(alpha_flag)" in code


def test_a_cut_off_edit_that_cannot_be_split_is_held_not_reported_done(monkeypatch, plan_db):
    # The split judge lists nothing: the step stays held, exactly as a real refusal does.
    calls, events, logs = _run_gpt(monkeypatch, plan_db, [
        CUT_OFF, json.dumps({"complete": True}), NOTHING])

    assert not any(e.get("type") == "smart_result" and "alpha_flag" in _card_code([e]) for e in events)
    assert "plan_decompose_done" in _names(logs)


def test_only_the_build_asks_for_the_cut_off_report():
    # Every other caller keeps the contract it always had: a reply with no block is None.
    from services.gpt_correction import execute_single_edit_gpt
    from services.plan_step_refusal import truncated_step_refusal

    def cut_off(client, model=None, messages=None, **kw):
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="<surgical_edit>{"), finish_reason="length")],
            usage=None)

    smap = pipeline.parser.parse(SRC, "big.py")

    def run(**extra):
        return asyncio.run(execute_single_edit_gpt(
            object(), "gpt-5.6-terra", "big.py", "big", DESC, SRC, smap, "u", cut_off, lambda *a, **k: None,
            session_id="s", user_id="u", **extra))

    assert run() is None
    got = run(report_truncation=True)
    assert got == truncated_step_refusal("big.py", "big")
    assert pipeline.parse_plan_step_refusal(got)


def test_a_complete_reply_is_never_reported_as_cut_off():
    from services.gpt_correction import execute_single_edit_gpt

    def fine(client, model=None, messages=None, **kw):
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=_block(EDIT_A)), finish_reason="stop")],
            usage=None)

    smap = pipeline.parser.parse(SRC, "big.py")
    got = asyncio.run(execute_single_edit_gpt(
        object(), "gpt-5.6-terra", "big.py", "big", DESC, SRC, smap, "u", fine, lambda *a, **k: None,
        session_id="s", user_id="u", report_truncation=True))
    assert json.loads(got)["new_code"].endswith("alpha_flag = True")


def test_a_claude_edit_cut_off_at_max_tokens_is_reported(monkeypatch):
    from tests.loop_harness import _FakeClient, _FakeStreamCtx

    class _Cut(_FakeStreamCtx):
        async def get_final_message(self):
            m = await super().get_final_message()
            m.stop_reason = "max_tokens"
            return m

    class _Msgs:
        def stream(self, **kw):
            return _Cut(_text_events('<surgical_edit>{"filename": "big.py", "old_code": "    marker_a'))

    client = _FakeClient([])
    client.messages = _Msgs()
    smap = pipeline.parser.parse(SRC, "big.py")

    def run(**extra):
        return asyncio.run(pipeline._execute_single_edit(
            client, "claude-sonnet", "big.py", "big", DESC, SRC, smap, "u", "s", "u", **extra))

    assert run() is None
    assert pipeline.parse_plan_step_refusal(run(report_truncation=True))


def test_a_cut_off_reply_is_not_paid_for_twice_when_the_build_will_split_it(monkeypatch):
    # The doubled-budget retry re-asks for the same oversized edit (up to 65,536 tokens) and
    # outlasts the step's time budget. The Build asks for the cut-off report instead.
    from services.pipeline import llm_calls

    seen: list = []

    class _Completions:
        def create(self, **kw):
            seen.append(dict(kw))
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(
                    message=types.SimpleNamespace(content="<surgical_edit>{", tool_calls=None),
                    finish_reason="length")],
                usage=None)

    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Completions()))
    msgs = [{"role": "user", "content": "x"}]

    llm_calls._chat_create(client, "gpt-5.6-terra", msgs)
    default_calls = len(seen)
    seen.clear()
    llm_calls._chat_create(client, "gpt-5.6-terra", msgs, no_truncation_retry=True)

    assert default_calls == 2, "the ordinary path still retries once with a larger budget"
    assert len(seen) == 1
    assert "no_truncation_retry" not in seen[0]


def test_the_build_asks_its_gpt_executor_not_to_retry_the_same_edit():
    from services.gpt_correction import execute_single_edit_gpt

    kwargs_seen: list = []

    def cut_off(client, model=None, messages=None, **kw):
        kwargs_seen.append(kw)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="<surgical_edit>{"), finish_reason="length")],
            usage=None)

    smap = pipeline.parser.parse(SRC, "big.py")

    def run(**extra):
        return asyncio.run(execute_single_edit_gpt(
            object(), "gpt-5.6-terra", "big.py", "big", DESC, SRC, smap, "u", cut_off, lambda *a, **k: None,
            session_id="s", user_id="u", **extra))

    run()
    run(report_truncation=True)
    assert kwargs_seen[0] == {} and kwargs_seen[1] == {"no_truncation_retry": True}


# ── Parts must name real members; a part the file already satisfies is not "missing" ──

def test_the_outline_lists_a_symbols_direct_members_as_written():
    from services.pipeline.plan_window import symbol_outline

    src = (
        "export const api = {\n"
        "  getSessions: () =>\n"
        "    request('/chat/sessions'),\n"
        "  // a comment\n"
        "  projects: () => request('/vercel/projects'),\n"
        "  nested: {\n"
        "    deep: 1,\n"
        "  },\n"
        "}\n"
        "const after = 1\n"
    )
    out = symbol_outline(src, 1, 9).splitlines()
    assert "2: getSessions: () =>" in out
    assert "5: projects: () => request('/vercel/projects')," in out
    assert "6: nested: {" in out
    assert not any("a comment" in line or "const after" in line or line.startswith("1:") for line in out)


def test_the_outline_works_for_a_python_function_and_stays_bounded():
    from services.pipeline.plan_window import symbol_outline

    src = "def big():\n" + "".join(f"    step_{i} = {i}\n        inner = {i}\n" for i in range(5000)) + "    return 1\n"
    out = symbol_outline(src, 1, len(src.splitlines()))
    assert out.startswith("2: step_0 = 0") and "inner" not in out
    assert len(out) <= 24000 + 10 and out.endswith("...")
    assert symbol_outline("", 1, 5) == "" and symbol_outline("x = 1\n", 1, 1) == ""


def test_the_split_judge_sees_the_members_so_parts_can_name_them(monkeypatch, plan_db):
    calls, _events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE])

    judge = calls[1]["messages"][0]["content"]
    assert "OUTLINE of `big`" in judge
    assert "marker_a = 1  # SITE_A" in judge and "marker_b = 2  # SITE_B" in judge
    assert "exact member from the outline" in calls[1]["system"]


def test_a_part_the_file_already_satisfies_is_not_reported_missing(monkeypatch, plan_db):
    already = dict(EDIT_A, old_code="    marker_a = 1  # SITE_A", new_code="    marker_a = 1  # SITE_A")
    _calls, events, logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(already), _block(EDIT_B), COMPLETE])

    assert "use(alpha_flag)" in _card_code(events)
    assert _card(events).get("unapplied_parts") in (None, [])
    assert "plan_decompose_part_already_satisfied" in _names(logs)


def test_a_later_part_the_file_already_satisfies_is_not_reported_missing(monkeypatch, plan_db):
    # The shown place already holds what the part adds (`alpha_flag`, written by the first part).
    # An identical old/new pair that does NOT hold it is a refusal, not a satisfied part
    # (see test_plan_followup_anchor.py, session 53541a52).
    holds = "    marker_a = 1  # SITE_A\n    alpha_flag = True"
    already = dict(EDIT_B, old_code=holds, new_code=holds)
    _calls, events, logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(already), COMPLETE])

    assert "alpha_flag = True" in _card_code(events)
    assert _card(events).get("unapplied_parts") in (None, [])
    assert "plan_followup_already_satisfied" in _names(logs)


def test_a_part_that_does_not_match_the_file_is_still_reported_missing(monkeypatch, plan_db):
    # Only an identical old/new block counts as satisfied; a block that matches nothing does not.
    _calls, events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_BAD), COMPLETE])

    assert _card(events)["unapplied_parts"] == [{"filename": "big.py", "symbol": "big", "part": PART_B}]


def test_the_outline_reaches_the_members_inside_groups_when_they_fit():
    from services.pipeline.plan_window import symbol_outline

    rows = ["export const api = {"]
    for g in ("chat", "vercel"):
        rows.append(f"  {g}: {{")
        rows += [f"    m{i}: () => request('/{g}/{i}')," for i in range(5)]
        rows.append("  },")
    rows.append("}")
    out = symbol_outline("\n".join(rows) + "\n", 1, len(rows)).splitlines()
    assert "2: chat: {" in out and "3: m0: () => request('/chat/0')," in out
    assert "9: vercel: {" in out and any("/vercel/4" in line for line in out)


def test_one_dedented_line_does_not_hide_the_members():
    from services.pipeline.plan_window import symbol_outline

    rows = ["export const api = {"] + [f"  m{i}: {i}," for i in range(6)] + ["stray: 1,", "}"]
    out = symbol_outline("\n".join(rows) + "\n", 1, len(rows))
    assert "2: m0: 0," in out and "7: m5: 5," in out


def test_a_symbol_too_big_for_two_levels_keeps_the_groups_whole():
    from services.pipeline.plan_window import symbol_outline

    rows = ["export const api = {"]
    for g in range(40):
        rows.append(f"  g{g}: {{")
        rows += [f"    member_{g}_{i}: () => request('/some/long/path/segment/{g}/{i}')," for i in range(30)]
        rows.append("  },")
    rows.append("}")
    out = symbol_outline("\n".join(rows) + "\n", 1, len(rows), max_chars=3000)
    assert "g39: {" in out and "member_" not in out


def test_the_plans_own_words_for_a_step_are_found_by_file_and_symbol():
    from services.pipeline.plan_window import plan_step_excerpt

    plan = (
        "1. **File: `a.ts` — `other` (1).** Do the other thing.\n\n"
        "2. **File: `frontend/src/api/client.ts` — `api` (10).** Append an optional `onSessionTitleSaved` "
        "callback.\n\n   ```ts\n   onSessionTitleSaved?.()\n   ```\n\n"
        "3. **File: `frontend/src/api/client.ts` — `request` (20).** Something else.\n"
    )
    got = plan_step_excerpt(plan, "frontend/src/api/client.ts", "api")
    assert "onSessionTitleSaved?.()" in got and "Something else" not in got and "other thing" not in got
    assert plan_step_excerpt(plan, "frontend/src/api/client.ts", "missing") == ""
    assert plan_step_excerpt("", "f", "s") == ""
    assert len(plan_step_excerpt(plan + "x" * 9000, "a.ts", "other", max_chars=100)) <= 104


def test_the_split_judge_reads_the_plans_own_names(monkeypatch, plan_db):
    # In a real Build the request carries the saved plan text, as ``plan_build_user_request`` makes it.
    plan_text = (
        "1. **File: `big.py` — `big` (41, 601).** Add `alpha_flag` next to `SITE_A` and read it "
        "next to `SITE_B`; call it exactly `alpha_flag`.\n"
    )
    calls, _events, _logs = _run_claude(monkeypatch, plan_db, [
        _block(REFUSAL), _parts(PART_A, PART_B), _block(EDIT_A), _block(EDIT_B), COMPLETE],
        request=plan_text + "\nImplement the attached implementation_plan steps exactly.")

    judge = calls[1]["messages"][0]["content"]
    assert "PLAN TEXT for this step (authoritative for names):" in judge
    assert "call it exactly `alpha_flag`" in judge
    assert "never invent a name" in calls[1]["system"]
