"""Files on this Mac outside the open folder: naming, approval and staging.

Everything here is local Mac app only. A file is read or edited only after the
user approved it in that chat, and it is saved through the same review and
Apply path as a project file.
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from pathlib import Path

from database import get_db_ctx, _dlog

_HISTORY_NAMES = frozenset({
    ".bash_history", ".zsh_history", ".zhistory", ".sh_history", ".history",
    ".python_history", ".psql_history", ".mysql_history", ".sqlite_history",
    ".node_repl_history", ".irb_history", "fish_history",
})
_SECRET_NAMES = _HISTORY_NAMES | {".netrc", ".git-credentials", "cookies", "cookies.binarycookies"}
_SECRET_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".zsh_sessions", ".bash_sessions"})
_SECRET_RUNS = (
    ("/.config/gh",), ("/.config/git/credentials",), ("/.docker/config.json",),
    ("/library/keychains",), ("/library/cookies",), ("/library/mail",), ("/library/messages",),
    ("/library/safari",), ("/library/containers/com.apple.safari",),
    ("/library/application support/google/chrome",), ("/library/application support/chromium",),
    ("/library/application support/bravesoftware",), ("/library/application support/microsoft edge",),
    ("/library/application support/firefox",), ("/library/application support/arc",),
)
_SYSTEM_ROOTS = ("/System", "/bin", "/sbin", "/usr")

SECRET_WARNING = (
    "This file can hold passwords or keys. Its contents are sent to the model provider "
    "(for a cloud model) and are stored in this chat."
)


class Refused(ValueError):
    """The file cannot be used. The message is safe to show."""


def _on_mac() -> bool:
    return sys.platform == "darwin"


def enabled(*, force: bool = False) -> bool:
    """Local Mac app with the local tool on. Hosted and Docker are unchanged.

    ``force`` is for offline replies, which offer commands without the setting.
    """
    try:
        from database import USE_POSTGRES
        if USE_POSTGRES or not _on_mac():
            return False
        if force:
            return True
        from services.local_exec import local_agent_enabled
        return local_agent_enabled()
    except Exception:
        return False


def _home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _within(path: str, root: str) -> bool:
    path, root = path.casefold(), root.casefold().rstrip("/")
    return path == root or path.startswith(root + "/")


def is_outside_name(name: str) -> bool:
    """A chat file name that points outside any project: ``~/...`` or absolute."""
    return (name or "").startswith(("~", "/"))


def display_name(path: str) -> str:
    home = _home()
    if path != home and path.startswith(home + os.sep):
        return "~/" + path[len(home) + 1:]
    return path


def canonical(name: str, root: str = "") -> str:
    """The real absolute path ``name`` means outside the open folder, or "".

    With a folder open only ``~`` and absolute names can mean an outside file.
    With none, a bare name also does when that file exists in the home folder.
    """
    text = (name or "").strip()
    if not text or "\x00" in text or "\n" in text:
        return ""
    if text == "~" or text.startswith("~/"):
        full = os.path.expanduser(text)
    elif os.path.isabs(text):
        full = text
    elif text.startswith("~"):
        return ""
    elif not root and "/" not in text and text not in (".", ".."):
        full = os.path.join(_home(), text)
        if not os.path.isfile(full):
            return ""
    else:
        return ""
    real = os.path.realpath(full)
    if root and _within(real, os.path.realpath(root)):
        return ""
    return real


def is_own_data(path: str) -> bool:
    """SurgicalAI's own database and tokens. Never read or edited."""
    real = os.path.realpath(os.path.expanduser(path or ""))
    home = _home()
    roots = [os.path.join(home, ".surgicalai")]
    try:
        from database import DB_DIR, USE_POSTGRES
        if not USE_POSTGRES:
            roots.append(os.path.realpath(str(DB_DIR)))
        from services.local_exec import _token_path
        roots.append(os.path.realpath(str(_token_path().parent)))
    except Exception:
        pass
    # A token file kept directly in home must not make all of home off limits.
    if any(root.casefold() != home.casefold() and _within(real, root) for root in roots):
        return True
    support = os.path.join(home, "Library", "Application Support").casefold() + "/"
    folded = real.casefold()
    return folded.startswith(support) and folded[len(support):].startswith("surgicalai")


def is_system_path(path: str) -> bool:
    """macOS-protected folders. They cannot be changed, even with the password."""
    real = os.path.realpath(path or "")
    if _within(real, "/usr/local"):
        return False
    return any(_within(real, root) for root in _SYSTEM_ROOTS)


def is_secret(*paths: str) -> bool:
    """True when any spelling of the file looks like it holds credentials."""
    for path in paths:
        if not path:
            continue
        text = str(path).replace("\\", "/").casefold().rstrip("/")
        if not text.startswith("/"):
            text = "/" + text
        parts = [part for part in text.split("/") if part]
        if not parts:
            continue
        name = parts[-1]
        if name in _SECRET_NAMES or name.endswith((".pem", ".key")) or name.startswith(".env"):
            return True
        if any(part in _SECRET_DIRS for part in parts):
            return True
        if any(run[0] + "/" in text + "/" for run in _SECRET_RUNS):
            return True
    return False


def _broad_folders() -> set:
    home = _home()
    names = ("", ".config", "Library", "Desktop", "Documents", "Downloads")
    broad = {os.path.join(home, name).rstrip("/").casefold() for name in names}
    for path in ("/", "/etc", "/private", "/private/etc", "/tmp", "/private/tmp", "/Users",
                 "/var", "/private/var", "/Volumes", "/opt", "/Library", "/Applications"):
        broad.add(path.casefold())
        broad.add(os.path.realpath(path).casefold())
    return broad


def scope_for(path: str, *requested: str) -> tuple[str, str]:
    """What one approval covers: ``(path, "file" | "dir")``."""
    if is_secret(path, *requested):
        return path, "file"
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if folder.casefold() in _broad_folders():
        return path, "file"
    return folder, "dir"


def _real_session(session_id: str) -> str:
    return (session_id or "").strip()


def list_grants(session_id: str) -> list:
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT path, kind, created_at FROM session_path_grants WHERE session_id = ? "
            "ORDER BY created_at, path",
            (_real_session(session_id),),
        ).fetchall()
    return [
        {"path": row["path"], "name": display_name(row["path"]), "kind": row["kind"],
         "created_at": str(row["created_at"] or "")}
        for row in rows
    ]


def covered(session_id: str, path: str, *requested: str) -> bool:
    if not _real_session(session_id) or not path or is_own_data(path):
        return False
    secret = is_secret(path, *requested)
    for grant in list_grants(session_id):
        if grant["path"] == path:
            return True
        if not secret and grant["kind"] == "dir" and _within(path, grant["path"]):
            return True
    return False


def add_grant(session_id: str, user_id: str, path: str, kind: str) -> None:
    with get_db_ctx() as conn:
        conn.execute(
            "DELETE FROM session_path_grants WHERE session_id = ? AND path = ?",
            (session_id, path),
        )
        conn.execute(
            "INSERT INTO session_path_grants (session_id, user_id, path, kind) VALUES (?, ?, ?, ?)",
            (session_id, user_id or "", path, kind),
        )
        conn.commit()
    _dlog("outside_access_granted", session_id=session_id, kind=kind)


def revoke(session_id: str, path: str) -> bool:
    with get_db_ctx() as conn:
        done = conn.execute(
            "DELETE FROM session_path_grants WHERE session_id = ? AND path = ?",
            (session_id, path),
        )
        conn.commit()
    return done.rowcount > 0


def mark_if_secret(session_id: str, *paths: str) -> bool:
    """Keep this chat's file text out of the debug log once a secret file is involved."""
    if not is_secret(*paths):
        return False
    import debug_events
    debug_events.mark_secret_session(session_id)
    return True


def eligible(path: str) -> str:
    """"" when the file can be loaded into a chat, else the reason."""
    from services.repo_apply import STAGE_MAX_BYTES
    if not path:
        return "No such file."
    if is_own_data(path):
        return "SurgicalAI's own data and tokens cannot be opened or edited."
    if os.path.isdir(path):
        return "That is a folder, not a file."
    if not os.path.exists(path):
        return ""
    if not os.path.isfile(path):
        return "That is not a regular file."
    try:
        if os.path.getsize(path) > STAGE_MAX_BYTES:
            return "File is over 1MB."
        from services.folder_write import read_text
        read_text(Path(path))
    except PermissionError:
        return "macOS does not let this account read that file."
    except (OSError, ValueError):
        return "Cannot safely load this file as UTF-8 text."
    return ""


def stage_outside_file(session_id: str, user_id: str, path: str) -> dict:
    """Copy one approved outside file into the chat. Does not write to disk."""
    from services.folder_write import read_text
    from services.repo_apply import content_sha, _count_symbols, _language

    if not covered(session_id, path):
        raise Refused("That file has not been approved for this chat.")
    problem = eligible(path)
    if problem:
        raise Refused(problem)
    if not os.path.isfile(path):
        raise Refused("No such file.")
    mark_if_secret(session_id, path)
    try:
        text = read_text(Path(path))
    except (OSError, ValueError):
        raise Refused("Cannot safely load this file as UTF-8 text.")
    name = display_name(path)
    sha = content_sha(text)
    language = _language(name)
    lines = len(text.splitlines())
    symbols = _count_symbols(text, name)
    with get_db_ctx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id, edited, content, outside_path, base_sha, lines, symbol_count "
            "FROM session_files WHERE session_id = ? AND filename = ?",
            (session_id, name),
        ).fetchone()
        if existing:
            file_id = existing["id"]
            kept = existing["content"] or ""
            base = existing["base_sha"] or ""
            if existing["outside_path"] != path:
                raise Refused("A different chat file already uses this name.")
            if (kept != text and content_sha(kept) != base) or (existing["edited"] and kept == text and base == sha):
                return {"id": file_id, "filename": name, "content": kept, "base_sha": base,
                        "kept_edits": True, "outside_path": path}
            conn.execute(
                "UPDATE session_files SET content = ?, language = ?, lines = ?, symbol_count = ?, "
                "base_sha = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND session_id = ?",
                (text, language, lines, symbols, sha, file_id, session_id),
            )
            if kept != text:
                from routers.session_files import _snapshot_version
                _snapshot_version(conn, session_id, file_id, kept, existing["lines"],
                                  existing["symbol_count"], label="Before reload from disk")
        else:
            file_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO session_files
                   (id, session_id, filename, content, language, lines, symbol_count,
                    file_type, origin, outside_path, base_sha, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'code', 'uploaded', ?, ?, CURRENT_TIMESTAMP)""",
                (file_id, session_id, name, text, language, lines, symbols, path, sha),
            )
        conn.commit()
    _dlog("outside_file_staged", session_id=session_id, filename=name)
    return {"id": file_id, "filename": name, "content": text, "base_sha": sha,
            "kept_edits": False, "outside_path": path}


def _access_card(path: str, secret: bool, listing: bool) -> dict:
    name = display_name(path)
    grant, kind = (path, "file") if secret else scope_for(path)
    if secret:
        title, summary = "Protected file", SECRET_WARNING + "\nApproval covers this one file, in this chat."
    else:
        title = "List a folder outside the open folder" if listing else "Access a file outside the open folder"
        covers = f"everything in {display_name(grant)}" if kind == "dir" else "this file only"
        summary = f"Approval covers {covers}, in this chat. Changes are shown for review before saving."
    return {
        "type": "local_approval_needed",
        "action": "access",
        "command": name,
        "path": name,
        "level": "protected" if secret else "access",
        "title": title,
        "target": name,
        "summary": summary,
        "cwd": "",
        "allow_always": False,
        "allow_edit": False,
    }


async def request_access(session_id: str, user_id: str, path: str, client_inbox,
                         timeout: float | None = None, *, requested: str = ""):
    """Yield the card when one is needed, then ``{"type": "access_done", ...}``."""
    from services.local_exec import (
        NO_INBOX_NOTE, REJECT_NOTE, SKIP_NOTE, TIMEOUT_NOTE, wait_local_decision,
    )

    done = {"type": "access_done", "granted": False, "note": "", "path": path}
    if is_own_data(path):
        yield {**done, "note": "SurgicalAI's own data and tokens cannot be opened or edited."}
        return
    secret = mark_if_secret(session_id, path, requested)
    if covered(session_id, path, requested):
        yield {**done, "granted": True}
        return
    if client_inbox is None or not session_id:
        yield {**done, "note": NO_INBOX_NOTE}
        return
    yield _access_card(path, secret, os.path.isdir(path))
    decision = await wait_local_decision(display_name(path), client_inbox, timeout=timeout)
    action = decision["action"]
    if action != "approve":
        note = {"reject": REJECT_NOTE, "skip": SKIP_NOTE, "timeout": TIMEOUT_NOTE}.get(action, NO_INBOX_NOTE)
        yield {**done, "note": note, "decision": action}
        return
    grant, kind = (path, "file") if secret else scope_for(path)
    add_grant(session_id, user_id, grant, kind)
    yield {**done, "granted": True}


# ---------------------------------------------------------------------------
# Disk: where a chat file lives, and how an outside file is saved
# ---------------------------------------------------------------------------

def disk_target(session_id: str, item: dict, root: str = "") -> tuple[str, str] | None:
    """``(folder, relative path)`` a chat file saves to, or None.

    An outside file needs its approval to still stand. A project file needs the
    open folder and a path that still matches its chat name.
    """
    outside = item.get("outside_path") or ""
    if outside:
        # Saving is the user's own action, so it does not depend on the tool setting.
        if not enabled(force=True) or not covered(session_id, outside):
            return None
        folder = os.path.dirname(outside)
        while folder != os.path.dirname(folder) and not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        return folder, os.path.relpath(outside, folder)
    rel = item.get("repo_path") or ""
    if rel and root and rel == item.get("filename"):
        return root, rel
    return None


def needs_admin(path: str) -> bool:
    """True when this account cannot replace the file without the password."""
    if os.path.exists(path):
        return (not os.access(path, os.W_OK) or not os.access(os.path.dirname(path), os.W_OK)
                or os.stat(path).st_uid != os.getuid())
    folder = os.path.dirname(path)
    while folder != os.path.dirname(folder) and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    return not os.access(folder, os.W_OK)


def backup_to_app_data(path: str) -> str:
    """Owner-only copy in SurgicalAI's data, never beside the original."""
    from database import DB_DIR
    source = Path(path)
    if not source.exists():
        return ""
    folder = Path(DB_DIR) / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"{source.name}.{uuid.uuid4().hex}.bak"
    data = source.read_bytes()
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    return str(target)


def admin_write(path: str, content: str, expected: str) -> dict:
    """Save through the helper, which asks for the macOS password."""
    from services.local_exec import _call_helper
    from services.folder_write import read_text
    from services.repo_apply import content_sha
    try:
        if expected:
            if content_sha(read_text(Path(path))) != expected:
                return {"ok": False, "reason": "retry"}
            backup_to_app_data(path)
        elif os.path.exists(path):
            return {"ok": False, "reason": "retry"}
    except (OSError, ValueError):
        return {"ok": False, "reason": "unavailable"}
    done = _call_helper("/admin-write", {
        "path": path, "content": content, "expected_sha": expected,
    }, timeout=610)
    if done.get("ok"):
        return {"ok": True, "sha": content_sha(content)}
    _dlog("outside_admin_write_refused", error=str(done.get("error") or "")[:200])
    if done.get("cancelled"):
        return {"ok": False, "reason": "cancelled"}
    return {"ok": False, "reason": "retry" if done.get("conflict") else "unavailable"}


def save_to_disk(target: tuple[str, str], content: str, expected: str) -> dict:
    """Write an approved, reviewed outside file."""
    from services.folder_write import write_disk
    path = os.path.join(*target)
    if is_own_data(path) or is_system_path(path) or os.path.realpath(path) != path:
        return {"ok": False, "reason": "unavailable"}
    if needs_admin(path):
        return admin_write(path, content, expected)
    return write_disk(target[0], target[1], content, expected, backup=backup_to_app_data)


def refresh_clean(session_id: str, session_files: list) -> None:
    """Reload outside files the chat has not changed, so an edit sees today's text."""
    if not session_id or not enabled(force=True):
        return
    for sf in session_files or []:
        if not is_outside_name(sf.get("filename") or ""):
            continue
        try:
            with get_db_ctx() as conn:
                row = conn.execute(
                    "SELECT content, outside_path, base_sha, edited FROM session_files "
                    "WHERE session_id = ? AND filename = ?", (session_id, sf["filename"]),
                ).fetchone()
            if not row or not row["outside_path"]:
                continue
            fresh = stage_outside_file(session_id, "", row["outside_path"])
            sf["content"] = fresh["content"]
        except Refused:
            continue
        except Exception as exc:
            _dlog("outside_refresh_failed", session_id=session_id, error=str(exc)[:200])


# ---------------------------------------------------------------------------
# Edits and new files that name something not in the chat
# ---------------------------------------------------------------------------

def _block_filename(raw: str) -> str:
    try:
        data = json.loads(raw.strip())
        return str(data.get("filename") or "") if isinstance(data, dict) else ""
    except (ValueError, AttributeError):
        found = re.search(r'"filename"\s*:\s*("(?:[^"\\]|\\.)*")', raw or "")
        try:
            return json.loads(found.group(1)) if found else ""
        except ValueError:
            return ""


def _rename_block(raw: str, new: str) -> str:
    try:
        data = json.loads(raw.strip())
        data["filename"] = new
        return json.dumps(data)
    except (ValueError, TypeError, AttributeError):
        return re.sub(r'("filename"\s*:\s*)"(?:[^"\\]|\\.)*"',
                      lambda m: m.group(1) + json.dumps(new), raw, count=1)


async def stage_targets(session_id: str, user_id: str, edit_blocks: list, new_file_blocks: list,
                        session_files: list, root: str, client_inbox, timeout: float | None = None):
    """Bring outside edit targets into the chat, asking first.

    Yields approval cards, then one ``targets_done`` with the blocks to keep
    (renamed to the chat name) and what was left out, with the reason.
    """
    edits, news, skipped, staged = [], [], [], []
    refused: dict = {}
    known = {sf.get("filename") for sf in session_files or []}
    for raw, is_new in [(b, False) for b in edit_blocks] + [(b, True) for b in new_file_blocks]:
        keep = news if is_new else edits
        name = _block_filename(raw)
        if not name or name in known:
            keep.append(raw)
            continue
        path = canonical(name, root)
        if not path:
            keep.append(raw)
            continue
        chat_name = display_name(path)
        if chat_name in known:
            keep.append(_rename_block(raw, chat_name))
            continue
        reason = refused.get(path, "")
        if not reason:
            reason = eligible(path)
            if not reason and is_system_path(path):
                reason = "macOS protects that folder, so it cannot be changed."
            if not reason and not is_new and not os.path.isfile(path):
                reason = "No such file."
        if not reason:
            granted = False
            async for event in request_access(session_id, user_id, path, client_inbox,
                                              timeout, requested=name):
                if event["type"] != "access_done":
                    yield event
                    continue
                granted = event["granted"]
                if not granted:
                    reason = {
                        "reject": f"You rejected access to {chat_name}.",
                        "skip": f"You skipped {chat_name}.",
                        "timeout": f"The access request for {chat_name} timed out.",
                    }.get(event.get("decision"), event["note"])
            if granted and not is_new:
                try:
                    row = stage_outside_file(session_id, user_id, path)
                    staged.append({"id": row["id"], "filename": row["filename"],
                                   "content": row["content"], "file_type": "code",
                                   "outside_path": path})
                    known.add(row["filename"])
                except Refused as exc:
                    reason = str(exc)
        if reason:
            refused[path] = reason
            skipped.append({"filename": chat_name, "symbol": "(whole file)", "reason": reason})
            continue
        keep.append(_rename_block(raw, chat_name))
    yield {"type": "targets_done", "edit_blocks": edits, "new_file_blocks": news,
           "staged": staged, "skipped": skipped}
