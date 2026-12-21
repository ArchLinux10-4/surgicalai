"""Dry-run a change against its source before it is offered to the user.

The Build already stages every change through ``apply_changes_to_file`` (see
build_receipts / build_verification), but an ordinary Edit turn emitted changes
that had never been applied. Log f6f979e0: a ChatPanel change with two
overlapping operations passed QA 8/10, was shown as ready, and failed five
times with "Operation 2: expected one anchor, found 0".

The simulation clones the change (``apply_changes_to_file`` sets ``applied``),
applies it to the same text the card was built from, and reports the outcome.
Only the proven contradictory class (an atomic failure that normalization could
not resolve) is blocked; every other failure is only logged.
"""
from __future__ import annotations

CONFLICT_SUMMARY = (
    "Two edits to the same lines conflict, so this change cannot be applied. "
    "Ask the agent to redo this edit."
)


def simulate_emit(change, filename: str, file_content, *, session_id: str = "") -> dict:
    """``{ok, atomic, reason, after}``. ``skipped`` when there is no source text."""
    if not isinstance(file_content, str):
        return {"ok": True, "skipped": True}
    from services.surgical_editor import apply_changes_to_file
    clone = change.model_copy(deep=True)
    try:
        res = apply_changes_to_file(
            file_path=filename, changes=[clone], file_content=file_content,
            session_id=session_id, source="emit_simulation",
        )
    except ValueError as exc:
        return {"ok": False, "atomic": False, "reason": str(exc)[:200]}
    failed = [f for f in (res.failed_changes or []) if not f.get("already_applied")]
    if failed:
        return {
            "ok": False,
            "atomic": any(f.get("atomic_failure") for f in failed),
            "reason": str(failed[0].get("reason") or "")[:200],
        }
    return {"ok": True, "after": res.modified_content}


def block_for_conflict(change) -> None:
    """Mark a contradictory change as not applicable, using the existing apply gate.

    ``machine_verified`` blocks hard-stop Apply in the UI (provenance sources
    tsc, structural, plan_*); ``apply_conflict`` joins them.
    """
    from models.schemas import QAResult
    qa = change.qa_result or QAResult()
    qa.verdict = "blocked"
    qa.qa_score = min(int(qa.qa_score or 3), 3)
    qa.summary = CONFLICT_SUMMARY
    qa.hard_blocked = True
    qa.machine_verified = True
    sources = list(qa.block_sources or [])
    if "apply_conflict" not in sources:
        sources.append("apply_conflict")
    qa.block_sources = sources
    change.qa_result = qa
