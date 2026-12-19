"""Server-side plan build supervisor — multi-segment continuation."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import AsyncIterator

MAX_SEGMENTS = 50
MAX_BUFFERED_EVENTS = 20000
MAX_LIVE_EVENTS = 1000
MAX_ATTEMPTS = 3
MAX_ZERO_PROGRESS = 2
RETAIN_FINISHED_S = 600
_TRUTHY = ("1", "true", "on", "yes")
APPLY_FAIL_REASON = "The file changed since this edit was generated."


def _fail_reason(fail: dict) -> str:
    if fail.get("code") == "syntax_check_failed":
        return (
            "Not written: it would leave a syntax error "
            f"({(fail.get('detail') or '')[:160]})."
        )
    return APPLY_FAIL_REASON


def _drop_held_changes(parsed: dict, apply_out: dict) -> None:
    """Remove edits the write gate refused so coverage does not mark them done."""
    if not isinstance(parsed, dict):
        return
    failed = apply_out.get("failed") or []
    held_ids = {
        f.get("change_id") for f in failed
        if f.get("change_id")
    }
    held_files = {
        f.get("filename") for f in failed
        if not f.get("change_id")
    }
    if held_ids:
        by_file = parsed.get("changes_by_file") or {}
        if isinstance(by_file, dict):
            for fd in by_file.values():
                if isinstance(fd, dict) and isinstance(fd.get("changes"), list):
                    fd["changes"] = [
                        c for c in fd["changes"]
                        if not (isinstance(c, dict) and c.get("id") in held_ids)
                    ]
    if held_files and isinstance(parsed.get("new_files"), list):
        parsed["new_files"] = [
            nf for nf in parsed["new_files"]
            if not (isinstance(nf, dict) and nf.get("filename") in held_files)
        ]
    if failed:
        parsed["summary"] = f"Not written: {len(failed)} change(s) failed the write check."


def build_continuation_enabled() -> bool:
    try:
        from database import get_setting
        v = (get_setting("build_continuation", "true") or "").strip().lower()
        if not v:
            v = (os.environ.get("BUILD_CONTINUATION", "true") or "").strip().lower()
        return v in _TRUTHY
    except Exception:
        return True


def segment_budget_s() -> float:
    try:
        from database import get_setting
        raw = (
            get_setting("build_segment_budget_s", "")
            or os.environ.get("BUILD_SEGMENT_BUDGET_S", "")
            or "540"
        )
        return max(60.0, float(raw))
    except Exception:
        return 540.0


@dataclass
class BuildRun:
    session_id: str
    run_id: str
    user_id: str
    task: asyncio.Task | None = None
    segment: int = 0
    attempts: dict[tuple[str, str], int] = field(default_factory=dict)
    timeouts: dict[tuple[str, str], float] = field(default_factory=dict)
    stop: bool = False
    events: list[tuple[int, str]] = field(default_factory=list)
    # edit_live typing events: delivered to attached consumers, never replayed.
    live: deque = field(default_factory=lambda: deque(maxlen=MAX_LIVE_EVENTS))
    seq: int = 0
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    done: bool = False
    finished_at: float | None = None
    user_request: str = ""
    planned_steps: list[dict] = field(default_factory=list)


_runs: dict[str, BuildRun] = {}
_lock = asyncio.Lock()


def _prune_finished():
    now = time.time()
    dead = [
        rid for rid, run in _runs.items()
        if run.done and run.finished_at and (now - run.finished_at) > RETAIN_FINISHED_S
    ]
    for rid in dead:
        _runs.pop(rid, None)


def session_build_active(session_id: str) -> bool:
    return any(run.session_id == session_id and not run.done for run in _runs.copy().values())


def is_active(run_id: str) -> bool:
    run = _runs.get(run_id)
    return bool(run and not run.done)


def request_stop(run_id: str) -> bool:
    run = _runs.get(run_id)
    if not run or run.done:
        return False
    run.stop = True
    return True


def get_run(run_id: str) -> BuildRun | None:
    return _runs.get(run_id)


async def tail(run_id: str, after: int = 0) -> AsyncIterator[str]:
    """Yield buffered SSE chunks without holding the condition across yield."""
    run = _runs.get(run_id)
    if not run:
        return
    # Live typing is only sent for events emitted after this consumer attached.
    live_floor = run.seq
    while True:
        async with run.cond:
            pending = [(s, c) for s, c in run.events if s > after]
            pending += [(s, c) for s, c in run.live if s > max(after, live_floor)]
            pending.sort(key=lambda item: item[0])
            finished = run.done and not any(s > after for s, _ in run.events)
        for _s, chunk in pending:
            after = _s
            yield chunk
        if finished:
            return
        async with run.cond:
            # Re-check under lock in case events arrived while yielding.
            if any(s > after for s, _ in run.events):
                continue
            if run.done:
                return
            try:
                await asyncio.wait_for(run.cond.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
        # Emit keepalive outside the lock so emit can proceed.
        if not any(s > after for s, _ in run.events) and not run.done:
            yield ": keepalive\n\n"


async def _emit_async(run: BuildRun, payload: dict, *, buffer: bool = True):
    if payload.get("type") == "tool_activity":
        from services.tool_activity import ToolTrail
        if getattr(run, "_segment_trail", None) is None:
            run._segment_trail = ToolTrail()
        run._segment_trail.observe(payload)
    run.seq += 1
    payload = dict(payload)
    payload["bseq"] = run.seq
    chunk = "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
    if payload.get("type") == "edit_live" or not buffer:
        run.live.append((run.seq, chunk))
    else:
        run.events.append((run.seq, chunk))
        if len(run.events) > MAX_BUFFERED_EVENTS:
            del run.events[: len(run.events) - MAX_BUFFERED_EVENTS]
    async with run.cond:
        run.cond.notify_all()
    return chunk


async def start_build(
    session_id: str,
    run_id: str,
    user_id: str,
    *,
    user_request: str = "",
) -> dict:
    from services.pipeline import _dlog
    from services.plan_artifact import forced_edit_plan_from_run

    _prune_finished()
    async with _lock:
        if run_id in _runs and not _runs[run_id].done:
            _dlog("build_supervisor_already_running", session_id=session_id, run_id=run_id)
            return {"ok": False, "mode": "already_running"}

        steps = forced_edit_plan_from_run(session_id, run_id)
        if not steps:
            _dlog("build_supervisor_no_steps", session_id=session_id, run_id=run_id)
            return {"ok": False, "mode": "no_steps"}

        run = BuildRun(
            session_id=session_id,
            run_id=run_id,
            user_id=user_id,
            user_request=user_request,
            planned_steps=list(steps),
        )
        _runs[run_id] = run
        run.task = asyncio.create_task(_supervise(run, steps))
        _dlog("build_supervisor_start", session_id=session_id, run_id=run_id,
              steps=len(steps), user_id=user_id)
        return {"ok": True, "mode": "supervisor", "steps": len(steps)}


def _raw_timeouts_for_steps(run: BuildRun, steps: list[dict]) -> dict:
    from services.plan_artifact import _norm_key

    out: dict = {}
    for s in steps:
        fn = str(s.get("filename") or "")
        sym = str(s.get("symbol") or "")
        key = _norm_key(fn, sym)
        if key in run.timeouts:
            out[(fn, sym)] = run.timeouts[key]
    return out


def _plan_tasks(session_id: str, run_id: str) -> list[dict]:
    from services.task_planner import list_tasks
    return [
        t for t in list_tasks(session_id, run_id)
        if (t.get("source") or "") == "plan"
    ]


async def _review_with_stop(run, review, label):
    """Keep the supervisor responsive even when a reviewer is silent."""
    from services.heal_windows import own_tasks
    from services.task_planner import cancel_requested_for_run

    task = asyncio.create_task(review)
    start = time.monotonic()
    async with own_tasks([task]):
        emitted = -1
        while not task.done():
            if run.stop or cancel_requested_for_run(run.session_id, run.run_id):
                run.stop = True
                return False
            elapsed = int(time.monotonic() - start)
            if elapsed // 10 != emitted:
                emitted = elapsed // 10
                await _emit_async(run, {'type': 'progress', 'content': f'{label} · {elapsed}s · not written'})
            await asyncio.wait({task}, timeout=0.5)
        task.result()
        return not run.stop


async def _supervise(run: BuildRun, initial_steps: list[dict]):
    from database import get_db_ctx
    from services.pipeline import run_natural_pipeline_stream, _dlog
    from services.plan_artifact import (
        activate_first_plan_step,
        apply_segment_coverage,
        compute_plan_coverage,
        coverage_after_crash,
        follow_on_steps,
        plan_build_user_request,
        plan_run_phase,
        release_unshipped_plan_steps,
        serialize_plan_task,
        _norm_key,
    )
    from services.build_apply import apply_segment_result
    from services.build_verification import (
        COMPILER, hold_unverified, isolate_clean_subset, remove_blocked, verify_segment,
        assert_current, project_identity,
    )
    from services.build_staging import Staging
    from services.build_verification import _files as _verified_files
    from services.build_plan_context import load_plan_context
    from services.task_planner import cancel_requested_for_run
    from routers.chat import (
        _load_effective_memory,
        recovered_result_from_checkpoint,
    )
    from services.user_memory import attach_user_memory

    session_id = run.session_id
    run_id = run.run_id
    user_id = run.user_id
    from services.usage_context import set_usage_context
    set_usage_context(session_id, user_id, purpose="plan")
    steps = list(initial_steps)
    staged = Staging()
    zero_progress_streak = 0
    segment_keys_all: set[tuple[str, str]] = set()
    baseline: dict[str, str] = {}
    touched: set[str] = set()
    poll = 0
    failed = False

    try:
        user_request = run.user_request or plan_build_user_request(session_id, steps)
        for seg_i in range(MAX_SEGMENTS):
            if run.stop or cancel_requested_for_run(session_id, run_id):
                release_unshipped_plan_steps(session_id, run_id, "Stopped by you")
                break
            if not steps:
                break

            generate = [s for s in steps if _norm_key(s['filename'], s['symbol']) not in staged.keys]
            if not generate:
                break  # No repair budget left. Never apply the cached subset alone.

            run.segment = seg_i + 1
            segment_keys = {
                _norm_key(str(s.get("filename") or ""), str(s.get("symbol") or ""))
                for s in steps
            }

            ctx = await asyncio.to_thread(
                load_plan_context,
                session_id, user_id, _load_effective_memory, attach_user_memory,
            )
            if seg_i == 0:
                baseline = {
                    f["filename"]: f.get("content") or ""
                    for f in (ctx.get("session_files") or [])
                    if isinstance(f, dict) and f.get("filename")
                }
            activated = activate_first_plan_step(session_id, run_id)
            await _emit_async(run, {
                "type": "plan_updated",
                "run_id": run_id,
                "phase": "implementing",
                "tasks": [serialize_plan_task(t) for t in activated],
            })
            if seg_i > 0:
                await _emit_async(run, {
                    "type": "build_segment",
                    "segment": run.segment,
                    "remaining": len(generate),
                })

            collected: list[str] = []
            generated = []
            execution = {}
            result_content = None
            checkpoint_content = None
            error_message = None
            saw_credit_paused = False
            credit_pause_id = None
            credit_pause_view = None
            progress_before = _count_done_steps(session_id, run_id)

            budget = segment_budget_s()
            timeouts = _raw_timeouts_for_steps(run, generate)

            async with contextlib.aclosing(
                run_natural_pipeline_stream(
                    session_files=ctx["session_files"],
                    user_request=user_request,
                    conversation_history=ctx["conversation_history"],
                    session_id=session_id,
                    project_memory=ctx["project_memory"],
                    session_summary=ctx["session_summary"],
                    user_id=user_id,
                    forced_edit_plan=generate,
                    plan_run_id=run_id,
                    segment_budget_s=budget,
                    plan_step_timeouts=timeouts,
                )
            ) as agen:
                async for chunk in agen:
                    poll += 1
                    if run.stop:
                        break
                    if poll % 20 == 0 and cancel_requested_for_run(session_id, run_id):
                        break
                    if not chunk.startswith("data: "):
                        continue
                    try:
                        data = json.loads(chunk[6:])
                    except Exception:
                        continue
                    ctype = data.get("type", "")
                    if ctype in ("token", "chat"):
                        collected.append(data.get("content", ""))
                    elif ctype == "smart_result":
                        result_content = data.get("content", "")
                    elif ctype == "checkpoint":
                        if data.get("content"):
                            checkpoint_content = data.get("content")
                    elif ctype == "error":
                        error_message = data.get("content") or error_message
                    elif ctype == "credit_paused":
                        saw_credit_paused = True
                        credit_pause_view = data.get("content")
                        if isinstance(credit_pause_view, dict):
                            credit_pause_id = credit_pause_view.get("pause_id")
                    elif ctype == "done":
                        # One terminal done per build, emitted by the supervisor.
                        # Clients end the stream on the first done they see.
                        continue
                    elif ctype == "edit_live":
                        await _emit_async(run, data, buffer=False)
                    elif ctype == "build_step" and data.get("status") == "done":
                        generated.append(data)
                    else:
                        if ctype == "build_steps":
                            execution = {s["id"]: s for s in data.get("steps") or []}
                        await _emit_async(run, data)

            parsed: dict = {}
            if result_content:
                try:
                    parsed = json.loads(result_content)
                except Exception:
                    parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}

            if not result_content and checkpoint_content:
                recovered = recovered_result_from_checkpoint(
                    checkpoint_content,
                    summary="Recovered the edits finished before the segment ended.",
                    reasoning=error_message or "",
                )
                if recovered:
                    parsed = recovered
                    result_content = json.dumps(recovered)

            if run.stop or cancel_requested_for_run(session_id, run_id):
                release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                break
            if staged.entries and not saw_credit_paused and not error_message:
                staged.restore(parsed, ctx['session_files'], await asyncio.to_thread(project_identity, session_id))
                collected.append(f'\n\nReused {len(staged.entries)} staged file(s). Verifying the combined proposal.')
            staged = Staging()

            async def verify_proposal():
                check = await asyncio.to_thread(verify_segment, session_id, parsed)
                held_files: dict[str, list[str]] = {}
                if check.errors and not check.unavailable:
                    # One bad file must not discard the files finished with it.
                    check, held_files = await asyncio.to_thread(
                        isolate_clean_subset, session_id, parsed, steps, check,
                    )
                staged.retain(parsed, steps, ctx['session_files'], check)
                kept = sorted(fn for fn, _, _ in _verified_files(parsed))
                note = hold_unverified(parsed, steps, check)
                if held_files and not note:
                    note = (
                        f"Verified {len(kept)} file(s): they compile together and go to review. "
                        f"Held {len(held_files)} for repair, not written yet:\n"
                        + "\n".join(
                            f"- {fn}: {len(errs)} error(s). {(errs[0] if errs else '')[:200]}"
                            for fn, errs in sorted(held_files.items())
                        )
                    )
                if staged.entries:
                    note += f'\nRetained {len(staged.entries)} file(s) in memory for this build only. Not written.'
                if check.session_only:
                    collected.append("\n\nProject type check unavailable: no local project attached.")
                if note:
                    collected.append("\n\n**Build verification**\n" + note)
                if note or check.candidates or check.session_only:
                    _dlog("plan_project_verification", session_id=session_id, run_id=run_id,
                          segment=run.segment, files=list(check.candidates),
                          errors=len(check.errors), unavailable=bool(check.unavailable),
                          session_only=check.session_only, held=bool(note),
                          kept_files=kept, held_files=sorted(held_files))
                return check

            verification = await verify_proposal()
            if run.stop or cancel_requested_for_run(session_id, run_id):
                release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                break
            if saw_credit_paused:
                if verification.candidates and (parsed.get('changes_by_file') or parsed.get('new_files')):
                    # A pause is not a QA pass. Keep the task pending, not an applicable diff.
                    parsed = {}
                if parsed:
                    apply_out = apply_segment_result(
                        session_id, parsed, label="Build segment (credit pause)",
                        verified=verification.candidates,
                    )
                    _drop_held_changes(parsed, apply_out)
                    for fail in apply_out.get("failed") or []:
                        skips = list(parsed.get("skipped_changes") or [])
                        skips.append({
                            "filename": fail.get("filename") or "",
                            "symbol": fail.get("symbol") or "",
                            "reason": _fail_reason(fail),
                        })
                        parsed["skipped_changes"] = skips
                    cov = compute_plan_coverage(steps, parsed)
                    apply_segment_coverage(session_id, run_id, cov, segment_keys)
                    await _publish_segment(run, parsed, collected,
                                           only_if_content=not parsed.get("failed_steps"))
                release_unshipped_plan_steps(
                    session_id, run_id, "Paused: Anthropic credits ran out",
                )
                if credit_pause_id:
                    try:
                        from services.anthropic_billing import update_credit_pause_status
                        update_credit_pause_status(credit_pause_id, "superseded", dlog=_dlog)
                    except Exception:
                        pass
                await _emit_async(run, {
                    "type": "build_paused",
                    "reason": "credits",
                    "content": credit_pause_view,
                })
                break

            if error_message and not result_content:
                release_unshipped_plan_steps(session_id, run_id, error_message[:300])
                tasks = _plan_tasks(session_id, run_id)
                await _emit_async(run, {
                    "type": "plan_failed",
                    "run_id": run_id,
                    "phase": "ready",
                    "error": error_message[:300],
                    "tasks": [serialize_plan_task(t) for t in tasks],
                })
                failed = True
                break

            try:
                from services.build_syntax_check import _filenames_from_parsed, syntax_notes
                touched.update(_filenames_from_parsed(parsed))
                _syn = syntax_notes(
                    session_id, parsed, ctx["session_files"], include_clean=True,
                )
                if _syn:
                    collected.append("\n\n**Syntax check**\n" + _syn)
            except Exception:
                pass
            # A step can be built in part: the judge named places the first edit
            # missed and a follow-up pass could not write them. Say so in the
            # message instead of leaving "Built N of N" to stand alone.
            try:
                _unapplied = [u for u in (parsed.get("unapplied_parts") or []) if isinstance(u, dict)]
                if _unapplied:
                    collected.append(
                        "\n\n**Not fully built**\nThese parts of a step were not applied:\n"
                        + "\n".join(
                            f"- `{u.get('symbol') or ''}` in `{u.get('filename') or ''}`: {u.get('part') or ''}"
                            for u in _unapplied[:12]
                        )
                    )
            except Exception:
                pass
            from services.tool_activity import ToolTracker
            _qa_trail = ToolTracker(agent="plan_build", dlog=_dlog)
            _qa_start = _qa_trail.phase(
                "qa",
                "Reviewing steps against the plan",
                "Reviewed steps against the plan",
                target=", ".join(
                    sorted({
                        str((s.get("symbol") or ""))
                        for s in steps if isinstance(s, dict) and s.get("symbol")
                    })[:4]
                ),
            )
            if _qa_start:
                await _emit_async(run, _qa_start)
            try:
                from services.plan_build_qa import (
                    apply_blocked_qa_skips,
                    run_segment_qa,
                    step_review_section,
                )
                if not await _review_with_stop(run, run_segment_qa(session_id, user_id, parsed, steps=steps),
                                               'Reviewing proposed changes'):
                    release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                    break
                _qa_added = apply_blocked_qa_skips(parsed)
            except Exception as exc:
                raise RuntimeError("Step review failed before application") from exc
            try:
                _review = step_review_section(
                    parsed, attempts=run.attempts, max_attempts=MAX_ATTEMPTS,
                )
                if _review:
                    collected.append("\n\n" + _review)
                _dlog(
                    "plan_build_qa_guard",
                    session_id=session_id, run_id=run_id, segment=run.segment,
                    blocked=len(_qa_added),
                    keys=[
                        f"{r.get('filename')}:{r.get('symbol')}" for r in _qa_added
                    ],
                    attempts={f"{a}:{b}": n for (a, b), n in (run.attempts or {}).items()},
                )
            except Exception:
                pass
            _qa_summary = ""
            try:
                _blocked_n = len(_qa_added)
                _checked_n = sum(
                    1
                    for fd in (parsed.get("changes_by_file") or {}).values()
                    if isinstance(fd, dict)
                    for ch in (fd.get("changes") or [])
                    if isinstance(ch, dict) and (ch.get("qa_result") or {}).get("verdict") in ("safe", "warning", "blocked")
                ) + sum(1 for f in parsed.get("new_files") or [] if f.get("qa_result"))
                _ok_n = max(0, _checked_n - _blocked_n)
                if _blocked_n:
                    _names = ", ".join(
                        str(r.get("symbol") or "") for r in _qa_added[:3]
                    )
                    _qa_summary = (
                        f"{_ok_n} complete, {_blocked_n} incomplete"
                        + (f", retrying {_names}" if _names else "")
                    )
                elif _checked_n:
                    _qa_summary = f"{_ok_n} complete, 0 incomplete"
                else:
                    _qa_summary = "No step review this segment"
            except Exception:
                _qa_summary = "Step review finished"
            _qa_end = _qa_trail.end(_qa_summary, ok=not _qa_added)
            if _qa_end:
                await _emit_async(run, _qa_end)

            if _qa_added:
                remove_blocked(parsed, _qa_added)
                # Removing a provider can invalidate a previously clean consumer.
                if verification.candidates:
                    verification = await verify_proposal()
                    if verification.candidates and not verification.errors and not verification.unavailable:
                        # Companion snippets seen by the reviewer changed. Review only the
                        # surviving proposal once; never cascade into unbounded paid passes.
                        if not await _review_with_stop(run, run_segment_qa(session_id, user_id, parsed, steps=steps),
                                                       'Rechecking remaining changes after QA'):
                            release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                            break
                        rejected = apply_blocked_qa_skips(parsed)
                        collected.append('\n\n**Final candidate review**\n' + step_review_section(parsed))
                        if rejected:
                            verification.unavailable = 'Final review rejected a remaining dependency. Review the plan.'
                            collected.append('\n\n' + hold_unverified(parsed, steps, verification))
            if run.stop or cancel_requested_for_run(session_id, run_id):
                release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                break
            if parsed.get("changes_by_file") or parsed.get("new_files"):
                await asyncio.to_thread(assert_current, session_id, verification)
                if run.stop or cancel_requested_for_run(session_id, run_id):
                    release_unshipped_plan_steps(session_id, run_id, 'Stopped by you')
                    break
                apply_out = apply_segment_result(
                    session_id, parsed, label=f"Build segment {run.segment}",
                    verified=verification.candidates,
                )
                _drop_held_changes(parsed, apply_out)
                for fail in apply_out.get("failed") or []:
                    parsed.setdefault("skipped_changes", []).append({
                        "filename": fail.get("filename") or "",
                        "symbol": fail.get("symbol") or "",
                        "reason": _fail_reason(fail),
                    })

            if run.stop:
                cov = coverage_after_crash(steps, parsed, "Stopped by you")
            elif error_message:
                cov = coverage_after_crash(steps, parsed, error_message[:220])
            else:
                cov = compute_plan_coverage(steps, parsed)
            updated = apply_segment_coverage(session_id, run_id, cov, segment_keys)
            outcomes = {_norm_key(t["filename"], t["symbol"]): t for t in updated}
            for event in generated:
                item = execution.get(event.get("id"))
                if not item:
                    continue
                task = outcomes.get(_norm_key(item["filename"], item["symbol"])) or {}
                if task.get("status") != "done":
                    event.update(status="blocked", reason=task.get("result_summary") or "Not verified")
                await _emit_async(run, event)

            if run.stop:
                # Edits applied before the stop still get a message and diffs.
                await _publish_segment(run, parsed, collected, only_if_content=True)
                release_unshipped_plan_steps(session_id, run_id, "Stopped by you")
                break

            await _publish_segment(run, parsed, collected)

            _bump_attempts(run, parsed, segment_keys - staged.keys, steps)

            progress_after = _count_done_steps(session_id, run_id)
            made_progress = progress_after > progress_before or bool(
                parsed.get("changes_by_file") or parsed.get("new_files")
            )
            # A rejected proposal gets the same bounded repair budget as QA.
            if made_progress or verification.errors or _qa_added:
                zero_progress_streak = 0
            else:
                zero_progress_streak += 1

            if zero_progress_streak >= MAX_ZERO_PROGRESS:
                _dlog("build_supervisor_zero_progress", session_id=session_id, run_id=run_id,
                      segment=run.segment)
                break

            segment_keys_all |= segment_keys
            eligible = _eligible_follow_on_keys(
                session_id, run_id, segment_keys_all, run.attempts, parsed,
            )
            if staged.entries and not (eligible - staged.keys):
                break
            # Carry QA complaints into the retried step text (follow_on_steps
            # rebuilds from the saved plan detail only).
            _qa_reasons = {
                _norm_key(s.get("filename") or "", s.get("symbol") or ""): s.get("reason") or ""
                for s in (cov.get("pending") or [])
                if isinstance(s, dict) and (
                    "qa found the step incomplete" in (s.get("reason") or "").lower()
                    or (s.get("reason") or "").startswith(COMPILER)
                )
            }
            steps = follow_on_steps(session_id, run_id, eligible_keys=eligible)
            for _s in steps:
                if not isinstance(_s, dict):
                    continue
                _k = _norm_key(str(_s.get("filename") or ""), str(_s.get("symbol") or ""))
                _why = _qa_reasons.get(_k) or ""
                if not _why:
                    continue
                _detail = _why
                _idx = _why.lower().find("qa found the step incomplete")
                if _idx >= 0:
                    _detail = _why[_idx + len("qa found the step incomplete"):].lstrip(" :")
                _prev = str(_s.get("description") or "").rstrip()
                if _why.startswith(COMPILER):
                    _s["description"] = (
                        _why + verification.rejected_lines(_s["filename"])
                        + "\nThe previous proposal was NOT written. These diagnostics "
                        "refer to the rejected batch. Correct the errors and deliver the "
                        "original step against the current files:\n" + _prev
                    )
                    continue
                _s["description"] = (
                    _prev
                    + ("\n\n" if _prev else "")
                    + f"Previous attempt was incomplete: {_detail}"
                )
            if not steps:
                break

        try:
            from services.build_apply import _find_file_row
            from services.preflight import collect_issues, _only_new
            notes = []
            _js = (".ts", ".tsx", ".js", ".jsx")
            for fn in sorted(touched):
                low = fn.lower()
                if not (low.endswith(".py") or low.endswith(_js)):
                    continue
                row = _find_file_row(session_id, fn)
                if not row:
                    continue
                now = collect_issues(row["content"] or "", fn)
                was = collect_issues(baseline.get(fn, ""), fn) if fn in baseline else []
                if low.endswith(".py"):
                    now = [i for i in now if i.get("check") == "pyflakes"]
                    was = [w for w in was if w.get("check") == "pyflakes"]
                for i in _only_new(was, now)[:5]:
                    notes.append(
                        f"- {fn}:{i.get('line') or '?'} {(i.get('message') or '').strip(': ')}"
                    )
            if notes:
                await _publish_segment(
                    run,
                    {"changes_by_file": {}, "new_files": []},
                    ["**Build verification**\nNew problems in the finished files:\n" + "\n".join(notes)],
                )
        except Exception:
            pass

        tasks = _plan_tasks(session_id, run_id)
        if not failed:
            full_cov = _coverage_from_tasks(run.planned_steps, tasks)
            phase = plan_run_phase(tasks)
            await _emit_async(run, {
                "type": "plan_coverage",
                "run_id": run_id,
                "phase": phase,
                "coverage": full_cov,
                "tasks": [serialize_plan_task(t) for t in tasks],
            })
        await _emit_async(run, {"type": "done", "content": ""})

    except Exception as exc:
        from services.pipeline import _dlog
        _dlog("build_supervisor_fatal", session_id=session_id, run_id=run_id,
              error=str(exc)[:300])
        try:
            release_unshipped_plan_steps(session_id, run_id, str(exc)[:300])
        except Exception:
            pass
        await _emit_async(run, {"type": "error", "content": str(exc)[:300]})
        await _emit_async(run, {"type": "done", "content": ""})
    finally:
        run.done = True
        run.finished_at = time.time()
        async with run.cond:
            run.cond.notify_all()


async def _publish_segment(
    run: BuildRun,
    parsed: dict,
    collected: list[str],
    *,
    only_if_content: bool = False,
) -> None:
    """Save the segment as a chat message and emit its diff events."""
    from database import get_db_ctx
    from services.build_plan_context import plan_step_result_events, strip_defer_skips

    if only_if_content and not (parsed.get("changes_by_file") or parsed.get("new_files")):
        return
    natural_text = "".join(collected).strip()
    msg_id = str(uuid.uuid4())
    content = "__NATURAL_AND_RESULT__:" + json.dumps({
        "text": natural_text or f"Build segment {run.segment}",
        "result": strip_defer_skips(parsed),
    })
    meta = {"mode": "plan_implement", "plan_run_id": run.run_id}
    segment_trail = getattr(run, "_segment_trail", None)
    trail = segment_trail.rows() if segment_trail else []
    if trail:
        meta["tool_trail"] = trail
        run._segment_trail = None
    with get_db_ctx() as db:
        db.execute(
            "INSERT INTO chat_messages (id, session_id, role, content, metadata) "
            "VALUES (?, ?, ?, ?, ?)",
            (msg_id, run.session_id, "assistant", content,
             json.dumps(meta)),
        )
        db.commit()
    await _emit_async(run, {"type": "build_message", "message_id": msg_id})
    for ev in plan_step_result_events(run.run_id, parsed):
        await _emit_async(run, ev)


def _count_done_steps(session_id: str, run_id: str) -> int:
    return sum(
        1 for t in _plan_tasks(session_id, run_id)
        if (t.get("status") or "") == "done"
    )


def _bump_attempts(
    run: BuildRun,
    parsed: dict,
    segment_keys: set[tuple[str, str]],
    steps: list[dict],
):
    from services.plan_artifact import DEFER_REASON, _norm_key

    skip_by_key = {}
    for item in parsed.get("skipped_changes") or []:
        if not isinstance(item, dict):
            continue
        key = _norm_key(item.get("filename") or "", item.get("symbol") or "")
        skip_by_key[key] = item.get("reason") or ""

    for s in steps:
        key = _norm_key(str(s.get("filename") or ""), str(s.get("symbol") or ""))
        if key not in segment_keys:
            continue
        reason = skip_by_key.get(key, "")
        if reason == DEFER_REASON:
            continue
        if not reason and not _produced_keys(parsed, key):
            reason = "timed out"
        if reason and reason != DEFER_REASON:
            run.attempts[key] = run.attempts.get(key, 0) + 1
            n = run.attempts[key]
            run.timeouts[key] = min(240.0, 120.0 + 60.0 * n)


def _produced_keys(parsed: dict, key: tuple[str, str]) -> bool:
    from services.plan_artifact import _files_compatible, _keys_compatible
    fn, sym = key
    if any(_files_compatible(fn, item.get("filename") or "")
           for item in parsed.get("new_files") or [] if isinstance(item, dict)):
        return True
    cbf = parsed.get("changes_by_file") or {}
    if isinstance(cbf, dict):
        for fname, fd in cbf.items():
            name = fname
            changes = []
            if isinstance(fd, dict):
                name = fd.get("filename") or fname
                changes = fd.get("changes") or []
            for ch in changes:
                if not isinstance(ch, dict):
                    continue
                s = ch.get("symbol")
                sn = s.get("name") if isinstance(s, dict) else str(s or "")
                if _keys_compatible((fn, sym), (name, sn)):
                    return True
    return False


def _eligible_follow_on_keys(
    session_id: str,
    run_id: str,
    touched: set[tuple[str, str]],
    attempts: dict,
    parsed: dict,
) -> set[tuple[str, str]]:
    from services.plan_artifact import DEFER_REASON, is_retryable_reason, _norm_key

    eligible: set[tuple[str, str]] = set()
    defer_keys = set()
    for item in parsed.get("skipped_changes") or []:
        if isinstance(item, dict) and (item.get("reason") or "") == DEFER_REASON:
            defer_keys.add(_norm_key(item.get("filename") or "", item.get("symbol") or ""))

    for t in _plan_tasks(session_id, run_id):
        if (t.get("status") or "") in ("done", "cancelled"):
            continue
        key = _norm_key(t.get("filename") or "", t.get("symbol") or "")
        if key in defer_keys:
            eligible.add(key)
            continue
        if key not in touched and (t.get("status") or "") in ("pending", "blocked"):
            eligible.add(key)
            continue
        if is_retryable_reason(t.get("result_summary") or "", t.get("verdict") or ""):
            if attempts.get(key, 0) < MAX_ATTEMPTS:
                eligible.add(key)
    return eligible


def _coverage_from_tasks(planned_steps: list[dict], tasks: list[dict]) -> dict:
    from services.plan_artifact import _norm_key

    planned_keys = {
        _norm_key(str(s.get("filename") or ""), str(s.get("symbol") or ""))
        for s in planned_steps
    }
    covered = []
    pending = []
    missing = []
    for t in tasks:
        key = _norm_key(t.get("filename") or "", t.get("symbol") or "")
        if key not in planned_keys:
            continue
        fn, sym = t.get("filename") or "", t.get("symbol") or ""
        st = t.get("status") or ""
        if st == "done":
            covered.append({"filename": fn, "symbol": sym})
        elif st in ("pending", "blocked"):
            pending.append({
                "filename": fn,
                "symbol": sym,
                "reason": (t.get("result_summary") or "").strip() or "This step still needs work.",
            })
        else:
            missing.append({"filename": fn, "symbol": sym})
    observed = {_norm_key(t.get('filename', ''), t.get('symbol', '')) for t in tasks}
    missing.extend({'filename': s['filename'], 'symbol': s['symbol']} for s in planned_steps
                   if _norm_key(s['filename'], s['symbol']) not in observed)
    return {
        "ok": bool(planned_keys) and not pending and not missing,
        "covered": covered,
        "pending": pending,
        "missing": missing,
        "extra": [],
        "skipped": [],
    }


async def recover_orphaned_plan_runs(dlog=None):
    from services.plan_artifact import latest_plan_run, release_unshipped_plan_steps
    from services.pipeline import _dlog as plog
    from database import get_db_ctx

    dlog = dlog or plog
    try:
        with get_db_ctx() as conn:
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM agent_tasks WHERE source = 'plan'",
            ).fetchall()
        seen = set()
        for row in rows:
            sid = row["session_id"] if hasattr(row, "keys") else row[0]
            if sid in seen:
                continue
            seen.add(sid)
            latest = latest_plan_run(sid)
            if not latest or latest.get("phase") != "implementing":
                continue
            rid = latest["run_id"]
            if is_active(rid):
                continue
            release_unshipped_plan_steps(sid, rid, "Recovered after restart")
            dlog("build_orphan_recovered", session_id=sid, run_id=rid)
    except Exception as exc:
        dlog("build_orphan_recovery_error", error=str(exc)[:200])
