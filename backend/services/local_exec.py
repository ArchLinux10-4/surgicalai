"""run_local: one Mac action, classified, then approved like aws_cli.

The host helper runs the action. This module decides whether it may run.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import os
import shlex
import time
import urllib.error
import urllib.request
from pathlib import Path

from services.cli_approval import inbox_closed, poll_client_message
from services.cli_output import (
    LOCAL_HINTS,
    bound_streams,
    quote_rejection,
    refusal,
    unquoted_metachar,
)
from services.limits import (
    ASK_PLAN_MAX_CALLS,
    LOCAL_OUTPUT_MAX_CHARS as _OUTPUT_CAP,
    OFFLINE_OUTPUT_MAX_CHARS,
)

_FORBIDDEN = set(";|&`$<>")
_MAX_APPROVAL_CARDS = 4
_LEVEL_RANK = {"read": 0, "change": 1, "network": 2, "delete": 3, "protected": 4, "admin": 5}
# An approved command may run long (a brew upgrade). The helper's own maximum.
_APPROVED_TIMEOUT_S = 600

ASK_PLAN_STOP_NOTE = (
    f"You have used {ASK_PLAN_MAX_CALLS} of {ASK_PLAN_MAX_CALLS} commands allowed in this mode. "
    "Answer from what you have, say what you could not check, and suggest Agent mode for more."
)
ASK_PLAN_MUTATION_NOTE = (
    "run_local is available. Ask and Plan can only run a read. "
    "Use lsof, ps, or pgrep to check a process. "
    "Switch to Edit or Agent to change files or run this command."
)
REJECT_NOTE = "The user rejected this command."
SKIP_NOTE = "The user skipped this step. Carry on without it and do not retry it."
SUDO_FORM_NOTE = "Use sudo followed by the command only, with no sudo options or variables."
OWN_DATA_NOTE = "SurgicalAI's own data and tokens cannot be opened or edited."
TIMEOUT_NOTE = "The approval request timed out. Ask the user what to do."
NO_INBOX_NOTE = (
    "This action needs approval, and this chat has no live connection to ask. "
    "Ask the user to retry from the app."
)
HELPER_DOWN_NOTE = (
    "The local helper did not answer (it may have restarted). "
    "Confirm with a quick command like pwd, then tell the user instead of running a rebuild script."
)
_HELPER_RESTART_SCRIPTS = frozenset({
    "docker-rebuild-local.sh",
    "docker-pull-github-and-rebuild.sh",
    "install-folder-helper.sh",
})
HELPER_RESTART_SCRIPT_NOTE = (
    "That script restarts the Mac helper that runs run_local, so it cannot finish from here. "
    "Use the process tool for long rebuilds, or ask the user to run it in their terminal."
)
REDIRECT_NOTE = "Use git_cli for git and gh, and aws_cli for aws. Do not use run_local for those."

_READ_EXE = {
    "ls", "pwd", "cat", "head", "tail", "wc", "file", "stat", "rg", "grep",
    "which", "whoami", "uname", "sw_vers", "date", "echo", "find",
    "lsof", "ps", "pgrep",
}
_DELETE_EXE = {"rm", "rmdir", "unlink", "trash"}
_NETWORK_EXE = {"curl", "wget", "ssh", "scp", "sftp", "nc", "npx", "ping"}
_INSTALL_EXE = {"npm", "pnpm", "yarn", "pip", "pip3", "brew"}
_SHELLS = {"bash", "zsh", "sh"}
_REDIRECT = {"git", "gh", "aws"}
_GIT_NETWORK = {"push", "pull", "fetch", "clone", "ls-remote"}


def local_agent_enabled() -> bool:
    """True unless the user turned the tool off. Default on."""
    try:
        from database import get_setting
        raw = get_setting("local_agent_tools", "true")
    except Exception:
        raw = os.environ.get("LOCAL_AGENT_TOOLS", "")
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _token_path() -> Path:
    override = (os.environ.get("SURGICALAI_LOCAL_AGENT_TOKEN_FILE") or "").strip()
    if override:
        return Path(override)
    browse = (os.environ.get("SURGICALAI_BROWSE_ROOT") or "").strip()
    base = Path(browse) if browse else Path.home()
    return base / ".surgicalai" / "local-agent-token"


def _helper_base() -> str:
    from services.folder_picker import _helper_url
    return _helper_url()


def local_helper_ready() -> bool:
    """Hosted check, token file and helper reachable. Ignores local_agent_tools."""
    try:
        from database import USE_POSTGRES
        if USE_POSTGRES:
            return False
    except Exception:
        return False
    if not _token_path().is_file():
        return False
    try:
        from services.folder_picker import helper_reachable
        return bool(helper_reachable())
    except Exception:
        return False


def local_gate_report() -> dict:
    """Why the local tool is or isn't offered. Cheap; the helper check runs only when the rest pass."""
    from database import USE_POSTGRES
    report = {
        "setting_on": local_agent_enabled(),
        "hosted": bool(USE_POSTGRES),
        "token_file": _token_path().is_file(),
    }
    if report["setting_on"] and not report["hosted"] and report["token_file"]:
        report["helper_reachable"] = local_helper_ready()
    return report


def local_available(user_id: str = "") -> bool:
    """Tool is offered only on a local install with the helper up."""
    del user_id
    if not local_agent_enabled():
        return False
    return local_helper_ready()


def _ask_plan(mode: str) -> bool:
    return (mode or "").strip().lower() in ("ask", "plan")


def level_is_worse(old: str, new: str) -> bool:
    return _LEVEL_RANK.get(new, 0) > _LEVEL_RANK.get(old, 0)


def _join_command(lines: list[str]) -> tuple[str, str]:
    """Join continuation lines. A bare newline is rejected."""
    if not lines:
        return "", "Command is empty."
    parts: list[str] = []
    for index, line in enumerate(lines):
        if line.endswith("\\"):
            parts.append(line[:-1])
            continue
        parts.append(line)
        if index != len(lines) - 1:
            return "", quote_rejection("newline")
    command = " ".join(part.strip() for part in parts).strip()
    if not command:
        return "", "Command is empty."
    bad = unquoted_metachar(command, "".join(sorted(_FORBIDDEN)))
    if bad:
        return "", quote_rejection(bad)
    return command, ""


def parse_local_body(body: str) -> dict:
    """Line format. Returns an error string the model can correct."""
    text = (body or "").replace("\r\n", "\n").strip()
    if not text:
        return {"error": "Say action: exec, read, write, or list."}
    if text.startswith("---"):
        return {"error": "Start with action: write, then a path, then ---."}
    lines = text.split("\n")
    headers: dict[str, str] = {}
    rest_at = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "---":
            rest_at = index + 1
            break
        if ":" in line and not headers.get("_command"):
            key, _, value = line.partition(":")
            name = key.strip().lower()
            if name in ("action", "cwd", "path", "lines", "expected_sha"):
                headers[name] = value.strip()
                rest_at = index + 1
                continue
        headers["_command"] = "1"
        rest_at = index
        break
    action = (headers.get("action") or "").lower()
    if action not in ("exec", "read", "write", "list"):
        return {"error": "action must be exec, read, write, or list."}
    if action == "write":
        content = "\n".join(lines[rest_at:])
        if "---" not in text:
            return {"error": "A write needs a line that is only --- before the file content."}
        path = headers.get("path") or ""
        if not path:
            return {"error": "A write needs path: the file to write."}
        return {
            "action": "write",
            "path": path,
            "expected_sha": headers.get("expected_sha") or "",
            "content": content,
            "command": path,
            "cwd": headers.get("cwd") or "",
        }
    if action in ("read", "list"):
        path = headers.get("path") or ""
        if not path:
            return {"error": f"A {action} needs path: the file or folder."}
        offset, limit = None, None
        span = headers.get("lines") or ""
        if "-" in span:
            left, _, right = span.partition("-")
            try:
                offset = int(left)
                limit = max(0, int(right) - offset + 1)
            except ValueError:
                return {"error": "lines must look like 1-200."}
        return {
            "action": action,
            "path": path,
            "offset": offset,
            "limit": limit,
            "command": path,
            "cwd": headers.get("cwd") or "",
        }
    command, err = _join_command(lines[rest_at:])
    if err:
        return {"error": err}
    return {
        "action": "exec",
        "command": command,
        "cwd": headers.get("cwd") or "",
        "path": "",
    }


def _basename(token: str) -> str:
    return os.path.basename(token or "")


def _exec_script_basename(argv: list[str]) -> str:
    if not argv:
        return ""
    exe = _basename(argv[0])
    if exe in _SHELLS and len(argv) >= 2:
        return _basename(argv[1])
    return exe


def _shell_form(argv: list[str]) -> bool:
    if not argv:
        return False
    if _basename(argv[0]) not in _SHELLS:
        return False
    return any(flag in argv for flag in ("-lc", "-c"))


def _looks_like_path(token: str) -> bool:
    if token.startswith("-"):
        return False
    if token in (".", "..") or token.startswith("."):
        return True
    return token.startswith(("~", "/", "./", "../")) or "/" in token


def _inside(root: str, requested: str) -> bool:
    if not root:
        return False
    from fastapi import HTTPException
    from services.repositories import resolve_inside
    try:
        resolve_inside(root, requested)
    except HTTPException as exc:
        if exc.status_code == 403:
            return False
        raise
    return True


def _is_protected_path(path: str) -> bool:
    raw = (path or "").replace("\\", "/")
    if "/.git/config" in raw or raw.endswith("/.git/config") or raw == ".git/config":
        return True
    if "/.git/hooks" in raw or raw.startswith(".git/hooks"):
        return True
    if "/Library/" in raw or raw.startswith("~/Library") or raw.startswith("/Library/"):
        return True
    parts = [part for part in raw.split("/") if part not in ("", ".", "..")]
    for part in parts:
        if part.startswith("."):
            return True
    return False


def _argv_paths(argv: list[str]) -> list[str]:
    found = []
    for token in argv[1:]:
        if _looks_like_path(token):
            found.append(token)
    return found


def _is_delete(argv: list[str]) -> bool:
    exe = _basename(argv[0]) if argv else ""
    if exe in _DELETE_EXE:
        return True
    if exe == "find" and ("-delete" in argv or "-exec" in argv):
        return "-delete" in argv
    if exe in ("mv", "cp") and len(argv) >= 3:
        dest = argv[-1]
        if not dest.startswith("-") and os.path.exists(os.path.expanduser(dest)):
            return True
    return False


def _is_network(argv: list[str]) -> bool:
    exe = _basename(argv[0]) if argv else ""
    if exe in _NETWORK_EXE:
        return True
    if exe in _INSTALL_EXE and "install" in argv:
        return True
    return False


def _is_read_exe(argv: list[str]) -> bool:
    exe = _basename(argv[0]) if argv else ""
    if exe not in _READ_EXE:
        return False
    if exe in ("find", "lsof", "ps") and any(
        flag in argv for flag in ("-exec", "-delete", "-ok")
    ):
        return False
    if exe in ("env", "printenv"):
        return False
    return True


def _full_access(force: bool = False) -> bool:
    """This Mac app can administer the Mac: outside files, sudo, no folder needed."""
    from services.outside_access import enabled
    return enabled(force=force)


def _expand(token: str) -> str:
    """The helper runs without a shell, so a literal ``~`` would not resolve."""
    if token == "~" or token.startswith("~/"):
        return os.path.expanduser(token)
    return token


def classify(action: str, args: dict, root: str = "", full: bool | None = None) -> dict:
    """No approval decision. Levels: read, change, network, delete, protected, admin."""
    if full is None:
        full = _full_access()
    action = action or ""
    command = args.get("command") or ""
    path = args.get("path") or ""
    cwd = args.get("cwd") or root or ""
    shell = False
    admin = False
    argv: list[str] = []
    if full:
        path, cwd = _expand(path), _expand(cwd)
    if action == "exec":
        try:
            argv = shlex.split(command)
        except ValueError:
            return {"error": "Command could not be parsed."}
        if not argv:
            return {"error": "Command is empty."}
        if full:
            argv = [_expand(token) for token in argv]
        if full and argv[0] in ("sudo", "/usr/bin/sudo"):
            argv = argv[1:]
            if not argv or argv[0].startswith("-") or "=" in argv[0]:
                return {"error": SUDO_FORM_NOTE}
            admin = True
        exe = _basename(argv[0])
        if exe in ("sudo", "su", "doas"):
            return {"error": "sudo is not allowed."}
        # With no folder open there is no git tool, so run_local carries git and gh.
        if exe in _REDIRECT and not (full and not root and exe in ("git", "gh")):
            return {"error": REDIRECT_NOTE}
        shell = _shell_form(argv)
    paths = []
    if path:
        paths.append(path)
    if action == "exec":
        paths.extend(_argv_paths(argv))
        if args.get("cwd"):
            paths.append(cwd)
    protected = False
    outside = False
    for item in paths:
        if _is_protected_path(item):
            protected = True
        if root and not _inside(root, item):
            outside = True
        if not root and os.path.isabs(os.path.expanduser(item)):
            outside = True
    # With no folder open a command starts in home, so a relative name reads
    # personal files. Every command asks first.
    if not root and action == "exec" and (full or not paths):
        outside = True
    if full:
        from services.outside_access import is_own_data, is_secret
        if is_secret(*paths):
            protected = True
        if action in ("read", "list", "write") and is_own_data(_full_path(path, root)):
            return {"error": OWN_DATA_NOTE}
    level = "change"
    if action in ("read", "list"):
        level = "read"
    elif action == "exec" and _is_read_exe(argv) and not shell:
        level = "read"
    if action == "exec" and _is_network(argv):
        level = "network"
    if action == "exec" and _basename(argv[0]) in ("git", "gh"):
        level = "network" if _basename(argv[0]) == "gh" or _GIT_NETWORK & set(argv[1:]) else "change"
    if action == "exec" and _is_delete(argv):
        level = "delete"
    if shell and _LEVEL_RANK.get(level, 0) < _LEVEL_RANK["change"]:
        level = "change"
    if protected or outside:
        level = "protected"
    if admin:
        level = "admin"
    title = {
        "read": "Read",
        "change": "Change on this Mac",
        "network": "Network",
        "delete": "Delete",
        "protected": "Protected path",
        "admin": "Administrator (macOS asks for your password)",
    }[level]
    target = path or command or cwd
    if len(target) > 180:
        target = target[:177] + "..."
    return {
        "level": level,
        "title": title,
        "target": target,
        "argv": argv,
        "shell": shell,
        "outside": outside or not bool(root),
        "summary": "",
    }


def _full_path(path: str, root: str) -> str:
    """The real path a run_local file action means. Relative is the folder, else home."""
    text = os.path.expanduser(path or "")
    if not os.path.isabs(text):
        text = os.path.join(root or os.path.expanduser("~"), text)
    return os.path.realpath(text)


def _outside_folder(real: str, root: str) -> bool:
    if not root:
        return True
    base = os.path.realpath(root)
    return real != base and not real.startswith(base.rstrip("/") + os.sep)


def _allow_key(user_id: str) -> str:
    return f"local_allowlist:{(user_id or '').strip()}"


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


def _rule_matches(argv: list[str], rules: list) -> bool:
    for rule in rules:
        if argv[: len(rule)] == rule:
            return True
    return False


def _prefix_for(argv: list[str]) -> list[str]:
    if len(argv) >= 2 and not argv[1].startswith("-"):
        return argv[:2]
    return argv[:1]


def allowlist_can_skip(state: dict, rules: list) -> bool:
    if state.get("shell") or state.get("level") in ("delete", "protected", "read"):
        return False
    if state.get("outside"):
        return False
    if state.get("level") not in ("change", "network"):
        return False
    return _rule_matches(state.get("argv") or [], rules)


def begin_local_call(body: str, mode: str, calls_so_far: int, root: str = "", allow_rules=None,
                     full: bool | None = None) -> dict:
    """Decide run, refuse, or card. Does not call the helper."""
    if full is None:
        full = _full_access()
    parsed = parse_local_body(body)
    state = {
        "body": body or "",
        "action": parsed.get("action") or "",
        "command": parsed.get("command") or "",
        "path": parsed.get("path") or "",
        "cwd": parsed.get("cwd") or root or "",
        "content": parsed.get("content"),
        "expected_sha": parsed.get("expected_sha") or "",
        "offset": parsed.get("offset"),
        "limit": parsed.get("limit"),
        "mode": (mode or "").strip().lower(),
        "level": "",
        "title": "",
        "target": "",
        "summary": "",
        "argv": [],
        "shell": False,
        "outside": False,
        "needs_approval": False,
        "needs_access": False,
        "approved": False,
        "root": root or "",
        "full": full,
        "run": False,
        "note": "",
    }
    if full:
        state["cwd"] = _expand(state["cwd"])
        if parsed.get("action") in ("read", "write", "list"):
            state["path"] = _expand(state["path"])
    if parsed.get("error"):
        state["note"] = parsed["error"]
        return state
    try:
        classified = classify(parsed["action"], parsed, root, full)
    except Exception as exc:
        state["note"] = str(exc) or "Could not classify that action."
        return state
    if classified.get("error"):
        state["note"] = classified["error"]
        return state
    state.update({
        "level": classified["level"],
        "title": classified["title"],
        "target": classified["target"],
        "argv": classified["argv"],
        "shell": classified["shell"],
        "outside": classified["outside"],
        "summary": classified.get("summary") or "",
    })
    if state["action"] == "exec":
        script = _exec_script_basename(state["argv"])
        if script in _HELPER_RESTART_SCRIPTS:
            state["note"] = HELPER_RESTART_SCRIPT_NOTE
            return state
    if _ask_plan(state["mode"]) and calls_so_far >= ASK_PLAN_MAX_CALLS:
        state["note"] = ASK_PLAN_STOP_NOTE
        return state
    # Reading outside the folder asks once per chat, in every mode.
    if full and state["action"] in ("read", "list"):
        real = _full_path(state["path"], root)
        if _outside_folder(real, root):
            state.update(level="access", title="Access outside the open folder",
                         real_path=real, needs_access=True)
            return state
    if _ask_plan(state["mode"]):
        if state["level"] != "read":
            state["note"] = ASK_PLAN_MUTATION_NOTE
            return state
        state["run"] = True
        return state
    if state["level"] == "read":
        state["run"] = True
        return state
    if allowlist_can_skip(state, allow_rules or []):
        state["run"] = True
        return state
    state["needs_approval"] = True
    return state


def _diff_summary(path: str, old: str, new: str) -> str:
    lines = list(difflib.unified_diff(
        (old or "").splitlines(),
        (new or "").splitlines(),
        fromfile=path or "before",
        tofile=path or "after",
        lineterm="",
    ))
    if len(lines) > 80:
        lines = lines[:80] + ["... diff truncated"]
    return "\n".join(lines)


def _local_token() -> str:
    env = (os.environ.get("SURGICALAI_LOCAL_AGENT_TOKEN") or "").strip()
    if env:
        return env
    try:
        return _token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _call_helper(endpoint: str, payload: dict, timeout: float = 120) -> dict:
    token = _local_token()
    if not token:
        return {"error": HELPER_DOWN_NOTE, "status": 503}
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _helper_base() + endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-SurgicalAI-Local-Token": token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict):
                data.setdefault("status", resp.status)
                return data
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"error": "The local helper rejected that action."}
        if isinstance(data, dict):
            data["status"] = exc.code
            return data
    except Exception:
        return {"error": HELPER_DOWN_NOTE, "status": 503}
    return {"error": HELPER_DOWN_NOTE, "status": 503}


def local_result_status(done: dict) -> str:
    """Retain only a status, never the command, paths, or untrusted output."""
    if done.get("run") is False:
        return "not_run"
    out = done.get("out")
    if done.get("run") is not True or not isinstance(out, dict):
        return "unknown"
    if out.get("timed_out"):
        return "timeout"
    if out.get("conflict"):
        return "conflict"
    if out.get("error") or out.get("ok") is False or out.get("binary"):
        return "unknown"
    code = out.get("exit_code")
    if type(code) is int and code != 0:
        return "nonzero"
    if (out.get("incomplete") or out.get("incomplete_reason") or out.get("truncated")
            or out.get("complete") is False):
        return "incomplete"
    if "exit_code" in out:
        # format_local_result sets complete after enforcing the output limit.
        return "zero" if type(code) is int and code == 0 and out.get("complete") is True else "unknown"
    if out.get("ok") is True and out.get("sha"):
        return "write"
    if isinstance(out.get("content"), str) or isinstance(out.get("entries"), list):
        return "read"
    return "unknown"


def render_local_timeout(statuses: list[str]) -> str:
    """A process exit is evidence about that command, not the user's whole task."""
    if all(s == "not_run" for s in statuses):
        return "My final reply timed out. No requested local actions ran."
    last = statuses[-1]
    if last == "zero":
        streak = 0
        for status in reversed(statuses):
            if status != "zero":
                break
            streak += 1
        subject = "The last local command" if streak == 1 else f"The last {streak} local commands"
        result = f"{subject} reported success (exit code 0)."
    else:
        result = {
            "nonzero": "The last local command returned a nonzero exit code.",
            "timeout": "The last local command also timed out.",
            "not_run": "The last local action did not run.",
            "conflict": "The last write was blocked because the file changed.",
            "incomplete": "The last local result was incomplete.",
            "write": "The last local file write was confirmed.",
            "read": "The last local read returned data.",
        }.get(last, "I couldn't verify the last local action.")
    earlier = statuses[:-1]
    issues = [f"{earlier.count(key)} {label}" for key, label in (
        ("nonzero", "returned a nonzero code"), ("not_run", "did not run"), ("timeout", "timed out"),
        ("incomplete", "incomplete"), ("conflict", "blocked by a conflict"), ("unknown", "unverified"),
    ) if key in earlier]
    if issues:
        result += " Earlier local actions: " + ", ".join(issues) + "."
    return (
        f"My final reply timed out. {result}\n\n"
        "I can't confirm the whole task finished. Check **This Mac** and your files before retrying."
    )


def format_local_result(out: dict, cap: int = _OUTPUT_CAP) -> str:
    if out.get("error") and "exit_code" not in out and "content" not in out and "entries" not in out and not out.get("ok"):
        return str(out.get("error"))
    if out.get("conflict"):
        return "The file changed since it was read. Read it again and retry the write."
    if "entries" in out:
        total = out.get("total") or len(out.get("entries") or [])
        if out.get("truncated"):
            return (
                f"exit 0\n{total} entries. Too many to list, so none are shown. "
                "Narrow with a deeper path."
            )
        names = ", ".join(item.get("name", "") for item in out.get("entries") or [])
        return f"exit 0, {total} entries, complete\n{names}".strip()
    if "content" in out and "exit_code" not in out:
        if out.get("binary"):
            return "That file is binary. It was not read."
        text = out.get("content") or ""
        if len(text) > cap or "[output truncated" in text:
            return "exit 0\n" + refusal(len(text), cap, LOCAL_HINTS)
        start = out.get("lines_from")
        end = out.get("lines_to")
        total = out.get("lines_total")
        window = ""
        if start and end is not None and total:
            window = f"\nLines {start}-{end} of {total}."
            if out.get("truncated") and end < total:
                window += f" Continue with lines: {end + 1}-{min(total, end + (end - start + 1))}."
        return f"exit 0, {len(text)} chars, complete\n{text}{window}"
    if out.get("ok") and "sha" in out:
        verb = "Created" if out.get("created") else "Wrote"
        return f"exit 0\n{verb} the file."
    code = out.get("exit_code")
    stdout = out.get("stdout") or ""
    stderr = out.get("stderr") or ""
    if out.get("timed_out") and len(stdout) + len(stderr) <= cap and not out.get("truncated"):
        head = (
            "exit timeout, INCOMPLETE: the command was stopped; the output below stops where it was cut. "
            "Do not conclude anything is absent from it."
        )
        return "\n".join([head, "stdout:", stdout, "stderr:", stderr]).strip()
    bound_streams(out, cap, LOCAL_HINTS)
    if not out.get("complete", True):
        return f"exit {code if code is not None else 1}\n{out.get('stderr') or ''}".strip()
    stdout = out.get("stdout") or ""
    stderr = out.get("stderr") or ""
    head = f"exit {code if code is not None else 0}, stdout {len(stdout)} chars, complete"
    return "\n".join([head, "stdout:", stdout, "stderr:", stderr]).strip()


OFFLINE_NO_WRITE = "run_local cannot write files offline. Use write_file or edit_file."
NO_SANDBOX_NOTE = (
    "Nothing ran: offline commands need the current Mac helper, and the one running is older "
    "or failed its sandbox test. Tell the user to restart the Mac, or in a source checkout "
    "to run scripts/install-folder-helper.sh."
)


def _helper_path(state: dict, path: str) -> str:
    """Join a relative path to the folder, or to home, so it never resolves from the helper."""
    base = state.get("root") or (os.path.expanduser("~") if state.get("full") else "")
    if not path or not base or path.startswith("~") or os.path.isabs(path):
        return path
    return os.path.join(base, path)


def _perform(state: dict) -> dict:
    action = state.get("action")
    long_run = bool(state.get("full") and state.get("approved"))
    seconds = _APPROVED_TIMEOUT_S if long_run else 120
    cwd = _helper_path(state, state.get("cwd") or "")
    if not cwd and state.get("full"):
        cwd = os.path.expanduser("~")
    if action == "exec" and state.get("level") == "admin":
        if not state.get("approved"):
            return {"error": "Nothing ran. An administrator command needs your approval.", "status": 403}
        return _call_helper("/admin-exec", {
            "argv": state.get("argv") or [],
            "cwd": cwd,
            "timeout_s": seconds,
        }, timeout=seconds + 10)
    if action == "exec" and state.get("sandbox_root") is not None:
        from services.offline.offline_sandbox import blocked_ports, protected_dirs
        root = state["sandbox_root"]
        return _call_helper("/exec-sandboxed", {
            "argv": state.get("argv") or [],
            "root": root,
            "cwd": cwd or root,
            # A command that ran without a card is a read and cannot write.
            "writable": state.get("level") != "read",
            "ports": blocked_ports(),
            "protect": protected_dirs(),
            "timeout_s": 120,
        }, timeout=130)
    if action == "exec":
        return _call_helper("/exec", {
            "argv": state.get("argv") or [],
            "cwd": cwd,
            "timeout_s": seconds,
            **({"allow_protected": True} if state.get("approved") else {}),
        }, timeout=seconds + 10)
    if action == "read":
        return _call_helper("/read", {
            "path": _helper_path(state, state.get("path") or state.get("command") or ""),
            "offset": state.get("offset"),
            "limit": state.get("limit"),
        })
    if action == "write":
        return _call_helper("/write", {
            "path": _helper_path(state, state.get("path") or state.get("command") or ""),
            "content": state.get("content") if state.get("content") is not None else "",
            "expected_sha": state.get("expected_sha") or "",
            **({"allow_protected": True} if state.get("approved") else {}),
        })
    if action == "list":
        return _call_helper("/list", {"path": _helper_path(state, state.get("path") or state.get("command") or "")})
    return {"error": "Unknown action.", "status": 400}


def _audit(dlog, **kwargs) -> None:
    if dlog is None:
        return
    try:
        dlog("local_cli_run", **kwargs)
    except Exception:
        return


def _running_label(state: dict) -> str:
    shown = state.get("command") or state.get("path") or state.get("action") or "local"
    shown = " ".join(str(shown).split())
    if len(shown) > 120:
        shown = shown[:117] + "..."
    return shown


async def wait_local_decision(command: str, client_inbox, timeout: float | None = None) -> dict:
    """Approve returns the server command. The client string is ignored."""
    if client_inbox is None:
        return {"action": "no_inbox", "command": "", "always": False}
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass
    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return {"action": "no_inbox", "command": "", "always": False}
        msg = await poll_client_message(client_inbox, deadline)
        if not isinstance(msg, dict) or msg.get("type") != "local_cli_response":
            continue
        action = str(msg.get("action") or "").lower()
        always = bool(msg.get("always"))
        if action in ("reject", "skip"):
            return {"action": action, "command": "", "always": False}
        if action == "approve":
            return {"action": "approve", "command": command, "always": always}
        if action == "edit":
            edited = str(msg.get("command") or "").strip()
            return {"action": "edit", "command": edited or command, "always": False}
    return {"action": "timeout", "command": "", "always": False}


def _rebuild_body(state: dict, edited: str) -> str:
    action = state.get("action") or "exec"
    if action == "exec":
        cwd = state.get("cwd") or ""
        cwd_line = f"cwd: {cwd}\n" if cwd else ""
        return f"action: exec\n{cwd_line}{edited}"
    if action == "write":
        content = state.get("content") if state.get("content") is not None else ""
        sha = state.get("expected_sha") or ""
        sha_line = f"expected_sha: {sha}\n" if sha else ""
        return f"action: write\npath: {edited}\n{sha_line}---\n{content}"
    return f"action: {action}\npath: {edited}"


async def _after_decision(state: dict, client_inbox, timeout: float | None, root: str, allow_rules,
                          full: bool) -> dict:
    decision = await wait_local_decision(state["command"], client_inbox, timeout=timeout)
    action = decision["action"]
    if action == "no_inbox":
        return {**state, "needs_approval": False, "run": False, "note": NO_INBOX_NOTE, "always": False}
    if action == "reject":
        return {**state, "needs_approval": False, "run": False, "note": REJECT_NOTE, "always": False}
    if action == "skip":
        return {**state, "needs_approval": False, "run": False, "note": SKIP_NOTE, "always": False}
    if action == "timeout":
        return {**state, "needs_approval": False, "run": False, "note": TIMEOUT_NOTE, "always": False}
    if action == "approve":
        return {**state, "needs_approval": False, "run": True, "note": "", "approved": True,
                "always": decision.get("always")}
    edited = begin_local_call(
        _rebuild_body(state, decision["command"]),
        state.get("mode") or "edit",
        0,
        root,
        allow_rules,
        full,
    )
    if edited["needs_access"] or (edited["note"] and not edited["run"] and not edited["needs_approval"]):
        return edited
    if level_is_worse(state.get("level") or "", edited.get("level") or ""):
        edited["needs_approval"] = True
        edited["run"] = False
        edited["note"] = ""
        return edited
    edited["needs_approval"] = False
    edited["approved"] = True
    edited["run"] = True
    edited["note"] = ""
    return edited


def _attach_write_summary(state: dict) -> dict:
    if state.get("action") != "write" or not state.get("needs_approval"):
        return state
    path = state.get("path") or state.get("command") or ""
    current = _call_helper("/read", {"path": _helper_path(state, path)})
    old = "" if current.get("error") or current.get("binary") else (current.get("content") or "")
    state["summary"] = _diff_summary(path, old, state.get("content") or "")
    if current.get("sha"):
        state["expected_sha"] = current["sha"]
    return state


def _remember_always(state: dict, user_id: str, rules: list) -> None:
    if not state.get("always"):
        return
    if state.get("shell") or state.get("outside"):
        return
    if state.get("level") not in ("change", "network"):
        return
    prefix = _prefix_for(state.get("argv") or [])
    if not prefix or prefix in rules:
        return
    save_allowlist(user_id, rules + [prefix])


async def resolve_local_call(
    body: str,
    mode: str,
    calls_so_far: int,
    client_inbox,
    user_id: str = "",
    dlog=None,
    session_id: str = "",
    root: str = "",
    timeout: float | None = None,
    force_enabled: bool = False,
    offline: bool = False,
    session_files: list | None = None,
    content_lookup: dict | None = None,
):
    """Yield SSE payloads, then one local_done dict.

    ``offline`` ignores saved "always allow" rules and sandboxes every command
    that runs without a card. A file read from outside the folder is added to
    ``session_files`` and ``content_lookup`` so it can be edited.
    """
    try:
        from database import USE_POSTGRES
        hosted = bool(USE_POSTGRES)
    except Exception:
        hosted = False
    if hosted or not (force_enabled or local_agent_enabled()):
        yield {
            "type": "local_done",
            "run": False,
            "counted": False,
            "note": "The local tool is off.",
            "command": "",
            "level": "",
            "title": "",
            "target": "",
        }
        return
    rules = [] if offline else load_allowlist(user_id)
    full = _full_access(force_enabled)
    state = begin_local_call(body, mode, calls_so_far, root, rules, full)
    if full and session_id and state["action"]:
        from services.outside_access import mark_if_secret
        mark_if_secret(session_id, state.get("path") or "", *(state.get("argv") or []))
    # With full access an approved action runs like cloud; only card-free
    # commands stay sandboxed.
    sandboxed = offline and (state["run"] if full else (state["run"] or state["needs_approval"]))
    if sandboxed:
        refused = ""
        if state["action"] == "write" and not full:
            refused = OFFLINE_NO_WRITE
        elif state["action"] == "exec":
            from services.offline.offline_sandbox import helper_ready
            if not await asyncio.to_thread(helper_ready):
                refused = NO_SANDBOX_NOTE
        if refused:
            state.update(run=False, needs_approval=False, note=refused)
    if (state["needs_approval"] or state["needs_access"]) and client_inbox is None:
        yield {
            "type": "local_done",
            "run": False,
            "counted": False,
            "note": NO_INBOX_NOTE,
            "command": state["command"],
            "level": state["level"],
            "title": state["title"],
            "target": state["target"],
        }
        return
    cards = 0
    waited = 0.0
    while state.get("needs_approval"):
        cards += 1
        if cards > _MAX_APPROVAL_CARDS:
            yield {
                "type": "local_done",
                "run": False,
                "counted": False,
                "note": REJECT_NOTE,
                "command": state["command"],
                "level": state["level"],
                "title": state["title"],
                "target": state["target"],
            }
            return
        state = _attach_write_summary(state)
        yield {
            "type": "local_approval_needed",
            "action": state.get("action") or "",
            "command": state.get("command") or "",
            "path": state.get("path") or "",
            "level": state.get("level") or "",
            "title": state.get("title") or "",
            "target": state.get("target") or "",
            "summary": state.get("summary") or "",
            "cwd": state.get("cwd") or "",
            **({"allow_always": False} if offline else {}),
        }
        started_wait = time.perf_counter()
        state = await _after_decision(state, client_inbox, timeout, root, rules, full)
        waited += time.perf_counter() - started_wait
    if state.get("needs_access"):
        from services.outside_access import request_access
        started_wait = time.perf_counter()
        async for event in request_access(
            session_id, user_id, state["real_path"], client_inbox, timeout,
            requested=state.get("path") or "",
        ):
            if event["type"] != "access_done":
                yield event
                continue
            state.update(needs_access=False, run=event["granted"], note=event["note"])
        waited += time.perf_counter() - started_wait
        state["path"] = state["real_path"]
    if not state["run"]:
        if dlog is not None:
            try:
                dlog("local_cli_rejected", session_id=session_id,
                     command=(state.get("command") or "")[:180],
                     reason=(state.get("note") or "")[:300])
            except Exception:
                pass
        yield {
            "type": "local_done",
            "run": False,
            "counted": False,
            "note": state["note"],
            "command": state.get("command") or "",
            "level": state.get("level") or "",
            "title": state.get("title") or "",
            "target": state.get("target") or "",
            "waited_s": round(waited, 3),
        }
        return
    if not (local_helper_ready() if force_enabled else local_available(user_id)):
        yield {
            "type": "local_done",
            "run": False,
            "counted": False,
            "note": HELPER_DOWN_NOTE,
            "command": state.get("command") or "",
            "level": state.get("level") or "",
            "title": state.get("title") or "",
            "target": state.get("target") or "",
            "waited_s": round(waited, 3),
        }
        return
    yield {"type": "progress", "content": f"Running {_running_label(state)}..."}
    started = time.perf_counter()
    if offline and not (full and state.get("approved")):
        state["sandbox_root"] = root
    out = await asyncio.to_thread(_perform, state)
    if full and state.get("approved"):
        # A long approved command does not use up the turn's time budget.
        waited += time.perf_counter() - started
    if (
        state.get("action") == "write"
        and out.get("ok")
        and "sha" in out
        and session_id
    ):
        try:
            from services.semantic_index import notify_repo_files_changed
            await asyncio.to_thread(
                notify_repo_files_changed, session_id=session_id, user_id=user_id or "",
            )
        except Exception:
            pass
    if state.get("always") and not offline:
        _remember_always(state, user_id, rules)
    cap = OFFLINE_OUTPUT_MAX_CHARS if force_enabled else _OUTPUT_CAP
    text = format_local_result(out, cap=cap)
    staged = None
    if state.get("real_path") and state.get("action") == "read" and not out.get("error"):
        staged, note = await asyncio.to_thread(
            _stage_read, session_id, user_id, state["real_path"], session_files, content_lookup)
        text = f"{text}\n{note}"
    _audit(
        dlog,
        session_id=session_id,
        command=(state.get("command") or state.get("path") or "")[:180],
        level=state.get("level") or "",
        mode=(mode or ""),
        exit=out.get("exit_code"),
        stdout_len=len(out.get("stdout") or out.get("content") or ""),
        stdout_chars=out.get("stdout_chars", len(out.get("stdout") or out.get("content") or "")),
        stderr_chars=out.get("stderr_chars", len(out.get("stderr") or "")),
        complete=bool(out.get("complete", not out.get("timed_out"))),
        incomplete_reason=out.get("incomplete_reason") or ("timeout" if out.get("timed_out") else ""),
        cap=cap,
        result_chars=len(text),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    if _ask_plan(mode) and calls_so_far + 1 >= ASK_PLAN_MAX_CALLS:
        text = text + "\n" + ASK_PLAN_STOP_NOTE
    shown = out.get("stdout") or out.get("content") or ""
    display_cut = len(shown) > 1_000_000
    yield {
        "type": "local_cli",
        "command": state.get("command") or "",
        "stdout": shown[:1_000_000],
        "display_truncated": display_cut,
        "stdout_chars": len(shown),
        "stderr": out.get("stderr") or "",
        "exit_code": out.get("exit_code", 0 if not out.get("error") else 1),
        "level": state.get("level") or "",
        "title": state.get("title") or "",
        "target": state.get("target") or "",
    }
    yield {
        "type": "local_done",
        "run": True,
        "counted": True,
        "note": text,
        "command": state.get("command") or "",
        "level": state.get("level") or "",
        "title": state.get("title") or "",
        "target": state.get("target") or "",
        "out": out,
        "staged": staged,
        "waited_s": round(waited, 3),
    }


def index_staged(done: dict, symbol_maps: dict) -> None:
    """Give a file read into the chat a symbol map, so tools can search and edit it."""
    entry = done.get("staged")
    if not entry:
        return
    try:
        from services.ast_parser import ASTParser
        symbol_maps[entry["filename"]] = (ASTParser().parse(entry["content"], entry["filename"]), entry)
    except Exception:
        symbol_maps[entry["filename"]] = (None, entry)


def _stage_read(session_id: str, user_id: str, path: str, session_files, content_lookup) -> tuple:
    """Put a file just read from outside the folder into the chat, ready to edit."""
    from services.outside_access import Refused, stage_outside_file
    try:
        row = stage_outside_file(session_id, user_id, path)
    except Refused as exc:
        return None, f"It cannot be edited here: {exc}"
    except Exception as exc:
        from database import _dlog
        _dlog("outside_stage_failed", session_id=session_id, error=str(exc)[:200])
        return None, "It could not be added to the chat, so it cannot be edited here."
    entry = {"id": row["id"], "filename": row["filename"], "content": row["content"],
             "file_type": "code", "outside_path": path}
    if session_files is not None and not any(
            item.get("filename") == row["filename"] for item in session_files):
        session_files.append(entry)
    if content_lookup is not None:
        content_lookup[row["filename"]] = row["content"]
    return entry, (f"The file is now in this chat as `{row['filename']}`. To change it, use the edit "
                   "tool with that exact name; the user reviews and saves the change.")


def local_agent_guidance() -> str:
    """Prompt text for tag models. Callers must not paraphrase a shorter version."""
    from services.agent_tool_spec import local_text
    return local_text("tag")
