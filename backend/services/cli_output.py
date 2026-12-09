"""Command output is complete or not shown. No partial text is ever returned."""
from __future__ import annotations

LOCAL_HINTS = "pgrep -lf NAME, ps -p PID, rg -n TERM PATH, head -n 50 FILE"
GIT_HINTS = "git status --short, git diff --stat, git log --oneline -n 20, git show --stat REV"
AWS_HINTS = "aws ... --query '...', --max-items 50, --output text"

_OLD_NOTE = "[output truncated"


def fit_output(text: str, cap: int) -> tuple[str, bool]:
    body = text or ""
    if len(body) <= cap:
        return body, True
    return "", False


def refusal(chars: int, cap: int, hints: str) -> str:
    return (
        f"Output not shown: {chars} characters is over the limit of {cap}. "
        "Partial output can mislead, so none is shown. "
        f"Run a narrower command: {hints}."
    )


def unquoted_metachar(command: str, forbidden: str = ";|&`$<>") -> str | None:
    """First shell metacharacter that is not hidden by quotes, or None.

    Single quotes hide every character. Double quotes hide | ; & < > but not
    $ or a backtick. A backslash escapes the next character.
    """
    text = command or ""
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if quote == '"':
            if ch == '"':
                quote = ""
            elif ch in ("$", "`"):
                return ch
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch in forbidden:
            return ch
        i += 1
    return None


def quote_rejection(ch: str) -> str:
    return (
        f"Unquoted `{ch}` found. Commands run without a shell. "
        "Put it inside quotes, for example 'a|b', or run one program. "
        "There is no limit on how many commands you run across turns."
    )


def bound_streams(out: dict, cap: int, hints: str) -> dict:
    """Replace over-cap or already-cut output with a refusal. Mutates out."""
    if out.get("incomplete_reason"):
        return out
    stdout = out.get("stdout") or ""
    stderr = out.get("stderr") or ""
    files = out.get("files") or []
    file_chars = 0
    for item in files:
        if isinstance(item, dict):
            file_chars += len(item.get("content") or "")
    total = len(stdout) + len(stderr) + file_chars
    old = bool(out.get("truncated")) or _OLD_NOTE in stdout or _OLD_NOTE in stderr
    over = total > cap or file_chars > cap
    if old or over:
        shown = total or len(stdout)
        out["stdout"] = ""
        out["stderr"] = refusal(shown, cap, hints)
        out["files"] = []
        out["complete"] = False
        out["incomplete_reason"] = "old_helper" if old else "over_cap"
        return out
    out["complete"] = True
    out["incomplete_reason"] = ""
    return out
