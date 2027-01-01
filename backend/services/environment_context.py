"""Environment section injected into every agent prompt for a repo chat.

Unscoped chats and hosted deploys get an empty string, so their prompts
stay the same as before this feature. A local install that sets
DATABASE_URL is hosted by the existing USE_POSTGRES signal and also gets
an empty string.
"""
import os
import platform
from pathlib import Path

from services.repositories import detect_git, repository_for_session


_STATUS_FILE_CAP = 20
_STATUS_LABELS = (
    ("applied", "Applied to disk (saved, matches the chat)"),
    ("pending", "Staged in the chat, not applied to disk yet"),
    ("outdated", "Changed on disk since last sync; no unsaved chat edits. Read the folder, not the old chat copy"),
    ("removed", "Removed from folder; no unsaved chat edits. Do not recreate automatically"),
    ("unavailable", "Folder state could not be verified"),
    ("conflict", "Chat and folder both changed; review before overwriting"),
    ("missing", "Applied earlier but now missing from disk"),
)


def _file_status_lines(session_id: str) -> list[str]:
    """Which edited or created files are really on disk right now.

    Without this the agent only knows the generic rule that edits wait for
    Apply, so after the user saved everything it still said nothing was on
    disk. Only files this chat edited or created are listed; an unchanged
    chat adds nothing.
    """
    try:
        from database import get_db_ctx
        from services.repo_apply import annotate_disk_state
        with get_db_ctx() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id, filename, repo_path, base_sha, content, origin, edited, outside_path "
                "FROM session_files WHERE session_id = ? "
                "AND (COALESCE(repo_path, '') <> '' OR COALESCE(outside_path, '') <> '') "
                "AND (edited = 1 OR origin = 'created') ORDER BY filename",
                (session_id,),
            ).fetchall()]
        rows = annotate_disk_state(session_id, rows)
    except Exception:
        return []
    groups: dict[str, list[str]] = {key: [] for key, _ in _STATUS_LABELS}
    for row in rows:
        state = row.get("disk_state") or ""
        if state in groups:
            groups[state].append(row.get("repo_path") or row.get("filename") or "")
    out: list[str] = []
    for key, label in _STATUS_LABELS:
        names = groups[key]
        if not names:
            continue
        shown = ", ".join(names[:_STATUS_FILE_CAP])
        if len(names) > _STATUS_FILE_CAP:
            shown += f" and {len(names) - _STATUS_FILE_CAP} more"
        out.append(f"{label}: {shown}")
    if out:
        out.insert(0, "File status (checked on disk just now; use this when asked what is saved or done):")
    return out


def _preview_lines(root: str) -> list[str]:
    """How the user sees a proposal. Only for a folder that has a dev script."""
    try:
        from services.preview_project import find_project_dir
        project, _ = find_project_dir(Path(root), "")
    except Exception:
        return []
    if project is None:
        return []
    return [
        "Proposed edits are not on disk, so the project's dev server and use_browser show the "
        "saved files, never a proposal. The user sees a proposal with the Preview changes button "
        "under your reply. Never rewrite a proposal because it does not appear in the running app. "
        "To say where to look, give an app path such as /?variant=b, not a server URL."
    ]


def environment_block(conn, session_id: str) -> str:
    """Stable identity and capabilities, plus the current branch on the last line.

    `conn` is unused on purpose: the repository lookup has its own connection
    and must not depend on the caller's transaction. The argument is kept so
    every _load_effective_memory site can pass the connection it already holds.
    """
    del conn
    from database import USE_POSTGRES
    if USE_POSTGRES or not session_id:
        return ""
    try:
        repo = repository_for_session(session_id)
    except Exception:
        return ""
    if not repo or repo.get("removed_at"):
        return ""
    root = repo.get("root_path") or ""
    if not root or not os.path.isdir(root):
        return (
            "ENVIRONMENT\n"
            "SurgicalAI is running locally, but this chat's folder is missing on disk. "
            "Ask the user to relink it. Do not invent file contents."
        )
    shell = os.environ.get("SHELL") or "unknown"
    owner = (repo.get("github_owner") or "").strip()
    gh_repo = (repo.get("github_repo") or "").strip()
    remote = (repo.get("git_remote_url") or "").strip()
    git = detect_git(root)
    if git.get("remote"):
        remote = git["remote"]
    branch = (git.get("branch") or repo.get("default_branch") or "").strip()
    lines = [
        "ENVIRONMENT",
        "SurgicalAI is running locally on this machine.",
        f"OS: {platform.system() or 'unknown'}",
        f"Shell: {Path(shell).name}",
        f"Repository: {repo.get('name') or Path(root).name}",
        f"Root: {root}",
    ]
    if remote:
        lines.append(f"Git remote: {remote}")
    if owner and gh_repo:
        lines.append(f"GitHub: {owner}/{gh_repo}")
        lines.append("GitHub reads and pushes are available only when that account is connected.")
    else:
        lines.append("This folder is not linked to a GitHub repository.")
    shell_line = "You cannot run other shell commands."
    try:
        from services.local_exec import local_available
        if local_available():
            shell_line = (
                "run_local can run commands and read or write files on this Mac. "
                "Reads run immediately. Changes wait for approval."
            )
    except Exception:
        shell_line = "You cannot run other shell commands."
    lines.append(
        "You can read files in this repository. Edits are staged in the chat and "
        "are not written to disk until the user applies them. "
        "When git_cli is available, use it for git and pull requests. "
        + shell_line
    )
    lines.extend(_preview_lines(root))
    try:
        from services.process_manager import list_processes, live_urls
        procs = list_processes(session_id)
        for proc in procs:
            if proc.get("status") not in ("running", "exited") and proc.get("exit_code") is None:
                continue
            seq = proc.get("seq_no")
            name = proc.get("name") or proc.get("command") or ""
            status = proc.get("status") or ""
            code = proc.get("exit_code")
            extra = f" exit {code}" if code is not None and status != "running" else ""
            if status == "running":
                extra = " running"
            url_list = live_urls(proc.get("id") or "") or proc.get("urls") or []
            url_bit = f" url {url_list[0]}" if url_list else ""
            lines.append(f"Process #{seq}: {name}{extra}{url_bit}")
    except Exception:
        pass
    lines.extend(_file_status_lines(session_id))
    if branch:
        lines.append(f"Current branch: {branch}. Call git_status for uncommitted changes.")
    return "\n".join(lines)
