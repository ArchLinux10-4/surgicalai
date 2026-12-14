"""Project preview helpers and the local dev-server job."""
from __future__ import annotations

import json
import os
import shlex
import signal
import sys
import time
import urllib.request
import uuid

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db  # noqa: E402
from services import process_manager as pm  # noqa: E402
from services import preview_project as pp  # noqa: E402
from services.repo_apply import apply_files, content_sha  # noqa: E402


def _pkg(scripts=None, **extra) -> str:
    data = {"name": "demo", "scripts": scripts or {"dev": "vite"}}
    data.update(extra)
    return json.dumps(data)


def test_pick_script_prefers_dev_and_ignores_empty():
    assert pp.pick_script({"scripts": {"start": "a", "dev": "b"}}) == "dev"
    assert pp.pick_script({"scripts": {"dev": "  ", "start": "serve"}}) == "start"
    assert pp.pick_script({"scripts": {"dev": ""}}) is None
    assert pp.pick_script({"scripts": []}) is None
    assert pp.pick_script({}) is None
    assert pp.pick_script({"scripts": "dev"}) is None


def test_find_project_dir_nearest_root_child_and_rejects(tmp_path):
    root = tmp_path / "repo"
    front = root / "frontend"
    (front / "src").mkdir(parents=True)
    (root / "package.json").write_text(_pkg({"start": "root"}))
    (front / "package.json").write_text(_pkg({"dev": "vite"}))
    found, reason = pp.find_project_dir(root, "frontend/src/App.tsx")
    assert reason is None
    assert found == (front.resolve())

    bare = tmp_path / "bare"
    (bare / "src").mkdir(parents=True)
    (bare / "package.json").write_text(_pkg())
    found, reason = pp.find_project_dir(bare, "src/App.tsx")
    assert found == bare.resolve()
    assert reason is None

    mono = tmp_path / "mono"
    (mono / "frontend").mkdir(parents=True)
    (mono / "frontend" / "package.json").write_text(_pkg())
    (mono / "README.md").write_text("hi")
    found, reason = pp.find_project_dir(mono, "README.md")
    assert found == (mono / "frontend").resolve()
    assert reason is None

    nested = tmp_path / "nm"
    pkg_dir = nested / "node_modules" / "pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "package.json").write_text(_pkg())
    (pkg_dir / "index.js").write_text("")
    found, reason = pp.find_project_dir(nested, "node_modules/pkg/index.js")
    assert found is None
    assert reason == "no_project"

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "package.json").write_text(_pkg())
    jail = tmp_path / "jail"
    jail.mkdir()
    found, reason = pp.find_project_dir(jail, "../outside/file.js")
    assert found is None
    assert reason == "no_project"

    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "link").symlink_to(outside, target_is_directory=True)
    found, reason = pp.find_project_dir(linked, "link/src/App.tsx")
    assert found is None
    assert reason == "no_project"

    empty = tmp_path / "empty"
    empty.mkdir()
    assert pp.find_project_dir(empty, "a.js") == (None, "no_project")

    noscript = tmp_path / "noscript"
    noscript.mkdir()
    (noscript / "package.json").write_text(json.dumps({"name": "x"}))
    assert pp.find_project_dir(noscript, "a.js")[1] == "no_dev_script"


def test_detect_package_manager_and_needs_install(tmp_path):
    root = tmp_path / "repo"
    front = root / "frontend"
    front.mkdir(parents=True)
    (front / "package.json").write_text(_pkg())
    assert pp.detect_package_manager(front, root, {"scripts": {"dev": "x"}}) == "npm"
    (root / "pnpm-lock.yaml").write_text("lock")
    assert pp.detect_package_manager(front, root, {}) == "pnpm"
    (root / "pnpm-lock.yaml").unlink()
    (front / "yarn.lock").write_text("lock")
    assert pp.detect_package_manager(front, root, {}) == "yarn"
    (front / "yarn.lock").unlink()
    (front / "package-lock.json").write_text("{}")
    assert pp.detect_package_manager(front, root, {}) == "npm"
    (front / "package-lock.json").unlink()
    assert pp.detect_package_manager(front, root, {"packageManager": "pnpm@9.0.0"}) == "pnpm"

    assert pp.needs_install(front, root) is True
    (root / "node_modules").mkdir()
    assert pp.needs_install(front, root) is False


def test_extract_url_and_argv_and_docker(monkeypatch):
    colored = "Local: http://localhost:\x1b[1m5173\x1b[22m/\x1b[39m"
    assert pp.extract_url(colored) == "http://localhost:5173/"
    assert "\x1b" not in pp.extract_url(colored)
    assert pp.extract_url("http://0.0.0.0:3000/app") == "http://localhost:3000/app"
    text = "Network: http://192.168.1.5:5173/\n  http://127.0.0.1:5173/"
    assert pp.extract_url(text) == "http://127.0.0.1:5173/"
    assert pp.extract_url("nothing here") is None

    assert pp.install_argv("npm") == ["npm", "install"]
    assert pp.dev_argv("npm", "dev") == ["npm", "run", "dev"]
    assert pp.dev_argv("pnpm", "start") == ["pnpm", "run", "start"]
    assert pp.dev_argv("yarn", "dev") == ["yarn", "dev"]
    for arg in pp.install_argv("npm") + pp.dev_argv("npm", "dev"):
        assert ".." not in arg
        assert not arg.startswith("/")

    monkeypatch.setenv("SURGICALAI_IN_DOCKER", "1")
    assert pp.in_docker() is True


def _init_state(monkeypatch, tmp_path):
    import database as db
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SURGICALAI_IN_DOCKER", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "surgicalai.db")
    pm._path_cache = None
    init_db()
    return db


def _write_npm(bin_dir, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / "npm"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def _npm_body(mode: str, port: int, marker: str = "") -> str:
    py = shlex.quote(sys.executable)
    if mode == "install_fail":
        return 'if [ "$1" = "install" ]; then echo "npm ERR! boom"; exit 1; fi\necho should-not-dev\nexit 1\n'
    if mode == "install_hang":
        return 'if [ "$1" = "install" ]; then sleep 120; exit 0; fi\nexit 0\n'
    if mode == "crash":
        return "echo crashed\nexit 1\n"
    if mode == "no_url":
        return "sleep 30\nexit 0\n"
    touch = f"touch {shlex.quote(marker)}\n" if marker else ""
    return (
        'if [ "$1" = "install" ]; then\n'
        "  echo installing\n"
        "  mkdir -p node_modules\n"
        "  echo '{}' > package-lock.json\n"
        f"  {touch}"
        "  exit 0\n"
        "fi\n"
        'echo "BROWSER=$BROWSER"\n'
        f"printf 'Local: http://127.0.0.1:\\033[1m%s\\033[22m/\\033[39m\\n' '{port}'\n"
        f"exec {py} -m http.server {port} --bind 127.0.0.1\n"
    )


def _use_npm(monkeypatch, tmp_path, mode: str, port: int = 0, marker: str = "") -> None:
    bin_dir = tmp_path / f"bin-{mode}-{port}"
    _write_npm(bin_dir, _npm_body(mode, port, marker))
    monkeypatch.setattr(pm, "resolve_login_path", lambda: f"{bin_dir}:/usr/bin:/bin")
    pm._path_cache = None


def _free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _seed(db, root, sids, *, repo_path="src/App.tsx", content="export {}", base_sha="", filename="", user="user-a", with_file=True):
    sid = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    fid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO repositories (id, user_id, name, root_path) VALUES (?, ?, ?, ?)",
            (repo_id, user, "proj", str(root)),
        )
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id, repository_id) VALUES (?, ?, ?, ?)",
            (sid, "t", user, repo_id),
        )
        if with_file:
            conn.execute(
                """INSERT INTO session_files
                   (id, session_id, filename, content, repo_path, base_sha)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (fid, sid, filename or (os.path.basename(repo_path) if repo_path else "file.txt"), content, repo_path, base_sha),
            )
        conn.commit()
    sids.append(sid)
    return sid, fid


def _wait(sid, fid, predicate, timeout=12):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = pp.status(sid, "user-a", fid)
        if predicate(last):
            return last
        time.sleep(0.05)
    raise AssertionError(last)


@pytest.fixture
def world(monkeypatch, tmp_path):
    db = _init_state(monkeypatch, tmp_path)
    monkeypatch.setattr(pp, "in_docker", lambda: False)
    monkeypatch.setattr(pp, "POLL_S", 0.05)
    monkeypatch.setattr(pp, "URL_TIMEOUT_S", 8)
    monkeypatch.setattr(pp, "READY_TIMEOUT_S", 5)
    monkeypatch.setattr(pp, "INSTALL_TIMEOUT_S", 8)
    sids: list[str] = []
    info = {"db": db, "tmp": tmp_path, "sids": sids, "monkeypatch": monkeypatch}
    yield info
    for sid in list(sids):
        try:
            pp.stop(sid, "user-a")
        except Exception:
            pass
        try:
            pm.stop_session(sid)
        except Exception:
            pass
    with pp._jobs_lock:
        pp._jobs.clear()


def _app(world, *, modules=False, repo_path="src/App.tsx"):
    root = world["tmp"] / f"app-{uuid.uuid4().hex[:8]}"
    (root / "src").mkdir(parents=True)
    (root / "package.json").write_text(_pkg())
    (root / "src" / "App.tsx").write_text("export {}\n")
    if modules:
        (root / "node_modules").mkdir()
    return root


def test_status_never_spawns(world, monkeypatch):
    root = _app(world)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    def boom(*_args, **_kwargs):
        raise AssertionError("status spawned a process")
    monkeypatch.setattr(pm, "start", boom)
    body = pp.status(sid, "user-a", fid)
    assert body["available"] is True
    assert body["state"] == "idle"
    assert body["dev_command"] == "npm run dev"


def test_confirm_then_install_and_dev(world, monkeypatch):
    port = _free_port()
    root = _app(world)
    _use_npm(monkeypatch, world["tmp"], "ok", port)
    sid, fid = _seed(world["db"], root, world["sids"], repo_path="src/App.tsx")
    first = pp.start(sid, "user-a", fid, confirm_install=False)
    assert first["need_confirm"] is True
    assert first["install_command"] == "npm install"
    assert pm.list_processes(sid) == []

    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] in ("running", "failed"))
    assert st["state"] == "running", st
    assert st["url"] == f"http://127.0.0.1:{port}/"
    assert "\x1b" not in st["url"]
    names = {row["name"] for row in pm.list_processes(sid)}
    assert pp.PREVIEW_NAME in names
    assert pp.INSTALL_NAME in names
    plain = pm.read_output(st["process_id"], 0).get("plain") or ""
    assert "BROWSER=none" in plain
    # Real npm writes a lockfile during install. That must not read as "dependencies changed".
    assert (root / "package-lock.json").is_file()
    assert st["restart_hint"] is None, st["restart_hint"]

    again = pp.status(sid, "user-a", "")
    assert again["state"] == "running"
    assert again["url"] == st["url"]


def test_start_twice_is_one_server(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "running")
    third = pp.start(sid, "user-a", fid, confirm_install=True)
    assert third["process_id"] == st["process_id"]
    running = [
        row for row in pm.list_processes(sid)
        if row["name"] == pp.PREVIEW_NAME and row["status"] == "running"
    ]
    assert len(running) == 1


def test_freshness_serves_disk_then_apply(world, monkeypatch):
    root = _app(world, modules=True)
    (root / "page.txt").write_text("old\n")
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(
        world["db"], root, world["sids"],
        repo_path="page.txt",
        filename="page.txt",
        content="new\n",
        base_sha=content_sha("old\n"),
    )
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "running")
    assert any(item["id"] == fid and item["disk_state"] == "pending" for item in st["unsaved_files"])
    assert urllib.request.urlopen(st["url"] + "page.txt", timeout=2).read() == b"old\n"
    apply_files(sid, "user-a", [fid], False)
    st2 = pp.status(sid, "user-a", fid)
    assert st2["unsaved_total"] == 0
    assert urllib.request.urlopen(st["url"] + "page.txt", timeout=2).read() == b"new\n"


def test_restart_hint_deps_config_and_clears_on_start(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    _wait(sid, fid, lambda body: body["state"] == "running")
    pkg_path = root / "package.json"
    data = json.loads(pkg_path.read_text())
    data["version"] = "9.9.9"
    pkg_path.write_text(json.dumps(data))
    assert pp.status(sid, "user-a", fid)["restart_hint"] is None

    data["dependencies"] = {"left-pad": "1.0.0"}
    pkg_path.write_text(json.dumps(data))
    assert pp.status(sid, "user-a", fid)["restart_hint"] == "deps"
    data.pop("dependencies", None)
    pkg_path.write_text(json.dumps(data))
    assert pp.status(sid, "user-a", fid)["restart_hint"] is None

    (root / "package-lock.json").write_text("{}\n")
    assert pp.status(sid, "user-a", fid)["restart_hint"] == "deps"
    (root / "package-lock.json").unlink()
    assert pp.status(sid, "user-a", fid)["restart_hint"] is None

    (root / "vite.config.ts").write_text("export default {}\n")
    assert pp.status(sid, "user-a", fid)["restart_hint"] == "config"
    pp.stop(sid, "user-a")
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "running")
    assert st["restart_hint"] is None


def test_reinstall_confirms_then_runs_install(world, monkeypatch):
    root = _app(world, modules=True)
    marker = root / "did-install"
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port(), marker=str(marker))
    sid, fid = _seed(world["db"], root, world["sids"])
    first = pp.start(sid, "user-a", fid, confirm_install=False, reinstall=True)
    assert first["need_confirm"] is True
    assert first["install_command"] == "npm install"
    assert marker.exists() is False
    assert pm.list_processes(sid) == []
    pp.start(sid, "user-a", fid, confirm_install=True, reinstall=True)
    _wait(sid, fid, lambda body: body["state"] == "running")
    assert marker.is_file()


def test_status_without_job_reports_folder_and_disk(world):
    sid = str(uuid.uuid4())
    with world["db"].get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.commit()
    world["sids"].append(sid)
    body = pp.status(sid, "user-a", "")
    assert body["available"] is False
    assert body["reason"] == "no_folder"

    root = _app(world, modules=True)
    sid2, fid2 = _seed(world["db"], root, world["sids"], repo_path="", filename="notes.md")
    missing = pp.status(sid2, "user-a", fid2)
    assert missing["reason"] == "file_not_on_disk"


def test_install_fail_stops_before_dev(world, monkeypatch):
    root = _app(world)
    _use_npm(monkeypatch, world["tmp"], "install_fail")
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "failed")
    assert st["reason"] == "install_failed"
    assert "boom" in st["log_tail"]
    assert all(row["name"] != pp.PREVIEW_NAME for row in pm.list_processes(sid))


def test_install_hang_stop(world, monkeypatch):
    monkeypatch.setattr(pp, "INSTALL_TIMEOUT_S", 30)
    root = _app(world)
    _use_npm(monkeypatch, world["tmp"], "install_hang")
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    _wait(sid, fid, lambda body: body["state"] == "installing")
    stopped = pp.stop(sid, "user-a")
    assert stopped["state"] == "stopped"
    deadline = time.time() + 5
    while time.time() < deadline:
        if all(row["status"] != "running" for row in pm.list_processes(sid)):
            break
        time.sleep(0.05)
    assert all(row["status"] != "running" for row in pm.list_processes(sid))


def test_crash_stays_failed(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "crash")
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "failed")
    assert st["reason"] == "dev_exited"
    again = pp.status(sid, "user-a", fid)
    assert again["state"] == "failed"
    assert again["reason"] == "dev_exited"


def test_no_url_stops_process(world, monkeypatch):
    monkeypatch.setattr(pp, "URL_TIMEOUT_S", 1.2)
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "no_url")
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "failed", timeout=8)
    assert st["reason"] == "no_url"
    proc = pm.get_process(st["process_id"]) if st["process_id"] else None
    assert proc is None or proc.get("status") != "running"


def test_dev_exit_reconciles(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "running")
    proc = pm.get_process(st["process_id"])
    os.kill(int(proc["pid"]), signal.SIGTERM)
    failed = _wait(sid, fid, lambda body: body["state"] == "failed")
    assert failed["reason"] == "dev_exited"


def test_stop_session_returns_idle(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    _wait(sid, fid, lambda body: body["state"] == "running")
    pm.stop_session(sid)
    body = pp.status(sid, "user-a", fid)
    assert body["state"] == "idle"


def test_session_cap_cannot_start(world, monkeypatch):
    root = _app(world, modules=True)
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], root, world["sids"])
    for _ in range(4):
        pm.start(sid, "user-a", [sys.executable, "-c", "import time; time.sleep(30)"], str(root), root=str(root))
    pp.start(sid, "user-a", fid, confirm_install=True)
    st = _wait(sid, fid, lambda body: body["state"] == "failed")
    assert st["reason"] == "cannot_start"
    assert "per chat" in st["message"]


def test_retry_deletes_stale_rows(world, monkeypatch):
    root = _app(world)
    _use_npm(monkeypatch, world["tmp"], "install_fail")
    sid, fid = _seed(world["db"], root, world["sids"])
    pp.start(sid, "user-a", fid, confirm_install=True)
    _wait(sid, fid, lambda body: body["state"] == "failed")
    assert len(pm.list_processes(sid)) == 1
    pp.start(sid, "user-a", fid, confirm_install=True)
    _wait(sid, fid, lambda body: body["state"] == "failed")
    assert len(pm.list_processes(sid)) == 1


def test_protected_path_and_monorepo_and_missing_tool(world, monkeypatch):
    hidden = world["tmp"] / ".hidden"
    hidden.mkdir()
    (hidden / "package.json").write_text(_pkg())
    _use_npm(monkeypatch, world["tmp"], "ok", _free_port())
    sid, fid = _seed(world["db"], hidden, world["sids"], repo_path="package.json")
    blocked = pp.status(sid, "user-a", fid)
    assert blocked["reason"] == "protected_path"
    assert pm.list_processes(sid) == []

    mono = world["tmp"] / "mono"
    front = mono / "frontend"
    (front / "src").mkdir(parents=True)
    (front / "package.json").write_text(_pkg())
    (front / "node_modules").mkdir()
    (front / "src" / "x.tsx").write_text("export {}\n")
    port = _free_port()
    _use_npm(monkeypatch, world["tmp"], "ok", port)
    sid2, fid2 = _seed(world["db"], mono, world["sids"], repo_path="frontend/src/x.tsx", filename="x.tsx")
    pp.start(sid2, "user-a", fid2, confirm_install=True)
    st = _wait(sid2, fid2, lambda body: body["state"] == "running")
    assert st["project_dir"] == "frontend"
    dev = next(row for row in pm.list_processes(sid2) if row["name"] == pp.PREVIEW_NAME)
    assert os.path.realpath(dev["cwd"]) == os.path.realpath(str(front))

    bare = _app(world, modules=True)
    empty_bin = world["tmp"] / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setattr(pm, "resolve_login_path", lambda: str(empty_bin))
    sid3, fid3 = _seed(world["db"], bare, world["sids"])
    missing = pp.status(sid3, "user-a", fid3)
    assert missing["reason"] == "missing_tool"
    assert missing["message"] == "Install Node.js to run project previews."


# ── local https dev servers (mkcert / self-signed) ──────────────────────────

def _make_cert(directory):
    import shutil
    import subprocess
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is not installed")
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    return cert, key


def _https_server_script(directory, cert, key, port) -> str:
    script = directory / f"https_server_{port}.py"
    script.write_text(
        "import http.server, ssl\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(b'ok')\n"
        "    def log_message(self, *a): pass\n"
        f"srv = http.server.HTTPServer(('127.0.0.1', {port}), H)\n"
        "ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)\n"
        f"ctx.load_cert_chain({str(cert)!r}, {str(key)!r})\n"
        "srv.socket = ctx.wrap_socket(srv.socket, server_side=True)\n"
        "srv.serve_forever()\n"
    )
    return str(script)


def test_loopback_tls_context_only_for_https_on_this_machine():
    assert pp._loopback_tls_context("http://localhost:5173/") is None
    assert pp._loopback_tls_context("http://127.0.0.1:3000/") is None
    assert pp._loopback_tls_context("https://example.com/") is None
    assert pp._loopback_tls_context("https://localhost.evil.com:5173/") is None
    assert pp._loopback_tls_context("https://10.0.0.5:5173/") is None
    assert pp._loopback_tls_context("not a url") is None
    for url in ("https://localhost:5174/", "https://127.0.0.1:5174/", "https://[::1]:5174/", "HTTPS://LOCALHOST:5174/"):
        ctx = pp._loopback_tls_context(url)
        assert ctx is not None, url
        import ssl
        assert ctx.verify_mode == ssl.CERT_NONE


def test_describe_url_drops_path_and_query():
    assert pp.describe_url("https://localhost:5174/?token=secret#x") == "https://localhost:5174"
    assert pp.describe_url("http://127.0.0.1:3000/a/b") == "http://127.0.0.1:3000"
    assert pp.describe_url("http://localhost/") == "http://localhost"


def test_probe_ready_accepts_local_self_signed_https(tmp_path):
    import subprocess
    cert, key = _make_cert(tmp_path)
    port = _free_port()
    proc = subprocess.Popen([sys.executable, _https_server_script(tmp_path, cert, key, port, )])
    try:
        assert pp.probe_ready(f"https://127.0.0.1:{port}/", 6) is True
        assert pp.probe_ready(f"https://localhost:{port}/", 6) is True
    finally:
        proc.kill()
        proc.wait()


def test_probe_ready_still_false_when_nothing_listens():
    port = _free_port()
    started = time.time()
    assert pp.probe_ready(f"https://127.0.0.1:{port}/", 1.2) is False
    assert pp.probe_ready(f"http://127.0.0.1:{port}/", 1.2) is False
    assert time.time() - started < 6
    assert pp._probe_errors.get(f"https://127.0.0.1:{port}/") == "ConnectionRefusedError"


def test_https_dev_server_reaches_running_and_stops_clean(world, monkeypatch):
    cert, key = _make_cert(world["tmp"])
    port = _free_port()
    script = _https_server_script(world["tmp"], cert, key, port)
    py = shlex.quote(sys.executable)
    bin_dir = world["tmp"] / "bin-https"
    _write_npm(
        bin_dir,
        f"printf '  Local:   https://localhost:%s/\\n' '{port}'\nexec {py} {shlex.quote(script)}\n",
    )
    monkeypatch.setattr(pm, "resolve_login_path", lambda: f"{bin_dir}:/usr/bin:/bin")
    pm._path_cache = None
    root = _app(world, modules=True)
    sid, fid = _seed(world["db"], root, world["sids"])

    for _ in range(2):  # start, stop, start again, stop again
        pp.start(sid, "user-a", fid, confirm_install=True)
        st = _wait(sid, fid, lambda body: body["state"] in ("running", "failed"))
        assert st["state"] == "running", st
        assert st["url"] == f"https://localhost:{port}/"
        dev = next(row for row in pm.list_processes(sid) if row["name"] == pp.PREVIEW_NAME)
        pid, pgid = dev["pid"], dev["pgid"]
        pp.stop(sid, "user-a")
        time.sleep(0.3)
        for target in (pid,):
            with pytest.raises(ProcessLookupError):
                os.kill(target, 0)
        with pytest.raises(ProcessLookupError):
            os.killpg(pgid, 0)
        assert pp.probe_ready(f"http://127.0.0.1:{port}/", 0.6) is False
