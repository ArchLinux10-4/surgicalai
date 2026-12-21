"""Server-side state for a change nobody should have to apply: skipped, dismissed, superseded, already applied.

Kept apart from ``applied_changes`` on purpose. ``folder_refresh`` and ``release_review`` read that table to mean
"this edit is in the file"; a dismissed change is not.
"""
from __future__ import annotations

import re
from typing import Optional

from database import get_db_ctx
from debug_events import emit as _dlog

USER_STATES = ("skipped", "dismissed")
PROOF_STATES = ("superseded", "already_applied")
ALL_STATES = USER_STATES + PROOF_STATES

_DDL = (
    "CREATE TABLE IF NOT EXISTS change_resolutions ("
    "session_id TEXT NOT NULL, change_id TEXT NOT NULL, state TEXT NOT NULL, "
    "resolved_by TEXT DEFAULT 'user', reason TEXT DEFAULT '', proof TEXT DEFAULT '', "
    "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))"
)
_WS = re.compile(r"\s+")


def ensure(conn) -> None:
    conn.execute(_DDL)


def norm(text) -> str:
    return _WS.sub(" ", str(text or "")).strip()


def set_state(session_id: str, change_id: str, state: str, *, by: str = "user", reason: str = "", proof: str = "") -> bool:
    """Record a resolution. Idempotent: the first state wins, so a proof is never downgraded by a later click."""
    if state not in ALL_STATES or not session_id or not change_id:
        return False
    with get_db_ctx() as conn:
        ensure(conn)
        conn.execute(
            "INSERT OR IGNORE INTO change_resolutions (session_id, change_id, state, resolved_by, reason, proof) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, change_id, state, by, reason[:300], proof[:300]),
        )
        conn.commit()
    _dlog("change_state_transition", session_id=session_id, change_id=change_id, to_state=state, by=by,
          reason=reason[:160], source="change_resolutions")
    return True


def clear(session_id: str, change_id: str) -> None:
    with get_db_ctx() as conn:
        ensure(conn)
        conn.execute("DELETE FROM change_resolutions WHERE session_id = ? AND change_id = ?", (session_id, change_id))
        conn.commit()
    _dlog("change_state_transition", session_id=session_id, change_id=change_id, to_state="pending", by="user",
          source="change_resolutions")


def list_resolved(session_id: str) -> list:
    with get_db_ctx() as conn:
        ensure(conn)
        rows = conn.execute(
            "SELECT change_id, state, resolved_by, reason FROM change_resolutions WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    return [{"id": r["change_id"], "state": r["state"], "by": r["resolved_by"], "reason": r["reason"]} for r in rows]


def ids_in_states(session_id: str, states) -> set:
    wanted = set(states)
    return {r["id"] for r in list_resolved(session_id) if r["state"] in wanted}
