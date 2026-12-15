"""One QA pass over the edits of a plan-build segment, after they are applied."""
from __future__ import annotations

import asyncio

_ON = ("1", "true", "on", "yes")


def _step_request(steps, filename: str, symbol: str) -> str:
    """The plan step this change was written for, worded as the request QA checks.

    The change's own description is written by the builder, so a builder that did
    part of the step can describe it as "Partial" and pass review. The plan step is
    the spec. Empty when no step matches or no steps were given.
    """
    if not steps or not symbol:
        return ""
    from services.plan_artifact import _keys_compatible
    for step in steps:
        if not isinstance(step, dict):
            continue
        text = str(step.get("description") or "").strip()
        if text and _keys_compatible(
            (filename, symbol), (str(step.get("filename") or ""), str(step.get("symbol") or "")),
        ):
            return (
                f"Plan step for `{symbol}` in `{filename}`. The change must deliver all of it:\n{text}"
            )
    return ""


async def run_segment_qa(
    session_id: str,
    user_id: str,
    parsed: dict,
    *,
    steps: list | None = None,
    timeout_s: float = 120.0,
    max_parallel: int = 6,
) -> int:
    from database import get_setting
    if str(get_setting("plan_build_qa", "1") or "1").strip().lower() not in _ON:
        return 0
    from services import pipeline
    items = []
    for fd in (parsed.get("changes_by_file") or {}).values():
        if not isinstance(fd, dict):
            continue
        for ch in fd.get("changes") or []:
            if isinstance(ch, dict) and ch.get("new_code") and ch.get("original_code") is not None:
                items.append((fd.get("filename") or "", ch))
    if not items:
        return 0
    sem = asyncio.Semaphore(max_parallel)

    async def _one(fn, ch):
        async with sem:
            sym = ch.get("symbol") or {}
            return await pipeline.run_qa_agent(
                original_code=ch["original_code"],
                new_code=ch["new_code"],
                change_description=ch.get("description") or "",
                new_logic=ch.get("description") or "",
                symbol_path=(sym.get("name") if isinstance(sym, dict) else "") or "",
                filename=fn,
                other_files_context="",
                session_id=session_id,
                user_id=user_id,
                architect_risks=[],
                targeted_context="",
                qa_feedback=None,
                same_run_context="",
                user_request=_step_request(
                    steps, fn, (sym.get("name") if isinstance(sym, dict) else "") or "",
                ),
            )

    tasks = [asyncio.create_task(_one(fn, ch)) for fn, ch in items]
    done, pending = await asyncio.wait(tasks, timeout=timeout_s)
    for t in pending:
        t.cancel()
    ran = 0
    for (fn, ch), t in zip(items, tasks):
        del fn
        qa = None
        if t in done and not t.cancelled() and t.exception() is None:
            qa = t.result()
        if isinstance(qa, dict):
            ch["qa_result"] = qa
            ch["confidence"] = qa.get("qa_score")
            ran += 1
        else:
            ch["qa_result"] = {
                "verdict": "skipped", "qa_score": None, "skipped_reason": "error",
                "summary": "QA did not finish.", "import_issues": [],
                "downstream_risks": [], "type_errors": [], "plan_deviation": "",
                "risk_verdicts": [],
            }
    return ran
