"""Patching services.pipeline.X must reach every submodule that holds the same object."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

import services.pipeline as pipeline
from pipeline_source import is_split

_MAP = Path(__file__).resolve().parents[2] / "scripts" / "refactor" / "module_map.json"
_ORDER = json.loads(_MAP.read_text())["order"]
_PATCHED = [
    "AsyncAnthropic", "_chat_create", "_dlog", "_get_anthropic_key", "_get_client",
    "_get_client_for_model", "_get_effort_kwargs", "_get_thinking_kwargs",
    "_is_claude_model", "_is_gemini_model", "_max_output_tokens", "_should_use_ollama",
    "_stream_and_collect", "get_grok_client", "get_setting", "run_qa_agent",
]
_STRING_TARGETS = ["run_natural_pipeline_stream", "run_smart_pipeline_stream", "_resolve_key"]

pytestmark = pytest.mark.skipif(not is_split(), reason="package not generated yet")


def _subs():
    return [importlib.import_module(f"services.pipeline.{m}") for m in _ORDER]


@pytest.mark.parametrize("name", _PATCHED)
def test_patch_reaches_every_holder_and_undo_restores(name, monkeypatch):
    old = getattr(pipeline, name)
    holders = [s for s in _subs() if s.__dict__.get(name) is old]
    assert holders, f"{name}: no submodule holds the facade object (test would be vacuous)"
    fake = object()
    with monkeypatch.context() as mp:
        mp.setattr(pipeline, name, fake)
        assert getattr(pipeline, name) is fake
        assert all(s.__dict__[name] is fake for s in holders)
    assert getattr(pipeline, name) is old
    assert all(s.__dict__[name] is old for s in holders)


@pytest.mark.parametrize("name", _STRING_TARGETS)
def test_string_targets_resolve(name, monkeypatch):
    fake = object()
    monkeypatch.setattr(f"services.pipeline.{name}", fake)
    assert getattr(pipeline, name) is fake


def test_nested_patches_restore_in_order(monkeypatch):
    old = pipeline._dlog
    holders = [s for s in _subs() if s.__dict__.get("_dlog") is old]
    assert holders
    a, b = (lambda *x, **k: 1), (lambda *x, **k: 2)
    with monkeypatch.context() as outer:
        outer.setattr(pipeline, "_dlog", a)
        with monkeypatch.context() as inner:
            inner.setattr(pipeline, "_dlog", b)
            assert all(s.__dict__["_dlog"] is b for s in holders)
        assert all(s.__dict__["_dlog"] is a for s in holders)
    assert all(s.__dict__["_dlog"] is old for s in holders)


def test_raising_false_new_name_is_added_and_removed(monkeypatch):
    with monkeypatch.context() as mp:
        mp.setattr(pipeline, "_zz_missing_name", 1, raising=False)
        assert pipeline._zz_missing_name == 1
    assert not hasattr(pipeline, "_zz_missing_name")


def test_unused_name_patch_still_works(monkeypatch):
    monkeypatch.setattr(pipeline, "_zz_unused_probe", 1, raising=False)
    assert pipeline._zz_unused_probe == 1
