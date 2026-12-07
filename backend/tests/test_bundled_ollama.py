"""Bundled Ollama.app is opened only when the env var points at it."""
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import bundled_ollama


def test_ensure_started_is_a_noop_without_the_app_env(monkeypatch):
    monkeypatch.delenv("SURGICALAI_OLLAMA_APP", raising=False)
    calls = []
    monkeypatch.setattr(bundled_ollama, "_tags_ok", lambda base: False)
    monkeypatch.setattr(bundled_ollama.subprocess, "run", lambda *a, **k: calls.append(a))
    assert bundled_ollama.ensure_started("http://127.0.0.1:11434", wait_s=0) is False
    assert calls == []


def test_ensure_started_opens_the_bundled_app(monkeypatch, tmp_path):
    app = tmp_path / "Ollama.app"
    app.mkdir()
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(app))
    bundled_ollama._last_open = 0.0
    seen = {"n": 0}

    def tags(_base):
        seen["n"] += 1
        return seen["n"] > 1

    opened = []
    monkeypatch.setattr(bundled_ollama, "_tags_ok", tags)
    monkeypatch.setattr(bundled_ollama.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        bundled_ollama.subprocess,
        "run",
        lambda args, **k: opened.append(args),
    )
    assert bundled_ollama.ensure_started("http://127.0.0.1:11434", wait_s=1) is True
    assert opened == [["open", "-a", str(app)]]


def test_ensure_started_skips_open_when_already_up(monkeypatch, tmp_path):
    app = tmp_path / "Ollama.app"
    app.mkdir()
    monkeypatch.setenv("SURGICALAI_OLLAMA_APP", str(app))
    monkeypatch.setattr(bundled_ollama, "_tags_ok", lambda base: True)
    opened = []
    monkeypatch.setattr(bundled_ollama.subprocess, "run", lambda *a, **k: opened.append(a))
    assert bundled_ollama.ensure_started("http://127.0.0.1:11434") is True
    assert opened == []
