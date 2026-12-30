"""process_cli tool: grammar, approval, dispatch."""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import time
from typing import Any, AsyncIterator

from services.check_summary import describe_run, failure_lines
from services.cli_approval import wait_cli_decision
from services import local_exec
from services import process_manager as pm

_MAX_APPROVAL_CARDS = 4
UNTIL_EXIT_DEFAULT_S = 120.0
UNTIL_EXIT_MAX_S = 300.0
_UNTIL_EXIT_SLICE_S = 5.0
_LEVEL_RANK = {"read": 0, "stop": 1, "change": 2, "input": 3}

ASK_PLAN_STOP_NOTE = "Do not call the process tool again this turn. Answer the user now."
ASK_PLAN_MUTATION_NOTE = (
    "The process tool is available. Ask and Plan can only list or read output. "
    "Switch to Edit or Agent to start, stop, or send input."
)
REJECT_NOTE = "The user rejected this command."
TIMEOUT_NOTE = "The approval request timed out. Ask the user what to do."
NO_INBOX_NOTE = (
    "This action needs approval, and this chat has no live connection to ask. "
    "Ask the user to retry from the app."
)
SANDBOX_LABEL = "sandboxed: "
UNSANDBOXED_INPUT_NOTE = "Offline mode can only send input to processes it started."
HOSTED_OFF_NOTE = "Agent processes are not available on hosted deployments."
DISABLED_NOTE = "Agent processes are turned off in Settings."


def process_agent_tools_enabled() -> bool:
    """Default on; explicit false/0/no/off or PROCESS_AGENT_TOOLS=0 disables."""
    try:
        from database import USE_POSTGRES
        if USE_POSTGRES:
            return False
    except Exception:
        return False
    try:
        from database import get_setting
        raw = get_setting("process_agent_tools", "")
    except Exception:
        raw = os.environ.get("PROCESS_AGENT_TOOLS", "")
    text = str(raw or "").strip().lower()
    if not text:
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return text in ("1", "true", "yes", "on")


def pipeline_gate(repo_ctx: dict | None, arch_model: str, form: str) -> tuple[bool, str]:
    del form
    if not process_agent_tools_enabled():
        return False, ""
    root = (repo_ctx or {}).get("root_path") or (repo_ctx or {}).get("root") or ""
    if not str(root).strip():
        return False, ""
    model = (arch_model or "").strip().lower()
    if model.startswith("ollama") or model == "ollama":
        return False, ""
    try:
        from services.agent_tool_spec import process_text
        return True, process_text("tag")
    except Exception:
        return True, ""


def _ask_plan(mode: str) -> bool:
    return (mode or "").strip().lower() in ("ask", "plan")


def _allow_key(user_id: str) -> str:
    return f"process_allowlist:{(user_id or '').strip()}"


def load_allowlist(user_id: str) -> list:
    try:
        from database import get_setting
        raw = get_setting(_allow_key(user_id), "[]")
    except Exception:
        return []
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    rules = []
    for item in data:
        if isinstance(item, list) and all(isinstance(part, str) for part in item):
            rules.append(item)
    return rules


def save_allowlist(user_id: str, rules: list) -> None:
    from database import set_setting
    clean = [rule for rule in rules if isinstance(rule, list) and rule]
    set_setting(_allow_key(user_id), json.dumps(clean))


def allowlist_can_skip(state: dict, rules: list) -> bool:
    if state.get("action") != "start":
        return False
    if state.get("shell") or state.get("outside") or state.get("level") != "change":
        return False
    argv = state.get("argv") or []
    for rule in rules:
        if argv[: len(rule)] == rule:
            return True
    return False


def parse_process_body(body: str) -> dict[str, Any]:
    text = (body or "").replace("\r\n", "\n").strip()
    if not text:
        return {"error": "Say start, read, input, stop, or list."}
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if not lines:
        return {"error": "Say start, read, input, stop, or list."}
    head = lines[0].strip()
    parts = head.split(None, 1)
    action = (parts[0] or "").lower()
    rest = (parts[1] if len(parts) > 1 else "").strip()
    opts: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            return {"error": f"Unexpected line: {line.strip()}"}
        key, _, val = line.partition(":")
        opts[key.strip().lower()] = val.strip()
    if action == "list":
        return {"action": "list"}
    if action == "stop":
        if not rest:
            return {"error": "stop needs a process id, e.g. stop 2."}
        try:
            seq = int(rest.split()[0])
        except ValueError:
            return {"error": "stop needs a numeric process id."}
        return {"action": "stop", "seq": seq}
    if action == "read":
        if not rest:
            return {"error": "read needs a process id."}
        try:
            seq = int(rest.split()[0])
        except ValueError:
            return {"error": "read needs a numeric process id."}
        since = int(opts.get("since") or "0")
        wait_s = float(opts.get("wait") or "0")
        return {"action": "read", "seq": seq, "since": since, "wait_s": min(20.0, max(0.0, wait_s))}
    if action == "input":
        if not rest:
            return {"error": "input needs a process id and text."}
        bits = rest.split(None, 1)
        try:
            seq = int(bits[0])
        except ValueError:
            return {"error": "input needs a numeric process id."}
        payload = bits[1] if len(bits) > 1 else ""
        keys = opts.get("keys") or ""
        enter = opts.get("enter", "true").strip().lower() not in ("0", "false", "no")
        return {
            "action": "input",
            "seq": seq,
            "text": payload,
            "keys": keys,
            "enter": enter,
        }
    if action == "start":
        if not rest:
            return {"error": "start needs a command after start."}
        try:
            argv = shlex.split(rest)
        except ValueError:
            return {"error": "Could not parse the start command."}
        wait_s = float(opts.get("wait") or "8")
        parsed = {
            "action": "start",
            "argv": argv,
            "command": rest,
            "cwd": opts.get("cwd") or "",
            "name": opts.get("name") or "",
            "wait_s": min(20.0, max(0.0, wait_s)),
        }
        until = (opts.get("until") or "").strip().lower()
        if until and until != "exit":
            return {"error": "until must be exit, for example until: exit."}
        if until == "exit":
            try:
                limit = float(opts.get("timeout") or UNTIL_EXIT_DEFAULT_S)
            except ValueError:
                return {"error": "timeout must be a number of seconds."}
            parsed["until_exit"] = True
            parsed["timeout_s"] = min(UNTIL_EXIT_MAX_S, max(5.0, limit))
        return parsed
    return {"error": "Unknown action. Use start, read, input, stop, or list."}


def begin_process_call(
    body: str,
    mode: str,
    calls_so_far: int,
    root: str = "",
    allow_rules: list | None = None,
) -> dict:
    parsed = parse_process_body(body)
    state: dict[str, Any] = {
        "body": body or "",
        "mode": (mode or "").strip().lower(),
        "run": False,
        "needs_approval": False,
        "note": "",
        "level": "read",
        "title": "",
        "command": "",
        "summary": "",
        "cwd": root or "",
        "action": parsed.get("action") or "",
        "argv": parsed.get("argv") or [],
        "shell": False,
        "outside": False,
        "seq": parsed.get("seq"),
        "since": parsed.get("since", 0),
        "wait_s": parsed.get("wait_s", 0),
        "text": parsed.get("text", ""),
        "keys": parsed.get("keys", ""),
        "enter": parsed.get("enter", True),
        "name": parsed.get("name", ""),
        "until_exit": bool(parsed.get("until_exit")),
        "timeout_s": parsed.get("timeout_s", 0),
    }
    if parsed.get("error"):
        state["note"] = parsed["error"]
        return state
    action = state["action"]
    if _ask_plan(state["mode"]):
        if calls_so_far >= 3:
            state["note"] = ASK_PLAN_STOP_NOTE
            return state
        if action not in ("list", "read"):
            state["note"] = ASK_PLAN_MUTATION_NOTE
            return state
        state["run"] = True
        state["level"] = "read"
        return state
    if action == "list":
        state["run"] = True
        state["level"] = "read"
        return state
    if action == "read":
        state["run"] = True
        state["level"] = "read"
        state["command"] = f"read {state['seq']}"
        return state
    if action == "stop":
        state["run"] = True
        state["level"] = "stop"
        state["command"] = f"stop {state['seq']}"
        state["title"] = "Stop process"
        return state
    if action == "input":
        state["level"] = "input"
        state["title"] = "Send input to process"
        state["command"] = f"input {state['seq']} {state.get('text') or state.get('keys') or ''}".strip()
        state["needs_approval"] = True
        return state
    if action == "start":
        cmd = parsed.get("command") or ""
        classified = local_exec.classify("exec", {"command": cmd, "cwd": parsed.get("cwd") or root}, root)
        if classified.get("error"):
            state["note"] = classified["error"]
            return state
        level = classified["level"]
        if level == "read":
            level = "change"
        state.update({
            "level": level,
            "argv": classified["argv"],
            "shell": classified["shell"],
            "outside": classified["outside"],
            "cwd": parsed.get("cwd") or root,
            "command": cmd,
            "title": "Start process",
            "summary": parsed.get("name") or cmd,
            "wait_s": parsed.get("wait_s", 8),
        })
        if allowlist_can_skip(state, allow_rules or []):
            state["run"] = True
            return state
        state["needs_approval"] = True
        return state
    state["note"] = "Unknown action."
    return state


def level_is_worse(old: str, new: str) -> bool:
    return _LEVEL_RANK.get(new, 0) > _LEVEL_RANK.get(old, 0)


def _rebuild_start_body(state: dict, edited: str) -> str:
    lines = [f"start {edited}"]
    if state.get("cwd"):
        lines.append(f"cwd: {state['cwd']}")
    if state.get("name"):
        lines.append(f"name: {state['name']}")
    if state.get("wait_s"):
        lines.append(f"wait: {int(state['wait_s'])}")
    if state.get("until_exit"):
        lines.append("until: exit")
        lines.append(f"timeout: {int(state.get('timeout_s') or UNTIL_EXIT_DEFAULT_S)}")
    return "\n".join(lines)


async def _after_decision(
    state: dict,
    client_inbox,
    timeout: float | None,
    root: str,
    rules: list,
) -> dict:
    decision = await wait_cli_decision(
        state["command"],
        client_inbox,
        "process_cli_response",
        timeout=timeout,
    )
    action = decision["action"]
    if action == "no_inbox":
        return {**state, "needs_approval": False, "run": False, "note": NO_INBOX_NOTE}
    if action == "reject":
        return {**state, "needs_approval": False, "run": False, "note": REJECT_NOTE}
    if action == "timeout":
        return {**state, "needs_approval": False, "run": False, "note": TIMEOUT_NOTE}
    if action == "approve":
        return {**state, "needs_approval": False, "run": True, "note": "", "always": decision.get("always")}
    if state.get("action") == "start":
        edited = begin_process_call(
            _rebuild_start_body(state, decision["command"]),
            state.get("mode") or "edit",
            0,
            root,
            rules,
        )
    else:
        edited = begin_process_call(state.get("body") or "", state.get("mode") or "edit", 0, root, rules)
    if edited["note"] and not edited["run"] and not edited["needs_approval"]:
        return edited
    if level_is_worse(state.get("level") or "", edited.get("level") or ""):
        edited["needs_approval"] = True
        edited["run"] = False
        edited["note"] = ""
        return edited
    edited["needs_approval"] = False
    edited["run"] = True
    edited["note"] = ""
    return edited


def _remember_always(state: dict, user_id: str, rules: list) -> None:
    if not state.get("always"):
        return
    if state.get("action") != "start" or state.get("shell") or state.get("outside"):
        return
    argv = state.get("argv") or []
    prefix = argv[:2] if len(argv) >= 2 and not argv[1].startswith("-") else argv[:1]
    if not prefix or prefix in rules:
        return
    save_allowlist(user_id, rules + [prefix])


def _format_list(session_id: str) -> str:
    rows = pm.list_processes(session_id)
    if not rows:
        return "No processes for this chat."
    lines = []
    for row in rows:
        seq = row.get("seq_no")
        name = row.get("name") or row.get("command") or ""
        status = row.get("status") or ""
        code = row.get("exit_code")
        suffix = f" exit {code}" if code is not None and status != "running" else ""
        if status == "running":
            suffix = " running"
        lines.append(f"#{seq} {name}{suffix}")
    return "\n".join(lines)


async def resolve_process_call(
    body: str,
    mode: str,
    calls_so_far: int,
    client_inbox,
    user_id: str = "",
    dlog=None,
    session_id: str = "",
    root: str = "",
    timeout: float | None = None,
    sandbox=None,
) -> AsyncIterator[dict]:
    """``sandbox(argv, root) -> (argv, extra_env)`` is set by offline replies.

    It also turns off saved "always allow" rules.
    """
    if not process_agent_tools_enabled():
        yield {
            "type": "process_done",
            "run": False,
            "counted": False,
            "note": DISABLED_NOTE,
            "waited_s": 0,
        }
        return
    rules = [] if sandbox else load_allowlist(user_id)
    state = begin_process_call(body, mode, calls_so_far, root, rules)
    if sandbox and state["action"] == "input" and state["needs_approval"]:
        target = pm.get_process_by_seq(session_id, int(state["seq"]))
        if not str((target or {}).get("command") or "").startswith(SANDBOX_LABEL):
            state.update(needs_approval=False, note=UNSANDBOXED_INPUT_NOTE)
    if state["needs_approval"] and client_inbox is None:
        yield {
            "type": "process_done",
            "run": False,
            "counted": False,
            "note": NO_INBOX_NOTE,
        }
        return
    cards = 0
    waited = 0.0
    while state.get("needs_approval"):
        cards += 1
        if cards > _MAX_APPROVAL_CARDS:
            yield {
                "type": "process_done",
                "run": False,
                "counted": False,
                "note": REJECT_NOTE,
                "waited_s": round(waited, 3),
            }
            return
        yield {
            "type": "process_approval_needed",
            "session_id": session_id,
            "action": state.get("action") or "",
            "command": state.get("command") or "",
            "level": state.get("level") or "",
            "title": state.get("title") or "",
            "summary": state.get("summary") or "",
            "cwd": state.get("cwd") or "",
            **({"allow_always": False} if sandbox else {}),
        }
        started = time.perf_counter()
        state = await _after_decision(state, client_inbox, timeout, root, rules)
        waited += time.perf_counter() - started
    if not state["run"]:
        yield {
            "type": "process_done",
            "run": False,
            "counted": False,
            "note": state.get("note") or "",
            "waited_s": round(waited, 3),
        }
        return
    action = state.get("action")
    note = ""
    counted = False
    if action == "list":
        note = _format_list(session_id)
        counted = True
    elif action == "read":
        row = pm.get_process_by_seq(session_id, int(state["seq"]))
        if not row:
            note = f"Process #{state['seq']} was not found."
        else:
            if state.get("wait_s"):
                await asyncio.to_thread(
                    pm.wait_for_activity,
                    row["id"],
                    int(state.get("since") or 0),
                    float(state["wait_s"]),
                )
            out = pm.read_output(row["id"], since=int(state.get("since") or 0))
            note = out.get("text") or out.get("error") or ""
            yield {
                "type": "process_update",
                "session_id": session_id,
                "process_id": row["id"],
                "seq_no": row.get("seq_no"),
                "status": row.get("status"),
            }
        counted = True
    elif action == "stop":
        row = pm.get_process_by_seq(session_id, int(state["seq"]))
        if not row:
            note = f"Process #{state['seq']} was not found."
        else:
            result = await asyncio.to_thread(pm.stop, row["id"], "agent")
            note = result.get("error") or f"Stopped #{state['seq']}."
            yield {
                "type": "process_done",
                "run": True,
                "counted": True,
                "note": note,
                "waited_s": round(waited, 3),
            }
            return
        counted = True
    elif action == "start":
        try:
            argv, spawn = state.get("argv") or [], {}
            if sandbox:
                label = SANDBOX_LABEL + (state.get("command") or "")
                argv, env = await asyncio.to_thread(sandbox, argv, root)
                spawn = {"extra_env": env, "label": label}
            row = await asyncio.to_thread(
                pm.start,
                session_id,
                user_id,
                argv,
                state.get("cwd") or root,
                state.get("name") or "",
                root,
                **spawn,
            )
            if state.get("always") and not sandbox:
                _remember_always(state, user_id, rules)
            if state.get("until_exit"):
                limit = float(state.get("timeout_s") or UNTIL_EXIT_DEFAULT_S)
                began = time.perf_counter()
                result: dict = {"exited": False, "exit_code": None}
                while True:
                    left = limit - (time.perf_counter() - began)
                    if left <= 0:
                        break
                    result = await asyncio.to_thread(
                        pm.wait_for_exit, row["id"], min(_UNTIL_EXIT_SLICE_S, left),
                    )
                    if result.get("exited"):
                        break
                    yield {
                        "type": "process_update",
                        "session_id": session_id,
                        "process_id": row["id"],
                        "seq_no": row.get("seq_no"),
                        "status": "running",
                    }
                ran = time.perf_counter() - began
                # Run time is credited like approval time so a long test run
                # does not use up the turn's streaming budget.
                waited += ran
                tail = await asyncio.to_thread(pm.tail_output, row["id"])
                note = describe_run(
                    seq=row.get("seq_no"),
                    exited=bool(result.get("exited")),
                    exit_code=result.get("exit_code"),
                    duration_s=ran,
                    timeout_s=limit,
                    plain=tail.get("plain") or "",
                    truncated=bool(tail.get("truncated")),
                )
                counted = True
                if dlog:
                    try:
                        dlog(
                            "process_until_exit", session_id=session_id,
                            seq=row.get("seq_no"), command=(state.get("command") or "")[:200],
                            exited=bool(result.get("exited")), exit_code=result.get("exit_code"),
                            duration_s=round(ran, 2), timeout_s=limit,
                            failure_lines=len(failure_lines(tail.get("plain") or "")),
                        )
                    except Exception:
                        pass
                done_update = {
                    "type": "process_update",
                    "session_id": session_id,
                    "process_id": row["id"],
                    "seq_no": row.get("seq_no"),
                    "status": "exited" if result.get("exited") else "running",
                }
                if result.get("exited") and result.get("exit_code") is not None:
                    done_update["exit_code"] = result.get("exit_code")
                yield done_update
            else:
                wait_s = float(state.get("wait_s") or 8)
                activity = await asyncio.to_thread(pm.wait_for_activity, row["id"], 0, wait_s)
                out = pm.read_output(row["id"], since=0)
                pieces = [f"Started process #{row.get('seq_no')} ({row.get('name') or row.get('command')})."]
                if activity.get("urls"):
                    pieces.append("URLs: " + ", ".join(activity["urls"]))
                if out.get("plain"):
                    pieces.append(out["text"])
                note = "\n".join(pieces)
                counted = True
                yield {
                    "type": "process_update",
                    "session_id": session_id,
                    "process_id": row["id"],
                    "seq_no": row.get("seq_no"),
                    "status": "running",
                    "urls": activity.get("urls") or [],
                }
        except ValueError as exc:
            note = str(exc)
    elif action == "input":
        row = pm.get_process_by_seq(session_id, int(state["seq"]))
        if not row:
            note = f"Process #{state['seq']} was not found."
        else:
            result = await asyncio.to_thread(_send_input_row, row["id"], state)
            note = result.get("error") or f"Sent input to #{state['seq']}."
            counted = True
    if _ask_plan(mode) and calls_so_far + 1 >= 3 and note:
        note = note + "\n" + ASK_PLAN_STOP_NOTE
    yield {
        "type": "process_done",
        "run": True,
        "counted": counted,
        "note": note,
        "waited_s": round(waited, 3),
    }


def _send_input_row(db_id: str, state: dict) -> dict:
    if state.get("keys"):
        return pm.send_keys(db_id, state["keys"])
    return pm.send_input(db_id, state.get("text") or "", newline=bool(state.get("enter", True)))


def process_agent_guidance() -> str:
    from services.agent_tool_spec import process_text
    return process_text("tag")