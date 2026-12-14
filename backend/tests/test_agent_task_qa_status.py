"""What an Agent-mode user is told while QA reviews and heals a task.

The pipeline emits two kinds of QA status while it works:

* ``progress`` text ("Running QA...", "Fixing 1 blocked change(s)...",
  "Re-QA ...") and ``tool_activity``;
* ``qa_progress`` records, which only drive the "checking / fixing round N"
  label on a *pending* diff card.

An Agent task has no pending card: its card is sent after QA finishes. So the
user-visible status of a heal round must arrive as ``task_progress``. This
drives the real ``/api/chat/execute-task`` endpoint with the pipeline replaced
by the event sequence a live Agent run produced (sandbox run9 / p12_A).
"""
import json

from test_repositories import env  # noqa: F401  (fixture re-use)


def _sse(obj):
    return "data: " + json.dumps(obj) + "\n\n"


def _live_agent_sequence():
    """Event order from a real Agent task that was blocked, healed and re-reviewed."""
    cid = "chg-1"
    yield _sse({"type": "tool_activity", "id": "at2", "phase": "start", "kind": "qa",
                "label": "Running QA", "done_label": "Ran QA", "target": "1 change"})
    yield _sse({"type": "progress", "content": "Running QA on 1 change(s)..."})
    yield _sse({"type": "qa_progress", "change_id": cid, "phase": "reviewed",
                "verdict": "blocked", "score": 2, "done": 1, "total": 1})
    yield _sse({"type": "qa_progress", "change_id": cid, "phase": "fixing",
                "round": 1, "rounds": 2})
    yield _sse({"type": "progress", "content": "\U0001F501 Fixing 1 blocked change(s) \u2014 attempt 1/2..."})
    yield _sse({"type": "progress",
                "content": "Re-QA \u2705 auth_middleware: call_next is now awaited. (score: 9)"})
    yield _sse({"type": "tool_activity", "id": "at2", "phase": "end", "ok": True,
                "summary": "QA finished"})
    yield _sse({"type": "done", "content": "", "model": "claude-fake"})


def _run_task(env, monkeypatch):
    from services import pipeline
    from services.task_planner import create_tasks

    async def fake_pipeline(*_a, **_k):
        for chunk in _live_agent_sequence():
            yield chunk

    monkeypatch.setattr(pipeline, "run_natural_pipeline_stream", fake_pipeline)
    client = env["client"]
    session = client.post("/api/chat/sessions", json={"title": "Agent QA"}).json()
    (task,) = create_tasks(session["id"], "run-1", [
        {"title": "Add middleware", "detail": "Add request_id_middleware", "kind": "code"},
    ])
    events = []
    with client.stream("POST", "/api/chat/execute-task", json={
        "session_id": session["id"], "run_id": "run-1", "task_id": task["id"],
    }) as res:
        assert res.status_code == 200
        for line in res.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events, task


def test_agent_user_sees_the_heal_round_as_task_progress(env, monkeypatch):
    events, task = _run_task(env, monkeypatch)
    said = [e["content"] for e in events if e.get("type") == "task_progress"]
    assert any("Running QA" in s for s in said), said
    assert any("Fixing 1 blocked change(s)" in s and "attempt 1/2" in s for s in said), said
    assert any("Re-QA" in s and "score: 9" in s for s in said), said
    assert all(e.get("id") == task["id"] for e in events if e.get("type") == "task_progress"), \
        "every progress line is tied to the task it belongs to"


def test_agent_user_sees_qa_as_a_tool_activity_row(env, monkeypatch):
    events, task = _run_task(env, monkeypatch)
    rows = [e for e in events if e.get("type") == "tool_activity" and e.get("kind") == "qa"
            or (e.get("type") == "tool_activity" and e.get("id") == "at2")]
    assert [r["phase"] for r in rows] == ["start", "end"]
    assert all(r.get("task_id") == task["id"] for r in rows)


def test_the_task_stream_ends_cleanly(env, monkeypatch):
    events, _ = _run_task(env, monkeypatch)
    assert events[0]["type"] == "task_start"
    assert events[-1]["type"] == "done"
