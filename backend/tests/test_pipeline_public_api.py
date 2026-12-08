"""Public surface of services.pipeline must match the pre-split snapshot."""
from __future__ import annotations

import importlib
import inspect
import json
from pathlib import Path

import pytest

import services.pipeline as pipeline
from pipeline_source import is_split

_DATA = Path(__file__).resolve().parent / "data" / "pipeline_public_api.json"
_MAP = Path(__file__).resolve().parents[2] / "scripts" / "refactor" / "module_map.json"


def test_public_names_and_signatures():
    expected = json.loads(_DATA.read_text())
    for name, meta in expected.items():
        assert hasattr(pipeline, name), f"missing public name: {name}"
        obj = getattr(pipeline, name)
        assert type(obj).__name__ == meta["type"], f"{name} type changed"
        if meta.get("signature") and callable(obj) and not isinstance(obj, type):
            assert str(inspect.signature(obj)) == meta["signature"], f"{name} signature changed"


@pytest.mark.skipif(not is_split(), reason="package not generated yet")
def test_facade_aliases_home_module_objects():
    name_to_mod = {}
    for mod, names in json.loads(_MAP.read_text())["names"].items():
        for n in names:
            name_to_mod[n] = mod
    for name, mod in name_to_mod.items():
        if not hasattr(pipeline, name):
            continue
        home = importlib.import_module(f"services.pipeline.{mod}")
        if not hasattr(home, name):
            continue
        assert getattr(pipeline, name) is getattr(home, name), (
            f"{name} not identity-aliased from {mod}"
        )
