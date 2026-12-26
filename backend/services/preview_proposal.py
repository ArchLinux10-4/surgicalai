"""Preview changes the user has not applied, on a second dev server.

The open folder is never written. The project is cloned (macOS ``clonefile``,
copy-on-write) under the app's data folder, the proposed files are written
there, and the project's own dev script runs in that copy. The normal project
preview is a separate job and is not touched.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from services import preview_project as pp

PROPOSAL_NAME = "proposal preview (unapplied changes)"
_PREFIXES = ("__NATURAL_AND_RESULT__:", "__SURGICAL_RESULT__:")
_SCAN_MESSAGES = 20
_SKIP_DIRS = {".git", "node_modules", "dist", "build", ".next", "coverage", "__pycache__", ".venv", "venv"}
_SAFE_DIRS = ("src/", "public/")
_SAFE_FILES = ("index.html",)
_IMPORT_RE = re.compile(r"""(?:from\s+|import\s*\(\s*|require\s*\(\s*|import\s+)['"](\.{1,2}/[^'"]+)['"]""")
_SCRIPT_SUFFIXES = (".js", ".ts", ".mjs", ".mts", ".cjs", ".jsx", ".tsx", ".json")

REASON_MESSAGES = {
    "nothing_pending": "There are no unapplied changes to preview.",
    "cannot_compose": "Some proposed changes cannot be applied cleanly, so nothing was previewed.",
    "no_clone": "This project cannot be copied cheaply on this system.",
    "needs_install": "Dependencies are not installed. Run the dev server once first.",
}


def _key(session_id: str) -> str:
    return f"{session_id}#proposal"


def _previews_dir() -> Path:
    from database import DB_DIR
    return Path(DB_DIR) / "previews"


def shadow_dir(session_id: str) -> Path:
    return _previews_dir() / hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


# ── What is proposed ─────────────────────────────────────────────────────────

def _results(session_id: str) -> list:
    """Edit results on screen, newest first."""
    from database import get_db_ctx
    sql = ("SELECT id, content FROM chat_messages WHERE session_id = ? AND role = 'assistant' "
           "AND (content LIKE '%NATURAL_AND_RESULT__:%' OR content LIKE '%SURGICAL_RESULT__:%') ")
    with get_db_ctx() as conn:
        rows = conn.execute(sql + "ORDER BY created_at DESC LIMIT ?", (session_id, _SCAN_MESSAGES)).fetchall()
    out = []
    for row in rows:
        content = str(row["content"])
        prefix = next((p for p in _PREFIXES if content.startswith(p)), None)
        if not prefix:
            continue
        try:
            data = json.loads(content[len(prefix):])
            if prefix == _PREFIXES[0]:
                data = data["result"]
        except (ValueError, TypeError, KeyError):
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def _session_files(session_id: str) -> list:
    from database import get_db_ctx
    from services.repo_apply import annotate_disk_state
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT id, filename, content, repo_path, base_sha FROM session_files WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    return annotate_disk_state(session_id, [dict(row) for row in rows])


def _rel(path: str) -> str:
    """A safe folder-relative path, or ""."""
    text = (path or "").replace("\\", "/")
    if text.startswith("/") or any(part in ("..", ".git", "node_modules") for part in text.split("/")):
        return ""
    return "/".join(part for part in text.split("/") if part not in ("", "."))


def proposed_files(session_id: str, only: list | None = None) -> tuple:
    """``(files, failures)``: the unapplied changes composed onto the current files.

    Each file is ``{"file_id", "filename", "path", "content"}``; ``path`` is
    folder-relative and "" for an upload. Any failure means nothing should be
    previewed: a partial design is not what the user was shown. ``only`` limits
    it to one card: that card's change ids and new file names.
    """
    wanted = set(only or ())
    from models.schemas import SurgicalChange
    from services.change_ledger import _states
    from services.surgical_editor import apply_changes_to_file

    applied, resolved = _states(session_id)
    session_files = _session_files(session_id)
    by_id = {row["id"]: row for row in session_files}
    by_name = {}
    for row in session_files:
        by_name.setdefault(row["filename"], row)
        if row.get("repo_path"):
            by_name[row["repo_path"]] = row

    files, failures, seen = [], [], set()
    for result in _results(session_id):  # the newest card per file wins, as in the UI
        for key, group in (result.get("changes_by_file") or {}).items():
            name = (group or {}).get("filename") or key
            row = by_id.get((group or {}).get("file_id")) or by_name.get(name)
            path = _rel((row or {}).get("repo_path") or name)
            changes = [c for c in group.get("changes") or [] if not wanted or c.get("id") in wanted]
            if path in seen or (wanted and not changes):
                continue
            seen.add(path)
            pending = [c for c in changes if c.get("id") not in applied and c.get("id") not in resolved]
            if not pending:
                continue
            if row is None:
                failures.append(f"{name}: the file is no longer part of this chat.")
                continue
            try:
                outcome = apply_changes_to_file(
                    name, [SurgicalChange(**c) for c in pending],
                    file_content=row.get("content") or "", session_id=session_id, source="proposal_preview")
            except (ValueError, TypeError) as exc:
                failures.append(f"{name}: {exc}")
                continue
            if outcome.failed_count or not isinstance(outcome.modified_content, str):
                failures.append(f"{name}: {outcome.failed_count} change(s) no longer match the file.")
                continue
            files.append({"file_id": row["id"], "filename": name,
                          "path": _rel(row.get("repo_path") or ""), "content": outcome.modified_content})
        for created in result.get("new_files") or []:
            name = created.get("filename") or ""
            path = _rel(name)
            if (not path or path in seen or not isinstance(created.get("content"), str)
                    or (wanted and name not in wanted)):
                continue
            seen.add(path)
            if path not in by_name:  # once saved it is a session file, with its own content
                files.append({"file_id": "", "filename": name, "path": path, "content": created["content"]})
    return files, failures


def startup_code_touched(project_dir: Path, rels: list) -> list:
    """Proposed files that would run on this machine, not only in the browser."""
    queue = [project_dir / n for n in (*pp._CONFIG_FILES, "package.json") if (project_dir / n).is_file()]
    runs = {p.resolve() for p in queue}
    while queue:
        current = queue.pop()
        if current.suffix == ".json":
            continue
        try:
            text = current.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for spec in _IMPORT_RE.findall(text):
            base = current.parent / spec
            options = [base, *(Path(f"{base}{s}") for s in _SCRIPT_SUFFIXES),
                       *(base / f"index{s}" for s in _SCRIPT_SUFFIXES)]
            hit = next((o for o in options if o.is_file()), None)
            if hit is not None and hit.resolve() not in runs:
                runs.add(hit.resolve())
                queue.append(hit)
    return [rel for rel in rels
            if not (rel.startswith(_SAFE_DIRS) or rel in _SAFE_FILES)
            or (project_dir / rel).resolve() in runs]


# ── The private copy ─────────────────────────────────────────────────────────

class CloneUnavailable(RuntimeError):
    pass


def clone(src: Path, dst: Path) -> None:
    """Copy-on-write clone of a file or a whole directory. Never a full copy."""
    if sys.platform != "darwin":
        raise CloneUnavailable("clonefile needs macOS")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.clonefile(os.fsencode(src), os.fsencode(dst), 0) != 0:
        raise CloneUnavailable(os.strerror(ctypes.get_errno()))


def _source_files(root: Path) -> list:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "-co", "--exclude-standard"],
            cwd=root, capture_output=True, timeout=30, check=True,
        ).stdout.decode("utf-8", "surrogateescape")
        return [rel for rel in out.split("\0") if rel and "node_modules" not in rel.split("/")]
    except (OSError, subprocess.SubprocessError):
        found = []
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            found += [os.path.relpath(os.path.join(base, n), root) for n in names]
        return found


def _local_files(root: Path, project: Path) -> list:
    """Ignored files a dev server needs: env files, local overrides, certificates."""
    found = []
    for base in {root, project}:
        for pattern in (".env*", "*.local", ".cert", ".certs", "certs"):
            found += [p.relative_to(root).as_posix() for p in base.glob(pattern)]
    return found


def _same(src: Path, dst: Path) -> bool:
    try:
        a, b = src.lstat(), dst.lstat()
    except OSError:
        return False
    return a.st_mtime_ns == b.st_mtime_ns and a.st_size == b.st_size


def _points_into(link: Path, root: Path) -> bool:
    """An absolute link back into the user's folder would let the copy write there."""
    target = os.readlink(link)
    if not os.path.isabs(target):
        return False
    real = os.path.realpath(target)
    return real == str(root) or real.startswith(str(root) + os.sep)


def _inside(shadow: Path, rel: str) -> Path:
    dst = shadow / rel
    if not os.path.realpath(dst.parent).startswith(os.path.realpath(shadow)):
        raise CloneUnavailable(f"{rel} leaves the preview copy")
    return dst


def sync_shadow(root: Path, project: Path, session_id: str, files: list) -> Path:
    """Bring the copy up to date with the folder, then lay the proposal over it.

    Only files that differ are rewritten, so a running server reloads once.
    """
    root = Path(os.path.realpath(root))
    shadow = shadow_dir(session_id)
    _previews_dir().mkdir(mode=0o700, parents=True, exist_ok=True)  # holds .env copies
    shadow.mkdir(exist_ok=True)
    manifest = shadow / ".proposal.json"
    try:
        before = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = []
    overlay = {f["path"]: f["content"] for f in files if f["path"]}
    # Applied but unsaved edits are part of what the user is looking at.
    for row in _session_files(session_id):
        rel = _rel(row.get("repo_path") or "")
        if rel and row.get("disk_state") == "pending":
            overlay.setdefault(rel, row.get("content") or "")

    listed = set(_source_files(root)) | set(_local_files(root, project)) | set(before)
    for rel in sorted(listed - set(overlay)):
        src, dst = root / rel, _inside(shadow, rel)
        if src.is_dir() and not src.is_symlink():
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                clone(src, dst)
            continue
        if _same(src, dst):
            continue
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        if not os.path.lexists(src) or (src.is_symlink() and _points_into(src, root)):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        clone(src, dst)

    for rel, content in overlay.items():
        dst = _inside(shadow, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink():
            dst.unlink()
        if not dst.is_file() or dst.read_bytes() != content.encode("utf-8"):
            dst.write_bytes(content.encode("utf-8"))

    for base in pp._walk_up(project, root):
        modules = base / "node_modules"
        target = shadow / base.relative_to(root) / "node_modules"
        if modules.is_dir() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            clone(modules, target)
            for entry in [*target.iterdir(), *target.glob("@*/*")]:
                if entry.is_symlink() and _points_into(entry, root):
                    entry.unlink()

    manifest.write_text(json.dumps(sorted(overlay)), encoding="utf-8")
    return shadow


def remove_shadow(session_id: str) -> None:
    shutil.rmtree(shadow_dir(session_id), ignore_errors=True)


def remove_all_shadows() -> None:
    try:
        shutil.rmtree(_previews_dir(), ignore_errors=True)
    except Exception:
        pass


# ── Start, status, stop ──────────────────────────────────────────────────────

def _body(job=None, **extra) -> dict:
    body = {"available": True, "reason": None, "message": "", "state": "idle", "url": None,
            "need_confirm": False, "startup_files": [], "failures": [], "files": [],
            "log_tail": "", "process_id": None}
    if job is not None:
        body.update(state=job.phase, url=job.url or None, reason=job.reason or None,
                    message=job.message or "", log_tail=job.log_tail or "",
                    process_id=job.dev_id or None)
    body.update(extra)
    return body


def _unavailable(reason: str, message: str = "", **extra) -> dict:
    return _body(available=False, reason=reason,
                 message=message or REASON_MESSAGES.get(reason) or pp.REASON_MESSAGES.get(reason, reason), **extra)


def status(session_id: str, user_id: str) -> dict:
    del user_id  # ownership is enforced by the router
    return _body(pp._reconcile(_key(session_id)))


def files(session_id: str, only: list | None = None) -> dict:
    """The composed files alone, for the in-app sandbox preview. Writes nothing."""
    found, failures = proposed_files(session_id, only)
    return {"files": [] if failures else [{k: f[k] for k in ("file_id", "filename", "content")} for f in found],
            "failures": failures}


def start(session_id: str, user_id: str, only: list | None = None, confirm: bool = False) -> dict:
    with pp._session_lock(_key(session_id)):
        files, failures = proposed_files(session_id, only)
        if failures:
            return _unavailable("cannot_compose", failures=failures)
        if not files:
            return _unavailable("nothing_pending")
        # The browser sandbox can show the files even when no dev server can run.
        shown = [{k: f[k] for k in ("file_id", "filename", "content")} for f in files]
        anchor = next((f["file_id"] for f in files if f["file_id"] and f["path"]), "")
        prepared = pp._prepare(session_id, user_id, anchor)
        if not prepared.get("available"):
            return _unavailable(prepared.get("reason") or "internal", prepared.get("message") or "", files=shown)
        if prepared.get("_needs_install"):
            return _unavailable("needs_install", files=shown)
        root = Path(os.path.realpath(prepared["_root"]))
        project = Path(prepared["_project_abs"]).resolve()
        project_rel = project.relative_to(root)
        rels = [os.path.relpath(root / f["path"], project).replace("\\", "/") for f in files if f["path"]]
        risky = startup_code_touched(project, rels)
        if risky and not confirm:
            return _body(need_confirm=True, startup_files=risky,
                         message="These files run on your Mac when the preview starts.")
        try:
            shadow = sync_shadow(root, project, session_id, files)
        except (CloneUnavailable, OSError) as exc:
            pp._log("proposal_preview", phase="clone_failed", session_id=session_id, detail=str(exc)[:300])
            return _unavailable("no_clone", files=shown)

        key = _key(session_id)
        job = pp._reconcile(key)
        if job is not None and pp._job_active(job):
            return _body(job)
        from services import process_manager as pm
        for row in pm.list_processes(session_id):
            if row.get("name") == PROPOSAL_NAME and row.get("status") != "running":
                pm.delete_row(row["id"])
        job = pp._Job(
            session_id=session_id, user_id=user_id, root=str(shadow), project_dir=str(shadow / project_rel),
            pm_name=prepared["_pm"], script=prepared["_script"], needs_install=False, phase="starting",
            key=key, name=PROPOSAL_NAME,
            # Stops git-based build scripts from finding a repository above the copy.
            extra_env={"GIT_CEILING_DIRECTORIES": str(_previews_dir())},
        )
        with pp._jobs_lock:
            pp._jobs[key] = job
        threading.Thread(target=pp._run, args=(job,), daemon=True, name="proposal-preview").start()
        return _body(job)


def stop(session_id: str, user_id: str) -> dict:
    del user_id
    key = _key(session_id)
    with pp._session_lock(key):
        with pp._jobs_lock:
            job = pp._jobs.pop(key, None)
        if job is not None:
            pp._stop_job(job)
        remove_shadow(session_id)
        return _body(state="stopped")


def discard(session_id: str) -> None:
    """The chat is being deleted."""
    try:
        stop(session_id, "")
    except Exception as exc:
        pp._log("proposal_preview", phase="discard_failed", session_id=session_id, detail=str(exc)[:200])
