"""PR5: carried-over steps are unverified, the marker survives a stop, and Edit sees a ledger."""
import uuid

from database import get_db_ctx
from services.plan_artifact import (
    CARRIED_OVER_NOTE, CARRY_OVER_SQL, forced_edit_plan_from_run, release_unshipped_plan_steps,
    with_saved_plan_reference,
)
from services.task_planner import create_tasks, list_tasks, update_task
from tests.test_plan_build_qa_branch import plan_db  # noqa: F401


def _plan(sid, run="run"):
    rows = create_tasks(sid, run, [
        {"title": "A", "detail": "do a", "kind": "code", "filename": "a.ts", "symbol": "A", "source": "plan"},
        {"title": "B", "detail": "do b", "kind": "code", "filename": "b.ts", "symbol": "B", "source": "plan"},
        {"title": "C", "detail": "do c", "kind": "code", "filename": "c.ts", "symbol": "C", "source": "plan"},
        {"title": "D", "detail": "do d", "kind": "code", "filename": "d.ts", "symbol": "D", "source": "plan"},
    ])
    update_task(rows[0]["id"], status="done", verdict="covered")
    update_task(rows[1]["id"], status="done", verdict="edited")
    update_task(rows[2]["id"], status="cancelled", result_summary="superseded")
    return rows


def _transfer(old):
    new = str(uuid.uuid4())
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (new, "n", "user-a"))
        conn.execute(CARRY_OVER_SQL, (new, old))
        conn.commit()
    return new


def test_transfer_marks_done_rows_carried_over_and_keeps_the_rest(plan_db):
    old = plan_db["sid"]
    _plan(old)
    new = _transfer(old)
    by = {t["symbol"]: t for t in list_tasks(new, "run")}
    assert (by["A"]["status"], by["A"]["verdict"]) == ("pending", "carried_over")
    assert (by["B"]["status"], by["B"]["verdict"]) == ("pending", "carried_over")
    assert by["C"]["status"] == "cancelled"  # cancelled stays cancelled
    assert by["D"]["status"] == "pending" and not by["D"]["verdict"]
    assert not list_tasks(old, "run")


def test_carried_steps_are_scheduled_with_the_verify_note(plan_db):
    new = _transfer(_plan(plan_db["sid"]) and plan_db["sid"])
    steps = {s["symbol"]: s for s in forced_edit_plan_from_run(new, "run")}
    assert set(steps) == {"A", "B", "D"}
    assert steps["A"]["description"].endswith(CARRIED_OVER_NOTE)
    assert CARRIED_OVER_NOTE not in steps["D"]["description"]


def test_a_stop_keeps_the_marker_until_coverage_clears_it(plan_db):
    new = _transfer(_plan(plan_db["sid"]) and plan_db["sid"])
    release_unshipped_plan_steps(new, "run", "Stopped by you")
    by = {t["symbol"]: t for t in list_tasks(new, "run")}
    assert by["A"]["verdict"] == "carried_over" and not by["D"]["verdict"]


def test_edit_gets_the_ledger_and_ask_does_not(plan_db):
    sid = plan_db["sid"]
    rows = _plan(sid)
    update_task(rows[3]["id"], status="done", verdict="verified_existing", result_summary="Already present (verified)")
    with get_db_ctx() as conn:
        conn.execute("INSERT INTO session_plans (id, session_id, user_id, title, markdown, version) VALUES (?,?,?,?,?,1)",
                     (str(uuid.uuid4()), sid, "user-a", "P", "# Plan\n- a", ))
        conn.commit()
    edit = with_saved_plan_reference("continue", sid, "user-a", include_progress=True)
    assert "Plan progress ledger:" in edit and "[recorded done] a.ts - A" in edit
    assert "[edit prepared, not confirmed] b.ts - B" in edit
    assert "[cancelled] c.ts - C" in edit and "[already present (verified)] d.ts - D" in edit
    assert "A status is the app's record, not proof." in edit and edit.endswith("continue")
    assert "ledger" not in with_saved_plan_reference("continue", sid, "user-a").lower()
