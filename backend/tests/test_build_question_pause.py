"""PR6: a Build question pauses the step; an answer is accepted once and reaches the next attempt."""
import asyncio
import json
import uuid

from database import get_db_ctx
from services import build_decisions, build_sequence
from services.plan_artifact import CARRIED_OVER_NOTE  # noqa: F401  (import check)
from tests.loop_harness import _run, _text_events
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401

FILE = "frontend/src/components/Wrapper.tsx"


def _pause(sid, status="open", decision="d1", run="r1"):
    meta = {"plan_questions": [{"id": "q1", "question": "Which store?", "options": []}],
            "build_pause": {"run_id": run, "step": {"filename": FILE, "symbol": "Wrapper"},
                            "decision_id": decision, "status": status}}
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_messages (id, session_id, role, content, metadata, created_at) VALUES (?,?,?,?,?,?)",
                     (str(uuid.uuid4()), sid, "assistant", "paused", json.dumps(meta), "2026-01-01 10:00:00"))
        conn.commit()


def test_answer_is_claimed_once(plan_db):
    sid = plan_db["sid"]
    _pause(sid)
    got = build_decisions.claim_answer(sid, {"decisionId": "d1", "runId": "r1"}, "Use Redis")
    assert got["answer"] == "Use Redis" and got["step"]["symbol"] == "Wrapper" and "Which store?" in got["question"]
    assert build_decisions.claim_answer(sid, {"decisionId": "d1", "runId": "r1"}, "Use Redis") is None  # duplicate


def test_stale_or_foreign_answers_are_ignored(plan_db):
    sid = plan_db["sid"]
    _pause(sid)
    assert build_decisions.claim_answer(sid, {"decisionId": "old", "runId": "r1"}, "x") is None
    assert build_decisions.claim_answer(sid, {"decisionId": "d1", "runId": "other"}, "x") is None
    assert build_decisions.claim_answer(sid, None, "x") is None
    assert build_decisions.claim_answer(sid, {"decisionId": "d1"}, "x") is None
    # still open for the right caller
    assert build_decisions.claim_answer(sid, {"decisionId": "d1", "runId": "r1"}, "ok")


def test_already_answered_is_not_reopened(plan_db):
    sid = plan_db["sid"]
    _pause(sid, status="answered")
    assert build_decisions.claim_answer(sid, {"decisionId": "d1", "runId": "r1"}, "x") is None


def test_decisions_reach_the_next_focused_request():
    history = [{"state": "request", "request": "r"},
               {"state": "decision", "question": "Which store?", "answer": "Use Redis",
                "step": {"filename": FILE, "symbol": "Wrapper"}}]
    text = build_sequence.focused_request("Build it", history, FILE)
    assert "User decisions (authoritative):" in text and "Which store? -> Use Redis" in text
    assert "User decisions" not in build_sequence.focused_request("Build it", history[:1], FILE)


def test_worker_questions_are_emitted_as_a_build_question_and_stop_the_step(monkeypatch, plan_db):
    raw = json.dumps({"filename": FILE, "symbol": "Wrapper", "questions": [
        {"question": "Which store?", "options": [{"label": "Redis"}, {"label": "Memory"}]}]})
    _, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.",
        [_text_events(f"<surgical_edit>{raw}</surgical_edit>")],
        session_id=plan_db["sid"], user_id="user-a",
        session_files=[{"id": "w", "filename": FILE, "content": "import React from 'react'\n\nexport function Wrapper() {\n  return <div />\n}\n", "language": "typescript", "file_type": "code"}],
        forced_edit_plan=[{"filename": FILE, "symbol": "Wrapper", "description": "Add Wrapper"}],
        plan_run_id="r1", segment_budget_s=600, settings={"plan_step_followup": "false"},
    ))
    q = next(e for e in events if e["type"] == "plan_questions")
    assert q["origin"] == "build" and q["step"]["symbol"] == "Wrapper" and q["questions"][0]["id"] == "q1"
    for e in events:  # no edit and no skipped step: the supervisor pauses on the question alone
        if e["type"] == "smart_result":
            result = json.loads(e["content"])
            assert not result["changes_by_file"] and not result["skipped_changes"]
