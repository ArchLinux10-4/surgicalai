"""Patching services.pipeline.X must reach the home submodule."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import services.pipeline as pipeline

_MAP = Path(__file__).resolve().parents[2] / "scripts" / "refactor" / "module_map.json"
_PKG = Path(__file__).resolve().parents[1] / "services" / "pipeline"

_PATCH_NAMES = [
    "_dlog", "_chat_create", "_get_anthropic_key", "_get_client",
    "_is_claude_model", "_max_output_tokens", "_should_use_ollama",
    "get_setting", "run_qa_agent",
]


def test_setattr_forwards_to_home_module(monkeypatch):
    if not _PKG.is_dir():
        return
    name_to_mod = {}
    for mod, names in json.loads(_MAP.read_text())["names"].items():
        for n in names:
            name_to_mod[n] = mod

    for name in _PATCH_NAMES:
        if not hasattr(pipeline, name):
            continue
        home_name = name_to_mod.get(name)
        if not home_name:
            continue
        home = importlib.import_module(f"services.pipeline.{home_name}")
        if not hasattr(home, name):
            continue
        original = getattr(pipeline, name)
        fake = object()
        monkeypatch.setattr(pipeline, name, fake)
        assert getattr(pipeline, name) is fake
        assert getattr(home, name) is fake
        # undo via monkeypatch teardown happens automatically; also verify identity restore path
        monkeypatch.setattr(pipeline, name, original)
        assert getattr(home, name) is original


def test_string_target_run_natural(monkeypatch):
    called = {}

    async def fake(*a, **k):
        called["yes"] = True
        if False:
            yield ""

    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", fake)
    assert pipeline.run_natural_pipeline_stream is fake
