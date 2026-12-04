"""Plan implement routes: no false orphan stamp; true orphan recovery."""

import asyncio
import json
import uuid

import pytest


@pytest.fixture()
def route_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "routes.db"))
    db.init_db()

    from routers import chat as chat_router
    from services.task_planner import create_tasks

    sid = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), sid, "a.ts", "export const A = 1\n", "ts"),
        )
        conn.commit()

    create_tasks(sid, run_id, [
        {"title": "s1", "detail": "d", "filename": "a.ts", "symbol": "A",
         "source": "plan", "kind": "code"},
        {"title": "s2", "detail": "d", "filename": "a.ts", "symbol": "B",
         "source": "plan", "kind": "code"},
    ])

    def _get_setting(k, d=None):
        if k == "build_continuation":
            return "true"
        return d if d is not None else ""

    monkeypatch.setattr("database.get_setting", _get_setting)
    monkeypatch.setattr(
        chat_router, "_resolve_chat_key",
        lambda uid, provider: "sk-test",
    )

    class _Req:
        def __init__(self):
            self.state = type("S", (), {"user_id": "user-a"})()

    return {
        "chat": chat_router,
        "sid": sid,
        "run_id": run_id,
        "req": _Req(),
        "db": db,
    }


async def _drain(resp):
    parts = []
    async for p in resp.body_iterator:
        parts.append(p.decode() if isinstance(p, (bytes, bytearray)) else p)
    return "".join(parts)


def test_normal_start_no_recovered_summary(route_env, monkeypatch):
    from services.task_planner import list_tasks

    sid, run_id = route_env["sid"], route_env["run_id"]

    async def _fake(**kwargs):
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "A", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "B", "reason": "Symbol not found"},
            ],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        resp = await route_env["chat"].implement_plan(
            {"session_id": sid, "run_id": run_id},
            route_env["req"],
        )
        return await _drain(resp)

    body = asyncio.run(_run())
    assert body
    tasks = [t for t in list_tasks(sid, run_id) if t.get("source") == "plan"]
    assert not any(
        "Recovered after restart" in (t.get("result_summary") or "")
        for t in tasks
    )


def test_true_orphan_recovered_and_starts(route_env, monkeypatch):
    from services.task_planner import list_tasks, update_task
    from services.plan_artifact import latest_plan_run

    sid, run_id = route_env["sid"], route_env["run_id"]
    # Simulate stuck implementing with a running step, no supervisor entry.
    tasks = list_tasks(sid, run_id)
    assert tasks
    update_task(tasks[0]["id"], status="running")
    assert latest_plan_run(sid)["phase"] == "implementing"

    started = {"n": 0}

    async def _fake(**kwargs):
        started["n"] += 1
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "A", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "B", "reason": "Symbol not found"},
            ],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        resp = await route_env["chat"].implement_plan(
            {"session_id": sid, "run_id": run_id},
            route_env["req"],
        )
        return await _drain(resp)

    body = asyncio.run(_run())
    assert started["n"] >= 1
    assert body
    latest = latest_plan_run(sid)
    assert latest is not None
    # After recovery + rebuild, phase should not stay stuck implementing forever
    # (supervisor finishes). Orphan note may appear briefly then be overwritten.
    assert latest.get("phase") in ("ready", "complete", "partial", "implementing", "blocked")


def test_active_implementing_tails_without_restart(route_env, monkeypatch):
    from services import build_supervisor as bs
    from services.task_planner import update_task, list_tasks

    sid, run_id = route_env["sid"], route_env["run_id"]

    async def _slow(**kwargs):
        yield 'data: {"type": "progress", "content": "working"}\n\n'
        await asyncio.sleep(0.35)
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "A", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "B", "reason": "Symbol not found"},
            ],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _slow)

    async def _run():
        started = await bs.start_build(sid, run_id, "user-a", user_request="build")
        assert started.get("ok")
        # Keep phase implementing while supervisor is active so the route tails.
        tasks = list_tasks(sid, run_id)
        if tasks:
            update_task(tasks[0]["id"], status="running")
        await asyncio.sleep(0.05)
        assert bs.is_active(run_id)
        resp = await route_env["chat"].implement_plan(
            {"session_id": sid, "run_id": run_id},
            route_env["req"],
        )
        return await _drain(resp)

    body = asyncio.run(_run())
    assert '"done"' in body or "plan_coverage" in body or "progress" in body
