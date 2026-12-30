"""Run the Ollama binary shipped inside the Mac app, headless.

Chat and model downloads already talk to Ollama over HTTP
(services/offline/offline_client.py and routers/settings.py). This module only
starts a server when SURGICALAI_OLLAMA_APP is set and nothing is answering on
the saved URL. It never pulls a model.

The bundled Ollama.app is not opened: its menu bar app checks ollama.com for
updates with a device id. `ollama serve` with OLLAMA_NO_CLOUD=1 does neither.
A server the user already runs is used as it is.
"""
from __future__ import annotations

import atexit
import os
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit

import httpx

from .local_only import is_local_url

_DEFAULT_PORT = 11434
_last_open = 0.0
_proc: subprocess.Popen | None = None
_swept = False
_lock = threading.Lock()


def bundled_app_path() -> str:
    return (os.environ.get("SURGICALAI_OLLAMA_APP") or "").strip()


def _binary(app: str) -> str:
    return os.path.join(app, "Contents", "Resources", "ollama")


def _tags_ok(base: str) -> bool:
    try:
        r = httpx.get(f"{base.rstrip('/')}/api/tags", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def _process_table() -> list[tuple[int, str]]:
    out = subprocess.run(
        ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10, check=False,
    ).stdout
    rows = []
    for line in out.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit():
            rows.append((int(pid), command.strip()))
    return rows


def kill_leftovers() -> int:
    """Stop Ollama processes left running from inside this app (not the user's own)."""
    app = bundled_app_path()
    if not app:
        return 0
    prefix = app.rstrip("/") + "/"
    own = _proc.pid if _proc and _proc.poll() is None else None
    killed = 0
    try:
        rows = _process_table()
    except Exception:
        return 0
    for pid, command in rows:
        if pid in (own, os.getpid()) or not command.startswith(prefix):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except OSError:
            pass
    if killed:
        time.sleep(0.5)
    return killed


def _log_file():
    state = (os.environ.get("SURGICALAI_STATE_DIR") or "").strip()
    if not state:
        return subprocess.DEVNULL
    try:
        return open(os.path.join(state, "ollama.log"), "ab")
    except OSError:
        return subprocess.DEVNULL


def serve_env(base: str) -> dict:
    port = urlsplit(base if "://" in base else f"http://{base}").port or _DEFAULT_PORT
    env = dict(os.environ)
    env.update({
        "OLLAMA_HOST": f"127.0.0.1:{port}",
        "OLLAMA_NO_CLOUD": "1",
        # One request at a time: a second slot doubles the context memory.
        "OLLAMA_NUM_PARALLEL": "1",
    })
    return env


def _start(app: str, base: str) -> None:
    global _proc
    if _proc and _proc.poll() is None:
        return
    log = _log_file()
    try:
        _proc = subprocess.Popen(
            [_binary(app), "serve"], env=serve_env(base), stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, start_new_session=True,
        )
    finally:
        if hasattr(log, "close"):
            log.close()


def ensure_started(base: str, *, wait_s: float = 8.0) -> bool:
    """Start the bundled server if the saved URL is down. No-op without the env var."""
    global _last_open, _swept
    app = bundled_app_path()
    with _lock:
        if app and not _swept:
            _swept = True
            kill_leftovers()
    if _tags_ok(base):
        return True
    if not app or not os.path.isfile(_binary(app)) or not is_local_url(base):
        return False
    with _lock:
        now = time.monotonic()
        if now - _last_open > 30:
            _last_open = now
            try:
                _start(app, base)
            except OSError:
                return False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _tags_ok(base):
            return True
        time.sleep(0.4)
    return False


def stop() -> None:
    """Stop the server this process started, with its model runners."""
    global _proc, _last_open
    proc, _proc, _last_open = _proc, None, 0.0
    if not proc or proc.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
            proc.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return


atexit.register(stop)
