"""Close a pending change only when the app can prove it is redundant (agent tool and card button).

Log bd721882: a flagged change duplicated code another change had already applied. The agent saw that and
had no way to say so. The model never decides here. Two mechanical proofs are tried, in order:

* ``superseded``: its line span lies inside an applied sibling's span and its normalized new code occurs in
  that sibling's new code.
* ``already_applied``: its normalized new code occurs in the current session file.

A machine-verified block (tsc, structural, plan checks) is never resolved here. QA is not re-run: it judges a
before/after pair, and for an applied change the file already is "after".
"""
from __future__ import annotations

import json
from typing import Optional

from services import change_resolutions as cr
from services.change_ledger import _cards, _states

TAG = "resolve_change"
TOOL_NAME = "resolve_change"


def spec_text(form: str = "tag") -> str:
    body = (
        "resolve_change closes a QA-flagged change on the user's screen when the change is already in the file or "
        "inside another change that is applied. Pass the change id from the change ledger. The app checks the file "
        "itself; you cannot close a change by asserting it. If the app refuses, fix the problem with an edit or tell "
        "the user why. It never closes a compile or structural failure."
    )
    if form == "tag":
        return body + '\n<resolve_change>{"change_id":"the id from the change ledger"}</resolve_change>'
    return body + ' Example: resolve_change with change_id set to an id from the change ledger.'


def function_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": TOOL_NAME,
            "description": spec_text("function"),
            "parameters": {
                "type": "object",
                "properties": {"change_id": {"type": "string"}},
                "required": ["change_id"],
            },
        },
    }


def parse_body(body) -> dict:
    """``{"change_id": ...}`` from a tag body (JSON or a bare id)."""
    text = (body or "").strip() if isinstance(body, str) else ""
    if not text:
        return {"_invalid": ""}
    try:
        obj = json.loads(text)
    except ValueError:
        return {"change_id": text.strip("\"' ")} if " " not in text and len(text) < 80 else {"_invalid": text[:200]}
    if isinstance(obj, dict) and str(obj.get("change_id") or "").strip():
        return {"change_id": str(obj["change_id"]).strip()}
    return {"_invalid": text[:200]}


def _find(session_id: str, change_id: str) -> Optional[dict]:
    seen_files: set = set()
    for card in _cards(session_id):  # newest first
        for key, group in card.items():
            if not isinstance(group, dict):
                continue
            path = group.get("filename") or key
            if path in seen_files:
                continue
            seen_files.add(path)
            changes = [c for c in (group.get("changes") or []) if isinstance(c, dict) and c.get("id")]
            for c in changes:
                if c["id"] == change_id:
                    return {"change": c, "path": path, "siblings": [s for s in changes if s["id"] != change_id]}
    return None


def _file_text(session_id: str, path: str) -> Optional[str]:
    from database import get_db_ctx
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE session_id = ? AND (filename = ? OR repo_path = ?) LIMIT 1",
            (session_id, path, path),
        ).fetchone()
    return None if row is None else (row[0] if not isinstance(row, dict) else row["content"])


def _span(change: dict) -> tuple:
    sym = change.get("symbol") or {}
    return int(sym.get("start_line") or 0), int(sym.get("end_line") or 0)


def prove(session_id: str, change_id: str) -> dict:
    """``{ok, state, reason, proof}``. ``ok`` means the change may be closed (or already is)."""
    if not session_id or not change_id:
        return {"ok": False, "reason": "No change id was given."}
    applied, resolved = _states(session_id)
    if change_id in applied:
        return {"ok": True, "state": "applied", "reason": "That change is already applied.", "noop": True}
    if change_id in resolved:
        return {"ok": True, "state": resolved[change_id], "reason": "That change is already closed.", "noop": True}
    hit = _find(session_id, change_id)
    if not hit:
        return {"ok": False, "reason": "No change with that id is on screen. Use an id from the change ledger."}
    change, path = hit["change"], hit["path"]
    qa = change.get("qa_result") or {}
    if qa.get("machine_verified") or (set(qa.get("block_sources") or []) - {"llm"}):
        return {"ok": False, "reason": "This is a machine-verified failure (compile or structural). Fix it with an edit."}
    new_norm = cr.norm(change.get("new_code"))
    if not new_norm:
        return {"ok": False, "reason": "The change has no new code to compare."}
    start, end = _span(change)
    for sib in hit["siblings"]:
        if sib["id"] not in applied:
            continue
        s_start, s_end = _span(sib)
        if start and s_start and s_start <= start and end <= s_end and new_norm in cr.norm(sib.get("new_code")):
            name = (sib.get("symbol") or {}).get("name") or sib["id"][:8]
            return {"ok": True, "state": "superseded", "reason": f"Its lines and code are inside the applied change {name}.",
                    "proof": f"inside {sib['id']}"}
    text = _file_text(session_id, path)
    if text is not None and new_norm in cr.norm(text):
        return {"ok": True, "state": "already_applied", "reason": "Its code is already in the file.", "proof": "in file"}
    return {"ok": False, "reason": "Its code is not in the file and no applied change contains it. "
                                   "Fix it with an edit, or ask the user to dismiss it."}


def resolve_change(session_id: str, change_id: str, *, by: str = "agent") -> dict:
    """Prove, then record. Returns the proof result plus ``changed`` (a new row was written)."""
    result = prove(session_id, change_id)
    if not result.get("ok") or result.get("noop"):
        return dict(result, changed=False)
    cr.set_state(session_id, change_id, result["state"], by=by, reason=result["reason"], proof=result.get("proof", ""))
    return dict(result, changed=True)


def run_tool_call(session_id: str, body, dlog=None) -> tuple:
    """(footer text for the model, resolved result or None) for one ``<resolve_change>`` call."""
    call = parse_body(body)
    if "_invalid" in call:
        return 'Your <resolve_change> was not valid. Use {"change_id":"<id from the change ledger>"}.', None
    result = resolve_change(session_id, call["change_id"], by="agent")
    if dlog:
        dlog("change_resolve_accepted" if result.get("ok") else "change_resolve_refused",
             session_id=session_id, change_id=call["change_id"], state=result.get("state"),
             reason=str(result.get("reason"))[:200], changed=result.get("changed"))
    if result.get("ok"):
        return f"Closed change {call['change_id'][:8]}: {result['reason']}", dict(result, change_id=call["change_id"])
    return f"Not closed: {result['reason']}", None
