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
        {"title": "s2", "detail": "d", "filename": "a.ts", "symbol": "B", "source": "plan", "kind": "code"},
        {"title": "s3", "detail": "d", "filename": "a.ts", "symbol": "C", "source": "plan", "kind": "code"},
    ])
    def _setting(k, d=None):
        if k == "plan_build_qa":
            return "0"
        return d if d is not None else ""
    monkeypatch.setattr("database.get_setting", _setting)
    monkeypatch.setattr("services.build_supervisor.segment_budget_s", lambda: 99999.0)
    monkeypatch.setattr(
        "services.build_apply.apply_segment_result",
        lambda *a, **k: {"applied_ids": [], "failed": [], "created": []},
    )
    return {"sid": sid, "run_id": run_id}


def _drain(run_id):
    from services import build_supervisor as bs

    async def _run():
        chunks = []
        async for c in bs.tail(run_id, 0):
            chunks.append(c)
        return chunks

    return asyncio.run(_run())


def test_supervisor_completes_one_segment(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.plan_artifact import DEFER_REASON

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake_pipeline(**kwargs):
        payload = {
            "intent": "edit",
            "changes_by_file": {
                "a.ts": {
                    "filename": "a.ts",
                    "changes": [{
                        "id": "c1",
                        "symbol": {"name": "A", "full_path": "A", "symbol_type": "variable",
                                   "start_line": 1, "end_line": 1, "code": "export const A = 1\n"},
                        "original_code": "export const A = 1\n",
                        "new_code": "export const A = 2\n",
                        "diff": "-export const A = 1\n+export const A = 2\n",
                        "description": "x",
                    }],
                },
            },
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "B", "reason": DEFER_REASON},
                {"filename": "a.ts", "symbol": "C", "reason": DEFER_REASON},
            ],
            "new_files": [],
        }
        # First call: finish A, defer B+C. Later calls: finish remaining.
        steps = kwargs.get("forced_edit_plan") or []
        if len(steps) == 1 and steps[0].get("symbol") == "B":
            payload = {
                "intent": "edit",
                "changes_by_file": {},
                "skipped_changes": [],
                "new_files": [],
                "plan_answered_steps": [{"filename": "a.ts", "symbol": "B"}],
            }
        elif len(steps) == 1 and steps[0].get("symbol") == "C":
            payload = {
                "intent": "edit",
                "changes_by_file": {},
                "skipped_changes": [],
                "new_files": [],
                "plan_answered_steps": [{"filename": "a.ts", "symbol": "C"}],
            }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield f'data: {json.dumps({"type": "done", "content": ""})}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake_pipeline)

    async def _run():
        started = await bs.start_build(sid, run_id, "u", user_request="build")
        assert started.get("ok")
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    coverages = [c for c in chunks if '"plan_coverage"' in c]
    assert len(coverages) == 1
    assert any('"bseq"' in c for c in chunks)


async def _collect(run_id):
    from services import build_supervisor as bs
    chunks = []
    async for c in bs.tail(run_id, 0):
        chunks.append(c)
    return chunks


def test_edit_live_forwarded_not_buffered(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        yield 'data: {"type": "edit_live", "key": ["plan", 0], "kind": "edit", "content": "x"}\n\n'
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        # Give supervisor a tick to emit
        await asyncio.sleep(0.05)
        run = bs.get_run(run_id)
        buffered = "".join(c for _, c in (run.events if run else []))
        assert "edit_live" not in buffered
        chunks = await _collect(run_id)
        return chunks

    chunks = asyncio.run(_run())
    assert any('"plan_coverage"' in c or '"done"' in c for c in chunks)


def test_every_segment_message_reaches_the_client(sup_env, monkeypatch):
    """Segment-end events must survive into the next segment (no buffer wipe)."""
    from services import build_supervisor as bs
    from services.plan_artifact import DEFER_REASON

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls = {"n": 0}

    async def _fake(**kwargs):
        calls["n"] += 1
        steps = kwargs.get("forced_edit_plan") or []
        deferred = [
            {"filename": "a.ts", "symbol": s["symbol"], "reason": DEFER_REASON}
            for s in steps[1:]
        ]
        sym = steps[0]["symbol"]
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": deferred,
            "new_files": [],
            "plan_answered_steps": [{"filename": "a.ts", "symbol": sym}],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        chunks = []
        # Slow consumer so the supervisor is already in the next segment.
        async for c in bs.tail(run_id, 0):
            chunks.append(c)
            await asyncio.sleep(0.01)
        return chunks

    chunks = asyncio.run(_run())
    assert calls["n"] >= 2
    messages = [c for c in chunks if '"build_message"' in c]
    assert len(messages) == calls["n"]
    assert sum('"build_segment"' in c for c in chunks) == calls["n"] - 1
    # Clients end the stream on the first done: only one, and it comes last.
    dones = [i for i, c in enumerate(chunks) if '"type": "done"' in c]
    assert len(dones) == 1
    assert dones[0] == len(chunks) - 1


def test_edit_live_reaches_attached_tail_but_is_not_replayed(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        yield 'data: {"type": "edit_live", "op": "open", "id": "le_1_0", "step": 0}\n\n'
        await asyncio.sleep(0.05)
        yield 'data: {"type": "edit_live", "op": "close", "id": "le_1_0"}\n\n'
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        attached = await _collect(run_id)
        run = bs.get_run(run_id)
        buffered = "".join(c for _, c in run.events)
        late = await _collect(run_id)
        return attached, buffered, late

    attached, buffered, late = asyncio.run(_run())
    assert any('"edit_live"' in c for c in attached)
    assert "edit_live" not in buffered
    assert not any('"edit_live"' in c for c in late)


def test_double_start_already_running(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _slow(**kwargs):
        await asyncio.sleep(0.2)
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _slow)

    async def _run():
        a = await bs.start_build(sid, run_id, "u", user_request="build")
        b = await bs.start_build(sid, run_id, "u", user_request="build")
        assert a.get("ok")
        assert b.get("mode") == "already_running"
        await _collect(run_id)

    asyncio.run(_run())


def test_plan_failed_keeps_tasks_no_coverage(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _boom(**kwargs):
        yield 'data: {"type": "error", "content": "boom"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _boom)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    failed = [c for c in chunks if '"plan_failed"' in c]
    assert failed
    assert '"tasks": []' not in failed[0]
    assert not any('"plan_coverage"' in c for c in chunks)


def test_stop_releases_pending(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.task_planner import list_tasks

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _slow(**kwargs):
        yield 'data: {"type": "progress", "content": "working"}\n\n'
        await asyncio.sleep(0.3)
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _slow)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await asyncio.sleep(0.05)
        assert bs.request_stop(run_id)
        return await _collect(run_id)

    asyncio.run(_run())
    tasks = [t for t in list_tasks(sid, run_id) if t.get("source") == "plan"]
    assert all(t.get("status") in ("pending", "done") for t in tasks)
    assert not any(t.get("status") == "running" for t in tasks)


def test_build_continuation_flag_off(monkeypatch):
    import database as db
    from services.build_supervisor import build_continuation_enabled

    monkeypatch.setattr(
        db, "get_setting",
        lambda k, d=None: "false" if k == "build_continuation" else (d or ""),
    )
    assert build_continuation_enabled() is False


def test_tail_does_not_block_emit(sup_env, monkeypatch):
    """A slow consumer must not hold the condition across yield."""
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        for i in range(5):
            yield f'data: {json.dumps({"type": "progress", "content": f"p{i}"})}\n\n'
            await asyncio.sleep(0.01)
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        # Slow consumer: sleep between yields
        chunks = []
        async for c in bs.tail(run_id, 0):
            chunks.append(c)
            await asyncio.sleep(0.02)
        return chunks

    chunks = asyncio.run(_run())
    assert any('"done"' in c for c in chunks)


def test_timeout_escalation_raw_keys_then_block(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.plan_artifact import _norm_key

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    seen_timeouts: list = []

    async def _fake(**kwargs):
        timeouts = kwargs.get("plan_step_timeouts") or {}
        seen_timeouts.append(dict(timeouts))
        # Only keep retrying A; B/C not found once.
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "A", "reason": "timed out editing A in a.ts"},
            ],
            "new_files": [],
        }
        if not timeouts:
            payload["skipped_changes"].extend([
                {"filename": "a.ts", "symbol": "B", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "C", "reason": "Symbol not found"},
            ])
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        started = await bs.start_build(sid, run_id, "u", user_request="build")
        assert started.get("ok")
        await _collect(run_id)
        return bs.get_run(run_id)

    run = asyncio.run(_run())
    assert run is not None
    assert run.attempts.get(_norm_key("a.ts", "A"), 0) >= 2
    # Pipeline must see raw (filename, symbol) keys, not casefolded tuples alone.
    raw_seen = [t for t in seen_timeouts if t]
    assert raw_seen, "expected at least one segment with plan_step_timeouts"
    for tmap in raw_seen:
        assert ("a.ts", "A") in tmap
    values = [tmap[("a.ts", "A")] for tmap in raw_seen]
    assert 180.0 in values or values[0] == 180.0
    if len(values) >= 2:
        assert values[1] >= 180.0


def test_deferred_steps_do_not_consume_attempts(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.plan_artifact import DEFER_REASON, _norm_key

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls = {"n": 0}
    after_first = {}

    async def _fake(**kwargs):
        calls["n"] += 1
        steps = kwargs.get("forced_edit_plan") or []
        if calls["n"] == 1:
            payload = {
                "intent": "edit",
                "changes_by_file": {
                    "a.ts": {
                        "filename": "a.ts",
                        "changes": [{
                            "id": "c1",
                            "symbol": {"name": "A", "full_path": "A", "symbol_type": "variable",
                                       "start_line": 1, "end_line": 1, "code": "export const A = 1\n"},
                            "original_code": "export const A = 1\n",
                            "new_code": "export const A = 2\n",
                            "diff": "",
                            "description": "x",
                        }],
                    },
                },
                "skipped_changes": [
                    {"filename": "a.ts", "symbol": "B", "reason": DEFER_REASON},
                    {"filename": "a.ts", "symbol": "C", "reason": DEFER_REASON},
                ],
                "new_files": [],
            }
        else:
            # Capture attempts right as follow-on starts — deferred must be 0.
            run = bs.get_run(run_id)
            if run and not after_first:
                after_first.update(dict(run.attempts))
            sym = steps[0].get("symbol") if steps else "?"
            payload = {
                "intent": "edit",
                "changes_by_file": {
                    "a.ts": {
                        "filename": "a.ts",
                        "changes": [{
                            "id": f"c{sym}",
                            "symbol": {"name": sym, "full_path": sym, "symbol_type": "variable",
                                       "start_line": 1, "end_line": 1, "code": f"export const {sym} = 1\n"},
                            "original_code": f"export const {sym} = 1\n",
                            "new_code": f"export const {sym} = 2\n",
                            "diff": "",
                            "description": "x",
                        }],
                    },
                },
                "skipped_changes": [],
                "new_files": [],
            }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await _collect(run_id)
        return bs.get_run(run_id)

    asyncio.run(_run())
    assert after_first.get(_norm_key("a.ts", "B"), 0) == 0
    assert after_first.get(_norm_key("a.ts", "C"), 0) == 0


def test_symbol_not_found_not_retried(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.task_planner import list_tasks

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls = {"n": 0}

    async def _fake(**kwargs):
        calls["n"] += 1
        payload = {
            "intent": "edit",
            "changes_by_file": {},
            "skipped_changes": [
                {"filename": "a.ts", "symbol": "A", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "B", "reason": "Symbol not found"},
                {"filename": "a.ts", "symbol": "C", "reason": "Symbol not found"},
            ],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await _collect(run_id)

    asyncio.run(_run())
    assert calls["n"] == 1
    tasks = [t for t in list_tasks(sid, run_id) if t.get("source") == "plan"]
    assert all(t.get("status") in ("blocked", "done", "pending") for t in tasks)


def test_stop_mid_segment_pending_ready(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.task_planner import list_tasks
    from services.plan_artifact import plan_run_phase

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _slow(**kwargs):
        yield 'data: {"type": "progress", "content": "working"}\n\n'
        await asyncio.sleep(0.4)
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _slow)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await asyncio.sleep(0.05)
        assert bs.request_stop(run_id)
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    tasks = [t for t in list_tasks(sid, run_id) if t.get("source") == "plan"]
    assert all(t.get("status") == "pending" for t in tasks)
    assert any("Stopped by you" in (t.get("result_summary") or "") for t in tasks)
    assert plan_run_phase(tasks) == "ready"
    assert any('"plan_coverage"' in c or '"done"' in c for c in chunks)


def test_credit_pause_releases_no_forward(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.task_planner import list_tasks

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    pause_updates = []

    async def _fake(**kwargs):
        yield (
            'data: {"type": "credit_paused", "content": '
            '{"pause_id": "p1", "reason": "credits"}}\n\n'
        )
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)
    monkeypatch.setattr(
        "services.anthropic_billing.update_credit_pause_status",
        lambda pid, status, dlog=None: pause_updates.append((pid, status)),
    )

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    assert any('"build_paused"' in c for c in chunks)
    assert not any('"credit_paused"' in c for c in chunks)
    tasks = [t for t in list_tasks(sid, run_id) if t.get("source") == "plan"]
    assert not any(t.get("status") == "running" for t in tasks)
    assert ("p1", "superseded") in pause_updates


def _edit_payload():
    return {
        "intent": "edit",
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "changes": [{
                    "id": "c1",
                    "symbol": {"name": "A", "full_path": "A", "symbol_type": "variable",
                               "start_line": 1, "end_line": 1, "code": "export const A = 1\n"},
                    "original_code": "export const A = 1\n",
                    "new_code": "export const A = 2\n",
                    "diff": "-export const A = 1\n+export const A = 2\n",
                    "description": "x",
                }],
            },
        },
        "skipped_changes": [],
        "new_files": [],
    }


def _saved_segment_messages(sid):
    import database as db

    with db.get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT content FROM chat_messages WHERE session_id = ? AND content LIKE ?",
            (sid, "__NATURAL_AND_RESULT__%"),
        ).fetchall()
    return [r["content"] for r in rows]


def test_credit_pause_keeps_partial_edits_in_chat(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        yield 'data: {"type": "credit_paused", "content": {"pause_id": "p1"}}\n\n'
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(_edit_payload())})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)
    monkeypatch.setattr(
        "services.anthropic_billing.update_credit_pause_status", lambda *a, **k: None,
    )

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        return await _collect(run_id)

    chunks = asyncio.run(_run())
    assert any('"build_paused"' in c for c in chunks)
    assert any('"build_message"' in c for c in chunks)
    assert len(_saved_segment_messages(sid)) == 1


def test_stop_without_result_saves_no_empty_message(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        yield 'data: {"type": "progress", "content": "working"}\n\n'
        await asyncio.sleep(0.2)
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(_edit_payload())})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await asyncio.sleep(0.05)
        bs.request_stop(run_id)
        return await _collect(run_id)

    asyncio.run(_run())
    # Stop is polled per chunk, so the segment is cut before smart_result; a
    # stop with no result must not invent an empty message.
    assert _saved_segment_messages(sid) == []


def test_reattach_with_after(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]

    async def _fake(**kwargs):
        for i in range(3):
            yield f'data: {json.dumps({"type": "progress", "content": f"p{i}"})}\n\n'
        yield 'data: {"type": "smart_result", "content": "{}"}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake)

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await asyncio.sleep(0.05)
        run = bs.get_run(run_id)
        assert run and run.events
        after = run.events[0][0]
        mid = []
        async for c in bs.tail(run_id, after):
            mid.append(c)
        return mid

    chunks = asyncio.run(_run())
    assert chunks
    assert any('"done"' in c for c in chunks)


# ── QA-blocked step: retried, bounded, and visible ───────────────────────────

def _qa_fake_pipeline(calls):
    """One change per forced step, so each segment produces what it was asked for."""
    async def _fake(**kwargs):
        steps = kwargs.get("forced_edit_plan") or []
        calls.append([(s.get("symbol"), s.get("description")) for s in steps])
        changes = []
        for s in steps:
            sym = s.get("symbol")
            changes.append({
                "id": f"c{len(calls)}{sym}",
                "symbol": {"name": sym, "full_path": sym, "symbol_type": "variable",
                           "start_line": 1, "end_line": 1, "code": f"export const {sym} = 1\n"},
                "original_code": f"export const {sym} = 1\n",
                "new_code": f"export const {sym} = 2\n",
                "diff": "",
                "description": "x",
            })
        payload = {
            "intent": "edit",
            "changes_by_file": {"a.ts": {"filename": "a.ts", "changes": changes}},
            "skipped_changes": [],
            "new_files": [],
        }
        yield f'data: {json.dumps({"type": "smart_result", "content": json.dumps(payload)})}\n\n'
        yield 'data: {"type": "done", "content": ""}\n\n'
    return _fake


def _scripted_qa(verdict_for):
    async def _qa(session_id, user_id, parsed, *, steps=None, **kw):
        n = 0
        for fd in (parsed.get("changes_by_file") or {}).values():
            for ch in fd.get("changes") or []:
                sym = ch["symbol"]["name"]
                blocked = verdict_for(sym)
                ch["qa_result"] = {
                    "verdict": "blocked" if blocked else "safe",
                    "qa_score": 3 if blocked else 9,
                    "summary": "s",
                    "logic_errors": ["`compact` is never used; 'Editor 9/10' missing."] if blocked else [],
                    "plan_deviation": "",
                }
                ch["confidence"] = ch["qa_result"]["qa_score"]
                n += 1
        return n
    return _qa


def test_blocked_qa_step_is_retried_with_the_complaint_and_then_passes(sup_env, monkeypatch):
    from services import build_supervisor as bs
    from services.plan_artifact import _norm_key

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls: list = []
    seen_a = {"n": 0}

    def _verdict(sym):
        if sym != "A":
            return False
        seen_a["n"] += 1
        return seen_a["n"] == 1  # blocked once, then safe

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _qa_fake_pipeline(calls))
    monkeypatch.setattr("services.plan_build_qa.run_segment_qa", _scripted_qa(_verdict))

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        chunks = await _collect(run_id)
        return chunks, bs.get_run(run_id)

    chunks, run = asyncio.run(_run())
    assert len(calls) == 2, calls
    retried = dict(calls[1])
    assert set(retried) == {"A"}
    assert "Previous attempt was incomplete" in (retried["A"] or "")
    assert "compact" in (retried["A"] or "")
    assert run.attempts.get(_norm_key("a.ts", "A"), 0) == 1

    msgs = _saved_segment_messages(sid)
    assert len(msgs) == 2
    assert "Step review" in msgs[0] and "incomplete" in msgs[0]
    assert "Step review" in msgs[1] and "complete after retry" in msgs[1]

    rows = [json.loads(c[6:])["summary"] for c in chunks if '"tool_activity"' in c and '"phase": "end"' in c]
    assert any("incomplete" in r and "retrying A" in r for r in rows), rows
    assert any("0 incomplete" in r for r in rows), rows

    covs = [json.loads(c[6:]) for c in chunks if '"plan_coverage"' in c]
    assert covs and covs[-1].get("ok", True) is not False


def test_blocked_qa_retry_is_capped_by_max_attempts(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls: list = []
    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _qa_fake_pipeline(calls))
    monkeypatch.setattr("services.plan_build_qa.run_segment_qa", _scripted_qa(lambda sym: sym == "A"))

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        await _collect(run_id)
        return bs.get_run(run_id)

    asyncio.run(_run())
    a_calls = [c for c in calls if any(s == "A" for s, _ in c)]
    assert len(a_calls) == bs.MAX_ATTEMPTS, calls
    msgs = _saved_segment_messages(sid)
    assert any("still incomplete after" in m for m in msgs)


def test_safe_qa_adds_no_retry_and_still_shows_the_review(sup_env, monkeypatch):
    from services import build_supervisor as bs

    sid, run_id = sup_env["sid"], sup_env["run_id"]
    calls: list = []
    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _qa_fake_pipeline(calls))
    monkeypatch.setattr("services.plan_build_qa.run_segment_qa", _scripted_qa(lambda sym: False))

    async def _run():
        await bs.start_build(sid, run_id, "u", user_request="build")
        return await _collect(run_id)

    asyncio.run(_run())
    assert len(calls) == 1
    msgs = _saved_segment_messages(sid)
    assert len(msgs) == 1
    assert "Checked 3 step(s) against the plan: 3 passed review, 0 incomplete." in msgs[0]
    assert 'not test results' in msgs[0]
