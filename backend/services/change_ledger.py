"""The app's record of the edit cards on screen, as the Edit agent sees it.

Log bd721882: the agent was asked to "fix" a flagged change it could not see, did not know the other three
changes in the card were already applied, and could not tell the change was a duplicate. It saw only the
QA text. This module renders one line per change from ``change_set``, which the status bar and cards also use.
"""
from __future__ import annotations

import json
from typing import Optional

MAX_ROWS = 12
SCAN_MESSAGES = 8
_PREFIXES = ("__NATURAL_AND_RESULT__:", "__SURGICAL_RESULT__:")

DIRECTIVE = "A status is the app's record, not proof."
ACT_DIRECTIVE = (
    "Unapplied changes are not in the files you read; if the user still wants one, send it again. "
    "To apply, save, undo, set aside or bring back listed changes, use changes_request with their ids. "
    "Do not write them with the terminal or stash them. "
    "To look at a proposal the user presses Preview changes; applying first is not needed."
)
READ_DIRECTIVE = (
    "Unapplied changes are not in the files. This mode cannot apply or save; the user uses the status bar "
    "or Edit mode. To look at a proposal the user presses Preview changes."
)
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


def earlier_unapplied(session_id: str, filenames: list, limit: int = 6) -> list:
    """Diffs still waiting on the same files, so a review does not assume they landed."""
    if not session_id or not filenames:
        return []
    from services import change_set
    names = set(filenames)
    out = [f"{i.path}:\n{i.change.get('diff') or ''}" for i in change_set.evaluate(session_id)[0]
           if i.kind == "edit" and i.path in names and i.status in change_set.APPLICABLE and i.change.get("diff")]
    return out[-limit:]


def session_has_cards(session_id: str) -> bool:
    return bool(session_id) and bool(_cards(session_id))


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
    """One dict per change the user can still see, newest card first. Older versions are left out."""
    if not session_id:
        return []
    from services import change_set
    items, _files = change_set.evaluate(session_id)
    rows = []
    cards: dict = {}
    for item in items:
        cards.setdefault(item.message_id, []).append(item)
    for group in reversed(list(cards.values())):
        for item in group:
            if item.status == "replaced" and item.resolution != "superseded":
                continue
            qa = item.change.get("qa_result") or {}
            sym = item.change.get("symbol") or {}
            if item.status in change_set.APPLICABLE:
                state = "pending"
            elif item.status == "replaced":
                state = "superseded"
            elif item.status == "removed":
                state = item.resolution
            elif item.status == "in_file" and item.resolution == "already_applied":
                state = "already_applied"
            else:
                state = item.status
            rows.append({
                "id": item.id, "file": item.path,
                "symbol": sym.get("name") or sym.get("full_path") or ("new file" if item.kind == "new" else ""),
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


_LABELS = {
    "applied": "applied",
    "saved": "applied and saved to the folder",
    "in_file": "already in the file",
    "edited": "applied, then edited since",
    "superseded": "closed: inside another change",
    "already_applied": "closed: already in the file",
    "not_included": "set aside: came with an option the user replaced",
    "no_fit": "no longer fits the file",
    "unknown": "cannot tell whether it is applied",
    "no_file": "its file is no longer in the chat",
}
_ORDER = {"pending": 0, "applied": 1, "edited": 1, "not_included": 2, "skipped": 2, "dismissed": 2}


def _label(row: dict) -> str:
    state = row["state"]
    if state == "pending" and row["verdict"] == "blocked":
        return f"pending, QA blocked {row['score']}/10 ({'/'.join(row['sources']) or 'llm'})"
    if state == "pending":
        return "pending, not yet applied"
    if state in ("skipped", "dismissed"):
        return f"{state} by the user"
    return _LABELS.get(state, state)


def _summary(rows: list) -> str:
    """The same counts the status bar shows."""
    ready = [r for r in rows if r["state"] == "pending" and r["verdict"] != "blocked"]
    unsaved = sorted({r["file"] for r in rows if r["state"] in ("applied", "edited")})
    lines = []
    if ready:
        files = len({r["file"] for r in ready})
        lines.append(f"Ready to apply now: {len(ready)} change(s) in {files} file(s).")
    else:
        lines.append("Nothing is waiting to be applied.")
    if unsaved:
        lines.append("Applied in the chat: " + ", ".join(unsaved[:6]) + ".")
    return "\n".join(lines)


def render_ledger(rows: list, *, can_act: bool = True) -> str:
    if not rows:
        return ""
    shown = sorted(rows, key=lambda r: _ORDER.get(r["state"], 3))
    lines = []
    for n, r in enumerate(shown[:MAX_ROWS], 1):
        why = f": {r['reason']}" if r["state"] == "pending" and r["verdict"] == "blocked" and r["reason"] else ""
        lines.append(f"{n}. [{_label(r)}] {r['file']} - {r['symbol']} (id {r['id']}){why}")
    extra = len(rows) - MAX_ROWS
    if extra > 0:
        lines.append(f"... and {extra} more.")
    text = ("Change ledger (the edit cards on the user's screen):\n" + _summary(rows) + "\n"
            + "\n".join(lines) + "\n" + DIRECTIVE + " " + (ACT_DIRECTIVE if can_act else READ_DIRECTIVE))
    return text + (FLAGGED_DIRECTIVE if can_act and open_flagged(rows) else "")


def ledger_system_block(session_id: str, *, plan_build: bool, agent_task: bool, can_act: bool = True) -> str:
    """Block for a chat system prompt; empty for Build, agent tasks, or a session with no emitted changes."""
    if plan_build or agent_task or not session_id:
        return ""
    try:
        text = render_ledger(session_changes(session_id), can_act=can_act)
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
