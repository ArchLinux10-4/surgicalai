"""Agent-task hand-off to the segmented build supervisor.

Keeps a background finalizer so a dropped client never leaves the Agent task
row running forever, and never lets Resume start a second build on the same
files (the disconnect guard skips handed-off tasks).
"""
from __future__ import annotations

import asyncio

from services import build_supervisor as bs
from services.plan_artifact import (
    forced_edit_plan_from_run,
    handoff_user_request,
    plan_run_phase,
    supersede_plan_run,
)
from services.task_planner import (
    cancel_requested_for_run,
    list_tasks,
    mark_pending_cancelled,
    update_task,
)

POLL_S = 3.0
_finalizers: dict[str, asyncio.Task] = {}


def handoff_progress(session_id: str, build_run_id: str) -> tuple[int, int]:
    rows = [
        t for t in list_tasks(session_id, build_run_id)
        if (t.get("source") or "") == "plan"
    ]
    return sum(1 for t in rows if t.get("status") == "done"), len(rows)


async def start_agent_handoff(
    *,
    session_id: str,
    agent_run_id: str,
    task_id: str,
    build_run_id: str,
    user_id: str,
    task_request: str,
) -> asyncio.Task | None:
    steps = forced_edit_plan_from_run(session_id, build_run_id)
    started = await bs.start_build(
        session_id,
        build_run_id,
        user_id,
        user_request=handoff_user_request(task_request, steps),
    )
    if not started.get("ok"):
        supersede_plan_run(build_run_id, session_id)
        return None
    fin = asyncio.create_task(
        _finalize(session_id, agent_run_id, task_id, build_run_id)
    )
    _finalizers[task_id] = fin
    fin.add_done_callback(lambda _t: _finalizers.pop(task_id, None))
    return fin


async def _finalize(
    session_id: str,
    agent_run_id: str,
    task_id: str,
    build_run_id: str,
) -> str:
    """Wait for the supervisor, then set the Agent task row. Returns final status."""
    while bs.is_active(build_run_id):
        if cancel_requested_for_run(session_id, agent_run_id):
            bs.request_stop(build_run_id)
        await asyncio.sleep(POLL_S)
    done, total = handoff_progress(session_id, build_run_id)
    rows = [
        t for t in list_tasks(session_id, build_run_id)
        if (t.get("source") or "") == "plan"
    ]
    phase = plan_run_phase(rows)
    files = sorted({
        t.get("filename")
        for t in rows
        if t.get("status") == "done" and t.get("filename")
    })
    summary = f"Built {done} of {total} planned steps. Edited:\n" + "\n".join(files[:40])
    if cancel_requested_for_run(session_id, agent_run_id):
        update_task(task_id, status="cancelled", result_summary=summary[:800])
        mark_pending_cancelled(session_id, agent_run_id)
        return "cancelled"
    if phase == "complete":
        update_task(
            task_id,
            status="done",
            qa_score=None,
            verdict="build_complete",
            result_summary=summary[:800],
        )
        return "done"
    update_task(
        task_id,
        status="blocked",
        qa_score=None,
        verdict="build_incomplete",
        result_summary=summary[:800],
    )
    mark_pending_cancelled(session_id, agent_run_id)
    return "blocked"
