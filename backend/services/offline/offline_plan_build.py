"""Build a saved plan with a large local model.

Each step is one local Edit tool loop over an in-memory copy of the files, so a
later step sees what an earlier one proposed. Nothing is written: the run ends
with one review card per file. The cloud Build and its supervisor are not used.
"""
from __future__ import annotations

import asyncio
import json
import uuid
import weakref
from typing import AsyncIterator

from database import get_db_ctx
from services.offline import offline_tools
from services.offline.bundled_ollama import bundled_app_path, ensure_started
from services.offline.offline_client import (
    OfflineModelError,
    get_offline_config,
    require_local,
    require_recent_ollama,
    unload_other_large_models,
)
from services.offline.offline_pipeline import build_offline_messages
from services.plan_artifact import (
    _files_compatible,
    _plan_tasks,
    activate_first_plan_step,
    apply_coverage_to_run,
    compute_plan_coverage,
    note_plan_step,
    plan_build_user_request,
    plan_run_phase,
    release_unshipped_plan_steps,
    serialize_plan_task,
)
from services.plan_step_events import plan_step_result_events
from services.task_planner import update_task

NEEDS_LARGE_MODEL = (
    "Building a plan locally needs a large local model. To send this plan to your cloud "
    "model instead, press Build on the plan; it asks before anything is sent."
)
STOPPED = "Stopped by you"
NOT_RUN = "Not run: an earlier step did not finish."
# Wording matters: coverage reads "already" or "no change" as finished.
CHECK_EARLIER = ("Nothing separate was proposed for this step. Apply the earlier edit to this "
                 "file, check it covers this step, and Build again if it does not.")

# run_id -> {"session_id", "stop"}. Lives only in this process, like the run.
_ACTIVE: dict[str, dict] = {}


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


async def local_build_unavailable(**_ignored) -> AsyncIterator[str]:
    """Stands in for the edit pipeline: a typed Build never leaves this machine."""
    yield _sse({"type": "chat", "content": NEEDS_LARGE_MODEL})
    yield _sse({"type": "done", "content": ""})


def is_local_run_active(run_id: str) -> bool:
    return run_id in _ACTIVE


def local_run_session(run_id: str) -> str | None:
    run = _ACTIVE.get(run_id)
    return run["session_id"] if run else None


def request_local_stop(run_id: str) -> None:
    if run_id in _ACTIVE:
        _ACTIVE[run_id]["stop"] = True


def _release(run_id: str, run: dict) -> None:
    if _ACTIVE.get(run_id) is run:
        del _ACTIVE[run_id]


def start_local_build(
    *,
    session_id: str,
    run_id: str,
    user_id: str,
    plan_steps: list[dict],
    session_files: list,
    conversation_history: list,
    session_summary: str = "",
    project_memory: str = "",
    dlog=None,
) -> AsyncIterator[str] | None:
    """The run's SSE stream, or None when this plan is already building here."""
    if run_id in _ACTIVE:
        return None
    run = _ACTIVE[run_id] = {"session_id": session_id, "stop": False}
    stream = _run_build(
        run, session_id=session_id, run_id=run_id, user_id=user_id, plan_steps=plan_steps,
        session_files=session_files, conversation_history=conversation_history,
        session_summary=session_summary, project_memory=project_memory, dlog=dlog,
    )
    # A response that is never started must not leave the plan locked.
    weakref.finalize(stream, _release, run_id, run)
    return stream


async def _until_stopped(source: AsyncIterator[str], run: dict) -> AsyncIterator[str]:
    """Relay ``source`` until it ends or Stop is pressed, even while it is silent."""
    queue: asyncio.Queue = asyncio.Queue()

    async def _produce():
        try:
            async for item in source:
                queue.put_nowait(("item", item))
        except Exception as exc:
            queue.put_nowait(("error", exc))
        else:
            queue.put_nowait(("end", None))

    task = asyncio.create_task(_produce())
    quiet = 0
    try:
        while not run["stop"]:
            try:
                kind, value = await asyncio.wait_for(queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                quiet += 1
                if quiet >= 10:
                    quiet = 0
                    yield ": keepalive\n\n"
                continue
            if kind == "end":
                return
            if kind == "error":
                raise value
            yield value
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


class _Proposals:
    """What the steps so far propose, and the files as the next step sees them."""

    def __init__(self, session_files: list):
        self.files = [dict(f) for f in session_files or []]
        self.edits: dict[str, dict] = {}
        self.new_files: dict[str, dict] = {}

    def _put(self, name: str, content: str) -> None:
        for f in self.files:
            if f.get("filename") == name:
                f["content"] = content
                return
        self.files.append({"id": "", "filename": name, "content": content})

    def add(self, result: dict) -> None:
        for name, entry in (result.get("changes_by_file") or {}).items():
            changes = entry.get("changes") or []
            if not changes:
                continue
            after = changes[-1].get("new_code") or ""
            if name in self.new_files:
                self.new_files[name]["content"] = after
            else:
                edit = self.edits.setdefault(name, {
                    "file_id": entry.get("file_id") or "",
                    "original": changes[0].get("original_code") or "",
                    "notes": [],
                })
                edit["new"] = after
                edit["notes"] += [c.get("description") or "" for c in changes]
            self._put(name, after)
        for created in result.get("new_files") or []:
            name = created.get("filename") or ""
            self.new_files[name] = dict(created)
            self._put(name, created.get("content") or "")

    def changes_by_file(self) -> dict:
        merged = {}
        for name, edit in self.edits.items():
            built = offline_tools._build_file_change(
                filename=name, file_id=edit["file_id"], original=edit["original"],
                new_code=edit["new"],
                description="; ".join(dict.fromkeys(n for n in edit["notes"] if n)),
            )
            if built:
                merged[name] = {"filename": name, "file_id": built["file_id"],
                                "changes": [built["change"]]}
        return merged


def _changed_files(result: dict) -> list[str]:
    return [*(result.get("changes_by_file") or {}),
            *(f.get("filename") or "" for f in result.get("new_files") or [])]


async def _run_build(
    run: dict, *, session_id: str, run_id: str, user_id: str, plan_steps: list[dict],
    session_files: list, conversation_history: list, session_summary: str,
    project_memory: str, dlog,
) -> AsyncIterator[str]:
    from services.tool_activity import ToolTrail
    from services.usage_context import set_usage_context

    def _log(event: str, **kw):
        if dlog:
            dlog(event, session_id=session_id, user_id=user_id, run_id=run_id, **kw)

    def _tasks_event(kind: str, tasks: list, **extra) -> str:
        return _sse({"type": kind, "run_id": run_id, **extra,
                     "tasks": [serialize_plan_task(t) for t in tasks]})

    def _step_event(step: dict, status: str, reason: str = "") -> str | None:
        task = note_plan_step(
            session_id, run_id, step["filename"], step["symbol"], status, reason)
        if not task:
            return None
        return _sse({"type": "plan_step", "run_id": run_id, "task_id": task["id"],
                     "status": status, "filename": step["filename"], "symbol": step["symbol"]})

    proposals = _Proposals(session_files)
    trail = ToolTrail()
    thinking: list[str] = []
    text: list[str] = []
    built_steps: list[dict] = []
    unsure: list[dict] = []  # an earlier step's edit may already cover these
    failed: tuple[dict, str] | None = None
    result: dict | None = None
    error = ""
    finished = False
    try:
        set_usage_context(session_id, user_id, purpose="plan", turn_id=str(uuid.uuid4()))
        with get_db_ctx() as conn:
            # As for any offline turn: this chat now holds offline content.
            conn.execute("UPDATE chat_sessions SET local_only = 1 WHERE id = ?", (session_id,))
            conn.commit()
        yield _tasks_event(
            "plan_updated", activate_first_plan_step(session_id, run_id), phase="implementing")
        _log("plan_implement_start", steps=len(plan_steps), local=True)

        cfg = get_offline_config()
        try:
            if bundled_app_path():
                await asyncio.to_thread(ensure_started, cfg["base_url"])
            await asyncio.to_thread(require_local, cfg["model"], ask_server=True)
            await asyncio.to_thread(require_recent_ollama, cfg["model"])
            await asyncio.to_thread(unload_other_large_models, cfg["model"])
        except OfflineModelError as exc:
            error = str(exc)

        for number, step in enumerate(plan_steps, 1):
            if error or run["stop"]:
                break
            if event := _step_event(step, "running"):
                yield event
            yield _sse({"type": "progress",
                        "content": f"Building step {number} of {len(plan_steps)} locally…"})
            request = (
                plan_build_user_request(session_id, [step])
                + "\n\nDo only the step in that checklist now. The other steps are built separately."
            )
            messages = build_offline_messages(
                mode="edit", user_request=request,
                conversation_history=conversation_history, session_summary=session_summary,
                project_memory=project_memory, session_files=proposals.files,
                cfg_model=cfg["model"], files_as_index=True,
            )
            round_errors: list[str] = []

            def _step_log(event_name, **kw):
                if event_name == "local_tool_round_error":
                    round_errors.append(str(kw.get("error") or ""))
                if dlog:
                    dlog(event_name, **kw)

            step_result: dict = {}
            step_error = ""
            said = False
            loop = offline_tools.run_local_tool_loop(
                mode="edit", messages=messages,
                # The loop may append staged files; the copy keeps ours clean.
                session_files=[dict(f) for f in proposals.files],
                session_id=session_id, user_id=user_id, dlog=_step_log,
                # No approval channel: a Build proposes and never runs or writes.
                client_inbox=None,
            )
            try:
                async for chunk in _until_stopped(loop, run):
                    data = {}
                    if chunk.startswith("data: "):
                        data = json.loads(chunk[6:])
                    kind = data.get("type", "")
                    if kind == "smart_result":
                        step_result = json.loads(data.get("content") or "{}")
                        continue
                    if kind == "error":
                        step_error = data.get("content") or "The local model failed."
                        continue
                    if kind == "done":
                        continue
                    if kind in ("token", "chat"):
                        if not said and text:
                            text.append("\n\n")
                            yield _sse({"type": "token", "content": "\n\n"})
                        said = True
                        text.append(data.get("content", ""))
                    elif kind == "tool_activity":
                        trail.observe(data)
                    elif kind == "thinking" and sum(map(len, thinking)) < 20000:
                        thinking.append(data.get("content") or "")
                    yield chunk
            except Exception as exc:
                step_error = str(exc)[:200]
            if run["stop"]:
                break
            # The loop keeps earlier proposals after its second failed round.
            if not step_error and len(round_errors) > 1:
                step_error = round_errors[-1]

            proposals.add(step_result)
            changed = _changed_files(step_result)
            hit = any(_files_compatible(step["filename"], name) for name in changed)
            earlier = any(_files_compatible(step["filename"], s["filename"]) for s in built_steps)
            if changed:
                for event in plan_step_result_events(step_result, run_id):
                    yield _sse(event)
            if step_error:
                failed = (step, f"The local model stopped: {step_error[:220]}")
            elif not hit and earlier:
                unsure.append(step)
                task = note_plan_step(
                    session_id, run_id, step["filename"], step["symbol"], "running")
                if task:
                    update_task(task["id"], status="pending", verdict="",
                                result_summary=CHECK_EARLIER)
                    yield _tasks_event(
                        "plan_updated", _plan_tasks(session_id, run_id), phase="implementing")
                continue
            elif not hit:
                failed = (step, "The local model proposed nothing for this step's file.")
            if failed:
                if event := _step_event(step, "blocked", failed[1]):
                    yield event
                break
            built_steps.append(step)
            if event := _step_event(step, "done"):
                yield event

        stopped = run["stop"]
        changes_by_file = proposals.changes_by_file()
        new_files = list(proposals.new_files.values())
        halt = error or (STOPPED if stopped else "") or (failed[1] if failed else "")
        unrun = [s for s in plan_steps
                 if s not in built_steps and s not in unsure
                 and not (failed and s is failed[0])]
        unrun_reason = error or (STOPPED if stopped else NOT_RUN)
        waiting_for = [(s, CHECK_EARLIER) for s in unsure] + [(s, unrun_reason) for s in unrun]
        natural_text = "".join(text).strip()

        if changes_by_file or new_files:
            left_out = ([failed] if failed else []) + waiting_for
            result = _review_result(changes_by_file, new_files, left_out, natural_text)
            yield _sse({"type": "smart_result", "model": cfg["model"],
                        "content": json.dumps(result)})

        if result is None and halt:
            tasks = release_unshipped_plan_steps(session_id, run_id, halt)
            if failed:
                note_plan_step(session_id, run_id, failed[0]["filename"],
                               failed[0]["symbol"], "blocked", failed[1])
                tasks = _plan_tasks(session_id, run_id)
            phase = plan_run_phase(tasks)
            yield _tasks_event(
                "plan_failed", tasks, error=halt[:300],
                phase=phase if phase in ("ready", "blocked") else "ready")
        else:
            # Local edits are named after the file, so coverage is told which
            # planned steps they answer. The review card is not touched.
            answered: dict[str, dict] = {}
            for s in built_steps:
                answered.setdefault(s["filename"], {"changes": []})["changes"].append(
                    {"symbol": s["symbol"]})
            coverage = compute_plan_coverage(plan_steps, {
                "changes_by_file": answered,
                "skipped_changes": [
                    {"filename": s["filename"], "symbol": s["symbol"], "reason": reason}
                    for s, reason in waiting_for
                ],
            })
            tasks = apply_coverage_to_run(session_id, run_id, coverage)
            if failed:
                note_plan_step(session_id, run_id, failed[0]["filename"],
                               failed[0]["symbol"], "blocked", failed[1])
            waiting = {(s["filename"], s["symbol"]): reason for s, reason in waiting_for}
            for task in tasks:
                reason = waiting.get((task.get("filename"), task.get("symbol")))
                if reason:
                    update_task(task["id"], status="pending", verdict="",
                                result_summary=reason[:300])
            tasks = _plan_tasks(session_id, run_id)
            yield _tasks_event(
                "plan_coverage", tasks, phase=plan_run_phase(tasks), coverage=coverage)

        if halt:
            note = f"The local Build did not finish. {halt}"
            natural_text = f"{natural_text}\n\n{note}".strip()
            yield _sse({"type": "token", "content": "\n\n" + note})
        _save_reply(session_id, run_id, natural_text, result, trail.rows(), "".join(thinking))
        finished = True
        _log("plan_implement_finish", done=len(built_steps), stopped=stopped,
             smart_result=result is not None, error=halt[:300], local=True)
    except Exception as exc:
        message = str(exc)[:300]
        _log("plan_implement_error", error=message, local=True)
        tasks = release_unshipped_plan_steps(session_id, run_id, message)
        finished = True
        yield _tasks_event("plan_failed", tasks, error=message, phase="ready")
        yield _sse({"type": "error", "content": message})
    finally:
        _release(run_id, run)
        if not finished:  # the client went away mid-run
            release_unshipped_plan_steps(
                session_id, run_id, "Stopped before the Build finished.")
        if result is None:
            # Keep what the finished steps proposed when the run did not get to save it.
            changes_by_file = proposals.changes_by_file()
            new_files = list(proposals.new_files.values())
            if changes_by_file or new_files:
                note = "The local Build was interrupted. These are the edits it made before that."
                _save_reply(session_id, run_id, note,
                            _review_result(changes_by_file, new_files, [], note),
                            trail.rows(), "")
    yield _sse({"type": "done", "content": ""})


def _review_result(changes_by_file: dict, new_files: list, left_out: list,
                   natural_text: str) -> dict:
    return {
        "intent": "edit",
        "summary": f"Proposed {len(changes_by_file) + len(new_files)} file edit(s)",
        "reasoning": "",
        "risks": offline_tools._proposal_risks(changes_by_file, new_files),
        "skipped_changes": [
            {"filename": s["filename"], "symbol": s["symbol"], "reason": reason}
            for s, reason in left_out
        ],
        "changes_by_file": changes_by_file,
        "new_files": new_files,
        "natural_text": natural_text,
        "qa_status": "off",
    }


def _save_reply(session_id: str, run_id: str, text: str, result: dict | None,
                tool_trail: list, thinking: str) -> None:
    content = text or "(plan implement finished)"
    if result is not None:
        content = "__NATURAL_AND_RESULT__:" + json.dumps({"text": text, "result": result})
    metadata = {"mode": "plan_implement", "plan_run_id": run_id}
    if tool_trail:
        metadata["tool_trail"] = tool_trail
    if thinking.strip():
        metadata["thinking_text"] = thinking[:20000]
    with get_db_ctx() as conn:
        if not conn.execute("SELECT 1 FROM chat_sessions WHERE id = ?", (session_id,)).fetchone():
            return  # the chat was deleted during the run
        conn.execute(
            "INSERT INTO chat_messages (id, session_id, role, content, metadata) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), session_id, "assistant", content, json.dumps(metadata)),
        )
        conn.commit()
