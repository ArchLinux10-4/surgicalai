"""Last real usage from llm_usage_events for the context meter."""

from __future__ import annotations

from typing import Any


_TURN_PURPOSES = frozenset({"ask", "plan", "chat", "agent", "task"})


def tracking_enabled() -> bool:
    from services.usage_meter import _tracking_enabled
    return bool(_tracking_enabled())


def peak_input_tokens(row: dict) -> int:
    return int(row.get("input_tokens") or 0) + int(row.get("cache_read_tokens") or 0) + int(
        row.get("cache_write_tokens") or 0
    )


def last_usage_for_session(
    session_id: str,
    *,
    model: str,
    flush_timeout: float = 2.0,
) -> dict[str, Any] | None:
    """Peak request of the newest matching turn for the current model.

    Returns null when tracking is off or nothing matches.
    """
    if not tracking_enabled():
        return None
    if not session_id:
        return None

    try:
        from services.usage_meter import flush
        flush(flush_timeout)
    except Exception:
        pass

    from database import get_db_connection

    conn = get_db_connection()
    try:
        rows = conn.execute(
            """
            SELECT turn_id, purpose, model, requested_model,
                   input_tokens, cache_read_tokens, cache_write_tokens,
                   output_tokens, created_at
            FROM llm_usage_events
            WHERE session_id = ?
              AND purpose IN ('ask', 'plan', 'chat', 'agent', 'task')
              AND (model = ? OR requested_model = ?)
            ORDER BY created_at DESC, rowid DESC
            LIMIT 200
            """,
            (session_id, model, model),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    # Newest turn_id among matching rows (rows are newest-first).
    newest_turn = None
    for r in rows:
        tid = (r["turn_id"] or "").strip()
        if tid:
            newest_turn = tid
            break
    if not newest_turn:
        return None

    turn_rows = [dict(r) for r in rows if (r["turn_id"] or "").strip() == newest_turn]
    if not turn_rows:
        return None

    peak = max(turn_rows, key=peak_input_tokens)
    total = peak_input_tokens(peak)
    return {
        "turn_id": newest_turn,
        "purpose": peak.get("purpose") or "",
        "model": peak.get("model") or model,
        "input_tokens": total,
        "raw_input_tokens": int(peak.get("input_tokens") or 0),
        "cache_read_tokens": int(peak.get("cache_read_tokens") or 0),
        "cache_write_tokens": int(peak.get("cache_write_tokens") or 0),
        "output_tokens": int(peak.get("output_tokens") or 0),
        "created_at": peak.get("created_at"),
    }
