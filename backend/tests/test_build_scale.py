"""Supervisor scale: many steps across attempts and protection against false completion."""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from test_build_apply import _change


@pytest.fixture()
def scale_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "scale.db"))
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
            (str(uuid.uuid4()), sid, "a.ts", ''.join(f'export const S{i} = 1\n' for i in range(60)), "ts"),
        )
        conn.commit()
    monkeypatch.setattr("database.get_setting", lambda k, d=None: '0' if k == 'plan_build_qa' else d)
    monkeypatch.setattr("services.build_supervisor.segment_budget_s", lambda: 99999.0)
    return {"sid": sid, "run_id": run_id}


def _make_tasks(sid, run_id, n):
    from services.task_planner import create_tasks
    create_tasks(sid, run_id, [
        {
            "title": f"s{i}",
            "detail": "d",
            "filename": "a.ts",
            "symbol": f"S{i}",
            "source": "plan",
            "kind": "code",
        }
        for i in range(n)
    ])


async def _collect(run_id):
    from services import build_supervisor as bs
    chunks = []
    async for c in bs.tail(run_id, 0):
        chunks.append(c)
    return chunks


def test_sixty_steps_twelve_segments(scale_env, monkeypatch):
    """5 completed per segment → 60 steps need exactly 12 segments."""
    from services import build_supervisor as bs
    from services.plan_artifact import DEFER_REASON, plan_run_phase
    from services.task_planner import list_tasks

    sid, run_id = scale_env["sid"], scale_env["run_id"]
    _make_tasks(sid, run_id, 60)
    calls = {"n": 0}

    async def _fake(**kwargs):
        calls["n"] += 1
        steps = kwargs.get("forced_edit_plan") or []
        done = steps[:5]
        deferred = steps[5:]
        changes = [_change(s['symbol'], s['symbol'], 'export const '+s['symbol']+' = 1',
                           'export const '+s['symbol']+' = 2') for s in done]
        payload = {'changes_by_file': {'a.ts': {'changes': changes}}, 'new_files': [],
                   'skipped_changes': [{**s, 'reason': DEFER_REASON} for s in deferred]}
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        started = await bs.start_build(sid, run_id, "u", user_request="build")
        assert started.get("ok")
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    assert calls["n"] == 12
    tasks = [t for t in list_tasks(sid, run_id) if (t.get("source") or "") == "plan"]
    assert len(tasks) == 60
    assert all(t.get("status") == "done" for t in tasks)
    assert plan_run_phase(tasks) == "complete"
    coverages = [c for c in chunks if '"plan_coverage"' in c]
    assert len(coverages) == 1
    assert len(chunks) < bs.MAX_BUFFERED_EVENTS
    from database import get_db_ctx
    with get_db_ctx() as db:
        text = db.execute('SELECT content FROM session_files WHERE session_id = ?', (sid,)).fetchone()['content']
    assert text == ''.join(f'export const S{i} = 2\n' for i in range(60))


def test_unproven_skips_never_advance(scale_env, monkeypatch):
    """A claim without any saved change cannot move the cursor."""
    from services import build_supervisor as bs
    from services.plan_artifact import DEFER_REASON, plan_run_phase
    from services.task_planner import list_tasks

    sid, run_id = scale_env["sid"], scale_env["run_id"]
    _make_tasks(sid, run_id, 60)
    calls = {"n": 0}

    async def _fake(**kwargs):
        calls["n"] += 1
        steps = kwargs.get("forced_edit_plan") or []
        first, rest = steps[:1], steps[1:]
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": (
                [{"filename": s["filename"], "symbol": s["symbol"], "reason": "already done"}
                 for s in first]
                + [{"filename": s["filename"], "symbol": s["symbol"], "reason": DEFER_REASON}
                   for s in rest]
            ),
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        return await _collect(run_id)

    asyncio.run(_run())
    assert calls['n'] == bs.MAX_ZERO_PROGRESS
    tasks = list_tasks(sid, run_id)
    assert len(tasks) == 60 and not any(t['status'] == 'done' for t in tasks)
    assert plan_run_phase(tasks) != 'complete'
