"""Answering a question that paused a Build step.

The pause message carries ``build_pause = {run_id, step, decision_id, status: "open"}``. An answer is
accepted once: the status flips from ``open`` to ``answered`` with a conditional update, so a double
submit, a stale card, or an answer for another run changes nothing and falls back to a normal message.
"""
from __future__ import annotations

import json
from typing import Optional


def claim_answer(session_id: str, answer_to, answer_text: str) -> Optional[dict]:
    """The decision to hand to the Build, or ``None`` when the answer is not valid (treat as a normal turn)."""
    if not session_id or not isinstance(answer_to, dict):
        return None
    decision_id = str(answer_to.get("decisionId") or answer_to.get("decision_id") or "")
    run_id = str(answer_to.get("runId") or answer_to.get("run_id") or "")
    if not decision_id or not run_id:
        return None
    from database import get_db_ctx
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT id, metadata FROM chat_messages WHERE session_id = ? AND role = 'assistant' "
            "ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row or not row["metadata"]:
            return None
        raw = row["metadata"]
        try:
            meta = json.loads(raw)
        except Exception:
            return None
        pause = meta.get("build_pause") if isinstance(meta, dict) else None
        if (not isinstance(pause, dict) or pause.get("status") != "open"
                or pause.get("decision_id") != decision_id or pause.get("run_id") != run_id):
            return None
        meta["build_pause"] = dict(pause, status="answered", answer=(answer_text or "")[:2000])
        cur = conn.execute(
            "UPDATE chat_messages SET metadata = ? WHERE id = ? AND metadata = ?",
            (json.dumps(meta), row["id"], raw),
        )
        conn.commit()
        if getattr(cur, "rowcount", 0) != 1:
            return None
    questions = meta.get("plan_questions") or []
    return {
        "run_id": run_id,
        "decision_id": decision_id,
        "step": pause.get("step") or {},
        "question": " / ".join(str(q.get("question") or "") for q in questions if isinstance(q, dict))[:400],
        "answer": (answer_text or "").strip()[:2000],
    }
