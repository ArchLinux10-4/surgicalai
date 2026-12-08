"""Enforce the pipeline package import DAG."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from pipeline_source import is_split

_PKG = Path(__file__).resolve().parents[1] / "services" / "pipeline"
_MAP = Path(__file__).resolve().parents[2] / "scripts" / "refactor" / "module_map.json"


@pytest.mark.skipif(not is_split(), reason="package not generated yet")
def test_relative_imports_match_allowed_dag():
    cfg = json.loads(_MAP.read_text())
    allowed = {k: set(v) for k, v in cfg["allowed_imports"].items()}
    for mod in cfg["order"]:
        tree = ast.parse((_PKG / f"{mod}.py").read_text(encoding="utf-8"))
        used = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                used.add(node.module)
            if (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module == "services.pipeline"
            ):
                raise AssertionError(f"{mod} imports services.pipeline (facade)")
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "services.pipeline" or a.name.startswith("services.pipeline."):
                        raise AssertionError(f"{mod} imports {a.name}")
        assert used <= allowed[mod], f"{mod} imports {sorted(used - allowed[mod])}"
