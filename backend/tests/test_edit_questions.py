"""PR6: Edit-turn questions: gate, prompt block, kill switch, never for Build or agent tasks."""
import json
import uuid

from database import get_db_ctx
from services import plan_questions as pq
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401


def _assistant(sid, meta, at="2026-01-01 10:00:00"):
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_messages (id, session_id, role, content, metadata, created_at) VALUES (?,?,?,?,?,?)",
                     (str(uuid.uuid4()), sid, "assistant", "x", json.dumps(meta), at))
        conn.commit()


def test_block_present_by_default_and_for_a_fresh_session(plan_db):
    block = pq.edit_questions_system_block(plan_db["sid"], plan_build=False, agent_task=False)
    assert "plan_questions" in block and "At most 3 questions" in block


def test_absent_for_build_agent_tasks_and_when_switched_off(plan_db, monkeypatch):
    sid = plan_db["sid"]
    assert pq.edit_questions_system_block(sid, plan_build=True, agent_task=False) == ""
    assert pq.edit_questions_system_block(sid, plan_build=False, agent_task=True) == ""
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "off" if k == "edit_questions" else d)
    assert pq.edit_questions_system_block(sid, plan_build=False, agent_task=False) == ""


def test_one_round_per_answer(plan_db):
    sid = plan_db["sid"]
    _assistant(sid, {"plan_questions": [{"id": "q1", "question": "Which?", "options": []}]})
    assert pq.edit_questions_allowed(sid) is False
    assert pq.edit_questions_system_block(sid, plan_build=False, agent_task=False) == ""
    _assistant(sid, {"model": "m"}, "2026-01-01 10:05:00")  # a later normal answer reopens it
    assert pq.edit_questions_allowed(sid) is True


def test_fails_closed_when_the_database_errors(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr("database.get_db_ctx", boom)
    assert pq.edit_questions_allowed("s") is False


def test_plan_mode_blocks_are_unchanged():
    assert pq.plan_questions_block(True).startswith("\n\n[PLAN QUESTIONS]")
    assert "CLOSED" in pq.plan_questions_block(False)
