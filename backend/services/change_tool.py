"""``changes_request``: the agent applies, saves and undoes exactly what the user approves.

Listing, setting aside and including run at once because they write no file.
Apply, save and undo send an approval card and wait. The card lists every file
and diff; nothing is written until the user presses the button.
"""
from __future__ import annotations

import difflib
import json

from services import change_set as cs

TOOL_NAME = "changes_request"
APPROVAL_EVENT = "change_approval_needed"
RESPONSE_TYPE = "change_cli_response"
_WRITES = ("apply", "save", "undo")
_DIFF_CHARS = 20_000

_RULES = (
    "Manage the proposed changes listed in the change ledger. One JSON object: "
    '{"action": "list" | "apply" | "save" | "undo" | "set_aside" | "include", '
    '"ids": ["..."], "files": ["..."], "save_to_folder": true|false, "receipt_id": "...", "reason": "..."}. '
    "Use this when the user asks to apply, save, undo, set aside or bring back changes, or asks what is left. "
    "apply with no ids means everything that is ready. save writes applied files to the open folder; with ids it "
    "saves only those changes. apply, save and undo show the user an approval card and wait; do not ask in chat first. "
    "Never do these with the terminal, git stash or a new edit."
)


def spec_text(form: str) -> str:
    if form == "tag":
        return f"• <{TOOL_NAME}>{{...}}</{TOOL_NAME}> — " + _RULES + " Emit one tag and stop."
    return _RULES


def function_schema() -> dict:
    strings = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "function",
        "function": {
            "name": TOOL_NAME,
            "description": _RULES,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "apply", "save", "undo", "set_aside", "include"]},
                    "ids": strings,
                    "files": strings,
                    "save_to_folder": {"type": "boolean"},
                    "receipt_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    }


def parse(body) -> dict:
    if isinstance(body, dict):
        data = body
    else:
        text = str(body or "").strip()
        try:
            data = json.loads(text)
        except ValueError:
            return {"action": text.lower()} if text.lower() in ("list", "apply", "save", "undo") else {"action": ""}
    if not isinstance(data, dict):
        return {"action": ""}
    out = dict(data)
    out["action"] = str(data.get("action") or "").strip().lower()
    for key in ("ids", "files"):
        value = data.get(key)
        out[key] = [str(v).strip() for v in value if str(v).strip()] if isinstance(value, list) else []
    return out


def _match_ids(wanted: list, changes: list) -> tuple:
    """Full ids, or a prefix of at least 8 characters that names exactly one."""
    found, unknown = [], []
    for raw in wanted:
        hits = [c["id"] for c in changes if c["id"] == raw]
        if not hits and len(raw) >= 8:
            hits = [c["id"] for c in changes if c["id"].startswith(raw)]
        if len(hits) == 1:
            found.append(hits[0])
        else:
            unknown.append(raw)
    return list(dict.fromkeys(found)), unknown


def describe(session_id: str) -> str:
    """The full list, for the agent."""
    snap = cs.snapshot(session_id)
    if not snap["changes"]:
        return "There are no proposed changes in this chat."
    lines = ["Changes (status, file, symbol, id, request):"]
    for c in snap["changes"]:
        if c["status"] == "replaced":
            continue
        why = f" - {c['reason']}" if c["reason"] else ""
        lines.append(f"[{c['status']}] {c['file']} {c['symbol']} id={c['id']} asked: {c['request_label']}{why}")
    older = sum(1 for c in snap["changes"] if c["status"] == "replaced")
    if older:
        lines.append(f"{older} older version(s) were replaced and are not listed.")
    for u in snap["unsaved"]:
        lines.append(f"Not saved to the folder: {u['file']}")
    for r in snap["receipts"][:3]:
        lines.append(f"Receipt {r['id']}: {', '.join(r['files'])} at {r['at']}")
    return "\n".join(lines)


def _clip_diff(diff: str) -> str:
    if len(diff) <= _DIFF_CHARS:
        return diff
    return diff[:_DIFF_CHARS] + f"\n... {len(diff) - _DIFF_CHARS} more characters not shown. Open the card to see all."


def _plan_apply(session_id: str, payload: dict) -> dict:
    snap = cs.snapshot(session_id)
    changes = snap["changes"]
    wanted, unknown = _match_ids(payload.get("ids") or [], changes)
    if unknown:
        return {"error": "No change with id " + ", ".join(unknown) + ".\n" + describe(session_id)}
    if not payload.get("ids"):
        wanted = [c["id"] for c in changes if c["status"] == "ready"]
    by_id = {c["id"]: c for c in changes}
    blocked_out = [by_id[i] for i in wanted if by_id[i]["status"] in ("no_fit", "unknown", "no_file")]
    if blocked_out:
        return {"error": "Cannot apply: " + "; ".join(f"{c['file']}: {c['reason']}" for c in blocked_out)}
    pending = [i for i in wanted if by_id[i]["status"] not in cs.DONE]
    save_to_folder = bool(payload.get("save_to_folder"))
    if not pending:
        if save_to_folder and snap["unsaved"]:
            return _plan_save(session_id, {"ids": [], "files": []})
        return {"error": "Those changes are already applied. Nothing to do.\n" + describe(session_id)}
    others = [c["id"] for c in changes if c["status"] == "ready" and c["id"] not in pending]
    items = []
    for cid in pending + others:
        c = by_id[cid]
        items.append({"id": cid, "file": c["file"], "label": c["symbol"] or c["summary"] or c["file"],
                      "request": c["request_label"], "status": c["status"], "reason": c["reason"],
                      "checked": cid in pending and c["status"] in cs.APPLICABLE})
    diffs = []
    for cid in pending:
        files, failures = cs.compose(session_id, [cid], check=False)
        if failures:
            return {"error": " ".join(failures)}
        for f in files:
            text = "\n".join(difflib.unified_diff((f["before"] or "").split("\n"), f["after"].split("\n"),
                                                  f["filename"], f["filename"], lineterm="", n=3))
            diffs.append({"id": cid, "file": f["filename"], "diff": _clip_diff(text)})
    title = f"Apply {sum(1 for i in items if i['checked'])} change(s)" + (" and save to your folder" if save_to_folder else "")
    return {"card": {"action": "apply", "title": title, "items": items, "diffs": diffs,
                     "save_to_folder": save_to_folder}, "revision": snap["revision"]}


def _plan_save(session_id: str, payload: dict) -> dict:
    review = cs.save_review(session_id)
    snap = cs.snapshot(session_id)
    only, unknown = _match_ids(payload.get("ids") or [], snap["changes"])
    if unknown:
        return {"error": "No change with id " + ", ".join(unknown) + "."}
    names = set(payload.get("files") or [])
    chosen = [r for r in review if (not names or r["file"] in names) and (not only or set(only) & set(r["change_ids"]))]
    if not chosen:
        return {"error": "Nothing is waiting to be saved.\n" + describe(session_id)}
    by_id = {c["id"]: c for c in snap["changes"]}
    items = []
    for r in chosen:
        for cid in r["change_ids"]:
            c = by_id[cid]
            items.append({"id": cid, "file": r["file"], "label": c["symbol"] or c["summary"] or r["file"],
                          "request": c["request_label"], "status": c["status"], "reason": "",
                          "checked": not only or cid in only})
    notes = [f"{r['file']} also has edits that are not from these changes; saving includes them."
             for r in chosen if r["other_edits"]]
    return {"card": {"action": "save", "title": f"Save {len(chosen)} file(s) to your folder", "items": items,
                     "diffs": [{"id": "", "file": r["file"], "diff": _clip_diff(r["diff"])} for r in chosen],
                     "note": " ".join(notes), "file_ids": [r["file_id"] for r in chosen]},
            "revision": snap["revision"]}


def _plan_undo(session_id: str, payload: dict) -> dict:
    found = cs.receipts(session_id)
    wanted = str(payload.get("receipt_id") or "")
    hit = next((r for r in found if r["id"] == wanted), None) if wanted else (found[0] if found else None)
    if not hit:
        return {"error": "There is nothing to undo."}
    return {"card": {"action": "undo", "title": "Undo the change to " + ", ".join(hit["files"]),
                     "items": [], "diffs": [], "receipt_id": hit["id"],
                     "note": f"Written at {hit['at']}. Files edited since then are left alone."},
            "revision": ""}


def _execute(session_id: str, user_id: str, card: dict, chosen: list, revision: str) -> str:
    action = card["action"]
    if action == "undo":
        result = cs.undo(session_id, card["receipt_id"], by="agent")
        return "Undo: " + "; ".join(
            f"{f['file']}: {'done' if f['ok'] else f['error']}" + (f" (folder {f['disk']})" if f.get("disk") else "")
            for f in result["files"])
    if revision and cs.snapshot(session_id)["revision"] != revision:
        raise cs.ChangeSetError("Files or changes moved while the card was open. Ask again.")
    listed = [i["id"] for i in card["items"]]
    chosen = [i for i in chosen if i in listed]
    if action == "save":
        if not chosen:
            return "The user ticked nothing. Nothing was saved."
        keep = None if set(chosen) == set(listed) else chosen
        result = cs.save(session_id, card["file_ids"], only_ids=keep, user_id=user_id, by="agent")
        return _saved_text(result)
    if not chosen:
        return "The user ticked nothing. Nothing was applied."
    set_aside = [i["id"] for i in card["items"]
                 if i["id"] in chosen and i["status"] in ("replaced", "not_included", "removed")]
    if set_aside:
        cs.include(session_id, set_aside)
    result = cs.apply(session_id, chosen, save_to_folder=card.get("save_to_folder", False), by="agent", user_id=user_id)
    lines = ["Applied: " + (", ".join(f["file"] for f in result["files"] if f["ok"]) or "nothing")]
    lines += [f"Not written: {f['file']}: {f['error']}" for f in result["files"] if not f["ok"]]
    if result["saved"]:
        lines.append(_saved_text(result["saved"]))
    if result["receipt_id"]:
        lines.append(f"Receipt {result['receipt_id']} (use undo to reverse).")
    return "\n".join(lines)


def _saved_text(result: dict) -> str:
    done = ", ".join(a["filename"] for a in result.get("applied") or []) or "none"
    text = f"Saved to the folder: {done}."
    for c in result.get("conflicts") or []:
        text += f" Not saved: {c['filename']} ({c['reason']})."
    for s in result.get("skipped") or []:
        if s.get("reason") != "applied":
            text += f" Skipped: {s.get('filename')} ({s.get('reason')})."
    return text


async def resolve_changes_call(body, *, session_id: str, user_id: str, client_inbox, dlog, timeout=None):
    """Yield UI events, then one ``changes_done`` event with the note for the model."""
    payload = parse(body)
    action = payload["action"]
    note, ran = "", False
    try:
        if action == "list":
            note, ran = describe(session_id), True
        elif action in ("set_aside", "include"):
            ids, unknown = _match_ids(payload.get("ids") or [], cs.snapshot(session_id)["changes"])
            if unknown or not ids:
                note = "Give the ids to use.\n" + describe(session_id)
            else:
                if action == "set_aside":
                    cs.set_aside(session_id, ids, by="agent", reason=str(payload.get("reason") or "")[:200])
                else:
                    cs.include(session_id, ids)
                yield {"type": "change_resolved", "change_id": ids[0], "state": action}
                note, ran = "Done. No file was written.\n" + describe(session_id), True
        elif action in _WRITES:
            planner = {"apply": _plan_apply, "save": _plan_save, "undo": _plan_undo}[action]
            plan = planner(session_id, payload)
            if "error" in plan:
                note = plan["error"]
            elif client_inbox is None:
                note = ("An approval card needs a live connection. Tell the user to use the buttons in the "
                        "status bar above the message box.")
            else:
                card = plan["card"]
                # Drop stale answers before the card goes out, never after: a fast answer must survive.
                _drain(client_inbox)
                yield {"type": APPROVAL_EVENT, "session_id": session_id, "card": card}
                reply = await _wait(client_inbox, timeout)
                if reply is None:
                    note = "No answer to the approval card. Nothing was written."
                elif reply.get("action") != "approve":
                    note = "The user rejected the card. Nothing was written. Do not retry unless asked."
                else:
                    chosen = [str(i) for i in reply.get("ids") or []]
                    note = _execute(session_id, user_id, card, chosen, plan["revision"])
                    ran = True
                    yield {"type": "change_resolved", "change_id": "", "state": action}
        else:
            note = "Unknown action. " + _RULES
    except cs.ChangeSetError as exc:
        note = str(exc)
    except Exception as exc:
        dlog("changes_tool_error", session_id=session_id, action=action,
             error_type=type(exc).__name__, error=str(exc)[:200])
        note = f"That did not run ({type(exc).__name__}). Check the list before trying again."
    dlog("changes_tool", session_id=session_id, action=action, ran=ran, note=note[:160])
    yield {"type": "changes_done", "note": note, "ran": ran}


def _drain(client_inbox) -> None:
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass


async def _wait(client_inbox, timeout):
    """The user's answer to the card, or None when nobody can answer."""
    import time
    from services.cli_approval import inbox_closed, poll_client_message

    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return None
        msg = await poll_client_message(client_inbox, deadline)
        if isinstance(msg, dict) and msg.get("type") == RESPONSE_TYPE:
            return msg
    return None
