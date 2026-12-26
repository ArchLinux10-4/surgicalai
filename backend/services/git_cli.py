"""Git and pull-request commands for the folder open in this chat.

The model sends one command inside <git_cli>, or the git_cli function.
The server classifies it. Reads, and local edits on a branch that is not
the default, run immediately. Push, pull requests, and a commit on the
default branch wait for an approval card. Commands that delete work or
rewrite history are refused.

Nothing here opens a shell. The GitHub token is placed only in the
environment of the git child, and the result text is scrubbed of it.
Hooks are left enabled. On a Linux Docker host, files git creates in a
bind mount are owned by the container user. Docker Desktop on macOS maps
that back to the host user. A hook that needs a tool the image does not
have fails in the tool result. There is no bypass.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time

from services.release_candidate import CandidateError, ReleaseCandidate
from services import release_recovery as recovery
from services.cli_approval import inbox_closed, poll_client_message

_FORBIDDEN = set(";|&`$<>")
_OUTPUT_CAP = 32_000
_TRUNC_NOTE = "[output truncated at 32000 characters]"
_MAX_FILE_BYTES = 5 * 1024 * 1024
_MAX_APPROVAL_CARDS = 4
_NETWORK_TIMEOUT = 90
_LOCAL_TIMEOUT = 30

from services.limits import ASK_PLAN_MAX_CALLS as _ASK_PLAN_MAX
ASK_PLAN_STOP_NOTE = (
    f"You have used {_ASK_PLAN_MAX} of {_ASK_PLAN_MAX} commands allowed in this mode. "
    "Answer from what you have, say what you could not check, and suggest Agent mode for more."
)
ASK_PLAN_MUTATION_NOTE = (
    "Git commands that change the repository are not available in Ask or Plan mode. "
    "Describe the command, or tell them to switch to Edit or Agent mode."
)
REJECT_NOTE = "The user rejected this command."
TIMEOUT_NOTE = "The approval request timed out. Ask the user what to do."
NO_INBOX_NOTE = (
    "Git command was not run because this connection cannot ask the user to approve it."
)
DESTRUCTIVE_NOTE = (
    "This git command can delete work or rewrite history, so it was not run. "
    "Run it yourself in a terminal if you still want it."
)
RESTORE_HINT = (
    " To put this whole folder back in line with GitHub, call git sync. "
    "To drop edits to some files, call git discard -- PATH. "
    "To bring a file back from another commit or branch, call git restore --source=REF -- PATH. "
    "All three save your edits to a stash first, so nothing is lost."
)
UNKNOWN_NOTE = (
    "That git command is not available. "
    "Use status, diff, log, branch, switch, add, commit, push, pull, fetch, sync, discard, gh pr, or gh release view and list."
)
MERGE_EDIT_NOTE = "Merge commands cannot be edited. Reject this and send a new command."
REPEAT_STOP_NOTE = (
    "This command failed the same way twice. Stop. Tell the user the error. Do not run it again."
)
MODEL_STOP_NOTE = "Stop. Report this to the user. Do not read or search this app's source code."

_last_fail: dict[str, str] = {}

_LEVEL_RANK = {"read": 0, "local": 1, "files": 2, "remote": 2, "merge": 3}
_READ_CMDS = {"status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "fetch"}
_DESTRUCTIVE_CMDS = {
    "reset", "clean", "rebase", "filter-branch", "filter-repo", "gc", "submodule",
}
_DANGEROUS_FLAGS = {
    "--force", "--force-with-lease", "--force-if-includes",
    "--no-verify", "--no-gpg-sign",
    "--git-dir", "--work-tree", "--exec-path", "--upload-pack", "--receive-pack",
    "--exec", "--output",
}
_SECRET_DIRS = {"node_modules", ".surgicalai"}


def git_agent_tools_enabled() -> bool:
    """True when the git_cli tool should be offered. Env or the settings row."""
    try:
        from database import get_setting
        raw = get_setting("git_agent_tools", "true")
    except Exception:
        raw = os.environ.get("GIT_AGENT_TOOLS", "")
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def allow_default_push() -> bool:
    try:
        from database import get_setting
        raw = get_setting("git_agent_allow_default_push", "false")
    except Exception:
        raw = os.environ.get("GIT_AGENT_ALLOW_DEFAULT_PUSH", "")
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def git_agent_guidance() -> str:
    """Prompt text for Claude, GPT, and Gemini. Grok gets the function form."""
    from services.agent_tool_spec import git_cli_text
    return git_cli_text("tag")


def normalize_git_command(command: str) -> str:
    """Join backslash continuations. A real newline that is not one stays."""
    text = (command or "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    i = 0
    quote = ""
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if nxt == "\n" or nxt == "" or nxt in " \t":
                i += 1
                while i < len(text) and text[i] in " \t\n":
                    i += 1
                out.append(" ")
                continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _argv(command: str) -> list[str]:
    try:
        return shlex.split(command or "")
    except ValueError:
        return []


def _reject_syntax(command: str) -> str | None:
    raw = command or ""
    if not raw.strip():
        return "Command is empty."
    from services.cli_output import quote_rejection, unquoted_metachar
    bad = unquoted_metachar(raw, "".join(sorted(_FORBIDDEN)))
    if "\n" in raw or "\r" in raw or bad:
        return "One command per call. Send them separately. " + quote_rejection(bad or "newline")
    try:
        argv = shlex.split(raw)
    except ValueError:
        return "Command could not be parsed."
    if not argv or argv[0] not in ("git", "gh"):
        return "Command must start with git or gh."
    return None


def _traverses(token: str) -> bool:
    norm = (token or "").replace("\\", "/")
    return ".." in norm.split("/")


def _absolute_outside(token: str, root: str) -> bool:
    if not token or not os.path.isabs(token):
        return False
    if not root:
        return True
    real = os.path.realpath(token)
    base = os.path.realpath(root)
    return real != base and not real.startswith(base + os.sep)


def _bad_path(token: str, root: str) -> bool:
    if not token or token.startswith("-"):
        return False
    if _traverses(token):
        return True
    if _absolute_outside(token, root):
        return True
    return False


def _flag_name(token: str) -> str:
    if "=" in token:
        return token.split("=", 1)[0]
    return token


def _flag_value(argv: list[str], *names: str) -> str:
    """The value of the first matching flag. ``-c name`` and ``-c=name`` both count."""
    wanted = set(names)
    for i, tok in enumerate(argv):
        name = _flag_name(tok)
        if name in wanted and "=" in tok:
            return tok.split("=", 1)[1].strip()
        if tok in wanted and i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            return argv[i + 1]
    return ""


def _dangerous_flag(argv: list[str]) -> str | None:
    for tok in argv[1:]:
        name = _flag_name(tok)
        if name in _DANGEROUS_FLAGS or name.startswith("--force"):
            return name
        if name in ("-c", "-C") and argv[1] == tok:
            return name
    if len(argv) > 1 and argv[1].startswith("-"):
        return argv[1]
    return None


def _has(argv: list[str], *names: str) -> bool:
    wanted = set(names)
    return any(_flag_name(tok) in wanted for tok in argv)


def _positionals(argv: list[str], value_flags: set[str]) -> list[str]:
    """Arguments that are not flags. A value flag consumes the next token."""
    out = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        name = _flag_name(tok)
        if tok == "--":
            out.extend(argv[i + 1:])
            break
        if tok.startswith("-") and "=" not in tok and name in value_flags:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def _refspec_problem(spec: str) -> str | None:
    if not spec or spec == "HEAD":
        return None
    if spec.startswith("+"):
        return "force"
    if spec.startswith(":") or spec.endswith(":") or ":*" in spec:
        return "delete"
    if "*" in spec:
        return "wildcard"
    return None


def _dest_of(spec: str, head: str) -> str:
    if not spec or spec == "HEAD":
        return head or ""
    if ":" in spec:
        return spec.split(":", 1)[1]
    return spec


def _blank(command: str, note: str, argv: list[str] | None = None) -> dict:
    return {
        "command": command,
        "level": "",
        "title": "",
        "target": "",
        "note": note,
        "argv": argv or [],
        "kind": "",
        "action": "",
    }


def _ok(command: str, level: str, title: str, target: str, argv: list[str], kind: str, action: str) -> dict:
    return {
        "command": command,
        "level": level,
        "title": title,
        "target": target,
        "note": "",
        "argv": argv,
        "kind": kind,
        "action": action,
    }


def _classify_gh(command: str, argv: list[str]) -> dict:
    if len(argv) >= 3 and argv[1] == "auth" and argv[2] == "status" and len(argv) == 3:
        return _ok(command, "read", "GitHub access", "", argv, "gh", "auth_status")
    if len(argv) >= 3 and argv[1] == "release":
        return _classify_gh_release(command, argv)
    if len(argv) < 3 or argv[1] != "pr":
        return _blank(command, UNKNOWN_NOTE, argv)
    action = argv[2]
    pos, flags, err = _gh_flags(argv[3:])
    if err:
        return _blank(command, err, argv)
    if flags.get("--watch") and action != "checks":
        return _blank(command, "--watch only works with gh pr checks NUMBER.", argv)
    if action == "create":
        if not (flags.get("--title") or "").strip():
            return _blank(command, "gh pr create needs --title.", argv)
        return _ok(command, "remote", "Open a pull request", flags.get("--base") or "", argv, "gh", "pr_create")
    if action == "view":
        target = pos[0] if pos else ""
        if len(pos) > 1:
            return _blank(command, UNKNOWN_NOTE, argv)
        return _ok(command, "read", "View a pull request", target, argv, "gh", "pr_view")
    if action == "list":
        if set(flags) - {"--head", "--base", "--state", "--limit"}:
            return _blank(command, "Use gh pr list [--head BRANCH] [--base BASE] [--state all] [--limit N].", argv)
        for key in ("--head", "--base"):
            if key in flags and (not flags[key].strip() or ':' in flags[key] or flags[key].startswith('-')):
                return _blank(command, f"{key} requires a branch in this repository.", argv)
        state = flags.get("--state") or "open"
        if state not in ("open", "closed", "all"):
            return _blank(command, "gh pr list --state must be open, closed, or all.", argv)
        limit = str(flags.get("--limit") or "").strip()
        if limit and (not limit.isdigit() or not 1 <= int(limit) <= 50):
            return _blank(command, "gh pr list --limit must be a number from 1 to 50.", argv)
        if pos:
            return _blank(command, UNKNOWN_NOTE, argv)
        return _ok(command, "read", "List pull requests", state, argv, "gh", "pr_list")
    if action == "checks":
        if len(pos) != 1 or not str(pos[0]).isdigit():
            return _blank(command, "gh pr checks needs a pull request number.", argv)
        return _ok(command, "read", "Pull request checks", pos[0], argv, "gh", "pr_checks")
    if action == "ready":
        if len(pos) != 1 or not str(pos[0]).isdigit():
            return _blank(command, "gh pr ready needs a pull request number.", argv)
        return _ok(command, "remote", f"Mark pull request #{pos[0]} ready", pos[0], argv, "gh", "pr_ready")
    if action == "merge":
        if len(pos) != 1 or not str(pos[0]).isdigit():
            return _blank(command, "gh pr merge needs a pull request number.", argv)
        styles = [name for name in ("--merge", "--squash", "--rebase") if flags.get(name)]
        if len(styles) > 1:
            return _blank(command, "Choose one of --merge, --squash, or --rebase.", argv)
        return _ok(command, "merge", f"Merge pull request #{pos[0]}", pos[0], argv, "gh", "pr_merge")
    return _blank(command, UNKNOWN_NOTE, argv)


_RELEASE_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,99}$")
_RELEASE_NOTE = "Only gh release view [TAG] and gh release list [--limit N] are available."


def _classify_gh_release(command: str, argv: list[str]) -> dict:
    """Read-only release lookups. Create, edit, delete, and upload stay unavailable."""
    action = argv[2]
    if action not in ("view", "list"):
        return _blank(command, _RELEASE_NOTE, argv)
    pos, flags, err = _gh_flags(argv[3:])
    if err:
        return _blank(command, err, argv)
    if action == "view":
        if set(flags) or len(pos) > 1:
            return _blank(command, _RELEASE_NOTE, argv)
        tag = pos[0] if pos else ""
        if tag and (not _RELEASE_TAG.match(tag) or ".." in tag):
            return _blank(command, "That release tag is not allowed.", argv)
        return _ok(command, "read", "View a release", tag, argv, "gh", "release_view")
    if set(flags) - {"--limit"} or pos:
        return _blank(command, _RELEASE_NOTE, argv)
    limit = str(flags.get("--limit") or "").strip()
    if limit and (not limit.isdigit() or not 1 <= int(limit) <= 50):
        return _blank(command, "gh release list --limit must be a number from 1 to 50.", argv)
    return _ok(command, "read", "List releases", limit, argv, "gh", "release_list")


def _gh_flags(argv: list[str]) -> tuple[list[str], dict, str]:
    bools = {"--draft", "--merge", "--squash", "--rebase", "--watch"}
    values = {"--title", "--body", "--base", "--head", "--state", "--limit"}
    positionals: list[str] = []
    flags: dict = {}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in bools:
            flags[tok] = True
            i += 1
            continue
        name = _flag_name(tok)
        if name in values and "=" in tok:
            flags[name] = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in values:
            if i + 1 >= len(argv):
                return [], {}, f"{tok} needs a value."
            flags[tok] = argv[i + 1]
            i += 2
            continue
        if tok.startswith("-"):
            return [], {}, f"Unknown flag {tok}."
        positionals.append(tok)
        i += 1
    return positionals, flags, ""


def _publish_flags(argv: list[str]) -> tuple[dict, str]:
    bools = {"--draft"}
    values = {"--branch", "--message", "--title", "--body", "--base"}
    flags: dict = {}
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in bools:
            flags[tok] = True
            i += 1
            continue
        name = _flag_name(tok)
        if name in values and "=" in tok:
            flags[name] = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in values:
            if i + 1 >= len(argv):
                return {}, f"{tok} needs a value."
            flags[tok] = argv[i + 1]
            i += 2
            continue
        return {}, f"Unknown publish flag {tok}."
    return flags, ""


def _classify_publish(command: str, argv: list[str]) -> dict:
    flags, err = _publish_flags(argv[2:])
    if err:
        return _blank(command, err, argv)
    branch = (flags.get("--branch") or "").strip()
    message = (flags.get("--message") or "").strip()
    title = (flags.get("--title") or "").strip()
    if not branch or not message or not title:
        return _blank(command, "git publish needs --branch, --message, and --title.", argv)
    if _bad_path(branch, "") or any(part == ".." for part in branch.split("/")):
        return _blank(command, "That branch name is not allowed.", argv)
    return _ok(command, "remote", f"Publish {branch}", branch, argv, "git", "publish")


def _classify_git(command: str, argv: list[str], root: str, head: str, default_branch: str, allow_default: bool) -> dict:
    if len(argv) < 2:
        return _blank(command, UNKNOWN_NOTE, argv)
    cmd = argv[1]
    rest = argv[2:]
    if cmd == "release-status" and not rest:
        return _ok(command, "read", "Verify current branch on GitHub", head, argv, "git", "release_status")
    if cmd == "publish":
        return _classify_publish(command, argv)
    if any(_bad_path(tok, root) for tok in rest):
        return _blank(command, "That path is outside the open folder.", argv)
    if any("://" in tok or tok.startswith("git@") for tok in rest):
        return _blank(command, "Only the remote name origin is allowed.", argv)

    if cmd == "sync":
        if rest:
            return _blank(command, "git sync takes no arguments.", argv)
        return _ok(command, "files", "Sync with GitHub", "", argv, "git", "sync")
    if cmd == "discard":
        return _classify_restore_files(command, argv, rest)

    if cmd in _DESTRUCTIVE_CMDS or cmd in ("config", "tag", "reflog", "cherry-pick", "revert", "rm", "mv", "am"):
        if cmd in ("reset", "clean"):
            return _blank(command, DESTRUCTIVE_NOTE + RESTORE_HINT, argv)
        if cmd in _DESTRUCTIVE_CMDS or cmd in ("reset", "clean", "rebase"):
            return _blank(command, DESTRUCTIVE_NOTE, argv)
        if cmd == "config":
            return _blank(command, DESTRUCTIVE_NOTE, argv)
        return _blank(command, UNKNOWN_NOTE, argv)

    if cmd in _READ_CMDS:
        if cmd == "fetch" and not _fetch_ok(rest):
            return _blank(command, "git fetch can only fetch origin.", argv)
        return _ok(command, "read", cmd, "", argv, "git", cmd)

    if cmd == "remote":
        return _classify_remote(command, argv, rest)
    if cmd == "branch":
        return _classify_branch(command, argv, rest)
    if cmd == "switch":
        return _classify_switch(command, argv, rest)
    if cmd == "checkout":
        return _classify_checkout(command, argv, rest)
    if cmd == "add":
        if _has(rest, "-p", "--patch", "-i", "--interactive", "--pathspec-from-file"):
            return _blank(command, DESTRUCTIVE_NOTE, argv)
        return _ok(command, "local", "Stage files", "", argv, "git", "add")
    if cmd == "restore":
        staged = _has(rest, "--staged", "-S")
        worktree = _has(rest, "--worktree", "-W") or not staged
        if worktree:
            return _classify_restore_files(command, argv, rest)
        return _ok(command, "local", "Unstage files", "", argv, "git", "restore")
    if cmd == "commit":
        if _has(rest, "--amend", "-C", "-c", "-F", "--file"):
            return _blank(command, DESTRUCTIVE_NOTE, argv)
        if not _commit_message(rest):
            return _blank(command, "git commit needs -m or --message so it does not open an editor.", argv)
        if head and default_branch and head == default_branch:
            return _ok(command, "remote", f"Commit on {head}", head, argv, "git", "commit")
        if not head:
            return _ok(command, "remote", "Commit on a detached HEAD", "", argv, "git", "commit")
        return _ok(command, "local", "Commit", head, argv, "git", "commit")
    if cmd == "stash":
        return _classify_stash(command, argv, rest)
    if cmd == "merge":
        if "--abort" in rest:
            return _ok(command, "local", "Abort the merge", "", argv, "git", "merge_abort")
        if _has(rest, "--continue"):
            return _ok(command, "local", "Continue the merge", "", argv, "git", "merge_continue")
        branch = next((tok for tok in _positionals(rest, set()) if tok != "--abort"), "")
        if not branch:
            return _blank(command, "git merge needs a branch, or --abort.", argv)
        return _ok(command, "merge", f"Merge {branch} into {head or 'HEAD'}", branch, argv, "git", "merge")
    if cmd == "pull":
        if _has(rest, "--rebase"):
            return _blank(command, DESTRUCTIVE_NOTE, argv)
        if not _remote_only_origin(rest):
            return _blank(command, "git pull can only use origin.", argv)
        if _has(rest, "--no-ff"):
            return _ok(command, "merge", "Pull without fast-forward", "", argv, "git", "pull")
        return _ok(command, "local", "Pull (fast-forward only)", "", argv, "git", "pull")
    if cmd == "push":
        return _classify_push(command, argv, rest, head, default_branch, allow_default)
    return _blank(command, UNKNOWN_NOTE, argv)


def _fetch_ok(rest: list[str]) -> bool:
    if _has(rest, "--all", "--prune", "-p", "--tags", "--mirror"):
        return False
    pos = _positionals(rest, set())
    if not pos:
        return True
    return pos[0] == "origin"


def _remote_only_origin(rest: list[str]) -> bool:
    pos = [tok for tok in _positionals(rest, set()) if tok]
    if not pos:
        return True
    return pos[0] == "origin"


def _classify_remote(command: str, argv: list[str], rest: list[str]) -> dict:
    if any(tok in ("add", "set-url", "remove", "rename", "rm") for tok in rest):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    pos = _positionals(rest, set())
    if not pos or pos == ["-v"] or set(rest).issubset({"-v", "--verbose"}):
        return _ok(command, "read", "remote", "", argv, "git", "remote")
    if pos[:1] == ["get-url"] and (len(pos) == 1 or pos[1] == "origin"):
        return _ok(command, "read", "remote", "origin", argv, "git", "remote")
    return _blank(command, UNKNOWN_NOTE, argv)


def _classify_branch(command: str, argv: list[str], rest: list[str]) -> dict:
    if _has(rest, "-d", "-D", "--delete", "-m", "-M", "--move", "--force"):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    pos = _positionals(rest, {"-u", "--set-upstream-to"})
    list_flags = {"-v", "-vv", "-a", "-r", "--list", "--show-current", "--verbose"}
    if not pos and (not rest or set(_flag_name(t) for t in rest).issubset(list_flags)):
        return _ok(command, "read", "branch", "", argv, "git", "branch")
    if len(pos) == 1 and not pos[0].startswith("-"):
        return _ok(command, "local", f"Create branch {pos[0]}", pos[0], argv, "git", "branch")
    return _blank(command, UNKNOWN_NOTE, argv)


def _classify_switch(command: str, argv: list[str], rest: list[str]) -> dict:
    if _has(rest, "--discard-changes", "-f", "--force", "--detach", "--orphan", "-C"):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    if _has(rest, "-c", "--create"):
        name = _flag_value(rest, "-c", "--create")
        if not name:
            return _blank(command, "git switch -c needs a branch name.", argv)
        return _ok(command, "local", f"Create and switch to {name}", name, argv, "git", "switch")
    pos = _positionals(rest, {"-c", "--create"})
    if len(pos) == 1:
        return _ok(command, "local", f"Switch to {pos[0]}", pos[0], argv, "git", "switch")
    return _blank(command, UNKNOWN_NOTE, argv)


def _classify_checkout(command: str, argv: list[str], rest: list[str]) -> dict:
    # Only `checkout -b` is a branch create. Every other form can overwrite files.
    if "--" in rest or _has(rest, "-f", "--force", "-B") or not _has(rest, "-b"):
        return _blank(command, DESTRUCTIVE_NOTE + RESTORE_HINT, argv)
    name = _flag_value(rest, "-b")
    if not name:
        return _blank(command, "git checkout -b needs a branch name.", argv)
    return _ok(command, "local", f"Create and switch to {name}", name, argv, "git", "checkout")


_REF_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@^~{}\-]*$")


def _restore_request(cmd: str, rest: list[str]) -> tuple[bool, list[str], str, str]:
    """(every, paths, source, error) for ``git discard`` and worktree ``git restore``.

    ``discard`` takes --all or paths. ``restore`` takes paths and an optional
    --source/-s revision. Every path is a literal path, never a pattern.
    """
    every = False
    paths: list[str] = []
    source = ""
    after_dashes = False
    i = 0
    while i < len(rest):
        tok = rest[i]
        i += 1
        if after_dashes:
            paths.append(tok)
        elif tok == "--":
            after_dashes = True
        elif cmd == "discard" and tok == "--all":
            every = True
        elif cmd == "restore" and _flag_name(tok) in ("--source", "-s"):
            if "=" in tok:
                source = tok.split("=", 1)[1].strip()
            elif i < len(rest):
                source = rest[i].strip()
                i += 1
            if not source:
                return False, [], "", "--source needs a branch, tag, or commit."
        elif cmd == "restore" and tok in ("-W", "--worktree", "-S", "--staged"):
            continue
        elif tok.startswith("-"):
            if cmd == "restore":
                return False, [], "", (
                    f"git restore {tok} is not supported. "
                    "Use git restore -- PATH, or git restore --source=REF -- PATH."
                )
            return False, [], "", f"Unknown flag {tok}. Use git discard --all, or git discard -- PATH."
        else:
            paths.append(tok)
    if any(not p.strip() or p.startswith(":") for p in paths):
        return False, [], "", "Give plain file or folder paths. Pathspec magic is not allowed."
    if source and (not _REF_OK.match(source) or ".." in source):
        return False, [], "", f"{source} is not a valid branch, tag, or commit name."
    if paths and all(p in (".", "./") for p in paths):
        paths = []
        every = True
    if every and paths:
        return False, [], "", "Use --all or a list of paths, not both."
    if every and source:
        return False, [], "", f"Name the files to restore from {source}. A whole-folder restore is git sync."
    if not every and not paths:
        return False, [], "", (
            "Name the files. Use git discard -- PATH, git discard --all, or git restore --source=REF -- PATH."
        )
    return every, paths, source, ""


def _classify_restore_files(command: str, argv: list[str], rest: list[str]) -> dict:
    cmd = argv[1]
    every, paths, source, err = _restore_request(cmd, rest)
    if err:
        return _blank(command, err, argv)
    target = "all tracked changes" if every else ", ".join(paths)[:120]
    title = f"Restore from {source}" if source else "Discard changes"
    action = "discard" if cmd == "discard" else "restore_files"
    return _ok(command, "files", title, target, argv, "git", action)


def _classify_stash(command: str, argv: list[str], rest: list[str]) -> dict:
    if any(tok in ("drop", "clear") for tok in rest):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    action = next((tok for tok in rest if not tok.startswith("-")), "push")
    if action in ("push", "pop", "apply") or not rest:
        return _ok(command, "local", f"Stash {action if rest else 'push'}", "", argv, "git", "stash")
    return _blank(command, UNKNOWN_NOTE, argv)


def _classify_push(command: str, argv: list[str], rest: list[str], head: str, default_branch: str, allow_default: bool) -> dict:
    if _has(rest, "-f", "--force", "--force-with-lease", "--force-if-includes", "--delete", "--mirror", "--all", "--tags", "--follow-tags"):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    pos = _positionals(rest, {"-o", "--push-option"})
    if any(_refspec_problem(tok) for tok in pos):
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    remote = ""
    specs = list(pos)
    if specs and specs[0] == "origin":
        remote = "origin"
        specs = specs[1:]
    elif specs and ":" not in specs[0] and specs[0] != "HEAD":
        return _blank(command, "Only the remote name origin is allowed.", argv)
    else:
        remote = "origin"
    if len(specs) > 1:
        return _blank(command, 'Review and push one branch at a time.', argv)
    if not specs:
        dests = [head or ""]
    else:
        dests = [_dest_of(spec, head) for spec in specs]
    if any(not d for d in dests):
        return _blank(command, "git push needs a branch name when HEAD is detached.", argv)
    default_hit = any(d == default_branch or d == f"refs/heads/{default_branch}" for d in dests)
    target = "origin/" + dests[0]
    if default_hit and not allow_default:
        return _blank(
            command,
            "Pushing to the default branch is blocked. Create a branch, push that, and open a pull request.",
            argv,
        )
    if default_hit:
        return _ok(command, "merge", f"Push {dests[0]} to the default branch", target, argv, "git", "push")
    return _ok(command, "remote", f"Push {dests[0]}", target, argv, "git", "push")


def _commit_message(rest: list[str]) -> str:
    for i, tok in enumerate(rest):
        if tok in ("-m", "--message") and i + 1 < len(rest):
            return rest[i + 1].strip()
        if tok.startswith("--message="):
            return tok.split("=", 1)[1].strip()
        if tok in ("-am",) and i + 1 < len(rest):
            return rest[i + 1].strip()
    return ""


def classify(command: str, *, root: str = "", head_branch: str = "", default_branch: str = "main", allow_default_push: bool = False) -> dict:
    """Level for one command. No I/O. ``note`` set means do not run it."""
    command = normalize_git_command(command)
    syntax = _reject_syntax(command)
    argv = _argv(command)
    if syntax:
        return _blank(command, syntax, argv)
    danger = _dangerous_flag(argv)
    if danger:
        return _blank(command, DESTRUCTIVE_NOTE, argv)
    if argv[0] == "gh":
        return _classify_gh(command, argv)
    return _classify_git(command, argv, root, head_branch, default_branch or "main", allow_default_push)


def _ask_plan(mode: str) -> bool:
    return (mode or "").strip().lower() in ("ask", "plan")


def level_is_worse(old: str, new: str) -> bool:
    return _LEVEL_RANK.get(new, 1) > _LEVEL_RANK.get(old, 1)


def begin_git_call(
    command: str,
    mode: str,
    calls_so_far: int,
    *,
    root: str = "",
    head_branch: str = "",
    default_branch: str = "main",
    allow_default: bool | None = None,
    summary: str = "",
) -> dict:
    """Decide whether a command runs, is refused, or needs a card. No network."""
    if allow_default is None:
        allow_default = allow_default_push()
    classified = classify(
        command,
        root=root,
        head_branch=head_branch,
        default_branch=default_branch,
        allow_default_push=bool(allow_default),
    )
    state = {
        "command": classified["command"],
        "level": classified["level"] or "",
        "title": classified["title"],
        "target": classified["target"],
        "summary": summary or "",
        "needs_approval": False,
        "run": False,
        "note": classified["note"],
        "mode": (mode or "").strip().lower(),
        "action": classified.get("action") or "",
    }
    if state["note"]:
        return state
    if _ask_plan(mode):
        if calls_so_far >= _ASK_PLAN_MAX:
            state["note"] = ASK_PLAN_STOP_NOTE
            return state
        if state["level"] != "read":
            state["note"] = ASK_PLAN_MUTATION_NOTE
            return state
        state["run"] = True
        return state
    if state["level"] in ("read", "local"):
        state["run"] = True
        return state
    state["needs_approval"] = True
    if not state["summary"] and root and state["level"] in ("remote", "merge"):
        state["summary"] = change_summary(root, default_branch, head_branch)
    return state


def _git(root: str, args: list[str], timeout: int = 20, env: dict | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [_git_bin(), *args],
            cwd=root or None,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            env=env or _plain_env(),
        )
        return proc.returncode, proc.stdout or "", (proc.stderr or "")
    except Exception as exc:
        return 1, "", str(exc)


def _git_bin() -> str:
    return shutil.which("git") or "git"


def _plain_env() -> dict:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "LANG": os.environ.get("LANG") or "C.UTF-8",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return env


def _head_branch(root: str) -> str:
    if not root:
        return ""
    code, out, _err = _git(root, ["branch", "--show-current"])
    return out.strip() if code == 0 else ""


def _default_branch(root: str, repo: dict | None) -> str:
    if root:
        code, out, _err = _git(root, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
        if code == 0 and out.strip():
            name = out.strip().split("/")[-1]
            if name:
                return name
    stored = ((repo or {}).get("default_branch") or "").strip()
    return stored or "main"


def _origin_url(root: str) -> str:
    code, out, _err = _git(root, ["remote", "get-url", "origin"])
    return out.strip() if code == 0 else ""


def _parse_user_config(path: str) -> tuple[str, str]:
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return "", ""
    name = ""
    email = ""
    in_user = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_user = stripped.lower() == "[user]"
            continue
        if not in_user or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip() == "name":
            name = value.strip()
        elif key.strip() == "email":
            email = value.strip()
    return name, email


def _gitconfig_path() -> str:
    explicit = (os.environ.get("SURGICALAI_GITCONFIG") or "").strip()
    if explicit:
        return explicit
    browse = (os.environ.get("SURGICALAI_BROWSE_ROOT") or "").strip()
    if browse:
        return os.path.join(browse, ".gitconfig")
    return os.path.expanduser("~/.gitconfig")


def read_identity(root: str, fallback_login: str = "") -> tuple[str, str]:
    name, email = "", ""
    if root:
        code, out, _err = _git(root, ["config", "--local", "--get", "user.name"])
        if code == 0:
            name = out.strip()
        code, out, _err = _git(root, ["config", "--local", "--get", "user.email"])
        if code == 0:
            email = out.strip()
    if not name or not email:
        file_name, file_email = _parse_user_config(_gitconfig_path())
        name = name or file_name
        email = email or file_email
    login = (fallback_login or "").strip()
    if not name:
        name = login or "SurgicalAI"
    if not email:
        who = login or "surgicalai"
        email = f"{who}@users.noreply.github.com"
    return name, email


def build_child_env(root: str, *, network_token: str = "", login: str = "") -> dict:
    """Environment for the git child. The server process environment is not copied.

    ``network_token`` is sent only as an http extraheader. It is never written
    to a config file.
    """
    tmp = tempfile.mkdtemp(prefix="gitcli-")
    empty = os.path.join(tmp, "gitconfig")
    with open(empty, "w", encoding="utf-8") as fh:
        fh.write("")
    name, email = read_identity(root, login)
    env = _plain_env()
    env["HOME"] = tmp
    env["GIT_CONFIG_GLOBAL"] = empty
    env["GIT_AUTHOR_NAME"] = name
    env["GIT_AUTHOR_EMAIL"] = email
    env["GIT_COMMITTER_NAME"] = name
    env["GIT_COMMITTER_EMAIL"] = email
    if network_token:
        basic = base64.b64encode(f"x-access-token:{network_token}".encode()).decode()
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {basic}"
    env["_surgicalai_tmp"] = tmp
    return env


def _cleanup_env(env: dict | None) -> None:
    if not env:
        return
    tmp = env.pop("_surgicalai_tmp", "")
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def _redact(text: str, secrets: list[str]) -> str:
    out = text or ""
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[redacted]")
    return out


def _repo_label(root: str, repo: dict | None) -> str:
    owner = ((repo or {}).get("github_owner") or "").strip()
    name = ((repo or {}).get("github_repo") or "").strip()
    if owner and name:
        return f"{owner}/{name}"
    url = _origin_url(root) if root else ""
    parsed = _parse_remote(url) if url else None
    if parsed:
        return f"{parsed['owner']}/{parsed['repo']}"
    return "origin"


def _parse_remote(url: str):
    from services.repositories import parse_git_remote
    return parse_git_remote(url or "")


def remote_allowed(url: str, user_id: str, repo: dict | None) -> str | None:
    """None when origin may be used. A message when it must not."""
    raw = (url or "").strip()
    if os.environ.get("GIT_AGENT_ALLOW_FILE_REMOTE") == "1" and (
        raw.startswith("/") or raw.startswith("file://")
    ):
        return None
    parsed = _parse_remote(raw)
    if not parsed or parsed.get("host") not in ("github.com", "www.github.com"):
        return "origin is not a GitHub repository this account can update."
    owner = (parsed.get("owner") or "")
    name = (parsed.get("repo") or "")
    linked_owner = ((repo or {}).get("github_owner") or "").strip()
    linked_repo = ((repo or {}).get("github_repo") or "").strip()
    if linked_owner and linked_repo:
        if owner.lower() == linked_owner.lower() and name.lower() == linked_repo.lower():
            return None
        return "origin does not match the GitHub repo linked to this folder."
    try:
        from database import list_github_app_installations
        installs = list_github_app_installations(user_id) or []
    except Exception:
        installs = []
    if any((i.get("account_login") or "").lower() == owner.lower() for i in installs):
        return None
    if _pat_for_user(user_id):
        return None
    return "No GitHub connection for this origin."


def _token_from_client(client) -> str:
    requester = getattr(client, "_Github__requester", None)
    auth = getattr(requester, "auth", None) if requester is not None else None
    token = getattr(auth, "token", "") if auth is not None else ""
    if callable(token):
        token = token()
    return str(token or "")


def _pat_for_user(user_id: str) -> str:
    try:
        from database import get_user_api_key
        from crypto_utils import decrypt_api_key
        enc = get_user_api_key(user_id, "github")
        return decrypt_api_key(enc) if enc else ""
    except Exception:
        return ""


def _open_with_pat(user_id: str, owner: str, repo_name: str):
    """(repo, installation, token, error) using the stored PAT."""
    pat = _pat_for_user(user_id)
    if not pat:
        return None, None, "", (
            "GitHub is not connected. Add a personal access token in Settings → GitHub."
        )
    try:
        from github import Auth, Github
        client = Github(auth=Auth.Token(pat))
        gh_repo = client.get_repo(f"{owner}/{repo_name}")
        login = client.get_user().login
    except Exception as exc:
        return None, None, "", f"GitHub rejected the token for {owner}/{repo_name}: {exc}"
    perms = getattr(gh_repo, "permissions", None)
    can_push = bool(getattr(perms, "push", False) or getattr(perms, "admin", False))
    inst = {
        "installation_id": "",
        "account_login": login,
        "permission_tier": "read_write" if can_push else "read_only",
        "auth": "pat",
    }
    return gh_repo, inst, pat, ""


def open_github_repo(user_id: str, owner: str, repo_name: str):
    """(repo, installation, token, error). Tests replace this."""
    try:
        from services.github_context_tools import _find_client_for_repo
    except Exception as exc:
        return None, None, "", str(exc)

    def _log(event, **_kw):
        return None

    client, inst, err = _find_client_for_repo(user_id, owner, repo_name, _log)
    if not err:
        try:
            gh_repo = client.get_repo(f"{owner}/{repo_name}")
        except Exception as exc:
            return None, inst, "", str(exc)
        return gh_repo, inst, _token_from_client(client), ""
    gh_repo, pat_inst, pat, pat_err = _open_with_pat(user_id, owner, repo_name)
    if gh_repo is not None:
        return gh_repo, pat_inst, pat, ""
    return None, None, "", pat_err if _pat_for_user(user_id) else err


def _github_coords(root: str, repo: dict | None) -> tuple[str, str]:
    owner = ((repo or {}).get("github_owner") or "").strip()
    name = ((repo or {}).get("github_repo") or "").strip()
    if owner and name:
        return owner, name
    parsed = _parse_remote(_origin_url(root))
    if not parsed:
        return "", ""
    return parsed.get("owner") or "", parsed.get("repo") or ""


def _secret_path(rel: str) -> bool:
    norm = (rel or "").replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    parts = [p for p in norm.split("/") if p]
    if any(p in _SECRET_DIRS for p in parts):
        return True
    base = (parts[-1] if parts else "").lower()
    if base == ".env" or base.startswith(".env."):
        return True
    if base.endswith((".pem", ".db", ".sqlite", ".sqlite3")):
        return True
    if base == "id_rsa" or base.startswith("id_rsa."):
        return True
    return False


def commit_block_reason(root: str) -> str:
    """Refuse the commit when the index holds a secret or a huge file."""
    code, out, err = _git(root, ["diff", "--cached", "--name-only", "-z"])
    if code != 0:
        return err.strip() or "Could not read the staged files."
    names = [n for n in out.split("\0") if n]
    blocked = [n for n in names if _secret_path(n)]
    huge = []
    for name in names:
        size_code, size_out, _size_err = _git(root, ["cat-file", "-s", f":{name}"])
        if size_code != 0:
            continue
        try:
            size = int((size_out or "").strip() or "0")
        except ValueError:
            continue
        if size > _MAX_FILE_BYTES:
            huge.append(name)
    if not blocked and not huge:
        return ""
    lines = ["Commit blocked."]
    if blocked:
        lines.append("These files look like secrets or local data: " + ", ".join(blocked))
    if huge:
        lines.append("These files are larger than 5 MB: " + ", ".join(huge))
    lines.append("Unstage them with git restore --staged <path> and commit again.")
    return " ".join(lines)


def session_repo_files(session_id: str) -> list[dict]:
    if not session_id:
        return []
    try:
        from database import get_db_ctx
        with get_db_ctx() as conn:
            rows = conn.execute(
                "SELECT filename, repo_path, content, base_sha FROM session_files "
                "WHERE session_id = ? AND repo_path IS NOT NULL AND repo_path != ''",
                (session_id,),
            ).fetchall()
    except Exception:
        return []
    out = []
    for row in rows:
        if hasattr(row, "keys"):
            out.append({k: row[k] for k in ("filename", "repo_path", "content", "base_sha")})
        else:
            out.append({
                "filename": row[0], "repo_path": row[1], "content": row[2], "base_sha": row[3],
            })
    return out


def _disk_name_list(names: list) -> str:
    shown = ", ".join(names[:12])
    if len(names) > 12:
        shown += f" ({len(names) - 12} more)"
    return shown


def unapplied_edits_note(session_id: str, root: str) -> str:
    """Chat copy versus the open folder. Not git's index."""
    rows = session_repo_files(session_id)
    if not rows or not root:
        return ""
    try:
        from services.repo_apply import disk_state_for
    except Exception:
        return ""
    pending, changed, missing, stale, unknown = [], [], [], [], []
    for row in rows:
        rel = row.get("repo_path") or ""
        state = disk_state_for(rel, root, row.get("content") or "", row.get("base_sha") or "")
        name = row.get("filename") or rel
        if state == "pending":
            pending.append(name)
        elif state == "conflict":
            changed.append(name)
        elif state == "missing":
            missing.append(name)
        elif state in ("outdated", "removed"):
            stale.append(name)
        elif state == "unavailable":
            unknown.append(name)
    parts = []
    if stale:
        parts.append(f"Folder changed or file removed; no unsaved chat edits for: {_disk_name_list(stale)}. "
                     "Check current folder contents; do not write old chat copies back.")
    if unknown:
        parts.append(f"Cannot verify folder state for: {_disk_name_list(unknown)}.")
    if pending:
        parts.append(
            f"{len(pending)} edited file(s) are not saved to the folder yet: {_disk_name_list(pending)}. "
            "They are not part of a commit until the user saves them."
        )
    if changed:
        parts.append(
            f"{len(changed)} file(s) changed on disk after this chat loaded them: {_disk_name_list(changed)}. "
            "Saving would overwrite the folder copy."
        )
    if missing:
        parts.append(
            f"{len(missing)} file(s) are missing from the folder: {_disk_name_list(missing)}. "
            "Saving would recreate them."
        )
    return " ".join(parts)


def change_summary(root: str, default_branch: str, head: str) -> str:
    if not root or not head:
        return ""
    base = f"origin/{default_branch}" if default_branch else ""
    commits = ""
    stat = ""
    if base:
        code, out, _err = _git(root, ["rev-parse", "--verify", "--quiet", base])
        if code != 0:
            base = default_branch
        code, out, _err = _git(root, ["log", "--oneline", f"{base}..{head}"])
        if code == 0:
            n = len([ln for ln in out.splitlines() if ln.strip()])
            commits = f"{n} commit(s)"
        code, out, _err = _git(root, ["diff", "--shortstat", f"{base}...{head}"])
        if code == 0:
            stat = (out or "").strip()
    return ", ".join(p for p in (commits, stat) if p)


def _with_ff_only(argv: list[str]) -> list[str]:
    if "--ff-only" in argv or "--no-ff" in argv or "--rebase" in argv:
        return argv
    return [*argv, "--ff-only"]


def _divergence(root: str, upstream: str) -> str:
    code, out, _err = _git(root, ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"])
    if code != 0:
        return ""
    parts = (out or "").split()
    if len(parts) != 2:
        return ""
    return f"Local is {parts[0]} ahead and {parts[1]} behind {upstream}."


def _conflict_note(root: str) -> str:
    code, out, _err = _git(root, ["diff", "--name-only", "--diff-filter=U"])
    if code != 0:
        return ""
    names = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if not names:
        return ""
    return (
        "Merge conflict in: " + ", ".join(names) + ". "
        "Read them with read_repo_file, edit, ask the user to Apply, then git add and git commit. "
        "git merge --abort undoes the merge."
    )


def _run_argv(argv: list[str], root: str, env: dict, timeout: int) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            argv,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            env={k: v for k, v in env.items() if k != "_surgicalai_tmp"},
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "git timed out."
    except Exception as exc:
        return 1, "", str(exc)


def _rewrite_argv(classified: dict) -> list[str]:
    argv = list(classified["argv"])
    if classified.get("action") == "pull" and classified.get("level") == "local":
        return _with_ff_only(argv)
    return argv


def explain_failure(text: str, owner: str = "", repo_name: str = "", auth: str = "app") -> tuple[str, bool]:
    """Turn a known git or GitHub failure into one next step. The bool means stop."""
    raw = text or ""
    low = raw.lower()
    where = f"{owner}/{repo_name}" if owner and repo_name else "this repository"
    denied = "permission to" in low and "denied" in low
    forbidden = "error: 403" in low or "http 403" in low
    if denied or forbidden:
        if auth == "pat":
            return (
                f"GitHub refused the push. The token needs the repo scope "
                f"(or fine-grained Contents and Pull requests: Read and write) for {where}. "
                f"Nothing was pushed.",
                True,
            )
        return (
            f"GitHub refused the push. The SurgicalAI GitHub App needs access to {where}, "
            f"with Contents: Read and write and Pull requests: Read and write. "
            f"Add the repository if it is not selected. Nothing was pushed.",
            True,
        )
    if "error: 401" in low or "authentication failed" in low or "invalid username or token" in low:
        if auth == "pat":
            return (
                f"GitHub rejected the credentials for {where}. Reconnect the token in Settings → GitHub.",
                True,
            )
        return (
            f"GitHub rejected the credentials for {where}. Reconnect the GitHub App in Settings.",
            True,
        )
    if "non-fast-forward" in low or ("rejected" in low and "fetch first" in low):
        return (
            "The remote branch has commits this folder does not. "
            "Run git fetch, then git pull --ff-only, and try the push again.",
            False,
        )
    return "", False


def _note_repeat(session_id: str, command: str, failed: bool) -> str:
    key = session_id or "_"
    sig = " ".join((command or "").split())
    if failed and _last_fail.get(key) == sig:
        return REPEAT_STOP_NOTE
    if failed:
        _last_fail[key] = sig
    else:
        _last_fail.pop(key, None)
    return ""


def _apply_failure(
    out: dict,
    *,
    owner: str = "",
    repo_name: str = "",
    session_id: str = "",
    command: str = "",
    auth: str = "app",
) -> dict:
    code = out.get("exit_code")
    stderr = out.get("stderr") or ""
    stdout = out.get("stdout") or ""
    explained, stop = explain_failure(stderr + "\n" + stdout, owner, repo_name, auth=auth)
    if code not in (0, None) and explained:
        stderr = explained
        out["stderr"] = stderr
        out["stop"] = True if stop else bool(out.get("stop"))
    elif stop:
        out["stop"] = True
    out.setdefault("stop", False)
    out.setdefault("steps", [])
    out.setdefault("verified", [])
    out.setdefault("pr_url", "")
    out.setdefault("commit", "")
    return out


def _selected_repos(inst_id: str):
    if not inst_id:
        return []
    try:
        from services.github_app_auth import installation_repositories
        return installation_repositories(inst_id)
    except Exception:
        return []


def _permissions_for(inst: dict | None) -> tuple[dict, str]:
    inst_id = str((inst or {}).get("installation_id") or "")
    if not inst_id:
        return {}, ""
    try:
        from services.github_app_auth import installation_permissions
        return installation_permissions(inst_id) or {}, inst_id
    except Exception:
        return {}, inst_id


def git_readiness(root: str, user_id: str = "", repo: dict | None = None, session_id: str = "") -> dict:
    """Checks that must pass before a push or a pull request. No approval card."""
    checks: list[dict] = []
    owner, repo_name = _github_coords(root, repo)
    url = _origin_url(root) if root else ""
    file_remote = os.environ.get("GIT_AGENT_ALLOW_FILE_REMOTE") == "1" and (
        url.startswith("/") or url.startswith("file://")
    )
    origin_problem = "" if file_remote else (remote_allowed(url, user_id, repo) if url else "origin is not set.")
    checks.append({
        "name": "origin",
        "ok": not origin_problem,
        "detail": origin_problem or (f"origin is {owner}/{repo_name}" if owner else "origin is set"),
    })
    perms: dict = {}
    inst_id = ""
    pat_mode = False
    if file_remote:
        checks.append({"name": "repository", "ok": True, "detail": "Local remote. GitHub repository selection is not required."})
        checks.append({"name": "contents", "ok": True, "detail": "Local remote. GitHub write is not required."})
        checks.append({"name": "pull_requests", "ok": True, "detail": "Local remote. GitHub write is not required."})
    elif owner and repo_name and user_id and not origin_problem:
        _gh_repo, inst, _token, err = open_github_repo(user_id, owner, repo_name)
        pat_mode = (inst or {}).get("auth") == "pat"
        perms, inst_id = _permissions_for(inst)
        if pat_mode:
            pat_ok = _gh_repo is not None and not err
            can_write = pat_ok and (inst or {}).get("permission_tier") == "read_write"
            detail_ok = f"{owner}/{repo_name} is writable with the personal access token."
            detail_bad = (
                err
                or f"The token cannot write to {owner}/{repo_name}. "
                f"Use a token with the repo scope, or fine-grained Contents and Pull requests: Read and write."
            )
            checks.append({
                "name": "repository",
                "ok": pat_ok,
                "detail": detail_ok if pat_ok else detail_bad,
            })
            checks.append({
                "name": "contents",
                "ok": can_write,
                "detail": detail_ok if can_write else detail_bad,
            })
            checks.append({
                "name": "pull_requests",
                "ok": can_write,
                "detail": detail_ok if can_write else detail_bad,
            })
        elif err and not perms:
            checks.append({"name": "repository", "ok": False, "detail": err})
            checks.append({"name": "contents", "ok": False, "detail": err})
            checks.append({"name": "pull_requests", "ok": False, "detail": err})
        else:
            full_name = f"{owner}/{repo_name}"
            selected = _selected_repos(inst_id)
            if selected is None:
                checks.append({"name": "repository", "ok": True, "detail": f"{full_name} is covered by this GitHub App installation."})
            elif full_name.lower() in {name.lower() for name in selected}:
                checks.append({"name": "repository", "ok": True, "detail": f"{full_name} is included in this GitHub App installation."})
            else:
                shown = ", ".join(selected[:5]) or "no repositories"
                checks.append({
                    "name": "repository",
                    "ok": False,
                    "detail": (
                        f"The GitHub App is not installed on {full_name}. "
                        f"It currently includes {shown}. Add {full_name} in the installation settings."
                    ),
                })
            contents = str(perms.get("contents") or "")
            pulls = str(perms.get("pull_requests") or "")
            checks.append({
                "name": "contents",
                "ok": contents == "write",
                "detail": (
                    "Contents: Read and write is granted."
                    if contents == "write"
                    else f"The GitHub App contents permission is '{contents or 'missing'}', not write."
                ),
            })
            checks.append({
                "name": "pull_requests",
                "ok": pulls == "write",
                "detail": (
                    "Pull requests: Read and write is granted."
                    if pulls == "write"
                    else f"The GitHub App pull request permission is '{pulls or 'missing'}', not write."
                ),
            })
    else:
        checks.append({"name": "repository", "ok": False, "detail": "This folder is not linked to a GitHub repository."})
        checks.append({"name": "contents", "ok": False, "detail": "This folder is not linked to a GitHub repository."})
        checks.append({"name": "pull_requests", "ok": False, "detail": "This folder is not linked to a GitHub repository."})
    auth_mode = "pat" if pat_mode else "app"
    fix_url = (
        "https://github.com/settings/tokens"
        if pat_mode
        else (
            f"https://github.com/settings/installations/{inst_id}"
            if inst_id else "https://github.com/settings/installations"
        )
    )
    head = _head_branch(root) if root else ""
    default = _default_branch(root, repo) if root else ""
    dirty = False
    if root:
        code, status_out, _err = _git(root, ["status", "--porcelain"])
        dirty = code == 0 and bool(status_out.strip())
    ahead = ""
    if root and head:
        ahead = _divergence(root, f"origin/{head}")
    checks.append({
        "name": "branch",
        "ok": True,
        "detail": " ".join(p for p in (
            f"On {head or 'no branch'}.",
            "Uncommitted changes." if dirty else "Working tree clean.",
            ahead,
        ) if p),
    })
    ident_name, ident_email = read_identity(root, "")
    checks.append({
        "name": "identity",
        "ok": bool(ident_name and ident_email),
        "detail": f"Commits use {ident_name} <{ident_email}>." if ident_name else "No git name or email is set.",
    })
    pending = unapplied_edits_note(session_id, root) if session_id else ""
    checks.append({
        "name": "unapplied",
        "ok": not pending,
        "detail": pending or "Chat edits match disk.",
    })
    blocking_names = {"origin", "repository", "contents", "pull_requests"}
    blocking = [c for c in checks if c["name"] in blocking_names and not c["ok"]]
    trailer = "fix the token." if pat_mode else "grant the missing access."
    message = ""
    if blocking:
        message = "\n".join(c["detail"] for c in blocking) + f"\nOpen {fix_url} and {trailer}"
    return {
        "ok": not blocking,
        "checks": checks,
        "message": message,
        "fix_url": fix_url,
        "auth": auth_mode,
        "branch": head,
        "default_branch": default,
        "dirty": dirty,
    }


def _readiness_relevant(action: str) -> set[str]:
    names = set()
    if action in ("push", "publish"):
        names.update({"origin", "repository", "contents"})
    if action in ("pr_create", "pr_ready", "pr_merge", "publish"):
        names.update({"origin", "repository", "pull_requests"})
    return names


def readiness_block(action: str, report: dict) -> str:
    if not _readiness_relevant(action):
        return ""
    failed = {c["name"] for c in report.get("checks") or [] if not c.get("ok")}
    hit = failed & _readiness_relevant(action)
    if not hit:
        return ""
    lines = [c["detail"] for c in report["checks"] if c["name"] in hit]
    fix_url = report.get("fix_url") or "https://github.com/settings/installations"
    trailer = "fix the token." if report.get("auth") == "pat" else "grant the missing access."
    return "\n".join(lines) + f"\nOpen {fix_url} and {trailer}"


def _publish_context(user_id, session_id, repo):
    return (user_id, session_id, *((repo or {}).get(k) for k in (
        'root_path', 'github_owner', 'github_repo', 'default_branch', 'user_id',
    )))


def _publish_candidate(root, command, default, user_id, session_id, repo):
    flags = _publish_flags_from(command)
    if flags['--branch'].strip() == (default or 'main'):
        raise CandidateError('Publish to a feature branch, not the default branch.')
    env = build_child_env(root)
    try:
        return ReleaseCandidate.capture(
            root, env, _publish_context(user_id, session_id, repo), command,
            flags['--branch'].strip(), (flags.get('--base') or default or 'main').strip(),
            _secret_path, _MAX_FILE_BYTES,
        )
    finally:
        _cleanup_env(env)


def publish_preview(candidate: ReleaseCandidate) -> str:
    flags = _publish_flags_from(candidate.command)
    return (f'Branch {candidate.branch} into {candidate.base}.\n'
            f"Commit: {flags['--message']}\nPull request: {flags['--title']}\n"
            + (f"Body: {flags['--body'][:240]}\n" if flags.get('--body') else '')
            + candidate.summary())


def _publish_flags_from(command: str) -> dict:
    flags, err = _publish_flags(_argv(command)[2:])
    if err:
        raise RuntimeError(err)
    return flags


def _step(name: str, ok: bool, detail: str, **extra) -> dict:
    item = {"name": name, "ok": bool(ok), "detail": detail}
    item.update(extra)
    return item


def _publish_branch(root: str, candidate: ReleaseCandidate, env: dict) -> dict:
    candidate.check(env)
    if candidate.source == candidate.branch:
        return _step('branch', True, f'Already on {candidate.branch}.')
    status, stdout, stderr = _run_argv(
        [_git_bin(), 'switch', '-c', candidate.branch, candidate.head], root, env, _LOCAL_TIMEOUT,
    )
    return _step('branch', status == 0, (stdout or stderr or '').strip())


def _publish_commit(root, message, env, session_id, candidate):
    sha = candidate.commit(env, message)
    if not candidate.changes:
        return _step('commit', True, 'Nothing new to commit.', skipped=True, sha=sha)
    note = unapplied_edits_note(session_id, root)
    return _step('commit', True, f'Committed {sha}. {note or ""}'.strip(), sha=sha)


def _publish_push(
    root: str, branch: str, env: dict, token: str, owner: str, repo_name: str, *, auth: str = "app",
    expected_sha: str = "", gh_repo=None, before_push=None,
) -> dict:
    if not expected_sha:
        expected_sha = _git(root, ['rev-parse', 'HEAD'])[1].strip()
    if not recovery.full_sha(expected_sha):
        return _step('push', False, 'Missing full candidate commit.', stop=True)
    tip = recovery.remote_tip(gh_repo, branch) if gh_repo is not None else ''
    if gh_repo is not None and not tip:
        # A missing API result is not proof of an absent ref. Only an exact
        # ls-remote no-match on an accessible remote establishes absence.
        code, refs, _ = _run_argv([_git_bin(), 'ls-remote', '--exit-code', '--heads', 'origin',
                                  f'refs/heads/{branch}'], root, env, 15)
        if code == 0 and refs.split()[1:] == [f'refs/heads/{branch}'] and recovery.full_sha(refs.split()[0]):
            tip = refs.split()[0]
        elif code != 2 or refs.strip():
            return _step('push', False, 'Could not establish remote state. Check GitHub again.', stop=True)
    if tip and tip != expected_sha and _git(root, ['merge-base', '--is-ancestor', tip, expected_sha])[0] != 0:
        return _step('push', False, 'Remote branch changed or diverged. Review its history before pushing.', stop=True)
    if tip == expected_sha:
        line = f'Verified: {branch} is already at {expected_sha[:12]}. No push needed.'
        return _step('push', True, line, skipped=True, verified=True, verify_line=line)
    if before_push:
        before_push()
    status, stdout, stderr = _run_argv(
        [_git_bin(), "push", "origin", f"{expected_sha}:refs/heads/{branch}"], root, env, _NETWORK_TIMEOUT,
    )
    text = _redact((stderr or stdout or "").strip(), [token] if token else [])
    if status != 0:
        explained, stop = explain_failure(text, owner, repo_name, auth=auth)
        if stop or explained or 'rejected' in text.lower():
            return _step('push', False, explained or text, stop=True, transport_exit=status)
    verified, line = _verify_push(root, branch, token, expected_sha, gh_repo)
    if not verified:
        return _step('push', False, ((text + '\n') if status else '') + line,
                     verified=False, transport_exit=status)
    if status:
        line += ' Git reported an error; the exact remote commit was confirmed independently.'
    return _step('push', True, line, verified=True, verify_line=line, transport_exit=status)


def _verify_push(root: str, branch: str, token: str, expected_sha='', gh_repo=None) -> tuple[bool, str]:
    local = expected_sha or _git(root, ['rev-parse', 'HEAD'])[1].strip()
    if not recovery.full_sha(local):
        return False, "Could not verify the push. This folder has no commit."
    if gh_repo is not None:
        tip = recovery.remote_tip(gh_repo, branch)
        if tip:
            if tip == local:
                return True, f'Verified: {branch} is at {local[:12]}.'
            return False, 'GitHub reports a different commit. Review before continuing.'
    env = build_child_env(root, network_token=token)
    try:
        status, out, err = _run_argv(
            [_git_bin(), "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}"], root, env, 15,
        )
    finally:
        _cleanup_env(env)
    if status != 0:
        return False, "Remote commit unconfirmed. Check GitHub again before retrying."
    wanted = f"refs/heads/{branch}"
    remote = ""
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1] == wanted:
            remote = parts[0]
            break
    if remote == local:
        return True, f"Verified: {branch} is at {local[:7]}."
    return False, "Could not verify the push. The remote branch does not match this folder."


def _sha_ok(local: str, remote: str) -> bool:
    return recovery.full_sha(local) and local == remote


def _pr_number_from(text: str) -> int:
    import re
    match = re.search(r"#(\d+)", text or "")
    return int(match.group(1)) if match else 0


def _verify_pr(gh_repo, number: int, local_sha: str, branch='', base='') -> tuple[bool, str, str]:
    try:
        pr = gh_repo.get_pull(int(number))
    except Exception as exc:
        return False, 'Could not verify the pull request. Check GitHub again.', ''
    url = getattr(pr, "html_url", "") or ""
    state = getattr(pr, "state", "") or ""
    head_sha = getattr(getattr(pr, "head", None), "sha", "") or ""
    merged = bool(getattr(pr, "merged", False))
    if merged or not url or (branch and not recovery.exact_pr(gh_repo, pr, branch, base, local_sha)):
        return False, f'PR #{number} is not the expected open candidate. Check its target and history.', ''
    if state == "open" and _sha_ok(local_sha, head_sha):
        return True, f"Verified: pull request #{number} is open. {url}", url
    return False, f"Could not verify pull request #{number} ({state or 'unknown'}). {url}", url


def _verify_default_branch(root: str, default: str, token: str) -> str:
    if not default:
        return "Could not verify the default branch."
    env = build_child_env(root, network_token=token)
    try:
        status, out, err = _run_argv(
            [_git_bin(), "ls-remote", "--heads", "origin", default], root, env, _NETWORK_TIMEOUT,
        )
    finally:
        _cleanup_env(env)
    if status != 0:
        return "Could not verify the default branch. " + (err or "").strip()
    wanted = f"refs/heads/{default}"
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1] == wanted:
            return f"Verified: {default} is at {parts[0][:7]}."
    return f"Could not verify {default} on GitHub."


def run_publish(
    command: str, *, root: str, user_id: str = '', session_id: str = '',
    repo: dict | None = None, head_branch: str = '', default_branch: str = '',
    on_step=None, candidate: ReleaseCandidate | None = None,
) -> dict:
    env = build_child_env(root)
    try:
        if candidate is None:
            # The low-level local test runner has no approval inbox. Never
            # synthesize a missing approval for a real remote.
            if not (os.environ.get('GIT_AGENT_ALLOW_FILE_REMOTE') == '1'
                    and _origin_url(root).startswith(('/', 'file://'))):
                raise CandidateError('Review and approve the publish candidate first.')
            candidate = _publish_candidate(root, command, default_branch, user_id, session_id, repo)
        flags = _publish_flags_from(command)
        base = (flags.get('--base') or default_branch or 'main').strip()
        context = _publish_context(user_id, session_id, repo)
        with candidate.writer(root, env, context, command, base):
            return _run_publish_locked(
                command, candidate=candidate, root=root, user_id=user_id, session_id=session_id,
                repo=repo, head_branch=head_branch, default_branch=default_branch, on_step=on_step,
            )
    except (OSError, CandidateError) as exc:
        return {'exit_code': 1, 'stdout': '', 'stderr': str(exc), 'stop': True,
                'steps': [_step('scope', False, str(exc), stop=True)]}
    finally:
        _cleanup_env(env)


def _run_publish_locked(
    command: str,
    *,
    root: str,
    user_id: str = "",
    session_id: str = "",
    repo: dict | None = None,
    head_branch: str = "",
    default_branch: str = "",
    on_step=None,
    candidate: ReleaseCandidate,
) -> dict:
    """Branch, commit, push, and open a pull request. Stops at the first failure."""
    flags = _publish_flags_from(command)
    branch = (flags.get("--branch") or "").strip()
    message = flags.get("--message") or ""
    title = flags.get("--title") or ""
    body = flags.get("--body") or ""
    base = (flags.get("--base") or default_branch or "main").strip()
    draft = bool(flags.get("--draft"))
    owner, repo_name = _github_coords(root, repo)
    url = _origin_url(root)
    steps: list[dict] = []

    def record(step: dict) -> dict:
        steps.append(step)
        if on_step:
            on_step(dict(step))
        return step

    token = ""
    login = ""
    gh_repo = None
    inst: dict | None = None
    gh_auth = "app"
    file_remote = os.environ.get("GIT_AGENT_ALLOW_FILE_REMOTE") == "1" and (
        url.startswith("/") or url.startswith("file://")
    )
    if not file_remote:
        problem = remote_allowed(url, user_id, repo)
        if problem:
            return _apply_failure({
                "exit_code": 1, "stdout": "", "stderr": problem, "stop": True,
                "steps": [record(_step("push", False, problem, stop=True))],
            }, owner=owner, repo_name=repo_name, session_id=session_id, command=command, auth=gh_auth)
        gh_repo, inst, token, err = open_github_repo(user_id, owner, repo_name) if owner and repo_name else (None, None, "", "This folder is not linked to a GitHub repository.")
        gh_auth = (inst or {}).get("auth") or "app"
        if err or not token or not gh_repo or (inst or {}).get('permission_tier') != 'read_write':
            detail = err or "Cannot confirm GitHub read_write access."
            return _apply_failure({
                "exit_code": 1, "stdout": "", "stderr": detail, "stop": True,
                "steps": [record(_step("push", False, detail, stop=True))],
            }, owner=owner, repo_name=repo_name, session_id=session_id, command=command, auth=gh_auth)
        if gh_repo.full_name.casefold() != f'{owner}/{repo_name}'.casefold() or branch == gh_repo.default_branch:
            return {'exit_code': 1, 'stdout': '', 'stderr': 'Review the linked repository and default branch.', 'stop': True}
        login = (inst or {}).get("account_login") or ""
    env = build_child_env(root, network_token=token, login=login)
    verified: list[str] = []
    pr_url = ""
    commit = ""
    try:
        branched = record(_publish_branch(root, candidate, env))
        if not branched["ok"]:
            raise RuntimeError(branched["detail"])
        committed = record(_publish_commit(root, message, env, session_id, candidate))
        if not committed["ok"]:
            raise RuntimeError(committed["detail"])
        commit = committed["sha"]
        candidate.check(env, switched=True, commit=commit)
        def check_local():
            candidate.check(env, switched=True, commit=commit)

        pushed = _publish_push(root, branch, env, token, owner, repo_name,
                               auth=gh_auth, expected_sha=commit, gh_repo=gh_repo,
                               before_push=check_local)
        record(pushed)
        if not pushed["ok"]:
            raise RuntimeError(pushed["detail"])
        if pushed.get("verify_line"):
            verified.append(pushed["verify_line"])
        if file_remote:
            record(_step("pull request", True, "Local remote. No pull request was opened.", skipped=True))
        else:
            try:
                number = recovery.ensure_pr(gh_repo, branch, base, commit, title, body, draft, check_local)
                ok, line, pr_url = _verify_pr(gh_repo, int(number), commit, branch, base)
                if not ok:
                    raise RuntimeError(line)
                verified.append(line)
                record(_step('pull request', True, line, url=pr_url))
            except Exception as exc:
                detail = str(exc) if isinstance(exc, RuntimeError) else 'PR status unavailable. Check GitHub again.'
                record(_step('pull request', False, detail))
                raise RuntimeError(detail) from None
        stdout = "\n".join(verified) or "Published."
        return _apply_failure({
            "exit_code": 0, "stdout": stdout, "stderr": "", "stop": False,
            "steps": steps, "verified": verified, "pr_url": pr_url, "commit": commit, "branch": branch,
        }, owner=owner, repo_name=repo_name, session_id=session_id, command=command, auth=gh_auth)
    except Exception as exc:
        if isinstance(exc, (OSError, CandidateError)):
            record(_step('scope', False, str(exc), stop=True))
        stderr = str(exc).strip() or "Publish stopped."
        explained, stop = explain_failure(stderr, owner, repo_name, auth=gh_auth)
        if any(step.get("stop") for step in steps):
            stop = True
        return _apply_failure({
            "exit_code": 1,
            "stdout": "",
            "stderr": explained or stderr,
            "stop": stop,
            "steps": steps,
            "verified": verified,
            "pr_url": pr_url,
            "commit": commit, "branch": _head_branch(root),
        }, owner=owner, repo_name=repo_name, session_id=session_id, command=command, auth=gh_auth)
    finally:
        _cleanup_env(env)


# --- sync, discard, restore -------------------------------------------------
#
# These three put files back the way they were. Each one saves any uncommitted
# work to a stash before it overwrites anything, so the user can always get it
# back with git stash pop. They never delete a commit and never touch ignored
# files (.env, build output).

_UNMERGED = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
_MERGE_FIRST = (
    "A merge is half done in this folder. Finish it, or run git merge --abort, then ask again. "
    "Nothing was changed."
)


def _literal_env() -> dict:
    env = _plain_env()
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def _status_entries(root: str, paths: list[str] | None = None, untracked: bool = True) -> list[tuple[str, str]]:
    """(XY, path) for each changed file. -z so odd file names survive."""
    args = ["status", "--porcelain=v1", "-z", "--untracked-files=" + ("all" if untracked else "no")]
    if paths:
        args += ["--", *paths]
    code, out, _err = _git(root, args, env=_literal_env())
    if code != 0:
        return []
    parts = out.split("\0")
    entries: list[tuple[str, str]] = []
    i = 0
    while i < len(parts):
        item = parts[i]
        i += 1
        if len(item) < 4:
            continue
        xy, path = item[:2], item[3:]
        if xy[0] in "RC":
            i += 1  # the original name of a rename or copy follows
        entries.append((xy, path))
    return entries


def _change_lines(entries: list[tuple[str, str]], limit: int = 12) -> list[str]:
    lines = []
    for xy, path in entries[:limit]:
        if xy == "??":
            lines.append(f"{path} (new, not tracked)")
            continue
        where = []
        if xy[0] not in " ?":
            where.append("staged")
        if xy[1] not in " ?":
            where.append("not staged")
        lines.append(f"{path} ({' and '.join(where) or 'changed'})")
    if len(entries) > limit:
        lines.append(f"+{len(entries) - limit} more")
    return lines


def _stash_ref(root: str) -> str:
    code, out, _err = _git(root, ["rev-parse", "-q", "--verify", "refs/stash"])
    return out.strip() if code == 0 else ""


def _stash_away(
    root: str, env: dict, kind: str, paths: list[str] | None, with_untracked: bool,
) -> tuple[bool, str, str]:
    """Save uncommitted work to a stash. Returns (ok, label, error)."""
    before = _stash_ref(root)
    label = f"surgicalai {kind} {time.strftime('%Y-%m-%d %H:%M')}"
    args = [_git_bin(), "stash", "push", "-m", label]
    if with_untracked:
        args.append("--include-untracked")
    if paths:
        args += ["--", *paths]
    code, out, err = _run_argv(args, root, env, _LOCAL_TIMEOUT)
    if code != 0:
        return False, label, (err or out).strip() or "git stash failed."
    if _stash_ref(root) == before:
        return False, label, "Git did not save the changes to a stash, so nothing was overwritten."
    return True, label, ""


def _parse_ls_tree(out: str) -> dict[str, str]:
    """{path: blob sha} from ``git ls-tree -r -z``. Links and submodules are skipped."""
    blobs: dict[str, str] = {}
    for item in out.split("\0"):
        meta, _tab, path = item.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob" and parts[0] != "120000":
            blobs[path] = parts[2]
    return blobs


def _blob_mismatches(root: str, env: dict, blobs: dict[str, str]) -> list[str]:
    """Paths whose working copy is not byte-for-byte the committed blob."""
    names = [n for n in sorted(blobs) if "\n" not in n]
    if not names:
        return []
    try:
        proc = subprocess.run(
            [_git_bin(), "hash-object", "--stdin-paths"],
            cwd=root, input="\n".join(names) + "\n", capture_output=True, text=True,
            timeout=_LOCAL_TIMEOUT, shell=False,
            env={k: v for k, v in env.items() if k != "_surgicalai_tmp"},
        )
    except Exception:
        return names
    got = (proc.stdout or "").split()
    if proc.returncode != 0 or len(got) != len(names):
        return names
    return [n for n, sha in zip(names, got) if sha != blobs[n]]


def _source_note(root: str, sha: str) -> str:
    code, out, _err = _git(root, ["log", "-1", "--format=%h %s", sha])
    return out.strip()[:120] if code == 0 else sha[:7]


def restore_preview(root: str, command: str) -> tuple[str, bool]:
    """Card text for discard and restore. The bool means there is nothing to do."""
    argv = _argv(command)
    if len(argv) < 2 or not root:
        return "", False
    every, paths, source, err = _restore_request(argv[1], argv[2:])
    if err:
        return "", False
    entries = _status_entries(root, None if every else paths, untracked=not every)
    lines: list[str] = []
    if source:
        code, out, _err = _git(root, ["rev-parse", "--verify", "--quiet", f"{source}^{{commit}}"])
        if code == 0:
            lines.append(f"Files come from {source}: {_source_note(root, out.strip())}")
        else:
            lines.append(f"{source} was not found in this repository.")
    if entries:
        lines.append("Your current edits that will be replaced:")
        lines.extend("  " + ln for ln in _change_lines(entries))
        lines.append("They are saved to a stash first. git stash pop brings them back.")
    elif not source:
        lines.append("No uncommitted changes here. Nothing to discard.")
    else:
        lines.append("You have no uncommitted edits to these files.")
    return "\n".join(lines), (not entries and not source)


def sync_preview(root: str, head: str, default: str) -> str:
    upstream = f"origin/{default}"
    lines = [f"Fetch origin, then make {default} match {upstream}."]
    if head and head != default:
        lines.append(f"Switches from {head} to {default}. Commits on {head} stay on {head}.")
    elif not head:
        lines.append(f"Switches from a detached HEAD to {default}.")
    entries = _status_entries(root, None, untracked=True)
    tracked = [e for e in entries if e[0] != "??"]
    untracked = [e for e in entries if e[0] == "??"]
    if tracked:
        lines.append(f"{len(tracked)} file(s) with uncommitted edits are saved to a stash first:")
        lines.extend("  " + ln for ln in _change_lines(tracked))
    if untracked:
        lines.append(f"{len(untracked)} untracked file(s) are left where they are.")
    code, out, _err = _git(root, ["rev-list", "--count", f"{upstream}..{default}"])
    if code == 0 and out.strip().isdigit() and int(out.strip()) > 0:
        lines.append(
            f"{default} has {out.strip()} commit(s) GitHub does not (as of the last fetch). "
            "Sync stops without changing anything if that is still true."
        )
    return "\n".join(lines)


def _runner_steps(on_step):
    steps: list[dict] = []

    def record(step: dict) -> dict:
        steps.append(step)
        if on_step:
            on_step(dict(step))
        return step

    return steps, record


def run_restore(
    command: str,
    *,
    root: str,
    user_id: str = "",
    session_id: str = "",
    repo: dict | None = None,
    head_branch: str = "",
    default_branch: str = "",
    on_step=None,
) -> dict:
    """git discard / git restore. Saves edits to a stash, then restores the files."""
    steps, record = _runner_steps(on_step)

    def fail(name: str, detail: str) -> dict:
        record(_step(name, False, detail))
        return {"exit_code": 1, "stdout": "", "stderr": detail, "stop": False, "steps": steps, "verified": []}

    argv = _argv(command)
    every, paths, source, err = _restore_request(argv[1] if len(argv) > 1 else "", argv[2:])
    if err:
        return fail("check", err)
    env = build_child_env(root)
    env["GIT_LITERAL_PATHSPECS"] = "1"
    try:
        code, _out, _err = _git(root, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
        if code != 0:
            return fail("check", "This repository has no commits yet, so there is nothing to restore to.")
        src_sha = ""
        src_label = "the last commit"
        tree_names: list[str] = []
        tree_blobs: dict[str, str] = {}
        if source:
            code, out, _err = _git(root, ["rev-parse", "--verify", "--quiet", f"{source}^{{commit}}"])
            if code != 0:
                return fail(
                    "check",
                    f"{source} is not a commit, branch, or tag in this repository. "
                    "Run git fetch if it is on GitHub.",
                )
            src_sha = out.strip()
            src_label = f"{source} ({src_sha[:7]})"
            code, out, _err = _git(
                root, ["ls-tree", "-r", "-z", src_sha, "--", *paths], env=_literal_env(),
            )
            tree_blobs = _parse_ls_tree(out) if code == 0 else {}
            tree_names = sorted(tree_blobs)
            if not tree_names:
                return fail(
                    "check",
                    f"None of those paths exist in {src_label}. Check the spelling with git ls-files or git log.",
                )
            for path in paths:
                if _git(root, ["check-ignore", "-q", "--", path])[0] == 0:
                    return fail(
                        "check",
                        f"{path} is ignored by git (for example .env or build output). "
                        "Restoring it would overwrite it with no backup, so nothing was changed.",
                    )
        entries = _status_entries(root, None if every else paths, untracked=not every)
        if any(xy in _UNMERGED for xy, _p in entries):
            return fail("check", _MERGE_FIRST)

        stashed = ""
        if entries:
            with_untracked = any(xy == "??" for xy, _p in entries)
            ok, label, problem = _stash_away(root, env, "discard", None if every else paths, with_untracked)
            if not ok:
                return fail("stash", problem)
            stashed = label
            record(_step(
                "stash", True,
                f"Saved {len(entries)} changed file(s) to stash \"{label}\". git stash pop brings them back.",
            ))
        elif not source:
            detail = "No uncommitted changes there. Nothing to discard."
            record(_step("restore", True, detail, skipped=True))
            return {"exit_code": 0, "stdout": detail, "stderr": "", "stop": False, "steps": steps, "verified": []}

        if source:
            code, out, err2 = _run_argv(
                [_git_bin(), "restore", "--source", src_sha, "--worktree", "--overlay", "--", *paths],
                root, env, _LOCAL_TIMEOUT,
            )
            if code != 0:
                note = (err2 or out).strip() or "git restore failed."
                if stashed:
                    note += f" Your edits are safe in stash \"{stashed}\"."
                return fail("restore", note)
            record(_step("restore", True, f"Restored {', '.join(paths)[:160]} from {src_label}."))
            still = _blob_mismatches(root, env, tree_blobs)
            verified = not still
            line = (
                f"Verified: {len(tree_names)} file(s) match {src_label}."
                if verified else "Still different from the source: " + ", ".join(still[:8])
            )
        else:
            record(_step("restore", True, f"Tracked files now match {src_label}."))
            left = _status_entries(root, None if every else paths, untracked=not every)
            verified = not left
            line = (
                "Verified: no uncommitted changes remain."
                if verified else "Still changed: " + ", ".join(p for _x, p in left[:8])
            )
        record(_step("verify", verified, line))
        if not verified:
            return {
                "exit_code": 1, "stdout": "", "stderr": line, "stop": False,
                "steps": steps, "verified": [],
            }
        what = "all tracked files" if every else ", ".join(paths)[:160]
        out_lines = [f"Restored {what} to {src_label}.", line]
        if stashed:
            out_lines.append(f"Your previous edits are saved in stash \"{stashed}\". git stash pop brings them back.")
        return {
            "exit_code": 0, "stdout": "\n".join(out_lines), "stderr": "", "stop": False,
            "steps": steps, "verified": [line],
        }
    finally:
        _cleanup_env(env)


def run_sync(
    command: str,
    *,
    root: str,
    user_id: str = "",
    session_id: str = "",
    repo: dict | None = None,
    head_branch: str = "",
    default_branch: str = "",
    on_step=None,
) -> dict:
    """Fetch, then make the default branch match GitHub. Edits go to a stash first."""
    steps, record = _runner_steps(on_step)
    head = head_branch or _head_branch(root)
    default = default_branch or _default_branch(root, repo)
    upstream = f"origin/{default}"

    def fail(name: str, detail: str, **extra) -> dict:
        record(_step(name, False, detail))
        return {
            "exit_code": 1, "stdout": "", "stderr": detail, "stop": False,
            "steps": steps, "verified": [], **extra,
        }

    if any(xy in _UNMERGED for xy, _p in _status_entries(root, None, untracked=False)):
        return fail("check", _MERGE_FIRST)

    fetched = run_git_cli(
        "git fetch origin", root=root, user_id=user_id, session_id=session_id, repo=repo,
        head_branch=head, default_branch=default,
    )
    if fetched.get("exit_code") not in (0, None):
        detail = (fetched.get("stderr") or fetched.get("stdout") or "git fetch failed.").strip()
        record(_step("fetch", False, detail, stop=bool(fetched.get("stop"))))
        return {**fetched, "steps": steps, "verified": []}
    record(_step("fetch", True, "Fetched origin."))

    code, up_sha, _err = _git(root, ["rev-parse", "--verify", "--quiet", f"refs/remotes/{upstream}^{{commit}}"])
    if code != 0:
        return fail("check", f"{upstream} was not found after the fetch. Check that {default} exists on GitHub.")
    up_sha = up_sha.strip()
    has_local = _git(root, ["show-ref", "--verify", "--quiet", f"refs/heads/{default}"])[0] == 0
    if has_local:
        code, out, _err = _git(root, ["rev-list", "--count", f"{upstream}..{default}"])
        ahead = int(out.strip()) if code == 0 and out.strip().isdigit() else 0
        if ahead:
            return fail(
                "check",
                f"{default} has {ahead} commit(s) that GitHub does not have. "
                "Sync stopped before changing anything, so those commits are safe. "
                "Run git publish to put them on a branch and open a pull request, "
                "or ask the user what they want.",
            )

    env = build_child_env(root)
    try:
        tracked = _status_entries(root, None, untracked=False)
        stashed = ""
        if tracked:
            ok, label, problem = _stash_away(root, env, "sync", None, False)
            if not ok:
                return fail("stash", problem)
            stashed = label
            record(_step(
                "stash", True,
                f"Saved {len(tracked)} changed file(s) to stash \"{label}\". git stash pop brings them back.",
            ))
        safe = f" Your edits are safe in stash \"{stashed}\"." if stashed else ""

        if head != default:
            code, out, err = _run_argv([_git_bin(), "switch", default], root, env, _LOCAL_TIMEOUT)
            if code != 0:
                return fail("branch", ((err or out).strip() or f"Could not switch to {default}.") + safe)
            record(_step("branch", True, f"Switched to {default}."))

        code, out, err = _run_argv([_git_bin(), "merge", "--ff-only", upstream], root, env, _LOCAL_TIMEOUT)
        if code != 0:
            detail = (err or out).strip() or "Could not fast-forward."
            if "untracked working tree files" in detail.lower():
                detail += (
                    " Move those files, or run git discard -- PATH on them "
                    "(untracked files are saved to a stash first), then sync again."
                )
            return fail("update", detail + safe)
        tail = (out or "").strip().splitlines()
        record(_step("update", True, tail[-1] if tail else f"{default} is up to date."))

        code, here, _err = _git(root, ["rev-parse", "HEAD"])
        verified = code == 0 and here.strip() == up_sha
        line = (
            f"Verified: {default} matches {upstream} at {up_sha[:7]}."
            if verified else f"{default} does not match {upstream} after the update."
        )
        record(_step("verify", verified, line))
        if not verified:
            return {"exit_code": 1, "stdout": "", "stderr": line + safe, "stop": False, "steps": steps, "verified": []}
        out_lines = [f"Synced. {line.replace('Verified: ', '')}"]
        if head != default:
            out_lines.append(f"You were on {head or 'a detached HEAD'}. Its commits are untouched.")
            if head:
                out_lines.append(f"git switch {head} returns to it.")
        if stashed:
            out_lines.append(f"Uncommitted edits are saved in stash \"{stashed}\". git stash pop brings them back.")
        left = [p for xy, p in _status_entries(root, None, untracked=True) if xy == "??"]
        if left:
            shown = ", ".join(left[:8]) + (f" (+{len(left) - 8} more)" if len(left) > 8 else "")
            out_lines.append(f"Untracked files left in place: {shown}")
        return {
            "exit_code": 0, "stdout": "\n".join(out_lines), "stderr": "", "stop": False,
            "steps": steps, "verified": [line], "branch": default,
        }
    finally:
        _cleanup_env(env)


_COMPOSITE_RUNNERS = {
    "publish": run_publish,
    "sync": run_sync,
    "discard": run_restore,
    "restore_files": run_restore,
}


def _first_line(text: str) -> str:
    lines = (text or "").strip().splitlines()
    return lines[0][:240] if lines else ""


def render_git_outcome(entries: list[dict]) -> str:
    """Markdown the user sees even when the model never writes a summary."""
    if not entries:
        return ""
    lines = ["**Git result**"]
    for entry in entries:
        steps = entry.get("steps") or []
        if steps:
            for step in steps:
                mark = "done" if step.get("ok") else "failed"
                detail = _first_line(step.get("detail"))
                lines.append(f"- {step.get('name')}: {mark}. {detail}")
        else:
            mark = "done" if entry.get("ok") else "failed"
            detail = _first_line(entry.get("detail"))
            lines.append(f"- `{entry.get('command') or 'git'}`: {mark}. {detail}")
        for line in entry.get("verified") or []:
            if line and line not in "\n".join(lines):
                lines.append(f"- {line}")
    last = entries[-1]
    if last.get("pr_url"):
        lines.append(f"- Pull request: {last['pr_url']}")
    nxt = (last.get("next") or "").strip()
    if nxt:
        lines.append("")
        lines.append(nxt)
    elif not last.get("ok"):
        lines.append("")
        lines.append("The operation was not confirmed. Check Git status before repeating any write.")
    if last.get("fix_url") and not last.get("ok"):
        lines.append(f"- Fix: {last['fix_url']}")
    branch = last.get("branch") or ""
    if branch and (last.get("command") or "").split()[:2] not in (["git", "sync"], ["git", "discard"], ["git", "restore"]):
        lines.append(f"This folder is on `{branch}`. `git switch main` returns you to the default branch.")
    return "\n".join(lines)


def run_git_cli(
    command: str,
    *,
    root: str,
    user_id: str = "",
    session_id: str = "",
    repo: dict | None = None,
    head_branch: str = "",
    default_branch: str = "",
    reviewed_pr: tuple | None = None,
) -> dict:
    """Run one already-classified command. Returns exit_code, stdout, stderr."""
    head = head_branch or _head_branch(root)
    default = default_branch or _default_branch(root, repo)
    classified = classify(
        command,
        root=root,
        head_branch=head,
        default_branch=default,
        allow_default_push=allow_default_push(),
    )
    if classified["note"]:
        return {"exit_code": 1, "stdout": "", "stderr": classified["note"]}
    if not root or not os.path.isdir(root):
        return {"exit_code": 1, "stdout": "", "stderr": "This chat has no open folder."}
    action = classified.get("action") or ""
    if action == 'release_status':
        commit = _git(root, ['rev-parse', 'HEAD'])[1].strip()
        evidence = recovery.status(root, user_id, repo, head, commit)
        return {'exit_code': 0 if evidence['ok'] else 1,
                'stdout': evidence['detail'] if evidence['ok'] else '',
                'stderr': '' if evidence['ok'] else evidence['detail']}
    runner = _COMPOSITE_RUNNERS.get(action)
    if runner is not None:
        return runner(
            command, root=root, user_id=user_id, session_id=session_id, repo=repo,
            head_branch=head, default_branch=default,
        )
    if action == "auth_status":
        report = git_readiness(root, user_id, repo, session_id)
        lines = [
            f"{item['name']}: {'ok' if item['ok'] else 'missing'} — {item['detail']}"
            for item in report.get("checks") or []
        ]
        if report.get("fix_url") and not report.get("ok"):
            lines.append(report["fix_url"])
        return {"exit_code": 0 if report.get("ok") else 1, "stdout": "\n".join(lines), "stderr": "" if report.get("ok") else (report.get("message") or ""), "stop": not report.get("ok")}
    if action == "commit":
        blocked = commit_block_reason(root)
        if blocked:
            return {"exit_code": 1, "stdout": "", "stderr": blocked}
    network = action in ("fetch", "push", "pull") or classified.get("kind") == "gh"
    token = ""
    login = ""
    gh_auth = "app"
    inst: dict | None = None
    _gh_repo = None
    if network and classified.get("kind") == "git":
        url = _origin_url(root)
        problem = remote_allowed(url, user_id, repo)
        if problem:
            return {"exit_code": 1, "stdout": "", "stderr": problem}
        if url.startswith("https://") or url.startswith("http://"):
            owner, name = _github_coords(root, repo)
            _gh_repo, inst, token, err = open_github_repo(user_id, owner, name) if owner and name else (None, None, "", "")
            if action == "push":
                tier = (inst or {}).get("permission_tier") or ""
                if tier != "read_write":
                    return {
                        "exit_code": 1, "stdout": "", "stderr":
                        "Push blocked: this GitHub connection is not read_write.",
                    }
            if not token and not (os.environ.get("GIT_AGENT_ALLOW_FILE_REMOTE") == "1"):
                return {"exit_code": 1, "stdout": "", "stderr": err or "Could not get a GitHub token."}
            login = (inst or {}).get("account_login") or ""
            gh_auth = (inst or {}).get("auth") or "app"
    if classified.get("kind") == "gh":
        return _run_gh({**classified, "reviewed_pr": reviewed_pr}, root, user_id, repo, head, default)
    env = build_child_env(root, network_token=token, login=login)
    extra = ""
    if action in ("commit", "push", "status"):
        extra = unapplied_edits_note(session_id, root)
    try:
        argv = _rewrite_argv(classified)
        if not argv or argv[0] != "git":
            return {"exit_code": 1, "stdout": "", "stderr": "Command must start with git."}
        argv = [_git_bin(), *argv[1:]]
        timeout = _NETWORK_TIMEOUT if action in ("fetch", "push", "pull") else _LOCAL_TIMEOUT
        if action in ("status", "diff", "log", "show", "rev-parse", "ls-files", "blame", "remote", "branch"):
            env["GIT_OPTIONAL_LOCKS"] = "0"
        push_sha = ''
        if action == 'push':
            push_sha = _git(root, ['rev-parse', 'HEAD'])[1].strip()
            if (not recovery.full_sha(push_sha) or _head_branch(root) != head
                    or _git(root, ['remote','get-url','--push','--all','origin'])[1].strip() != url):
                return {'exit_code': 1, 'stdout': '', 'stderr': 'Review the local branch and push destination again.'}
        code, stdout, stderr = _run_argv(argv, root, env, timeout)
        if action in ("pull", "merge") and code != 0:
            conflict = _conflict_note(root)
            if conflict:
                stderr = (stderr + "\n" + conflict).strip()
            elif action == "pull":
                upstream = f"origin/{default}" if default else "origin/HEAD"
                diverged = _divergence(root, upstream)
                if diverged:
                    stderr = (
                        stderr + "\n" + diverged + " "
                        "This cannot fast-forward. Propose git merge " + upstream + " to combine the histories."
                    ).strip()
        if extra:
            stdout = (stdout + ("\n" if stdout else "") + extra).strip()
        verified: list[str] = []
        transport_exit = code
        if action == 'push':
            dest = classified['target'].removeprefix('origin/').removeprefix('refs/heads/')
            # Only reconcile ambiguous writes when we can identify their exact source.
            specs = _positionals(classified['argv'][2:], {'-o', '--push-option'})
            if specs and specs[0] == 'origin':
                specs = specs[1:]
            same_source = (len(specs) == 1 and specs[0].split(':')[0] in ('HEAD', head, 'refs/heads/' + head))
            ambiguous = code and not explain_failure(stderr)[0] and 'rejected' not in stderr.lower()
            if code == 0 or (ambiguous and same_source):
                confirmed, line = _verify_push(root, dest, token, push_sha, _gh_repo)
                if confirmed and (code == 0 or same_source):
                    verified.append(line)
                    stdout = (stdout + '\n' + line).strip()
                    if code:
                        stdout += '\nGit reported an error; the exact remote commit was confirmed independently.'
                        stderr = ''
                    code = 0
                else:
                    code = code or 1
                    stderr = (stderr + '\n' + line).strip()
        secrets = [token] if token else []
        owner, repo_name = _github_coords(root, repo)
        return _apply_failure({
            "exit_code": code,
            "stdout": _redact(stdout, secrets),
            "stderr": _redact(stderr, secrets),
            "verified": verified,
            **({'transport_exit': transport_exit, 'commit': push_sha if dest == head and same_source else ''}
               if action == 'push' else {}),
        }, owner=owner, repo_name=repo_name, session_id=session_id, command=command, auth=gh_auth)
    finally:
        _cleanup_env(env)


def _gh_parsed(argv: list[str]) -> tuple[str, list[str], dict]:
    _pos, flags, _err = _gh_flags(argv[3:])
    pos = _pos
    return argv[2], pos, flags


_RELEASE_NOTES_CAP = 1500
_RELEASE_ASSETS_CAP = 20


def _gh_release_list(gh_repo, limit: int = 20) -> str:
    cap = limit if 1 <= limit <= 50 else 20
    lines = []
    for rel in gh_repo.get_releases():
        flags = [name for name, on in (("draft", getattr(rel, "draft", False)), ("prerelease", getattr(rel, "prerelease", False))) if on]
        when = getattr(rel, "published_at", None) or getattr(rel, "created_at", None)
        stamp = when.strftime("%Y-%m-%d") if hasattr(when, "strftime") else ""
        title = (getattr(rel, "title", "") or "").strip()
        extra = f" ({', '.join(flags)})" if flags else ""
        lines.append(" ".join(part for part in (str(rel.tag_name), title, stamp) if part) + extra)
        if len(lines) >= cap:
            break
    return "\n".join(lines) if lines else "No releases."


def _gh_release_view(gh_repo, tag: str) -> str:
    rel = gh_repo.get_release(tag) if tag else gh_repo.get_latest_release()
    when = getattr(rel, "published_at", None) or getattr(rel, "created_at", None)
    stamp = when.strftime("%Y-%m-%d %H:%M UTC") if hasattr(when, "strftime") else ""
    assets = list(getattr(rel, "assets", None) or [])
    asset_lines = [
        f"  {getattr(a, 'name', '')} ({int(getattr(a, 'size', 0) or 0)} bytes)"
        for a in assets[:_RELEASE_ASSETS_CAP]
    ]
    if len(assets) > _RELEASE_ASSETS_CAP:
        asset_lines.append(f"  ... and {len(assets) - _RELEASE_ASSETS_CAP} more")
    body = (getattr(rel, "body", "") or "").strip()
    if len(body) > _RELEASE_NOTES_CAP:
        body = body[:_RELEASE_NOTES_CAP].rstrip() + " ... (notes cut)"
    return "\n".join([
        f"{rel.tag_name} {(getattr(rel, 'title', '') or '').strip()}".strip(),
        f"draft: {bool(getattr(rel, 'draft', False))} prerelease: {bool(getattr(rel, 'prerelease', False))}"
        + (f" published: {stamp}" if stamp else ""),
        f"target: {getattr(rel, 'target_commitish', '')}",
        "assets:" + ("" if asset_lines else " none"),
        *asset_lines,
        "notes: " + (body or "(none)"),
        str(getattr(rel, "html_url", "") or ""),
    ]).strip()


def _run_gh(classified: dict, root: str, user_id: str, repo: dict | None, head: str, default: str) -> dict:
    owner, name = _github_coords(root, repo)
    if not owner or not name:
        return {"exit_code": 1, "stdout": "", "stderr": "This folder is not linked to a GitHub repository."}
    url = _origin_url(root)
    problem = remote_allowed(url, user_id, repo) if url else "origin is not set."
    if problem:
        return {"exit_code": 1, "stdout": "", "stderr": problem}
    gh_repo, inst, token, err = open_github_repo(user_id, owner, name)
    if err or gh_repo is None:
        return {"exit_code": 1, "stdout": "", "stderr": err or "Could not open the GitHub repository."}
    action = classified.get("action")
    if action in ("pr_create", "pr_ready", "pr_merge") and (inst or {}).get("permission_tier") != "read_write":
        return {"exit_code": 1, "stdout": "", "stderr": "This GitHub connection is not read_write."}
    _cmd, pos, flags = _gh_parsed(classified["argv"])
    try:
        if action == "pr_list":
            raw_limit = str(flags.get("--limit") or "").strip()
            text = _gh_list(gh_repo, flags.get("--state") or "open", int(raw_limit) if raw_limit.isdigit() else 20,
                            flags.get('--head', ''), flags.get('--base', ''))
        elif action == "release_list":
            raw_limit = str(flags.get("--limit") or "").strip()
            text = _gh_release_list(gh_repo, int(raw_limit) if raw_limit.isdigit() else 20)
        elif action == "release_view":
            text = _gh_release_view(gh_repo, pos[0] if pos else "")
        elif action == "pr_view":
            text = _gh_view(gh_repo, pos[0] if pos else "", head)
        elif action == "pr_checks":
            text = (_gh_checks_watch(gh_repo, int(pos[0])) if flags.get("--watch")
                    else _gh_checks(gh_repo, int(pos[0])))
        elif action == "pr_ready":
            text = _gh_ready(gh_repo, int(pos[0]))
        elif action == "pr_merge":
            text = _gh_merge(gh_repo, int(pos[0]), flags, classified.get("reviewed_pr"))
            text += "\n" + _release_status(root)
        elif action == "pr_create":
            branch = (flags.get('--head') or head).strip()
            base = (flags.get('--base') or default).strip()
            if not branch or branch == base or branch != _head_branch(root):
                raise RuntimeError('Review the intended local branch before opening a PR.')
            local = _git(root, ['rev-parse', 'HEAD'])[1].strip()
            def check_local():
                if (_head_branch(root) != branch or _origin_url(root) != url or
                        _git(root, ['rev-parse', 'HEAD'])[1].strip() != local):
                    raise RuntimeError('Local candidate changed. Review before continuing.')
            number = recovery.ensure_pr(gh_repo, branch, base, local, flags['--title'],
                                        flags.get('--body', ''), bool(flags.get('--draft')), check_local)
            ok, line, link = _verify_pr(gh_repo, int(number), local, branch, base)
            if not ok:
                raise RuntimeError(line)
            return {'exit_code': 0, 'stdout': line, 'stderr': '', 'pr_url': link, 'verified': [line]}
        else:
            text = UNKNOWN_NOTE
            return {"exit_code": 1, "stdout": "", "stderr": text}
    except Exception as exc:
        message = _redact(str(exc), [token] if token else [])
        gh_auth = (inst or {}).get("auth") or "app"
        explained, stop = explain_failure(message, owner, name, auth=gh_auth)
        return {"exit_code": 1, "stdout": "", "stderr": explained or message, "stop": stop}
    verified: list[str] = []
    pr_url = ""
    if action == 'pr_merge':
        # _gh_merge already verifies the reviewed head and the actual target, not
        # necessarily the default branch. Do not reclassify a merged PR as open.
        pr_url = next((line for line in text.splitlines() if line.startswith('https://github.com/')), '')
    return {
        "exit_code": 0, "stdout": _redact(text, [token] if token else []), "stderr": "",
        "stop": False, "verified": verified, "pr_url": pr_url, "merged": action == "pr_merge",
    }


def _gh_list(gh_repo, state: str, limit: int = 20, head='', base='') -> str:
    lines = []
    cap = limit if 1 <= limit <= 50 else 20
    for pr in recovery.matching_pulls(gh_repo, state, head, base):
        lines.append(
            f"#{pr.number} {getattr(pr, 'title', '')} ({getattr(pr, 'state', '')}) {getattr(pr, 'html_url', '')}"
        )
        if len(lines) >= cap:
            break
    if not lines:
        return f"No {state} pull requests."
    return "\n".join(lines)


def _gh_view(gh_repo, number: str, head: str) -> str:
    if number:
        pr = gh_repo.get_pull(int(number))
    else:
        pr = _pr_for_branch(gh_repo, head)
        if pr is None:
            return f"No open pull request for {head or 'the current branch'}."
    return (
        f"#{pr.number} {pr.title}\n"
        f"state: {getattr(pr, 'state', '')} draft: {getattr(pr, 'draft', False)} "
        f"mergeable: {getattr(pr, 'mergeable_state', '')}\n"
        f"{getattr(pr.head, 'ref', '')} -> {getattr(pr.base, 'ref', '')}\n"
        f"{getattr(pr, 'html_url', '')}\n{_pr_files(pr)}"
    )


def _pr_for_branch(gh_repo, head: str):
    if not head:
        return None
    return recovery.open_pull(gh_repo, head)


def _gh_checks(gh_repo, number: int) -> str:
    pr = gh_repo.get_pull(number)
    return _check_line(gh_repo, pr)


# `gh pr checks N --watch`: wait for running checks instead of making the model poll.
# One call waits at most about 110 s, then returns the state so the model can call it again.
_CHECKS_WATCH_MAX_S = 110
_CHECKS_WATCH_EVERY_S = 10
_CHECKS_WATCH_REGISTER_S = 30  # GitHub needs a moment to register checks after a push.


_CHECKS_WATCH_FRESH_S = 60


def _head_age_s(gh_repo, number: int):
    """Seconds since the PR head was committed, or None when unknown."""
    from datetime import datetime, timezone
    try:
        when = gh_repo.get_commit(gh_repo.get_pull(number).head.sha).commit.committer.date
        if not isinstance(when, datetime):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - when).total_seconds()
    except Exception:
        return None


def _gh_checks_watch(gh_repo, number: int, *, sleep=time.sleep, clock=time.monotonic) -> str:
    start = clock()
    failures = 0
    polled = False
    while True:
        try:
            line = _check_line(gh_repo, gh_repo.get_pull(number))
            failures = 0
            polled = True
        except Exception:
            failures += 1
            if not polled or failures > 2:
                raise
            line = "Checks still running: (GitHub read failed, retrying)"
        waited = int(clock() - start)
        suffix = f" Waited {waited}s." if waited else ""
        registering = line.endswith("has no checks.") and waited < _CHECKS_WATCH_REGISTER_S
        if registering:
            # An older head with no checks has none; only a fresh push is still registering.
            age = _head_age_s(gh_repo, number)
            registering = age is None or age < _CHECKS_WATCH_FRESH_S
        if not line.startswith("Checks still running") and not registering:
            return line + suffix
        if waited + _CHECKS_WATCH_EVERY_S > _CHECKS_WATCH_MAX_S:
            return (f"{line} Still not finished after waiting {waited}s. "
                    f"Run gh pr checks {number} --watch again to keep waiting. Do not merge until checks pass.")
        sleep(_CHECKS_WATCH_EVERY_S)


def _check_line(gh_repo, pr) -> str:
    sha = getattr(getattr(pr, "head", None), "sha", "") or ""
    if not sha:
        return "No head commit."
    try:
        commit = gh_repo.get_commit(sha)
        runs = list(commit.get_check_runs())
    except Exception as exc:
        return f"Could not read checks: {exc}"
    if not runs:
        return f"PR #{pr.number} has no checks."
    failing = []
    pending = []
    for run in runs:
        conclusion = (getattr(run, "conclusion", None) or "") or ""
        status = getattr(run, "status", "") or ""
        label = getattr(run, "name", "") or "check"
        if status != "completed":
            pending.append(label)
        elif conclusion not in ("success", "neutral", "skipped"):
            failing.append(f"{label} ({conclusion or status})")
    if failing:
        return f"Checks failing: {', '.join(failing)}"
    if pending:
        return f"Checks still running: {', '.join(pending)}"
    return f"Checks passing ({len(runs)})."


def _release_status(root):
    try:
        code, out, _ = _git(root, ["status", "--porcelain=v1", "--untracked-files=normal"])
        if code == 0:
            return ("Local changes remain; inspect git status before claiming completion."
                    if out.strip() else "Local working tree clean; this does not establish branch sync.")
    except Exception:
        pass
    return "Local status unknown; verify separately."


def _pr_files(pr):
    from itertools import islice
    import json
    try:
        files = list(islice(pr.get_files(), 31))
        names = [json.dumps(f.filename, ensure_ascii=True) for f in files[:30]]
        shown = ", ".join(names)
        partial = len(files) > 30 or len(shown) > 1500
        if names:
            return "PR files (untrusted data): " + shown[:1500] + (" [partial list]" if partial else "")
    except Exception:
        pass
    return "PR file list unavailable; verify separately."


def pr_merge_preview(user_id: str, owner: str, repo_name: str, number: int, *, snapshot=None) -> tuple[str, str]:
    """(block_reason, summary). block_reason set means do not show an approve button."""
    gh_repo, _inst, _token, err = open_github_repo(user_id, owner, repo_name)
    if err or gh_repo is None:
        return err or "Could not open the GitHub repository.", ""
    try:
        pr = gh_repo.get_pull(int(number))
    except Exception as exc:
        return f"Could not read pull request #{number}: {exc}", ""
    if getattr(pr, 'merged', False) or getattr(pr, 'state', 'open') != 'open':
        return 'PR already merged or closed. Verify the target history; do not merge again.', ''
    if getattr(pr, "draft", False):
        return f"Pull request #{number} is a draft. Run gh pr ready {number} first.", ""
    state = (getattr(pr, "mergeable_state", None) or "") or ""
    mergeable = getattr(pr, "mergeable", None)
    if mergeable is False or state == "dirty":
        return f"Pull request #{number} has merge conflicts.", ""
    if state == "blocked":
        return f"Pull request #{number} is blocked by failing checks or reviews.", ""
    checks = _check_line(gh_repo, pr)
    if checks.startswith(("Checks failing", "Checks still running", "Could not read checks")):
        return checks, ""
    base = getattr(getattr(pr, "base", None), "ref", "") or ""
    sha = getattr(getattr(pr, "head", None), "sha", "") or ""
    if not recovery.full_sha(sha) or not base:
        return "Cannot verify PR head and target. Refresh before merging.", ""
    if snapshot is not None:
        snapshot["reviewed_pr"] = (number, sha, base)
    return "", f"PR #{number} at {sha[:12]} into {base}. {checks}\n{_pr_files(pr)}"


def _gh_ready(gh_repo, number: int) -> str:
    pr = gh_repo.get_pull(number)
    requester = getattr(pr, "_requester", None)
    base = getattr(pr, "base", None)
    repo_obj = getattr(base, "repo", None)
    owner = getattr(getattr(repo_obj, "owner", None), "login", "") if repo_obj is not None else ""
    name = getattr(repo_obj, "name", "") if repo_obj is not None else ""
    if requester is None or not owner or not name:
        raise RuntimeError("Could not mark the pull request ready.")
    requester.requestJsonAndCheck("POST", f"/repos/{owner}/{name}/pulls/{number}/ready_for_review")
    return f"Pull request #{number} is ready: {getattr(pr, 'html_url', '')}"


def _gh_merge(gh_repo, number: int, flags: dict, reviewed_pr=None) -> str:
    if flags.get("--squash"):
        method = "squash"
    elif flags.get("--rebase"):
        method = "rebase"
    else:
        method = "merge"
    pr = gh_repo.get_pull(number)
    if getattr(pr, "draft", False):
        raise RuntimeError(f"Pull request #{number} is a draft. Run gh pr ready {number} first.")
    state = (getattr(pr, "mergeable_state", None) or "") or ""
    if getattr(pr, "mergeable", None) is False or state in ("dirty", "blocked"):
        raise RuntimeError(f"Pull request #{number} is not mergeable ({state or 'unknown'}).")
    checks = _check_line(gh_repo, pr)
    if checks.startswith(("Checks failing", "Checks still running", "Could not read checks", "No head commit")):
        if checks.startswith("Checks still running"):
            checks += f" Wait with gh pr checks {number} --watch, then merge."
        raise RuntimeError(checks)
    head_sha = getattr(getattr(pr, "head", None), "sha", "")
    base = getattr(getattr(pr, "base", None), "ref", "")
    if not recovery.full_sha(head_sha) or not base or (reviewed_pr and reviewed_pr != (number, head_sha, base)):
        raise RuntimeError("PR head or target changed or unavailable. Review again before merging.")
    if getattr(pr, 'merged', False) or getattr(pr, 'state', 'open') != 'open':
        raise RuntimeError('This PR is already merged. Verify target history; do not merge again.')
    try:
        result = pr.merge(merge_method=method, sha=head_sha)
    except Exception:
        # Never repeat the mutation after a lost response.
        observed = gh_repo.get_pull(number)
        if not (observed.merged is True and observed.head.sha == head_sha and observed.base.ref == base):
            raise RuntimeError('Merge not confirmed. Check PR status before retrying.') from None
        return (f'PR #{number} is merged on GitHub. Verify {base} history and contents before release. '
                'Do not repeat the merge.')
    if getattr(result, "merged", None) is not True:
        raise RuntimeError("GitHub did not confirm the merge. Check PR status before retrying.")
    sha = getattr(result, "sha", "") or ""
    url = getattr(pr, "html_url", "")
    verification = f"Target {base} not independently verified; inspect its history before release."
    if sha:
        try:
            tip = gh_repo.get_branch(base).commit.sha
            if recovery.full_sha(sha) and tip == sha:
                verification = f"Verified target {base} at merge commit {sha}."
        except Exception:
            pass  # The merge already happened. Never suggest retrying it on a read failure.
    return (
        f"Merged pull request #{number} with {method}. {sha}\n{url}\n{verification}\n"
        "To update the local default branch, run git switch <default> and then git pull --ff-only."
    )


def _branch_pushed(root: str, branch: str, token: str) -> str:
    env = build_child_env(root, network_token=token)
    try:
        code, out, err = _run_argv(
            [_git_bin(), "ls-remote", "--heads", "origin", branch],
            root, env, _NETWORK_TIMEOUT,
        )
    finally:
        _cleanup_env(env)
    if code != 0:
        return _redact(err.strip() or "Could not check whether the branch is on origin.", [token] if token else [])
    wanted = f"refs/heads/{branch}"
    found = any(line.split()[-1] == wanted for line in (out or "").splitlines() if line.split())
    if not found:
        return f"Push {branch} before opening a pull request."
    return ""


def format_git_result(command: str, out: dict) -> str:
    from services.cli_output import GIT_HINTS, bound_streams
    from services.limits import LOCAL_OUTPUT_MAX_CHARS
    bound_streams(out, LOCAL_OUTPUT_MAX_CHARS, GIT_HINTS)
    return (
        f"git exit {out.get('exit_code')}\n"
        f"command: {command}\n"
        f"stdout:\n{out.get('stdout') or ''}\n"
        f"stderr:\n{out.get('stderr') or ''}"
    )


def _repo_for(session_id: str, user_id: str):
    try:
        from services.repo_tools import session_repo
        repo = session_repo(session_id)
    except Exception as exc:
        return None, f"Repo tool failed: {exc}"
    if not repo:
        return None, "This chat has no open folder."
    if user_id and repo.get("user_id") and repo["user_id"] != user_id:
        return None, "This folder belongs to a different account."
    return repo, ""


def _audit(dlog, **kwargs) -> None:
    if dlog is None:
        return
    try:
        dlog("git_cli_run", **kwargs)
    except Exception:
        return


async def wait_git_decision(command: str, level: str, client_inbox, timeout: float | None = None) -> dict:
    """Wait for approve, edit, or reject.

    approve returns the server-stored command. The string on the client
    message is ignored. A merge card ignores edit.
    """
    if client_inbox is None:
        return {"action": "no_inbox", "command": ""}
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass
    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return {"action": "no_inbox", "command": ""}
        msg = await poll_client_message(client_inbox, deadline)
        if not isinstance(msg, dict) or msg.get("type") != "git_cli_response":
            continue
        action = str(msg.get("action") or "").lower()
        if action == "reject":
            return {"action": "reject", "command": ""}
        if action == "approve":
            return {"action": "approve", "command": command}
        if action == "edit":
            if level == "merge":
                return {"action": "merge_edit", "command": command}
            edited = str(msg.get("command") or "").strip()
            return {"action": "edit", "command": edited or command}
    return {"action": "timeout", "command": ""}


async def _after_decision(state: dict, client_inbox, timeout: float | None, root: str, head: str, default: str) -> dict:
    decision = await wait_git_decision(state["command"], state.get("level") or "", client_inbox, timeout=timeout)
    action = decision["action"]
    if action == "no_inbox":
        return {**state, "needs_approval": False, "run": False, "note": NO_INBOX_NOTE}
    if action == "reject":
        return {**state, "needs_approval": False, "run": False, "note": REJECT_NOTE}
    if action == "timeout":
        return {**state, "needs_approval": False, "run": False, "note": TIMEOUT_NOTE}
    if action == "merge_edit":
        return {**state, "needs_approval": False, "run": False, "note": MERGE_EDIT_NOTE}
    if action == "approve":
        return {**state, "needs_approval": False, "run": True, "note": ""}
    edited = begin_git_call(
        decision["command"], "", 0,
        root=root, head_branch=head, default_branch=default,
    )
    if state.get('action') == 'publish' or edited.get('action') == 'publish':
        return {**state, 'needs_approval': False, 'run': False,
                'note': 'Changed publish command. Start a fresh review before publishing.'}
    edited["mode"] = state.get("mode") or "edit"
    if edited["note"] and not edited["run"] and not edited["needs_approval"]:
        return edited
    if (state.get("level") == "merge") or level_is_worse(state.get("level") or "", edited.get("level") or ""):
        edited["needs_approval"] = True
        edited["run"] = False
        edited["note"] = ""
        return edited
    edited["needs_approval"] = False
    edited["run"] = True
    edited["note"] = ""
    return edited


def _apply_merge_preview(state: dict, user_id: str, repo: dict | None, root: str) -> dict:
    if state.get("action") != "pr_merge" and "pr merge" not in (state.get("command") or ""):
        return state
    if state.get("note"):
        return state
    number = state.get("target") or ""
    if not str(number).isdigit():
        return state
    owner, name = _github_coords(root, repo)
    if not owner or not name:
        return {**state, "run": False, "needs_approval": False, "note": "This folder is not linked to a GitHub repository."}
    snapshot = {}
    reason, summary = pr_merge_preview(user_id, owner, name, int(number), snapshot=snapshot)
    if not reason and state.get("reviewed_pr") and state["reviewed_pr"] != snapshot.get("reviewed_pr"):
        reason = "PR head or target changed since approval. Review and approve again."
    if reason:
        return {**state, "run": False, "needs_approval": False, "note": reason}
    if summary:
        state = {**state, **snapshot, "summary": summary + "\n" + _release_status(root)}
    return state


def _done(state: dict, *, run: bool, note: str, stop: bool = False, branch: str = "", waited_s: float = 0, **extra) -> dict:
    payload = {
        "type": "git_done",
        "run": run,
        "counted": bool(extra.pop("counted", False)),
        "note": note,
        "command": state.get("command") or "",
        "level": state.get("level") or "",
        "title": state.get("title") or "",
        "target": state.get("target") or "",
        "summary": state.get("summary") or "",
        "stop": stop,
        "steps": extra.pop("steps", []),
        "verified": extra.pop("verified", []),
        "waited_s": round(float(waited_s or 0), 3),
        "pr_url": extra.pop("pr_url", ""),
        "commit": extra.pop("commit", ""),
        "branch": branch or state.get("target") or "",
        "next": extra.pop("next", ""),
        "fix_url": extra.pop("fix_url", ""),
        "ok": bool(extra.pop("ok", False)),
        "detail": extra.pop("detail", ""),
    }
    payload.update(extra)
    return payload


def _outcome_next(out: dict, ok: bool) -> str:
    if ok and out.get('merged'):
        return 'Merge confirmed. Verify target contents before publishing.'
    if ok and out.get("pr_url"):
        return "Review the pull request. Say merge it when you want it on the default branch."
    if ok:
        return ""
    if out.get("stop"):
        return (out.get("stderr") or "Fix the GitHub App access, then ask again.").strip()
    if out.get('commit'):
        return 'Local commit preserved. Check GitHub again before repeating any write.'
    return "The step that failed is listed above. Fix that and ask again."


def _audit_refused(dlog, *, session_id: str, command: str, reason: str, detail: str = "") -> None:
    if dlog is None:
        return
    try:
        dlog("git_cli_refused", session_id=session_id or "", command=(command or "")[:180], reason=reason,
             detail=(detail or "")[:160])
    except Exception:
        return


def _pr_needs_push(root: str, user_id: str, repo: dict | None, state: dict, head: str, default: str) -> str:
    _pos, flags, _err = _gh_flags(_argv(state['command'])[3:])
    branch = (flags.get("--head") or head or "").strip()
    if not branch or branch == (flags.get("--base") or default):
        return ""
    url = _origin_url(root)
    file_remote = os.environ.get("GIT_AGENT_ALLOW_FILE_REMOTE") == "1" and (
        url.startswith("/") or url.startswith("file://")
    )
    if file_remote:
        return _branch_pushed(root, branch, "")
    if "github.com" not in (url or ""):
        return ""
    owner, name = _github_coords(root, repo)
    if not owner or not name:
        return ""
    _gh_repo, _inst, token, err = open_github_repo(user_id, owner, name)
    if err or not token:
        return err or "Could not check whether the branch is on GitHub."
    if remote_allowed(url, user_id, repo):
        return 'The remote does not match the linked repository.'
    local = _git(root, ['rev-parse', 'HEAD'])[1].strip()
    if branch != head or not recovery.full_sha(local) or recovery.remote_tip(_gh_repo, branch) != local:
        return 'Cannot confirm this exact branch and commit. Check git release-status before opening a PR.'
    return ''


async def resolve_git_call(
    command: str,
    mode: str,
    calls_so_far: int,
    client_inbox,
    user_id: str = "",
    dlog=None,
    session_id: str = "",
    timeout: float | None = None,
    pending_edits: bool = False,
):
    """Yield SSE payloads, then one ``git_done`` dict.

    The caller yields every event except ``git_done``. Read and local
    commands do not wait. Ask and Plan never open an approval card.
    """
    repo, repo_err = _repo_for(session_id, user_id)
    root = (repo or {}).get("root_path") or ""
    if repo_err and not root:
        yield {
            "type": "git_done", "run": False, "counted": False, "note": repo_err,
            "command": command, "level": "", "title": "", "target": "", "summary": "",
        }
        return
    head = _head_branch(root)
    default = _default_branch(root, repo)
    state = begin_git_call(
        command, mode, calls_so_far,
        root=root, head_branch=head, default_branch=default,
    )
    def pending_release(candidate):
        return pending_edits and not candidate.get("note") and candidate.get("action") in {
            "commit", "push", "publish", "pr_create", "pr_ready", "pr_merge", "sync",
        }

    pending_note = ("Not run: this turn has unapplied edits. Finish presenting the diff for Apply. "
                    "After application verify the working tree and resume the requested release. Do not retry now.")
    if pending_release(state):
        yield _done(state, run=False, note=pending_note, branch=head)
        return
    state = _apply_merge_preview(state, user_id, repo, root)
    label = _repo_label(root, repo)
    if state.get("action") == "push" and state.get("title"):
        state["title"] = f"{state['title']} to {label}"
    elif state.get("action") == "pr_create":
        state["title"] = f"Open a pull request on {label}"
    elif state.get("action") == "publish" and state.get("needs_approval"):
        state["title"] = f"Publish {state.get('target') or 'branch'} on {label}"
        try:
            candidate = await asyncio.to_thread(
                _publish_candidate, root, state['command'], default, user_id, session_id or '', repo,
            )
            state['summary'] = publish_preview(candidate)
        except (OSError, CandidateError) as exc:
            yield _done(state, run=False, note=str(exc), stop=True, branch=head)
            return
    elif state.get("action") == "sync" and not state.get("note"):
        state["title"] = f"Sync {label} with GitHub"
        state["summary"] = sync_preview(root, head, default)
    elif state.get("action") in ("discard", "restore_files") and not state.get("note"):
        summary, nothing = restore_preview(root, state["command"])
        state["summary"] = summary
        if nothing and state.get("needs_approval"):
            # Nothing to overwrite, so there is nothing to approve.
            state["needs_approval"] = False
            state["run"] = True
    origin = _origin_url(root) if root else ""
    if state.get("run") or state.get("needs_approval"):
        if "github.com" in origin and state.get("action") in ("push", "pr_create", "pr_ready", "pr_merge", "publish"):
            report = git_readiness(root, user_id, repo, session_id)
            blocked = readiness_block(state.get("action") or "", report)
            if blocked:
                _audit_refused(dlog, session_id=session_id, command=(state.get("command") or "")[:180], reason="readiness")
                yield {
                    "type": "git_result", "action": state.get("action"), "ok": False, "branch": head, "pr_url": "",
                    "commit": "", "fix_url": report.get("fix_url") or "", "next": blocked,
                    "steps": [], "verified": [],
                }
                yield _done(state, run=False, note=blocked, stop=True, fix_url=report.get("fix_url") or "", branch=head, next=blocked, detail=blocked)
                return
        if state.get("action") == "pr_create":
            missing = _pr_needs_push(root, user_id, repo, state, head, default)
            if missing:
                _audit_refused(dlog, session_id=session_id, command=(state.get("command") or "")[:180], reason="not_pushed")
                yield {
                    "type": "git_result", "action": state.get("action"), "ok": False, "branch": head, "pr_url": "",
                    "commit": "", "fix_url": "", "next": missing, "steps": [], "verified": [],
                }
                yield _done(state, run=False, note=missing, stop=False, branch=head, next=missing, detail=missing)
                return
    if state["needs_approval"] and client_inbox is None:
        yield {
            "type": "git_done", "run": False, "counted": False, "note": NO_INBOX_NOTE,
            "command": state["command"], "level": state["level"], "title": state["title"],
            "target": state["target"], "summary": state.get("summary") or "",
        }
        return
    def write_identity(current):
        return (_publish_context(user_id, session_id, current), _origin_url(root), _head_branch(root),
                _git(root, ['rev-parse', '--verify', 'HEAD'])[1].strip(), _default_branch(root, current))

    reviewed = write_identity(repo) if state.get('needs_approval') and state.get('action') in (
        'push', 'pr_create', 'pr_ready', 'pr_merge') else None
    if reviewed and state.get('action') in ('push', 'pr_create'):
        state['summary'] = (state.get('summary') or '') + f'\nCurrent local commit: {reviewed[3]}'
    cards = 0
    waited = 0.0
    while state.get("needs_approval"):
        cards += 1
        if cards > _MAX_APPROVAL_CARDS:
            yield {
                "type": "git_done", "run": False, "counted": False, "note": REJECT_NOTE,
                "command": state["command"], "level": state["level"], "title": state["title"],
                "target": state["target"], "summary": state.get("summary") or "",
            }
            return
        yield {
            "type": "git_approval_needed",
            "command": state["command"],
            "level": state["level"],
            "title": state["title"],
            "target": state["target"],
            "summary": state.get("summary") or "",
        }
        _wait_t0 = time.perf_counter()
        state = await _after_decision(state, client_inbox, timeout, root, head, default)
        waited += time.perf_counter() - _wait_t0
        if pending_release(state):
            yield _done(state, run=False, note=pending_note, branch=head, waited_s=waited)
            return
        state = _apply_merge_preview(state, user_id, repo, root)
    if not state["run"]:
        _note_text = state.get("note") or ""
        if "timed out" in _note_text:
            reason = "timeout"
        elif _note_text == REJECT_NOTE or "rejected" in _note_text.lower():
            reason = "rejected"
        else:
            reason = "refused"
        _audit_refused(dlog, session_id=session_id, command=(state.get("command") or "")[:180], reason=reason,
                       detail=str(state.get("note") or ""))
        yield _done(state, run=False, note=state["note"], stop=False, branch=head, waited_s=waited)
        return
    if state.get('action') in ('push', 'pr_create', 'pr_ready', 'pr_merge'):
        current, err = _repo_for(session_id, user_id)
        if err or not reviewed or reviewed != write_identity(current) or reviewed[2] != head:
            yield _done(state, run=False, note='Repository, branch or commit changed. Review again.', stop=True, branch=head)
            return
    if state.get('action') == 'publish':
        current, err = _repo_for(session_id, user_id)
        if err or _publish_context(user_id, session_id or '', current) != candidate.context:
            yield _done(state, run=False, note='Repository changed. Review again.', stop=True, branch=head)
            return
    shown = " ".join((state["command"] or "").split())
    yield {"type": "progress", "content": f"Running {shown[:120] or 'git'}..."}
    started = time.perf_counter()
    streamed_steps = False
    composite = _COMPOSITE_RUNNERS.get(state.get("action") or "")
    if composite is not None:
        import queue as _queue
        step_q: _queue.Queue = _queue.Queue()

        def _on_step(step, _q=step_q):
            _q.put(dict(step))

        task = asyncio.create_task(asyncio.to_thread(
            composite, state["command"],
            root=root, user_id=user_id, session_id=session_id or "", repo=repo,
            head_branch=head, default_branch=default, on_step=_on_step,
            **({'candidate': candidate} if state.get('action') == 'publish' else {}),
        ))
        while not task.done() or not step_q.empty():
            try:
                step = step_q.get_nowait()
            except _queue.Empty:
                await asyncio.sleep(0.05)
                continue
            streamed_steps = True
            yield {"type": "git_step", **step}
        try:
            out = task.result()
        except Exception as exc:
            out = {"exit_code": 1, "stdout": "", "stderr": str(exc), "stop": True, "steps": []}
    else:
        out = await asyncio.to_thread(
            run_git_cli, state["command"],
            root=root, user_id=user_id, session_id=session_id or "", repo=repo,
            head_branch=head, default_branch=default,
            **({"reviewed_pr": state["reviewed_pr"]} if state.get("reviewed_pr") else {}),
        )
    _audit(
        dlog,
        session_id=session_id,
        command=(state["command"] or "")[:180],
        level=state["level"],
        mode=(mode or ""),
        exit=out.get("exit_code"),
        transport_exit=out.get('transport_exit', next((s.get('transport_exit') for s in out.get('steps', []) if s.get('name') == 'push'), None)),
        stdout_len=len(out.get("stdout") or ""),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    repeat = _note_repeat(session_id or "", state["command"], out.get("exit_code") not in (0, None))
    if repeat:
        out["stderr"] = ((out.get("stderr") or "") + "\n" + repeat).strip()
        out["stop"] = True
    text = format_git_result(state["command"], out)
    if out.get("stop"):
        text = text + "\n" + MODEL_STOP_NOTE
    if _ask_plan(mode) and calls_so_far + 1 >= _ASK_PLAN_MAX:
        text = text + "\n" + ASK_PLAN_STOP_NOTE
    if not streamed_steps:
        for step in out.get("steps") or []:
            yield {"type": "git_step", **step}
    yield {
        "type": "git_cli",
        "command": state["command"],
        "stdout": out.get("stdout") or "",
        "stderr": out.get("stderr") or "",
        "exit_code": out.get("exit_code"),
        "level": state["level"],
        "title": state["title"],
        "target": state["target"],
        "summary": state.get("summary") or "",
    }
    ok = out.get("exit_code") in (0, None) and not out.get("stop")
    nxt = _outcome_next(out, ok)
    now_on = out.get("branch") or head
    done = _done(
        state, run=True, counted=True, note=text, stop=bool(out.get("stop")),
        branch=now_on, waited_s=waited, ok=ok, next=nxt,
        steps=out.get("steps") or [], verified=out.get("verified") or [],
        pr_url=out.get("pr_url") or "", commit=out.get("commit") or "",
        detail=(out.get("stderr") or out.get("stdout") or "")[:400],
    )
    done["out"] = out
    if (
        state.get("action") in ("publish", "push", "pr_create", "pr_merge", "pr_ready")
        or out.get("steps")
        or not ok
    ):
        yield {
            "type": "git_result", "action": state.get("action"),
            "ok": ok,
            "branch": now_on,
            "pr_url": out.get("pr_url") or "",
            "commit": out.get("commit") or "",
            "fix_url": "",
            "next": nxt,
            "steps": out.get("steps") or [],
            "verified": out.get("verified") or [],
            "markdown": render_git_outcome([done]),
        }
    yield done
