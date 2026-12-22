"""The app's record of the edit cards on screen, as the Edit agent sees it.

Log bd721882: the agent was asked to "fix" a flagged change it could not see, did not know the other three
changes in the card were already applied, and could not tell the change was a duplicate. It saw only the
QA text. This module reads the stored cards plus ``applied_changes`` and ``change_resolutions`` and renders
one line per change. Only the newest card per file counts, matching the UI.
"""
from __future__ import annotations

import json
from typing import Optional

MAX_ROWS = 12
SCAN_MESSAGES = 8
_PREFIXES = ("__NATURAL_AND_RESULT__:", "__SURGICAL_RESULT__:")

DIRECTIVE = "A status is the app's record, not proof."
FLAGGED_DIRECTIVE = (
    " A change marked QA blocked is still on the user's screen and the user cannot apply it. If it is already "
    "in the file or inside another applied change, call resolve_change with its id; the app checks and closes it. "
    "If it is a real defect, fix it with an edit. Do not tell the user to ignore it without resolving it."
)


def _short(change_id: str) -> str:
    return str(change_id)[:8]


def _cards(session_id: str) -> list:
    from database import get_db_ctx
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT content FROM chat_messages WHERE session_id = ? AND role = 'assistant' "
            "AND (content LIKE '%NATURAL_AND_RESULT__:%' OR content LIKE '%SURGICAL_RESULT__:%') "
            "ORDER BY created_at DESC LIMIT ?",
            (session_id, SCAN_MESSAGES),
        ).fetchall()
    out = []
    for row in rows:
        content = row[0] if not isinstance(row, dict) else row["content"]
        prefix = next((p for p in _PREFIXES if str(content).startswith(p)), None)
        if not prefix:
            continue
        try:
            data = json.loads(content[len(prefix):])
            if prefix == _PREFIXES[0]:
                data = data["result"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(data, dict) and isinstance(data.get("changes_by_file"), dict):
            out.append(data["changes_by_file"])
    return out


def _states(session_id: str) -> tuple:
    from database import get_db_ctx
    from services import change_resolutions as cr
    with get_db_ctx() as conn:
        cr.ensure(conn)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS applied_changes (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
                         "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))")
        except Exception:
            pass
        applied = {r[0] for r in conn.execute("SELECT change_id FROM applied_changes WHERE session_id = ?", (session_id,))}
        resolved = {r[0]: r[1] for r in conn.execute(
            "SELECT change_id, state FROM change_resolutions WHERE session_id = ?", (session_id,))}
    return applied, resolved


def session_changes(session_id: str) -> list:
    """One dict per change in the newest card of each file, with its state."""
    if not session_id:
        return []
    cards = _cards(session_id)
    if not cards:
        return []
    applied, resolved = _states(session_id)
    seen_files: set = set()
    rows = []
    for card in cards:  # newest first
        for key, group in card.items():
            if not isinstance(group, dict):
                continue
            path = group.get("filename") or key
            if path in seen_files:
                continue
            seen_files.add(path)
            for change in group.get("changes") or []:
                cid = change.get("id")
                if not cid or not str(change.get("diff") or "").strip():
                    continue
                qa = change.get("qa_result") or {}
                sym = change.get("symbol") or {}
                if cid in applied:
                    state = "applied"
                elif cid in resolved:
                    state = resolved[cid]
                else:
                    state = "pending"
                rows.append({
                    "id": cid, "file": path, "symbol": sym.get("name") or sym.get("full_path") or "",
                    "state": state, "verdict": qa.get("verdict") or "", "score": qa.get("qa_score"),
                    "sources": list(qa.get("block_sources") or []),
                    "reason": str(qa.get("summary") or "")[:160],
                })
    return rows


def open_flagged(rows: list) -> list:
    return [r for r in rows if r["state"] == "pending" and r["verdict"] == "blocked"]


def session_has_open_flagged(session_id: str) -> bool:
    try:
        return bool(open_flagged(session_changes(session_id)))
    except Exception:
        return False


def render_ledger(rows: list) -> str:
    if not rows:
        return ""
    lines = []
    for n, r in enumerate(rows[:MAX_ROWS], 1):
        label = r["state"]
        if r["state"] == "pending" and r["verdict"] == "blocked":
            src = "/".join(r["sources"]) or "llm"
            label = f"pending, QA blocked {r['score']}/10 ({src})"
        elif r["state"] == "pending":
            label = "pending, not yet applied"
        elif r["state"] in ("skipped", "dismissed"):
            label = f"{r['state']} by the user"
        elif r["state"] == "superseded":
            label = "closed: inside another change"
        elif r["state"] == "already_applied":
            label = "closed: already in the file"
        why = f": {r['reason']}" if r["state"] == "pending" and r["verdict"] == "blocked" and r["reason"] else ""
        lines.append(f"{n}. [{label}] {r['file']} - {r['symbol']} (id {r['id']}){why}")
    extra = len(rows) - MAX_ROWS
    if extra > 0:
        lines.append(f"... and {extra} more.")
    return ("Change ledger (the edit cards on the user's screen):\n" + "\n".join(lines) + "\n" + DIRECTIVE
            + (FLAGGED_DIRECTIVE if open_flagged(rows) else ""))


def ledger_system_block(session_id: str, *, plan_build: bool, agent_task: bool) -> str:
    """Block for an Edit system prompt; empty for Build, agent tasks, or a session with no emitted changes."""
    if plan_build or agent_task or not session_id:
        return ""
    try:
        text = render_ledger(session_changes(session_id))
    except Exception:
        return ""
    return ("\n\n[CHANGE LEDGER]\n" + text) if text else ""


def sibling_states(session_id: str, change_id: str) -> Optional[dict]:
    """Counts for the Retry-with-QA report: how many changes in the same file are applied."""
    rows = session_changes(session_id)
    me = next((r for r in rows if r["id"] == change_id), None)
    if not me:
        return None
    same = [r for r in rows if r["file"] == me["file"]]
    return {"file": me["file"], "total": len(same), "applied": sum(1 for r in same if r["state"] == "applied")}
