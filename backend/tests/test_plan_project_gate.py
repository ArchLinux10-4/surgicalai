"""Exercise real plan tasks, SQLite, folder auto-apply and the compiler feedback loop."""
import asyncio
import json
import uuid
from unittest.mock import AsyncMock

import pytest

from services import build_supervisor as supervisor
from services.task_planner import create_tasks, list_tasks
from test_agent_build_fixes import env, _open_session
from test_build_apply import _change


@pytest.fixture
def project(env, monkeypatch):
    from services.repositories import repository_for_session

    client, folder, sid = _open_session(env, "gate")
    rid = repository_for_session(sid)["id"]
    (folder / "tsconfig.json").write_text(json.dumps({
        "compilerOptions": {"strict": True, "noEmit": True, "skipLibCheck": True},
        "include": ["*.ts"],
    }))
    (folder / "panel.ts").write_text("export const panel = 1\n")
    response = client.post(f"/api/repositories/{rid}/stage",
                           json={"session_id": sid, "path": "panel.ts"})
    assert response.is_success
    assert client.patch(f"/api/repositories/{rid}", json={"auto_apply": True}).is_success
    run = str(uuid.uuid4())
    create_tasks(sid, run, [
        {"title": "Poll", "detail": "Create poll", "source": "plan", "kind": "create",
         "filename": "poll.ts", "symbol": "poll.ts"},
        {"title": "Panel", "detail": "Use poll", "source": "plan", "kind": "code",
         "filename": "panel.ts", "symbol": "panel"},
    ])
    monkeypatch.setattr("database.get_setting", lambda k, d=None: "0" if k == "plan_build_qa" else d)
    final_review = AsyncMock(return_value=[])
    monkeypatch.setattr("services.build_final_review.review_build", final_review)
    yield folder, sid, run
    final_review.assert_not_called()


def simulate(project, monkeypatch, *, fail_forever=False):
    folder, sid, run = project
    calls = []

    async def generate(**kwargs):
        calls.append(kwargs["forced_edit_plan"])
        assert (folder / "panel.ts").read_text() == "export const panel = 1\n"
        [step] = calls[-1]
        provider = step['filename'] == 'poll.ts'
        poll = "export const poll = (options: {read: number}) => options.read\n"
        if provider:
            assert not (folder / "poll.ts").exists()
        else:
            assert step['filename'] == 'panel.ts'
            assert (folder / 'poll.ts').read_text() == poll
            assert next(f for f in kwargs["session_files"] if f["filename"] == "panel.ts")[
                "content"] == "export const panel = 1\n"
        field = "readProjects" if fail_forever or len(calls) == 2 else "read"
        code = "import { poll } from './poll'\nexport const panel = poll({ " + field + ": 1 })"
        parsed = {
            "summary": "Built " + step['filename'],
            "changes_by_file": {} if provider else {"panel.ts": {"filename": "panel.ts", "changes": [
                _change("c1", "panel", "export const panel = 1", code),
            ]}},
            "new_files": [{"filename": "poll.ts", "language": "ts",
                           "content": poll}] if provider else [],
        }
        yield "data: " + json.dumps({"type": "build_steps", "steps": [
            {**step, "id": i} for i, step in enumerate(calls[-1])
        ]})
        for i in range(len(calls[-1])):
            yield "data: " + json.dumps({"type": "build_step", "id": i, "status": "done"})
        yield "data: " + json.dumps({"type": "smart_result", "content": json.dumps(parsed)})

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", generate)

    async def execute():
        await supervisor.start_build(sid, run, "user-a", user_request="Build plan")
        return [json.loads(c[6:]) async for c in supervisor.tail(run, 0)]

    events = asyncio.run(execute())
    assert not [e for e in events if e.get("type") == "error"], events
    return calls, events, list_tasks(sid, run)


def test_cross_file_failure_reaches_retry_before_auto_apply(project, monkeypatch):
    folder, _, _ = project
    calls, events, tasks = simulate(project, monkeypatch)
    assert [[s['filename'] for s in c] for c in calls] == [['poll.ts'], ['panel.ts'], ['panel.ts']], events
    assert ('poll.ts', 'poll.ts') not in supervisor.get_run(project[2]).attempts
    retry = calls[2][0]["description"]
    assert retry.startswith("Compiler diagnostics:\npanel.ts:")
    assert "TS2353" in retry and "readProjects" in retry and "Use poll" in retry
    assert "2: export const panel = poll({ readProjects: 1 })" in retry
    assert "read: 1" in (folder / "panel.ts").read_text()
    assert (folder / "poll.ts").exists()
    assert all(t["status"] == "done" for t in tasks)
    assert len([e for e in events if e["type"] == "plan_step_result"]) == 2
    # The new file compiled on its own, so it is written in the first segment.
    # Only the consumer the compiler named is held and repaired.
    assert [e["status"] for e in events if e["type"] == "build_step"] == [
        "done", "blocked", "done",
    ]


@pytest.mark.parametrize("unavailable", [True, False])
def test_no_write_or_success_on_failure(project, monkeypatch, unavailable):
    folder, _, _ = project

    def check(root, candidates):
        if unavailable:
            raise RuntimeError("Compiler missing")
        return ["poll.ts:1:11 TS2304: Cannot find name 'unchanged'."]

    monkeypatch.setattr("services.project_typecheck.check_project", check)
    calls, events, tasks = simulate(project, monkeypatch, fail_forever=True)
    assert len(calls) == (1 if unavailable else supervisor.MAX_ATTEMPTS)
    assert all([s['filename'] for s in c] == ['poll.ts'] for c in calls)
    assert [t['status'] for t in tasks] == ['blocked', 'pending']
    assert not any(t["status"] == "done" for t in tasks)
    assert not any(e["type"] == "plan_step_result" for e in events)
    assert not any(e.get("status") == "done" for e in events)
    assert (folder / "panel.ts").read_text() == "export const panel = 1\n"
    assert not (folder / "poll.ts").exists()


def test_review_rejection_stops_before_dependent_consumer(project, monkeypatch):
    """A low-scored creation must never reach disk or unlock its consumer."""
    folder, _, _ = project
    batches = []

    def check(root, candidates):
        batches.append(set(candidates))
        if "poll.ts" not in candidates:
            return ["panel.ts:1:22 TS2307 Cannot find module './poll'."]
        return []

    async def review(**kwargs):
        if kwargs["filename"] == "poll.ts":
            return {"verdict": "warning", "qa_score": 4, "type_errors": ["Missing read contract"]}
        return {"verdict": "safe", "qa_score": 10}

    monkeypatch.setattr("database.get_setting", lambda k, d=None: "1" if k == "plan_build_qa" else d)
    monkeypatch.setattr("services.pipeline.run_qa_agent", review)
    monkeypatch.setattr("services.project_typecheck.check_project", check)
    calls, events, tasks = simulate(project, monkeypatch)
    assert batches == [{"poll.ts"}] * supervisor.MAX_ATTEMPTS
    assert [[s['filename'] for s in c] for c in calls] == [['poll.ts']] * supervisor.MAX_ATTEMPTS
    assert "Missing read contract" in calls[1][0]["description"]
    assert [t['status'] for t in tasks] == ['blocked', 'pending']
    assert not any(t["status"] == "done" for t in tasks)
    assert not any(e["type"] == "plan_step_result" for e in events)
    assert (folder / "panel.ts").read_text() == "export const panel = 1\n"
    assert not (folder / "poll.ts").exists()
