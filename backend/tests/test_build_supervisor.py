"""Build supervisor segment loop (sync asyncio.run tests)."""

import asyncio
import json
import uuid

import pytest


@pytest.fixture()
def sup_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "sup.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "u"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), sid, "a.ts", "export const A = 1\n", "ts"),
        )
        conn.commit()
    from services.task_planner import create_tasks
    create_tasks(sid, run_id, [
        {"title": "s1", "detail": "d", "filename": "a.ts", "symbol": "A", "source": "plan", "kind": "code"},
    ])
    monkeypatch.setattr("database.get_setting", lambda k, d=None: d if d is not None else "")
    monkeypatch.setattr("services.build_supervisor.segment_budget_s", lambda: 99999.0)
    return {"sid": sid, "run_id": run_id}


def test_supervisor_completes_one_segment(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake_pipeline(**kwargs):
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield f'data: {json.dumps({"type": "done", "content": ""})}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake_pipeline)
    monkeypatch.setattr(
        "services.build_apply.apply_segment_result",
        lambda *a, **k: {"applied_ids": [], "failed": [], "created": []},
    )

    async def _run():
        started = await bs.start_build(sid, run_id, "u", user_request="build")
        assert started.get("ok")
        chunks = []
        async for c in bs.tail(run_id, 0):
            chunks.append(c)
        return chunks

    chunks = asyncio.run(_run())
    assert any('"plan_coverage"' in c for c in chunks)
    assert any('"bseq"' in c for c in chunks)


def test_build_continuation_flag_off_by_default_stream(monkeypatch, tmp_path):
    import database as db
    from services.build_supervisor import build_continuation_enabled

    monkeypatch.setattr(db, "get_setting", lambda k, d=None: "false" if k == "build_continuation" else (d or ""))
    assert build_continuation_enabled() is False