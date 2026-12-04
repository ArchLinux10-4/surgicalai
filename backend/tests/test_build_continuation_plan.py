"""Plan-artifact helpers for build continuation."""

import uuid

import pytest


@pytest.fixture()
def plan_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "bcont.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.commit()
    return {"sid": sid}


from services.plan_artifact import (
    DEFER_REASON,
    apply_segment_coverage,
    compute_plan_coverage,
    follow_on_steps,
    is_retryable_reason,
)


def test_defer_reason_becomes_pending(plan_db):
    from services.task_planner import create_tasks

    sid = plan_db["sid"]
    run_id = "run-defer"
    create_tasks(sid, run_id, [
        {"title": "A", "detail": "x", "filename": "a.ts", "symbol": "A", "source": "plan"},
        {"title": "B", "detail": "x", "filename": "b.ts", "symbol": "B", "source": "plan"},
    ])
    steps = [{"filename": "a.ts", "symbol": "A"}, {"filename": "b.ts", "symbol": "B"}]
    result = {
        "changes_by_file": {},
        "skipped_changes": [{"filename": "b.ts", "symbol": "B", "reason": DEFER_REASON}],
    }
    cov = compute_plan_coverage(steps, result)
    keys = {("a.ts", "A"), ("b.ts", "B")}
    updated = apply_segment_coverage(sid, run_id, cov, keys)
    by_sym = {(t["filename"], t["symbol"]): t for t in updated}
    assert by_sym[("b.ts", "B")]["status"] == "pending"


def test_segment_coverage_skips_cancelled(plan_db):
    from services.task_planner import create_tasks, update_task

    sid = plan_db["sid"]
    run_id = "run-cancel"
    tasks = create_tasks(sid, run_id, [
        {"title": "A", "detail": "x", "filename": "a.ts", "symbol": "A", "source": "plan"},
    ])
    update_task(tasks[0]["id"], status="cancelled")
    cov = {"missing": [], "pending": []}
    updated = apply_segment_coverage(sid, run_id, cov, {("a.ts", "A")})
    assert updated[0]["status"] == "cancelled"


def test_is_retryable_symbol_not_found():
    assert not is_retryable_reason("Symbol not found")
    assert is_retryable_reason("timed out editing X in y.ts")


def test_follow_on_filters_keys(plan_db):
    from services.task_planner import create_tasks

    sid = plan_db["sid"]
    run_id = "run-fo"
    create_tasks(sid, run_id, [
        {"title": "A", "detail": "x", "filename": "a.ts", "symbol": "A", "source": "plan"},
        {"title": "B", "detail": "x", "filename": "b.ts", "symbol": "B", "source": "plan"},
    ])
    steps = follow_on_steps(sid, run_id, eligible_keys={("b.ts", "B")})
    assert len(steps) == 1
    assert steps[0]["symbol"] == "B"