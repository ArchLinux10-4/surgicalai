"""The Mac helper restarts itself when its files change."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
NAMES = ("macos-folder-helper.py", "local_agent_core.py", "sandbox_profile.py")


def _health(port, wanted):
    deadline = time.time() + 15
    seen = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                seen = json.loads(resp.read())
        except OSError:
            seen = None
        if seen == wanted:
            break
        time.sleep(0.1)
    return seen


def test_restarts_on_change_but_not_into_broken_code(tmp_path):
    for name in NAMES:
        shutil.copy(SCRIPTS / name, tmp_path / name)
    helper = tmp_path / NAMES[0]
    original = helper.read_text(encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, str(helper)],
        env={**os.environ, "SURGICALAI_PICKER_PORT": str(port),
             "SURGICALAI_HELPER_WATCH_S": "0.2", "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert _health(port, {"ok": True}) == {"ok": True}
        helper.write_text(original + "\ndef broken(:\n", encoding="utf-8")
        time.sleep(1)
        assert _health(port, {"ok": True}) == {"ok": True}
        helper.write_text(
            original.replace('payload = {"ok": True}', 'payload = {"ok": True, "v": 2}'),
            encoding="utf-8")
        assert _health(port, {"ok": True, "v": 2}) == {"ok": True, "v": 2}
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait()
