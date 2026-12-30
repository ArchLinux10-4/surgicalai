"""Offline git: every command sandboxed, local writes behind an approval card.

No push, fetch, pull or gh: an offline reply never talks to a remote.
"""
from __future__ import annotations

import asyncio
import shlex

from services.cli_approval import wait_cli_decision
from services.offline import offline_sandbox

READ = frozenset({"status", "diff", "log", "show", "blame", "ls-files", "rev-parse"})
WRITE = frozenset({"add", "commit", "branch", "stash", "switch"})
_MAX_CARDS = 3
REFUSAL = (
    "Offline mode allows only: git status, diff, log, show, blame, ls-files, rev-parse"
)


def check(command: str, root: str, *, writes: bool) -> dict:
    """``{note}`` when refused, else ``{command, argv, level, title, target}``."""
    from services.git_cli import classify, normalize_git_command
    command = normalize_git_command(command)
    try:
        argv = shlex.split(command)
    except ValueError:
        return {"note": "Command could not be parsed."}
    allowed = READ | (WRITE if writes else frozenset())
    if len(argv) < 2 or argv[0] != "git" or argv[1] not in allowed:
        extra = ", add, commit, branch, stash, switch (after approval)" if writes else ""
        return {"note": REFUSAL + extra + ". Nothing that contacts a remote."}
    found = classify(command, root=root)
    if found.get("note"):
        return {"note": found["note"]}
    level = "read" if found.get("level") == "read" else "local"
    if level != "read" and not writes:
        return {"note": REFUSAL + "."}
    return {
        "note": "", "command": command, "argv": argv, "level": level,
        "title": found.get("title") or "Git", "target": found.get("target") or "",
    }


def _run(state: dict, root: str) -> str:
    from services.git_cli import _cleanup_env, _git_bin, build_child_env, format_git_result
    env = build_child_env(root)
    try:
        code, stdout, stderr = offline_sandbox.run_git(
            [_git_bin(), "--no-pager", *state["argv"][1:]], root,
            writable=state["level"] != "read", env=env)
    finally:
        _cleanup_env(env)
    state["out"] = {"exit_code": code, "stdout": stdout, "stderr": stderr}
    return format_git_result(state["command"], state["out"])


async def resolve_offline_git(command: str, client_inbox, *, root: str, writes: bool, dlog=None,
                              session_id: str = ""):
    """Yield SSE payloads, then one ``git_done`` dict."""
    state = check(command, root, writes=writes)
    cards = 0
    while not state["note"] and state["level"] != "read":
        if client_inbox is None or cards >= _MAX_CARDS:
            state["note"] = "This git command needs approval and could not get it. Nothing ran."
            break
        cards += 1
        yield {
            "type": "git_approval_needed", "command": state["command"], "level": state["level"],
            "title": state["title"], "target": state["target"], "summary": "",
        }
        decision = await wait_cli_decision(state["command"], client_inbox, "git_cli_response")
        if decision["action"] == "approve":
            break
        if decision["action"] == "edit":
            state = check(decision["command"], root, writes=writes)
            if not state["note"] and state["level"] != "read":
                break  # the user typed this exact command
            continue
        state["note"] = "The user rejected this command." if decision["action"] == "reject" else (
            "The approval did not arrive. Nothing ran.")
    if state["note"]:
        yield {"type": "git_done", "counted": False, "note": state["note"]}
        return
    note = await asyncio.to_thread(_run, state, root)
    if dlog:
        dlog("offline_git_run", session_id=session_id, command=state["command"][:180],
             level=state["level"], exit=state["out"]["exit_code"])
    yield {
        "type": "git_cli", "command": state["command"], "level": state["level"],
        "title": state["title"], "target": state["target"], "summary": "",
        "stdout": state["out"]["stdout"], "stderr": state["out"]["stderr"],
        "exit_code": state["out"]["exit_code"],
    }
    yield {"type": "git_done", "counted": True, "note": note}
