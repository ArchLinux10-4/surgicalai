"""The bundled Ollama binary is served headless, only when the env var points at it."""
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import bundled_ollama


class _Proc:
    pid = 4242

    def poll(self):
        return None


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(bundled_ollama, "_proc", None)
    monkeypatch.setattr(bundled_ollama, "_last_open", 0.0)
    monkeypatch.setattr(bundled_ollama, "_swept", True)
    monkeypatch.setattr(bundled_ollama.time, "sleep", lambda _s: None)


def _app(tmp_path: Path) -> Path:
    app = tmp_path / "Ollama.app"
    binary = app / "Contents" / "Resources" / "ollama"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    return app


def _record_popen(monkeypatch):
    started = []

    def fake(args, **kwargs):
        started.append((args, kwargs))
        return _Proc()

    monkeypatch.setattr(bundled_ollama.subprocess, "Popen", fake)
    return started


def test_ensure_started_is_a_noop_without_the_app_env(monkeypatch):
    monkeypatch.delenv("SURGICALAI_OLLAMA_APP", raising=False)
    monkeypatch.setattr(bundled_ollama, "_tags_ok", lambda base: False)
    started = _record_popen(monkeypatch)
    assert bundled_ollama.ensure_started("http://127.0.0.1:11434", wait_s=0) is False
    assert started == []


def test_ensure_started_serves_headless_with_cloud_off(monkeypatch, tmp_path):
    app = _app(tmp_path)
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(app))
    seen = {"n": 0}

    def tags(_base):
        seen["n"] += 1
        return seen["n"] > 1

    monkeypatch.setattr(bundled_ollama, "_tags_ok", tags)
    started = _record_popen(monkeypatch)
    assert bundled_ollama.ensure_started("http://localhost:11500", wait_s=1) is True
    args, kwargs = started[0]
    assert args == [str(app / "Contents" / "Resources" / "ollama"), "serve"]
    env = kwargs["env"]
    assert env["OLLAMA_NO_CLOUD"] == "1"
    assert env["OLLAMA_HOST"] == "127.0.0.1:11500"
    assert env["OLLAMA_NUM_PARALLEL"] == "1"


def test_ensure_started_never_serves_for_a_remote_url(monkeypatch, tmp_path):
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(_app(tmp_path)))
    monkeypatch.setattr(bundled_ollama, "_tags_ok", lambda base: False)
    started = _record_popen(monkeypatch)
    assert bundled_ollama.ensure_started("http://example.com:11434", wait_s=0) is False
    assert started == []


def test_ensure_started_uses_a_server_that_is_already_up(monkeypatch, tmp_path):
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(_app(tmp_path)))
    monkeypatch.setattr(bundled_ollama, "_tags_ok", lambda base: True)
    started = _record_popen(monkeypatch)
    assert bundled_ollama.ensure_started("http://127.0.0.1:11434") is True
    assert started == []


def test_kill_leftovers_only_stops_processes_from_inside_the_app(monkeypatch, tmp_path):
    app = _app(tmp_path)
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(app))
    monkeypatch.setattr(bundled_ollama, "_process_table", lambda: [
        (11, f"{app}/Contents/MacOS/Ollama"),
        (12, f"{app}/Contents/Resources/ollama serve"),
        (13, "/Applications/Ollama.app/Contents/Resources/ollama serve"),
        (14, f"tail -f {app}/x.log"),
    ])
    killed = []
    monkeypatch.setattr(bundled_ollama.os, "kill", lambda pid, sig: killed.append(pid))
    assert bundled_ollama.kill_leftovers() == 2
    assert killed == [11, 12]
