"""A later step never makes a working draft worse (session e712cb42).

The first draft of a hero component passed the syntax check. The follow-up judge
was shown a clipped copy of it, called it cut off, and the "repair" it asked for
broke the file, so the whole file was rolled back. The editor's question and two
"already satisfied" replies were thrown away on the way.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from tests.loop_harness import _text_events  # noqa: E402
from tests.test_plan_step_followup import (  # noqa: E402,F401
    REMAINING, _card_code, _edit, _first_edit, _names, _result_card,
    _run_plan, _second_edit, _verdict, plan_db,
)


def _satisfied(quote, line):
    return _text_events("```json\n" + json.dumps({
        "filename": "big.py", "symbol": "big", "already_satisfied": True,
        "requirements": [{"text": "it is there", "evidence": {
            "start_line": line, "end_line": line, "quote": quote}}],
    }) + "\n```")


def test_a_follow_up_that_breaks_the_file_is_discarded(monkeypatch, plan_db):
    breaking = _edit("    marker_b = 2  # SITE_B", "    marker_b = 2  # SITE_B\n    use(alpha_flag")
    _client, events, logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict(REMAINING), breaking])

    assert "plan_followup_broke_syntax" in _names(logs)
    code = _card_code(events)
    assert "alpha_flag = True" in code, "the good first draft must survive"
    assert "use(alpha_flag" not in code
    assert _result_card(events)["unapplied_parts"]


def test_the_judge_sees_the_whole_resulting_symbol(monkeypatch, plan_db):
    client, _events, _logs = _run_plan(
        monkeypatch, plan_db, [_first_edit(), _verdict({"complete": True})])

    judged = client.messages.calls[1]["messages"][0]["content"]
    assert "as it is now, complete" in judged
    assert "alpha_flag = True" in judged
    assert "v699 = 699" in judged, "the end of the symbol must be in view"


def test_a_long_edit_reaches_the_judge_unclipped(monkeypatch, plan_db):
    body = "".join(f"\n    added_{i} = {i}" for i in range(600))
    long_edit = _edit("    marker_a = 1  # SITE_A", "    marker_a = 1  # SITE_A" + body)
    client, _events, _logs = _run_plan(
        monkeypatch, plan_db, [long_edit, _verdict({"complete": True})])

    judged = client.messages.calls[1]["messages"][0]["content"]
    assert len(judged) > 6000
    assert "added_599 = 599" in judged


def test_a_proven_already_satisfied_part_is_not_reported_missing(monkeypatch, plan_db):
    # SITE_B is line 601 of the source; the first edit adds one line above it.
    _client, events, logs = _run_plan(
        monkeypatch, plan_db,
        [_first_edit(), _verdict(REMAINING), _satisfied("marker_b = 2  # SITE_B", 602)])

    assert "plan_followup_already_satisfied" in _names(logs)
    assert not _result_card(events).get("unapplied_parts")


def test_an_unproven_claim_is_still_reported_missing(monkeypatch, plan_db):
    _client, events, _logs = _run_plan(
        monkeypatch, plan_db,
        [_first_edit(), _verdict(REMAINING), _satisfied("this is not in the file", 5)])

    assert _result_card(events)["unapplied_parts"]


def test_a_bare_question_reply_is_returned_not_dropped():
    from services import pipeline
    from tests.loop_harness import _FakeStreamCtx

    reply = json.dumps({"filename": "big.py", "symbol": "big", "questions": [{
        "question": "Which one?",
        "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}]})

    class _Messages:
        def stream(self, **_kw):
            return _FakeStreamCtx(_text_events("```json\n" + reply + "\n```"))

    class _Client:
        messages = _Messages()

    raw = asyncio.run(pipeline._execute_single_edit(
        _Client(), "claude-sonnet-5-5", "big.py", "big", "change it",
        "def big():\n    return 1\n", None, "change it",
    ))
    assert json.loads(raw)["questions"][0]["question"] == "Which one?"
