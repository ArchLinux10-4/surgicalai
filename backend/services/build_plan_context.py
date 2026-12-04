"""Shared plan-implement context loading and step result events."""

from __future__ import annotations

import json


def load_plan_context(session_id: str, user_id: str, load_effective_memory, attach_user_memory) -> dict:
    from database import get_db_ctx

    with get_db_ctx() as conn:
        sess_row = conn.execute(
            "SELECT session_summary FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        session_summary = (
            (sess_row["session_summary"] if sess_row and sess_row["session_summary"] else "")
            or ""
        )
        history = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? AND is_compacted = 0 "
            "AND content NOT LIKE ? ORDER BY created_at ASC",
            (session_id, "__COMPACTION_EVENT__:%"),
        ).fetchall()
        conversation_history = [
            {"role": r["role"], "content": r["content"]} for r in history
        ]
        file_rows = conn.execute(
            "SELECT id, filename, content, language, lines, symbol_count, "
            "file_type, created_at, updated_at FROM session_files "
            "WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
        session_files = [dict(r) for r in file_rows]
        project_memory = load_effective_memory(conn, session_id)
        project_memory = attach_user_memory(project_memory, user_id, session_id, "")
        conn.commit()
    return {
        "session_summary": session_summary,
        "conversation_history": conversation_history,
        "session_files": session_files,
        "project_memory": project_memory,
    }


def _diff_line_counts(diff: str) -> tuple[int, int]:
    added = removed = 0
    for line in (diff or "").splitlines():
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def plan_step_result_events(run_id: str, parsed: dict) -> list[dict]:
    events = []
    changes_by_file = parsed.get("changes_by_file") if isinstance(parsed, dict) else None
    if isinstance(changes_by_file, dict):
        for filename, fd in changes_by_file.items():
            changes = []
            name = filename
            if isinstance(fd, dict):
                name = fd.get("filename") or filename
                changes = fd.get("changes") or []
            elif isinstance(fd, list):
                changes = fd
            for change in changes:
                if not isinstance(change, dict):
                    continue
                symbol = change.get("symbol")
                if isinstance(symbol, dict):
                    symbol = symbol.get("name") or symbol.get("full_path") or ""
                diff = str(change.get("diff") or "")
                added, removed = _diff_line_counts(diff)
                if not diff:
                    added = len(str(change.get("new_code") or "").splitlines())
                    removed = len(str(change.get("original_code") or "").splitlines())
                events.append({
                    "type": "plan_step_result",
                    "run_id": run_id,
                    "filename": name,
                    "symbol": str(symbol or ""),
                    "added": added,
                    "removed": removed,
                    "diff": diff[:8000],
                })
    for created in (parsed.get("new_files") or []) if isinstance(parsed, dict) else []:
        if not isinstance(created, dict):
            continue
        filename = str(created.get("filename") or "")
        events.append({
            "type": "plan_step_result",
            "run_id": run_id,
            "filename": filename,
            "symbol": filename,
            "added": len(str(created.get("content") or "").splitlines()),
            "removed": 0,
            "diff": "",
        })
    return events


def strip_defer_skips(parsed: dict) -> dict:
    from services.plan_artifact import DEFER_REASON

    if not isinstance(parsed, dict):
        return parsed or {}
    out = dict(parsed)
    skipped = [
        s for s in (out.get("skipped_changes") or [])
        if isinstance(s, dict) and (s.get("reason") or "") != DEFER_REASON
    ]
    out["skipped_changes"] = skipped
    return out