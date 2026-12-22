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


def simulate_emit_all(changes, filename: str, file_content, *, session_id: str = "") -> dict:
    """Apply every change of one file together, as Apply All would.

    Changes that each apply alone can still fight over the same text (log bd721882). On failure the
    changes are added one at a time, in emission order, and the first one whose addition fails is
    named. Earlier changes are never blamed.
    """
    if not isinstance(file_content, str) or len(changes) < 2:
        return {"ok": True, "skipped": True}
    from services.surgical_editor import apply_changes_to_file

    def run(subset):
        clones = [c.model_copy(deep=True) for c in subset]
        try:
            res = apply_changes_to_file(
                file_path=filename, changes=clones, file_content=file_content,
                session_id=session_id, source="emit_simulation",
            )
        except ValueError as exc:
            return str(exc)[:200] or "apply failed"
        failed = [f for f in (res.failed_changes or []) if not f.get("already_applied")]
        return (str(failed[0].get("reason") or "failed")[:200] or "failed") if failed else None

    # Same-span replacements do not fail when applied together: the later one silently overwrites the
    # earlier one (checked against apply_changes_to_file), so an overlap has to be found by span.
    for n, change in enumerate(changes):
        for earlier in changes[:n]:
            if _spans_overlap(earlier, change):
                return {"ok": False, "failing_index": n, "failing_id": change.id,
                        "reason": f"overlaps the lines of change {earlier.id[:8]}"}
    if run(changes) is None:
        return {"ok": True}
    for n in range(1, len(changes) + 1):
        reason = run(changes[:n])
        if reason is not None:
            return {"ok": False, "failing_index": n - 1, "failing_id": changes[n - 1].id, "reason": reason}
    return {"ok": False, "failing_index": len(changes) - 1, "failing_id": changes[-1].id, "reason": "composed apply failed"}


def _spans_overlap(a, b) -> bool:
    sa, sb = a.symbol, b.symbol
    if not (sa.start_line and sb.start_line):
        return False  # unknown span (early frame): leave it to the apply check
    return sa.start_line <= sb.end_line and sb.start_line <= sa.end_line
