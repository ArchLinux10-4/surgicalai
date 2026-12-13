"""Read-only session loader for the context-usage meter.

Never inserts chat messages, never calls set_setting, never writes the
file manifest. Caches environment_block text briefly to avoid spawning
git subprocesses on every debounced keystroke.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

# (session_id, repo_key) -> (monotonic_ts, text)
_ENV_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_ENV_TTL_S = 30.0


def _env_cache_get(session_id: str, repo_key: str) -> str | None:
    hit = _ENV_CACHE.get((session_id or "", repo_key or ""))
    if not hit:
        return None
    ts, text = hit
    if time.monotonic() - ts > _ENV_TTL_S:
        return None
    return text


def _env_cache_set(session_id: str, repo_key: str, text: str) -> None:
    _ENV_CACHE[(session_id or "", repo_key or "")] = (time.monotonic(), text)


def clear_env_cache() -> None:
    """Test helper."""
    _ENV_CACHE.clear()


def _load_memory_readonly(conn, session_id: str) -> str | None:
    """Same merge as chat._load_effective_memory, with cached environment_block."""
    from database import GLOBAL_MEMORY_KEY

    parts: list[str] = []
    g = conn.execute(
        "SELECT content FROM project_memory WHERE workspace_path = ? LIMIT 1",
        (GLOBAL_MEMORY_KEY,),
    ).fetchone()
    if g and (g["content"] or "").strip():
        parts.append(g["content"].strip())
    if session_id and session_id != GLOBAL_MEMORY_KEY:
        s = conn.execute(
            "SELECT content FROM project_memory WHERE workspace_path = ? LIMIT 1",
            (session_id,),
        ).fetchone()
        if s and (s["content"] or "").strip():
            parts.append(s["content"].strip())

    repo_key = ""
    try:
        row = conn.execute(
            "SELECT repository_id FROM chat_sessions WHERE id = ? LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            repo_key = str(row["repository_id"] or row[0] or "")
    except Exception:
        repo_key = ""

    cached = _env_cache_get(session_id, repo_key)
    if cached is None:
        try:
            from services.environment_context import environment_block
            cached = environment_block(conn, session_id) or ""
        except Exception:
            cached = ""
        _env_cache_set(session_id, repo_key, cached)
    if cached:
        parts.append(cached)
    return "\n\n".join(parts) if parts else None


def load_session_readonly(session_id: str, user_id: str = "") -> dict[str, Any]:
    """Load history/files/summary/memory without inserting the draft message."""
    from database import get_db_connection
    from services.user_memory import attach_user_memory
    from routers.chat import _estimate_history_tokens, HISTORY_TOKEN_BUDGET

    conn = get_db_connection()
    try:
        summary_row = conn.execute(
            "SELECT session_summary FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        session_summary = (
            (summary_row["session_summary"] if summary_row and summary_row["session_summary"] else "")
            or ""
        )

        rows = conn.execute(
            """
            SELECT role, content FROM chat_messages
            WHERE session_id = ?
              AND COALESCE(is_compacted, 0) = 0
              AND content NOT LIKE '__COMPACTION_EVENT__:%'
            ORDER BY created_at ASC
            """,
            (session_id,),
        ).fetchall()
        conversation_history = [
            {"role": r["role"], "content": r["content"]} for r in rows
        ]

        files = conn.execute(
            """
            SELECT id, filename, content, language, lines, symbol_count,
                   file_type, created_at, updated_at
            FROM session_files WHERE session_id = ?
            ORDER BY created_at ASC
            """,
            (session_id,),
        ).fetchall()
        session_files = [dict(f) for f in files]
        for sf in session_files:
            sf["content"] = sf.get("content") or ""
            sf["file_type"] = sf.get("file_type") or "code"

        history_tokens = _estimate_history_tokens(conversation_history)
        will_compact = history_tokens > HISTORY_TOKEN_BUDGET

        project_memory = _load_memory_readonly(conn, session_id)
        project_memory = attach_user_memory(project_memory, user_id, session_id, "")

        file_sig = hashlib.sha256(
            "|".join(
                f"{sf['filename']}:{len(sf.get('content') or '')}:{sf.get('updated_at') or ''}"
                for sf in session_files
            ).encode("utf-8", errors="replace")
        ).hexdigest()[:16]

        return {
            "session_summary": session_summary,
            "conversation_history": conversation_history,
            "session_files": session_files,
            "project_memory": project_memory,
            "will_compact": will_compact,
            "file_signature": file_sig,
            "history_len": len(conversation_history),
        }
    finally:
        conn.close()
