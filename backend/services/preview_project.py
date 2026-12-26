"""Run the open folder's own dev server for project preview.

Local installs only. Argv, cwd, and env are chosen here. The client sends
a session, an optional file id, and booleans. Nothing in this module is a
VM: it starts one or two child processes on this machine.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException

PREVIEW_NAME = "project-preview"
INSTALL_NAME = "project-preview-install"
INSTALL_TIMEOUT_S = 600
URL_TIMEOUT_S = 90
READY_TIMEOUT_S = 20
POLL_S = 0.25
DEV_SCRIPTS = ("dev", "start")
CHILD_DIRS = ("frontend", "client", "web", "app", "ui")
PREVIEW_ENV = {"BROWSER": "none", "NO_COLOR": "1"}
LOG_TAIL_LINES = 40
_PACKAGE_CAP = 1_000_000
_FINGERPRINT_CAP = 512 * 1024

_LOCK_FILES = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock")
_CONFIG_FILES = (
    "vite.config.js", "vite.config.ts", "vite.config.mjs", "vite.config.mts", "vite.config.cjs",
    "next.config.js", "next.config.mjs", "next.config.ts",
    "webpack.config.js", "webpack.config.ts",
    "tailwind.config.js", "tailwind.config.ts", "tailwind.config.cjs", "tailwind.config.mjs",
    "postcss.config.js", "postcss.config.cjs", "postcss.config.mjs",
    "tsconfig.json",
    ".env", ".env.local", ".env.development",
)

REASON_MESSAGES = {
    "hosted": "Project preview runs on this Mac, not on the hosted service.",
    "docker": "Project preview is not available in Docker.",
    "tools_off": "Turn on Agent processes in Settings.",
    "no_folder": "Open a folder to run a project preview.",
    "folder_missing": "The open folder is missing. Relink it from the sidebar.",
    "file_not_on_disk": "This file is not in the open folder.",
    "no_project": "No package.json found for this file.",
    "no_dev_script": "No dev or start script in package.json.",
    "missing_tool": "Install Node.js to run project previews.",
    "protected_path": "That folder is protected, so the preview cannot run there.",
    "install_failed": "Dependency install failed.",
    "install_timeout": "Dependency install timed out.",
    "dev_exited": "The dev server exited.",
    "no_url": "The dev server did not print a local URL.",
    "not_reachable": "The dev server did not accept connections.",
    "cannot_start": "Could not start the dev server.",
    "internal": "Project preview failed.",
}

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):\d+[^\s)\]\"']*",
    re.IGNORECASE,
)

_jobs_lock = threading.Lock()
_jobs: dict[str, "_Job"] = {}
_session_locks: dict[str, threading.Lock] = {}
_session_locks_guard = threading.Lock()


def _log(kind: str, **kwargs) -> None:
    try:
        from database import _dlog
        _dlog(kind, **kwargs)
    except Exception:
        pass


def in_docker() -> bool:
    if os.environ.get("SURGICALAI_IN_DOCKER") == "1":
        return True
    return Path("/.dockerenv").is_file()


def read_package_json(directory: Path) -> dict | None:
    path = Path(directory) / "package.json"
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > _PACKAGE_CAP:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def pick_script(pkg: dict) -> str | None:
    scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
    if not isinstance(scripts, dict):
        return None
    for name in DEV_SCRIPTS:
        value = scripts.get(name)
        if isinstance(value, str) and value.strip():
            return name
    return None


def _consider_dir(root: Path, rel: str, saw: list[bool]) -> Path | None:
    """Return the directory when it has a dev script. Records any package.json."""
    from services.repositories import resolve_inside

    rel = (rel or "").replace("\\", "/").strip()
    if rel in (".", ""):
        rel = ""
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts) or "node_modules" in parts:
        return None
    try:
        resolved = resolve_inside(str(root), rel)
    except HTTPException:
        return None
    if not resolved.is_dir():
        return None
    pkg = read_package_json(resolved)
    if pkg is None:
        return None
    saw.append(True)
    if pick_script(pkg):
        return resolved
    return None


def find_project_dir(root: Path, repo_path: str) -> tuple[Path | None, str | None]:
    """Nearest package.json with a dev/start script, else (None, reason)."""
    root = Path(root)
    saw: list[bool] = []
    repo_path = (repo_path or "").replace("\\", "/").strip().lstrip("/")
    if repo_path:
        start = str(Path(repo_path).parent).replace("\\", "/")
        if start == ".":
            start = ""
        current = start
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            if current.startswith("../") or current == "..":
                break
            hit = _consider_dir(root, current, saw)
            if hit is not None:
                return hit, None
            parent = str(Path(current).parent).replace("\\", "/")
            if parent in (current, "."):
                break
            current = parent
    hit = _consider_dir(root, "", saw)
    if hit is not None:
        return hit, None
    for name in CHILD_DIRS:
        child = root / name
        try:
            exists = child.is_dir()
        except OSError:
            exists = False
        if not exists:
            continue
        hit = _consider_dir(root, name, saw)
        if hit is not None:
            return hit, None
    if saw:
        return None, "no_dev_script"
    return None, "no_project"


def _walk_up(project_dir: Path, root: Path):
    current = Path(project_dir).resolve()
    root_res = Path(root).resolve()
    while True:
        yield current
        if current == root_res:
            return
        parent = current.parent
        if parent == current:
            return
        if parent != root_res and root_res not in parent.parents:
            return
        current = parent


def detect_package_manager(project_dir: Path, root: Path, pkg: dict) -> str:
    for directory in _walk_up(project_dir, root):
        if (directory / "pnpm-lock.yaml").is_file():
            return "pnpm"
        if (directory / "yarn.lock").is_file():
            return "yarn"
        if (directory / "package-lock.json").is_file():
            return "npm"
    field = str((pkg or {}).get("packageManager") or "")
    prefix = field.split("@", 1)[0].strip()
    if prefix in ("pnpm", "yarn", "npm"):
        return prefix
    return "npm"


def needs_install(project_dir: Path, root: Path) -> bool:
    for directory in _walk_up(project_dir, root):
        if (directory / "node_modules").is_dir():
            return False
    return True


def install_argv(pm_name: str) -> list[str]:
    return [pm_name, "install"]


def dev_argv(pm_name: str, script: str) -> list[str]:
    if pm_name == "yarn":
        return ["yarn", script]
    return [pm_name, "run", script]


def find_tool(pm_name: str) -> str | None:
    from services import process_manager as pm
    return shutil.which(pm_name, path=pm.resolve_login_path())


def extract_url(plain: str) -> str | None:
    text = _ANSI_RE.sub("", plain or "")
    match = _URL_RE.search(text)
    if not match:
        return None
    url = match.group(0)
    lowered = url.lower()
    for prefix in ("http://0.0.0.0", "https://0.0.0.0"):
        if lowered.startswith(prefix):
            url = "http://localhost" + url[len(prefix):] if prefix.startswith("http://") else "https://localhost" + url[len(prefix):]
            break
    return url


_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_probe_errors: dict[str, str] = {}


def _loopback_tls_context(url: str):
    """An unverified TLS context for https URLs on this machine, else None.

    A dev server with a local certificate (mkcert, self-signed) is reachable
    in the browser, but this process only trusts the system CA bundle. The
    probe only asks "is something accepting connections", and the host is
    always loopback, so the certificate check adds nothing here. Plain http
    and every non-loopback host keep the default behaviour.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or (parts.hostname or "").lower() not in _LOOPBACK_HOSTS:
        return None
    import ssl
    return ssl._create_unverified_context()


def describe_url(url: str) -> str:
    """scheme://host:port only. The path and query can carry tokens."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname or ''}{port}"
    except ValueError:
        return ""


def probe_ready(url: str, timeout_s: float) -> bool:
    deadline = time.time() + max(0.0, timeout_s)
    context = _loopback_tls_context(url)
    while time.time() < deadline:
        try:
            if context is None:
                urllib.request.urlopen(url, timeout=2)
            else:
                urllib.request.urlopen(url, timeout=2, context=context)
            _probe_errors.pop(url, None)
            return True
        except urllib.error.HTTPError:
            _probe_errors.pop(url, None)
            return True
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            _probe_errors[url] = type(reason if reason is not None else exc).__name__
            time.sleep(0.5)
    return False


def tail_log(db_id: str) -> str:
    if not db_id:
        return ""
    from services import process_manager as pm
    data = pm.read_output(db_id, 0)
    plain = data.get("plain") or ""
    lines = plain.splitlines()
    return "\n".join(lines[-LOG_TAIL_LINES:])


def classify_ok(argv: list[str], project_dir: Path, root: str) -> str | None:
    from services import local_exec
    result = local_exec.classify(
        "exec",
        {"command": shlex.join(argv), "cwd": str(project_dir)},
        root,
    )
    if result.get("error") or result.get("shell") or result.get("outside"):
        return "protected_path"
    if result.get("level") not in {"change", "network"}:
        return "protected_path"
    return None


def _read_capped(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(_FINGERPRINT_CAP)
    except OSError:
        return b""


def _hash_file(digest, label: str, path: Path) -> None:
    digest.update(label.encode("utf-8"))
    digest.update(b"\0")
    if path.is_file():
        digest.update(b"1")
        digest.update(_read_capped(path))
    else:
        digest.update(b"0")
    digest.update(b"\0")


def fingerprint(project_dir, root) -> dict:
    project_dir = Path(project_dir)
    root = Path(root)
    pkg = read_package_json(project_dir) or {}
    subset = {
        "dependencies": pkg.get("dependencies") if isinstance(pkg.get("dependencies"), dict) else {},
        "devDependencies": pkg.get("devDependencies") if isinstance(pkg.get("devDependencies"), dict) else {},
        "scripts": pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {},
    }
    deps = hashlib.sha256(json.dumps(subset, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    seen: set[Path] = set()
    for base in (project_dir, root):
        for name in _LOCK_FILES:
            path = (Path(base) / name).resolve()
            if path in seen:
                continue
            seen.add(path)
            _hash_file(deps, str(path), path)
    config = hashlib.sha256()
    for name in _CONFIG_FILES:
        _hash_file(config, name, project_dir / name)
    return {"deps": deps.hexdigest(), "config": config.hexdigest()}


def unsaved_files(session_id: str, project_dir, root) -> tuple[list[dict], int]:
    from database import get_db_ctx
    from services.repo_apply import annotate_disk_state
    from services.repositories import resolve_inside

    project_abs = Path(project_dir).resolve()
    root_s = str(root)
    with get_db_ctx() as conn:
        rows = conn.execute(
            """SELECT id, filename, content, repo_path, base_sha
               FROM session_files WHERE session_id = ?""",
            (session_id,),
        ).fetchall()
    annotated = annotate_disk_state(session_id, [dict(row) for row in rows])
    kept: list[dict] = []
    for item in annotated:
        rel = (item.get("repo_path") or "").replace("\\", "/").lstrip("/")
        if not rel or item.get("disk_state") != "pending":
            continue
        try:
            target = resolve_inside(root_s, rel)
            target.resolve().relative_to(project_abs)
        except (HTTPException, ValueError, OSError):
            continue
        kept.append({
            "id": item.get("id"),
            "filename": item.get("filename"),
            "repo_path": rel,
            "disk_state": item.get("disk_state"),
        })
    return kept[:50], len(kept)


def restart_hint(job: "_Job") -> str | None:
    if not job.fp:
        return None
    current = fingerprint(job.project_dir, job.root)
    if current.get("deps") != job.fp.get("deps"):
        return "deps"
    if current.get("config") != job.fp.get("config"):
        return "config"
    return None


@dataclass
class _Job:
    session_id: str
    user_id: str
    root: str
    project_dir: str
    pm_name: str
    script: str
    needs_install: bool
    phase: str
    install_id: str = ""
    dev_id: str = ""
    url: str = ""
    reason: str = ""
    message: str = ""
    log_tail: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    started_at: float = field(default_factory=time.time)
    fp: dict = field(default_factory=dict)
    key: str = ""  # registry key; a proposal preview runs beside the normal one
    name: str = PREVIEW_NAME
    extra_env: dict = field(default_factory=dict)

    def __post_init__(self):
        self.key = self.key or self.session_id


def _session_lock(session_id: str) -> threading.Lock:
    with _session_locks_guard:
        lock = _session_locks.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _session_locks[session_id] = lock
        return lock


def _display_dir(root: str, project: str) -> str:
    try:
        rel = os.path.relpath(project, root)
    except ValueError:
        return os.path.basename(project) or project
    rel = rel.replace("\\", "/")
    if rel in (".", ""):
        return os.path.basename(os.path.realpath(root)) or root
    return rel


def _blank() -> dict:
    return {
        "available": False,
        "reason": None,
        "message": "",
        "state": "idle",
        "need_confirm": False,
        "install_command": None,
        "dev_command": None,
        "project_dir": None,
        "package_manager": None,
        "disk_state": None,
        "url": None,
        "process_id": None,
        "started_at": None,
        "auto_apply": False,
        "unsaved_total": 0,
        "unsaved_files": [],
        "restart_hint": None,
        "log_tail": "",
    }


def _unavailable(reason: str, **extra) -> dict:
    body = _blank()
    body["reason"] = reason
    body["message"] = REASON_MESSAGES.get(reason, reason)
    body.update(extra)
    return body


def _auto_apply_flag(session_id: str) -> bool:
    from services.repositories import repository_for_session
    repo = repository_for_session(session_id)
    return bool(repo and repo.get("auto_apply"))


def _prepare(session_id: str, user_id: str, file_id: str) -> dict:
    """Gates in order. Raises HTTPException 404 when file_id is unknown."""
    del user_id  # ownership is enforced by the router
    from database import USE_POSTGRES
    from services.process_cli import process_agent_tools_enabled
    from services.repositories import repository_for_session

    if USE_POSTGRES:
        return _unavailable("hosted")
    if in_docker():
        return _unavailable("docker")
    if not process_agent_tools_enabled():
        return _unavailable("tools_off")
    repo = repository_for_session(session_id)
    if not repo:
        return _unavailable("no_folder")
    if repo.get("missing"):
        return _unavailable("folder_missing")
    root = os.path.realpath(repo.get("root_path") or "")
    file_row = None
    repo_path = ""
    disk_state = None
    if file_id:
        from database import get_db_ctx
        with get_db_ctx() as conn:
            row = conn.execute(
                """SELECT id, filename, content, repo_path, base_sha
                   FROM session_files WHERE id = ? AND session_id = ?""",
                (file_id, session_id),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="File not found.")
        file_row = dict(row)
        repo_path = (file_row.get("repo_path") or "").strip()
        if not repo_path:
            return _unavailable("file_not_on_disk", auto_apply=bool(repo.get("auto_apply")))
        from services.repo_apply import disk_state_for
        disk_state = disk_state_for(
            repo_path,
            root,
            file_row.get("content") or "",
            file_row.get("base_sha") or "",
        )
    project, project_reason = find_project_dir(Path(root), repo_path)
    if project is None:
        return _unavailable(project_reason or "no_project", auto_apply=bool(repo.get("auto_apply")))
    pkg = read_package_json(project) or {}
    script = pick_script(pkg)
    if not script:
        return _unavailable("no_dev_script", auto_apply=bool(repo.get("auto_apply")))
    pm_name = detect_package_manager(project, Path(root), pkg)
    if not find_tool(pm_name):
        body = _unavailable("missing_tool", auto_apply=bool(repo.get("auto_apply")))
        body["package_manager"] = pm_name
        body["project_dir"] = _display_dir(root, str(project))
        body["dev_command"] = " ".join(dev_argv(pm_name, script))
        return body
    dev_args = dev_argv(pm_name, script)
    if classify_ok(dev_args, project, root):
        return _unavailable(
            "protected_path",
            auto_apply=bool(repo.get("auto_apply")),
            project_dir=_display_dir(root, str(project)),
            dev_command=" ".join(dev_args),
            package_manager=pm_name,
        )
    install_args = install_argv(pm_name)
    if classify_ok(install_args, project, root):
        return _unavailable("protected_path", auto_apply=bool(repo.get("auto_apply")))
    body = _blank()
    body.update({
        "available": True,
        "reason": None,
        "message": "",
        "dev_command": " ".join(dev_args),
        "project_dir": _display_dir(root, str(project)),
        "package_manager": pm_name,
        "disk_state": disk_state,
        "auto_apply": bool(repo.get("auto_apply")),
        "_root": root,
        "_project_abs": str(project),
        "_pm": pm_name,
        "_script": script,
        "_needs_install": needs_install(project, Path(root)),
    })
    return body


def _strip_private(body: dict) -> dict:
    return {key: value for key, value in body.items() if not key.startswith("_")}


def _overlay(prepared: dict, job: _Job | None, **overrides) -> dict:
    body = _strip_private(prepared)
    body["need_confirm"] = False
    body["install_command"] = None
    body["state"] = "idle"
    body["url"] = None
    body["process_id"] = None
    body["started_at"] = None
    body["log_tail"] = ""
    body["unsaved_total"] = 0
    body["unsaved_files"] = []
    body["restart_hint"] = None
    if job is not None:
        body["available"] = True
        body["state"] = job.phase
        body["reason"] = job.reason or None
        body["message"] = job.message or ""
        body["url"] = job.url or None
        body["process_id"] = job.dev_id or job.install_id or None
        body["started_at"] = job.started_at
        body["log_tail"] = job.log_tail or ""
        body["project_dir"] = body.get("project_dir") or _display_dir(job.root, job.project_dir)
        body["dev_command"] = body.get("dev_command") or " ".join(dev_argv(job.pm_name, job.script))
        body["package_manager"] = body.get("package_manager") or job.pm_name
        if job.phase in ("installing", "starting", "running", "failed", "stopped"):
            files, total = unsaved_files(job.session_id, job.project_dir, job.root)
            body["unsaved_files"] = files
            body["unsaved_total"] = total
            body["restart_hint"] = restart_hint(job) if job.phase == "running" else None
        if not body.get("auto_apply"):
            body["auto_apply"] = _auto_apply_flag(job.session_id)
    body.update(overrides)
    return body


def _job_active(job: _Job) -> bool:
    from services import process_manager as pm
    if job.cancel.is_set() or job.phase in ("failed", "stopped"):
        return False
    if job.phase in ("installing", "starting"):
        return True
    if job.phase == "running" and job.dev_id:
        proc = pm.get_process(job.dev_id)
        return bool(proc and proc.get("status") == "running")
    return False


def _reconcile(session_id: str) -> _Job | None:
    from services import process_manager as pm
    with _jobs_lock:
        job = _jobs.get(session_id)
    if job is None:
        return None
    if job.phase == "stopped":
        return job
    dev = pm.get_process(job.dev_id) if job.dev_id else None
    if job.dev_id and (dev is None or (dev.get("stopped_by") or "") == "session_delete"):
        with _jobs_lock:
            if _jobs.get(session_id) is job:
                _jobs.pop(session_id, None)
        return None
    if job.phase == "running" and dev and dev.get("status") != "running":
        job.phase = "failed"
        job.reason = "dev_exited"
        job.message = REASON_MESSAGES["dev_exited"]
        job.log_tail = tail_log(job.dev_id)
    return job


def plan(session_id: str, user_id: str, file_id: str = "") -> dict:
    return _strip_private(_prepare(session_id, user_id, file_id or ""))


def status(session_id: str, user_id: str, file_id: str = "") -> dict:
    job = _reconcile(session_id)
    try:
        prepared = _prepare(session_id, user_id, file_id or "")
    except HTTPException:
        if job is None:
            raise
        prepared = _blank()
        prepared["available"] = True
    if job is None:
        return _strip_private(prepared)
    return _overlay(prepared, job)


def _delete_stale(session_id: str) -> None:
    from services import process_manager as pm
    for row in pm.list_processes(session_id):
        if row.get("name") in (PREVIEW_NAME, INSTALL_NAME) and row.get("status") != "running":
            pm.delete_row(row["id"])


def start(session_id: str, user_id: str, file_id: str = "", confirm_install: bool = False, reinstall: bool = False) -> dict:
    lock = _session_lock(session_id)
    with lock:
        prepared = _prepare(session_id, user_id, file_id or "")
        if not prepared.get("available"):
            return _strip_private(prepared)
        job = _reconcile(session_id)
        if job is not None and _job_active(job):
            return _overlay(prepared, job)
        needs = bool(prepared.get("_needs_install") or reinstall)
        if needs and not confirm_install:
            return _overlay(
                prepared,
                None,
                state="idle",
                need_confirm=True,
                install_command=" ".join(install_argv(prepared["_pm"])),
            )
        _delete_stale(session_id)
        project_abs = prepared["_project_abs"]
        root = prepared["_root"]
        job = _Job(
            session_id=session_id,
            user_id=user_id,
            root=root,
            project_dir=project_abs,
            pm_name=prepared["_pm"],
            script=prepared["_script"],
            needs_install=needs,
            phase="installing" if needs else "starting",
            fp=fingerprint(project_abs, root),
        )
        with _jobs_lock:
            _jobs[session_id] = job
        threading.Thread(target=_run, args=(job,), daemon=True, name="project-preview").start()
        return _overlay(prepared, job)


def stop(session_id: str, user_id: str) -> dict:
    lock = _session_lock(session_id)
    with lock:
        with _jobs_lock:
            job = _jobs.get(session_id)
        if job is None:
            return status(session_id, user_id)
        _stop_job(job)
        return _overlay(_safe_prepare(session_id, user_id), job)


def _stop_job(job: _Job) -> None:
    job.cancel.set()
    job.phase = "stopped"
    job.reason = ""
    job.message = ""
    from services import process_manager as pm
    for db_id in (job.install_id, job.dev_id):
        if db_id:
            try:
                pm.stop(db_id, "user")
            except Exception:
                pass


def _safe_prepare(session_id: str, user_id: str) -> dict:
    try:
        return _prepare(session_id, user_id, "")
    except HTTPException:
        body = _blank()
        body["available"] = True
        return body


def _fail(job: _Job, reason: str, log_tail: str = "") -> None:
    if job.cancel.is_set() or job.phase == "stopped":
        return
    job.phase = "failed"
    job.reason = reason
    job.message = REASON_MESSAGES.get(reason, reason)
    if reason == "cannot_start" and log_tail:
        job.message = f"{job.message} {log_tail}".strip()
    job.log_tail = log_tail or ""
    _log("project_preview", phase="fail", reason=reason, session_id=job.session_id)


def _phase(job: _Job, phase: str) -> bool:
    if job.cancel.is_set() or job.phase == "stopped":
        return False
    job.phase = phase
    return True


def _wait_done(job: _Job, db_id: str, timeout_s: float) -> str:
    """Return ok, fail, timeout, or cancel once the process leaves running."""
    from services import process_manager as pm
    deadline = time.time() + timeout_s
    while True:
        if job.cancel.is_set() or job.phase == "stopped":
            pm.stop(db_id, "user")
            return "cancel"
        proc = pm.get_process(db_id) or {}
        if proc.get("status") != "running":
            code = proc.get("exit_code")
            if code is None:
                time.sleep(POLL_S)
                proc = pm.get_process(db_id) or {}
                code = proc.get("exit_code")
            if proc.get("stopped_by") in ("user", "session_delete", "clear"):
                return "cancel"
            return "ok" if code == 0 else "fail"
        if time.time() > deadline:
            pm.stop(db_id, "user")
            return "timeout"
        time.sleep(POLL_S)


def _url_from_process(db_id: str) -> str | None:
    from services import process_manager as pm
    plain = (pm.read_output(db_id, 0).get("plain") or "")
    found = extract_url(plain)
    if found:
        return found
    for raw in pm.live_urls(db_id):
        found = extract_url(raw)
        if found:
            return found
    return None


def _run(job: _Job) -> None:
    from services import process_manager as pm
    started = time.time()
    _log("project_preview", phase="start", session_id=job.session_id)
    try:
        if job.needs_install:
            if not _phase(job, "installing"):
                return
            row = pm.start(
                job.session_id,
                job.user_id,
                install_argv(job.pm_name),
                job.project_dir,
                INSTALL_NAME,
                job.root,
                extra_env=PREVIEW_ENV,
            )
            job.install_id = row.get("id") or ""
            outcome = _wait_done(job, job.install_id, INSTALL_TIMEOUT_S)
            if outcome == "cancel":
                return
            if outcome == "timeout":
                _fail(job, "install_timeout", tail_log(job.install_id))
                return
            if outcome != "ok":
                _fail(job, "install_failed", tail_log(job.install_id))
                return
        if job.needs_install:
            # The install itself writes the lockfile. Re-baseline so that does
            # not show up as "dependencies changed" on a fresh run.
            try:
                job.fp = fingerprint(job.project_dir, job.root)
            except Exception:
                pass
        if not _phase(job, "starting"):
            return
        row = pm.start(
            job.session_id,
            job.user_id,
            dev_argv(job.pm_name, job.script),
            job.project_dir,
            job.name,
            job.root,
            extra_env={**PREVIEW_ENV, **job.extra_env},
        )
        job.dev_id = row.get("id") or ""
        deadline = time.time() + URL_TIMEOUT_S
        url = ""
        while time.time() < deadline:
            if job.cancel.is_set() or job.phase == "stopped":
                pm.stop(job.dev_id, "user")
                return
            proc = pm.get_process(job.dev_id) or {}
            url = _url_from_process(job.dev_id) or ""
            if url:
                break
            if proc.get("status") != "running":
                _fail(job, "dev_exited", tail_log(job.dev_id))
                return
            time.sleep(POLL_S)
        if not url:
            if job.dev_id:
                pm.stop(job.dev_id, "user")
            _fail(job, "no_url", tail_log(job.dev_id))
            return
        if job.cancel.is_set() or job.phase == "stopped":
            pm.stop(job.dev_id, "user")
            return
        if not probe_ready(url, READY_TIMEOUT_S):
            if job.cancel.is_set() or job.phase == "stopped":
                pm.stop(job.dev_id, "user")
                return
            pm.stop(job.dev_id, "user")
            _log(
                "project_preview",
                phase="probe_failed",
                session_id=job.session_id,
                target=describe_url(url),
                error=_probe_errors.pop(url, ""),
            )
            _fail(job, "not_reachable", tail_log(job.dev_id))
            return
        if job.cancel.is_set() or job.phase == "stopped":
            pm.stop(job.dev_id, "user")
            return
        job.url = url
        job.phase = "running"
        job.reason = ""
        job.message = ""
        _log(
            "project_preview",
            phase="ready",
            session_id=job.session_id,
            ms=int((time.time() - started) * 1000),
        )
    except ValueError as exc:
        _fail(job, "cannot_start", str(exc))
    except Exception as exc:
        _fail(job, "internal")
        _log("project_preview_error", phase="error", error=str(exc), session_id=job.session_id)
