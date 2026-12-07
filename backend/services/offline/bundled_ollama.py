"""Start the Ollama.app shipped inside the Mac app.

Chat and model downloads already talk to Ollama over HTTP
(services/offline/offline_client.py and routers/settings.py). This module
only opens that app when SURGICALAI_OLLAMA_APP is set and nothing is
answering on the saved URL. It never pulls a model.
"""
from __future__ import annotations

import os
import subprocess
import time

import httpx

_last_open = 0.0


def bundled_app_path() -> str:
    return (os.environ.get("SURGICALAI_OLLAMA_APP") or "").strip()


def _tags_ok(base: str) -> bool:
    try:
        r = httpx.get(f"{base.rstrip('/')}/api/tags", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def ensure_started(base: str, *, wait_s: float = 8.0) -> bool:
    """Open the bundled Ollama app if the server is down. No-op without the env var."""
    global _last_open
    if _tags_ok(base):
        return True
    app = bundled_app_path()
    if not app or not os.path.isdir(app):
        return False
    now = time.monotonic()
    if now - _last_open > 30:
        _last_open = now
        subprocess.run(["open", "-a", app], check=False, timeout=15)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _tags_ok(base):
            return True
        time.sleep(0.4)
    return False
