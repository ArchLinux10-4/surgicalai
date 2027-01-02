"""Typed Build and local Build for offline models."""
from __future__ import annotations

import json

import pytest

import database

from test_plan_build import _long_plan, _stream, plan_db  # noqa: F401  (plan_db is a fixture)
from services.offline import offline_plan_build, offline_tools
from services.plan_artifact import _plan_tasks, latest_plan_run, persist_plan_from_assistant_text


def _go_offline(monkeypatch, model):
    seen = {"supervisor": 0, "offline": []}

    async def _start_build(*a, **k):
        seen["supervisor"] += 1
        return {"ok": False}

    async def _offline(*, session_files, user_request, conversation_history, session_id="",
                       project_memory="", session_summary="", user_id="", mode="edit",
                       client_inbox=None):
        seen["offline"].append(user_request)
        yield 'data: {"type": "done", "content": ""}\n\n'

    # Real settings in the test's own database (the caller uses plan_db).
    database.set_setting("architect_model", f"ollama:{model}")
    database.set_setting("ollama_model", model)
    monkeypatch.setattr("services.build_supervisor.start_build", _start_build)
    monkeypatch.setattr("services.offline.offline_pipeline.run_offline_stream", _offline)
    # A saved reply would start a background memory update that outlives the test
    # and calls the real Ollama.
    monkeypatch.setattr("services.user_memory.schedule_memory_update", lambda *a, **k: None)
    return seen


@pytest.mark.ollama_down  # the saved reply schedules a local memory update
@pytest.mark.parametrize("continuation", [True, False])
def test_offline_typed_build_never_starts_a_cloud_build(plan_db, monkeypatch, continuation):
    persist_plan_from_assistant_text(plan_db["sid"], _long_plan(), user_id="user-a")
    seen = _go_offline(monkeypatch, "qwen2.5-coder:7b")
    monkeypatch.setattr(
        "services.build_supervisor.build_continuation_enabled", lambda: continuation)
    calls, body = _stream(monkeypatch, plan_db["sid"], "build the plan")
    assert seen["supervisor"] == 0
    assert "kwargs" not in calls and seen["offline"] == []
    assert "needs a large local model" in body
    assert '"type": "error"' not in body and '"type": "done"' in body


def test_offline_ordinary_edit_still_reaches_the_offline_stream(plan_db, monkeypatch):
    persist_plan_from_assistant_text(plan_db["sid"], _long_plan(), user_id="user-a")
    seen = _go_offline(monkeypatch, "qwen2.5-coder:7b")
    _stream(monkeypatch, plan_db["sid"], "fix the typo")
    assert seen["offline"] == ["fix the typo"]


# ── Plan drafting ──────────────────────────────────────────────────────────

def _plan_turn(monkeypatch, sid, model):
    from routers import chat as chat_router
    from test_mode_selector import _drain, _run

    _go_offline(monkeypatch, model)
    modes = []

    async def _chat_stream(messages, **kwargs):
        modes.append(kwargs.get("mode"))
        yield "data: " + json.dumps({"type": "token", "content": _long_plan()}) + "\n\n"
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr(chat_router, "run_chat_stream", _chat_stream)
    # smart_stream wants some backend configured; no key is used by these turns.
    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda *a, **k: "test-key")
    request = type("R", (), {"state": type("S", (), {"user_id": "user-a"})()})()
    response = _run(chat_router.smart_stream(
        {"session_id": sid, "message": "plan it", "mode": "plan"}, request))
    return modes, _run(_drain(response))


@pytest.mark.ollama_down
def test_large_local_model_drafts_and_saves_a_plan(plan_db, monkeypatch):
    modes, body = _plan_turn(monkeypatch, plan_db["sid"], "qwen3.8:27b")
    assert modes == ["plan"]
    assert '"type": "plan_ready"' in body
    assert latest_plan_run(plan_db["sid"])["phase"] == "ready"


@pytest.mark.ollama_down
def test_small_local_model_still_gets_ask(plan_db, monkeypatch):
    modes, body = _plan_turn(monkeypatch, plan_db["sid"], "qwen2.5-coder:7b")
    assert modes == ["ask"]
    assert "plan_ready" not in body
    assert latest_plan_run(plan_db["sid"]) is None


@pytest.mark.ollama_down
@pytest.mark.parametrize("mode", ["plan", "ask"])
def test_local_ask_and_plan_reach_the_tool_loop_without_write_tools(plan_db, monkeypatch, mode):
    import asyncio

    from services.pipeline import run_chat_stream

    _go_offline(monkeypatch, "qwen3.8:27b")
    seen = []

    async def _loop(**kwargs):
        seen.append(kwargs["mode"])
        yield 'data: {"type": "token", "content": "ok"}\n\n'

    monkeypatch.setattr(offline_tools, "run_local_tool_loop", _loop)

    async def _drain_all():
        return [c async for c in run_chat_stream(
            [{"role": "user", "content": "hi"}], mode=mode, session_id="s")]

    asyncio.run(_drain_all())
    assert seen == [mode]
    names = {t["function"]["name"] for t in offline_tools.build_local_tools(
        mode, repo_enabled=True, local_enabled=False, git_enabled=False)}
    assert not names & {"write_file", "edit_file", "write_new_file"}


def test_plan_instructions_forbid_edits_and_ask_for_the_fence():
    text = offline_tools.local_tool_instructions(
        "plan", repo_enabled=False, local_enabled=False, git_enabled=False, file_index="")
    assert "implementation_plan" in text and "Do not edit" in text
    assert "write_file" not in text and "Ask mode" not in text


def test_picker_rows_say_which_local_models_have_tools():
    from services.offline.ollama_models import offline_model_choices

    rows = {m["id"]: m for m in offline_model_choices(["qwen3.8:27b", "llama3:8b"])}
    assert (rows["ollama:qwen3.8:27b"]["tools"], rows["ollama:qwen3.8:27b"]["large"]) == (True, True)
    assert rows["ollama:qwen2.5-coder:7b"]["tools"] is False
    assert (rows["ollama:llama3:8b"]["tools"], rows["ollama:llama3:8b"]["large"]) == (False, False)


# ── Local Build ────────────────────────────────────────────────────────────

TWO_STEPS = [
    {"filename": "a.py", "symbol": "foo", "description": "return 1"},
    {"filename": "a.py", "symbol": "bar", "description": "return 2"},
]
SOURCE = "def foo():\n    pass\n\n\ndef bar():\n    pass\n"


def _plan_body():
    return (
        "## Problem\n" + ("Fix the helpers so they work for everyone. " * 12) + "\n\n"
        "## Chosen approach\n" + ("Change one function per step. " * 12) + "\n\n"
        "```implementation_plan\n" + json.dumps({"steps": TWO_STEPS}) + "\n```\n"
    )


def _loop_result(name, before, after):
    built = offline_tools._build_file_change(
        filename=name, file_id="f1", original=before, new_code=after, description="edit")
    return {"changes_by_file": {name: {
        "filename": name, "file_id": "f1", "changes": [built["change"]]}}, "new_files": []}


def _fake_loop(monkeypatch, edits, seen):
    """Each entry is (old, new) applied to a.py, None for no proposal, or an exception."""

    async def _loop(**kwargs):
        content = kwargs["session_files"][0]["content"]
        seen.append({"content": content, "inbox": kwargs["client_inbox"], "mode": kwargs["mode"]})
        edit = edits[len(seen) - 1]
        if isinstance(edit, Exception):
            raise edit
        yield "data: " + json.dumps({"type": "token", "content": f"step {len(seen)}"}) + "\n\n"
        if edit:
            result = _loop_result("a.py", content, content.replace(*edit))
            yield "data: " + json.dumps(
                {"type": "smart_result", "content": json.dumps(result)}) + "\n\n"

    monkeypatch.setattr(offline_tools, "run_local_tool_loop", _loop)


def _setup_build(plan_db, monkeypatch, model="qwen3.8:27b"):
    sid = plan_db["sid"]
    with database.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content) VALUES (?, ?, ?, ?)",
            ("f1", sid, "a.py", SOURCE))
        conn.commit()
    persist_plan_from_assistant_text(sid, _plan_body(), user_id="user-a")
    seen = _go_offline(monkeypatch, model)
    for name in ("require_local", "require_recent_ollama", "unload_other_large_models"):
        monkeypatch.setattr(offline_plan_build, name, lambda *a, **k: None)
    monkeypatch.setattr(offline_plan_build, "bundled_app_path", lambda: "")
    return sid, latest_plan_run(sid)["run_id"], seen


def _request():
    return type("R", (), {"state": type("S", (), {"user_id": "user-a"})()})()


def _implement(sid):
    from routers import chat as chat_router
    from test_mode_selector import _drain, _run

    async def _go():
        response = await chat_router.implement_plan({"session_id": sid}, _request())
        return await _drain(response)

    body = _run(_go())
    return body, [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def _statuses(sid, run_id):
    return [t["status"] for t in _plan_tasks(sid, run_id)]


def _saved_replies(sid):
    with database.get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT content, metadata FROM chat_messages WHERE session_id = ? "
            "AND role = 'assistant'", (sid,)).fetchall()
    return [(r["content"], json.loads(r["metadata"] or "{}")) for r in rows]


@pytest.mark.ollama_down
def test_large_local_build_carries_steps_forward_and_ends_covered(plan_db, monkeypatch):
    sid, run_id, seen = _setup_build(plan_db, monkeypatch)
    turns = []
    _fake_loop(monkeypatch, [
        ("def foo():\n    pass", "def foo():\n    return 1"),
        ("def bar():\n    pass", "def bar():\n    return 2"),
    ], turns)
    monkeypatch.setattr(
        "services.pipeline.run_natural_pipeline_stream",
        lambda **k: pytest.fail("cloud pipeline used"))

    body, events = _implement(sid)

    assert seen["supervisor"] == 0
    assert [t["mode"] for t in turns] == ["edit", "edit"]
    assert [t["inbox"] for t in turns] == [None, None]
    assert "return 1" in turns[1]["content"]
    results = [e for e in events if e["type"] == "smart_result"]
    assert len(results) == 1
    merged = json.loads(results[0]["content"])["changes_by_file"]["a.py"]["changes"]
    assert len(merged) == 1
    assert merged[0]["original_code"] == SOURCE
    assert "return 1" in merged[0]["new_code"] and "return 2" in merged[0]["new_code"]
    assert [e["type"] for e in events].count("plan_step_result") == 2
    coverage = next(e for e in events if e["type"] == "plan_coverage")
    assert coverage["coverage"]["ok"] is True
    assert [t["status"] for t in coverage["tasks"]] == ["done", "done"]
    assert events[-1]["type"] == "done"
    assert _statuses(sid, run_id) == ["done", "done"]
    (content, metadata), = _saved_replies(sid)
    assert content.startswith("__NATURAL_AND_RESULT__:")
    assert metadata["mode"] == "plan_implement"
    # Nothing was written.
    with database.get_db_ctx() as conn:
        assert conn.execute(
            "SELECT content FROM session_files WHERE id = 'f1'").fetchone()["content"] == SOURCE
    assert not offline_plan_build.is_local_run_active(run_id)


@pytest.mark.ollama_down
def test_a_failed_step_is_blocked_and_earlier_proposals_are_kept(plan_db, monkeypatch):
    sid, run_id, _ = _setup_build(plan_db, monkeypatch)
    _fake_loop(monkeypatch, [("def foo():\n    pass", "def foo():\n    return 1"),
                             RuntimeError("model crashed")], [])

    _, events = _implement(sid)

    assert [e["type"] for e in events].count("smart_result") == 1
    assert _statuses(sid, run_id) == ["done", "blocked"]
    assert any(e["type"] == "plan_coverage" for e in events)
    assert events[-1]["type"] == "done"


@pytest.mark.ollama_down
def test_a_first_step_with_no_proposal_fails_the_plan(plan_db, monkeypatch):
    sid, run_id, _ = _setup_build(plan_db, monkeypatch)
    turns = []
    _fake_loop(monkeypatch, [None, None], turns)

    _, events = _implement(sid)

    assert len(turns) == 1
    assert any(e["type"] == "plan_failed" for e in events)
    assert not any(e["type"] == "smart_result" for e in events)
    assert _statuses(sid, run_id) == ["blocked", "pending"]
    assert events[-1]["type"] == "done"
    assert len(_saved_replies(sid)) == 1


@pytest.mark.ollama_down
def test_second_build_is_refused_and_stop_ends_the_run(plan_db, monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from routers import chat as chat_router
    from test_mode_selector import _run

    sid, run_id, _ = _setup_build(plan_db, monkeypatch)
    started = []

    async def _hang(**kwargs):
        started.append(1)
        yield 'data: {"type": "progress", "content": "thinking"}\n\n'
        await asyncio.sleep(60)

    monkeypatch.setattr(offline_tools, "run_local_tool_loop", _hang)

    async def _go():
        response = await chat_router.implement_plan({"session_id": sid}, _request())
        body = []

        async def _read():
            async for chunk in response.body_iterator:
                body.append(chunk)

        reader = asyncio.create_task(_read())
        while not started:
            await asyncio.sleep(0.05)
        with pytest.raises(HTTPException) as second:
            await chat_router.implement_plan({"session_id": sid}, _request())
        assert second.value.status_code == 409
        # The refused call must not have released the running build's steps.
        assert _statuses(sid, run_id) == ["running", "pending"]
        await chat_router.build_stop(run_id, _request())
        await asyncio.wait_for(reader, 10)
        return "".join(body)

    body = _run(_go())

    assert "Stopped by you" in body and '"type": "done"' in body
    assert _statuses(sid, run_id) == ["pending", "pending"]
    assert not offline_plan_build.is_local_run_active(run_id)


@pytest.mark.ollama_down
def test_a_client_that_goes_away_releases_the_steps(plan_db, monkeypatch):
    from routers import chat as chat_router
    from test_mode_selector import _run

    sid, run_id, _ = _setup_build(plan_db, monkeypatch)
    _fake_loop(monkeypatch, [("def foo():\n    pass", "def foo():\n    return 1")] * 2, [])

    async def _go():
        response = await chat_router.implement_plan({"session_id": sid}, _request())
        async for chunk in response.body_iterator:
            if '"type": "token"' in chunk:
                break
        await response.body_iterator.aclose()

    _run(_go())

    assert _statuses(sid, run_id) == ["pending", "pending"]
    assert not offline_plan_build.is_local_run_active(run_id)


@pytest.mark.ollama_down
def test_typed_build_on_a_large_model_builds_locally(plan_db, monkeypatch):
    sid, run_id, seen = _setup_build(plan_db, monkeypatch)
    _fake_loop(monkeypatch, [
        ("def foo():\n    pass", "def foo():\n    return 1"),
        ("def bar():\n    pass", "def bar():\n    return 2"),
    ], [])

    _, body = _stream(monkeypatch, sid, "build the plan")

    assert seen["supervisor"] == 0 and seen["offline"] == []
    assert '"type": "plan_coverage"' in body and '"type": "done"' in body
    assert _statuses(sid, run_id) == ["done", "done"]
    assert [m["mode"] for _, m in _saved_replies(sid)] == ["plan_implement"]


@pytest.mark.ollama_down
def test_small_model_build_button_keeps_the_cloud_path(plan_db, monkeypatch):
    sid, _run_id, seen = _setup_build(plan_db, monkeypatch, model="qwen2.5-coder:7b")
    monkeypatch.setattr(
        offline_plan_build, "start_local_build", lambda **k: pytest.fail("local build used"))

    from fastapi import HTTPException
    monkeypatch.setattr("services.build_supervisor.build_continuation_enabled", lambda: True)
    with pytest.raises(HTTPException):  # the supervisor stub declines to start
        _implement(sid)

    assert seen["supervisor"] == 1


@pytest.mark.ollama_down
def test_a_step_covered_by_an_earlier_edit_does_not_halt_the_build(plan_db, monkeypatch):
    sid, run_id, _ = _setup_build(plan_db, monkeypatch)
    _fake_loop(monkeypatch, [("pass", "return 1"), None], [])

    _, events = _implement(sid)

    assert _statuses(sid, run_id) == ["done", "pending"]
    result = json.loads(next(e for e in events if e["type"] == "smart_result")["content"])
    assert result["skipped_changes"][0]["reason"] == offline_plan_build.CHECK_EARLIER
    assert not any("did not finish" in e.get("content", "") for e in events)


@pytest.mark.ollama_down
def test_leaving_mid_build_keeps_the_finished_steps_edits(plan_db, monkeypatch):
    from routers import chat as chat_router
    from test_mode_selector import _run

    sid, _run_id, _ = _setup_build(plan_db, monkeypatch)
    _fake_loop(monkeypatch, [("def foo():\n    pass", "def foo():\n    return 1"),
                             ("def bar():\n    pass", "def bar():\n    return 2")], [])

    async def _go():
        response = await chat_router.implement_plan({"session_id": sid}, _request())
        async for chunk in response.body_iterator:
            if "step 2" in chunk:
                break
        await response.body_iterator.aclose()

    _run(_go())

    (content, _metadata), = _saved_replies(sid)
    assert "return 1" in content and "return 2" not in content


@pytest.mark.ollama_down
@pytest.mark.parametrize("message", ["fix the typo", "build the plan"])
def test_other_edits_wait_while_a_local_build_runs(plan_db, monkeypatch, message):
    sid, run_id, seen = _setup_build(plan_db, monkeypatch)
    monkeypatch.setitem(offline_plan_build._ACTIVE, run_id, {"session_id": sid, "stop": False})

    calls, body = _stream(monkeypatch, sid, message)

    assert "still running" in body
    assert "kwargs" not in calls and seen["offline"] == []


def test_multi_line_edit_keeps_crlf_endings():
    before = "def foo():\r\n    pass\r\n"
    after, error = offline_tools._apply_unique_edit(
        before, "def foo():\n    pass", "def foo():\n    return 1", replace_all=False)
    assert error is None and after == "def foo():\r\n    return 1\r\n"
