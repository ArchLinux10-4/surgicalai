"""Semantic confirmation of 'already present' claims before a Build step closes (supervisor side).

The pipeline has already proved the quotes mechanically. Here an independent
review judges the exact excerpts the app re-read from the file. Anything short
of an explicit ``satisfied`` keeps the step open under the unverified-no-op
reason, so it is retried (bounded) instead of silently counted done.
"""
from __future__ import annotations

from services.plan_artifact import UNVERIFIED_NOOP_REASON, _norm_key


def _step_text(steps, row) -> str:
    want = _norm_key(row.get("filename") or "", row.get("symbol") or "")
    for step in steps or []:
        if isinstance(step, dict) and _norm_key(step.get("filename") or "", step.get("symbol") or "") == want:
            return str(step.get("description") or "")
    return ""


async def confirm(rows, steps, *, session_id, user_id, qa_enabled: bool, review=None):
    """Return ``(accepted_rows, rejected_skips)``."""
    if review is None:
        from services.plan_build_qa import review_existing as review
    accepted, rejected = [], []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("filename"):
            continue
        why = ""
        if not qa_enabled:
            why = "the review that confirms this is switched off"
        else:
            try:
                verdict = await review(session_id, user_id, _step_text(steps, row), row.get("excerpts") or [])
                if verdict.get("satisfied") is not True:
                    why = "; ".join(verdict.get("unmet") or []) or "the review did not confirm it"
            except Exception as exc:  # unavailable or timed out: stays unverified
                why = f"the review could not finish ({type(exc).__name__})"
        if why:
            rejected.append({
                "filename": row["filename"], "symbol": row.get("symbol") or "",
                "reason": f"{UNVERIFIED_NOOP_REASON}: {why[:300]}",
            })
        else:
            accepted.append(row)
    return accepted, rejected
