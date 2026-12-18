"""Streamed whole-file rewrite on the offline path. No live model, no database."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import offline_pipeline as op

START = op.FILE_REWRITE_START
END = op.FILE_REWRITE_END


def _events(monkeypatch, deltas, target_file, *, save=None, truncated=False):
    monkeypatch.setattr(
        op, "get_offline_config", lambda: {"model": "qwen2.5-coder:7b", "base_url": "x"}
    )

    async def _stream(*_a, status=None, **_k):
        for d in deltas:
            yield d
        if status is not None:
            status["truncated"] = truncated

    monkeypatch.setattr(op, "ollama_chat_stream", _stream)
    if save is not None:
        pkg = types.ModuleType("routers")
        pkg.__path__ = []
        mod = types.ModuleType("routers.session_files")
        mod._update_session_file_impl = save
        monkeypatch.setitem(sys.modules, "routers", pkg)
        monkeypatch.setitem(sys.modules, "routers.session_files", mod)

    async def _go():
        out = []
        async for chunk in op._run_offline_edit(target_file, "make it so", "s1", "u1"):
            out.append(json.loads(chunk[len("data: "):]))
        return out

    return asyncio.run(_go())


def _chat_text(events):
    return "".join(e["content"] for e in events if e["type"] == "chat")


def test_unsaved_fallback_does_not_repeat_the_streamed_explanation(monkeypatch):
    events = _events(
        monkeypatch,
        ["Plan: rename the ", "variable.\n", START, "\nx = 2\n", END],
        {"filename": "a.py", "content": "x = 1"},
    )
    text = _chat_text(events)
    assert text.count("Plan: rename the variable.") == 1
    assert "Could not auto-save" in text
    assert "x = 2" in text
    assert START not in text and END not in text


def test_parse_failure_does_not_repeat_the_streamed_text(monkeypatch):
    events = _events(
        monkeypatch,
        ["I cannot ", "do that."],
        {"filename": "a.py", "content": "x = 1"},
    )
    text = _chat_text(events)
    assert text.count("I cannot do that.") == 1
    assert "didn't return the expected rewrite format" in text


def test_parse_failure_when_the_end_marker_is_missing_shows_the_unseen_part(monkeypatch):
    events = _events(
        monkeypatch,
        ["Intro line.\n", START, "\npartial file body"],
        {"filename": "a.py", "content": "x = 1"},
    )
    text = _chat_text(events)
    assert text.count("Intro line.") == 1
    assert "didn't return the expected rewrite format" in text
    assert "partial file body" in text


def test_marker_split_across_chunks_never_leaks_into_chat(monkeypatch):
    cut = len(START) // 2
    events = _events(
        monkeypatch,
        ["Explained.\n", START[:cut], START[cut:], "\ny = 1\n", END],
        {"filename": "a.py", "content": "y = 0"},
    )
    streamed = [e["content"] for e in events if e["type"] == "chat"]
    assert not any("###" in piece for piece in streamed)
    assert _chat_text(events).count("Explained.") == 1


def test_saved_result_has_single_explanation_and_clean_spacing(monkeypatch):
    events = _events(
        monkeypatch,
        ["Done as asked.\n", START, "\nz = 1\n", END],
        {"id": "f1", "filename": "a.py", "content": "z = 0"},
        save=lambda *_a, **_k: {"ok": True},
    )
    text = _chat_text(events)
    assert text.count("Done as asked.") == 1
    assert "`a.py` has been updated." in text
    assert "Done as asked.\n\n\u2705" in text
    assert "\n\n\n" not in text
    assert len([e for e in events if e["type"] == "progress"]) == 2


def test_truncated_output_warns_once_after_the_streamed_text(monkeypatch):
    events = _events(
        monkeypatch,
        ["Heads up.\n", START, "\nw = 1\n", END],
        {"id": "f1", "filename": "a.py", "content": "w = 0"},
        save=lambda *_a, **_k: {"ok": True},
        truncated=True,
    )
    text = _chat_text(events)
    assert text.count("Heads up.") == 1
    assert text.count("cut off before finishing") == 1
