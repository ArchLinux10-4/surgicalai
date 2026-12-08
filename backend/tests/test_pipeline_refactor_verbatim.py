"""Prove Phase 1 moved code verbatim (AST dump hashes match the base manifest)."""
from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

import pytest

from pipeline_source import pipeline_files, pipeline_source, pipeline_tree

_DATA = Path(__file__).resolve().parent / "data" / "pipeline_ast_manifest.json"
_MANIFEST = json.loads(_DATA.read_text())
_PY = f"{sys.version_info.major}.{sys.version_info.minor}"


def _node_names(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, (ast.Try, ast.If)):
        names = []
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                for a in sub.names:
                    names.append((a.asname or a.name).split(".")[0])
            elif isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Name):
                        names.append(t.id)
        return names
    return []


def _entries_from_source(src: str) -> list[tuple]:
    tree = ast.parse(src)
    out = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if not isinstance(node, (
            ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
            ast.Assign, ast.AnnAssign, ast.Try, ast.If,
        )):
            continue
        dump = ast.dump(node, include_attributes=False)
        out.append((
            type(node).__name__,
            tuple(_node_names(node)),
            hashlib.sha256(dump.encode()).hexdigest(),
        ))
    return out


@pytest.mark.skipif(
    _MANIFEST.get("python") != _PY,
    reason=(
        f"AST hashes recorded on Python {_MANIFEST.get('python')}; "
        "ast.dump output differs across minor versions"
    ),
)
def test_source_matches_ast_manifest():
    """Runs in every layout: monolith, mid-move (git mv) and split. The facade is excluded."""
    expected = [
        (e["kind"], tuple(e["names"]), e["hash"])
        for e in _MANIFEST["entries"]
    ]
    actual = []
    for path in pipeline_files(include_init=False):
        actual.extend(_entries_from_source(path.read_text(encoding="utf-8")))
    assert sorted(actual) == sorted(expected), (
        f"verbatim mismatch: missing={set(expected) - set(actual)} "
        f"extra={set(actual) - set(expected)}"
    )


def test_duplicate_definitions_survive():
    src = pipeline_source()
    extracts = [
        n for n in pipeline_tree().body
        if isinstance(n, ast.FunctionDef) and n.name == "_extract_json_from_text"
    ]
    assert len(extracts) == 2
    assert src.count("CHAT_PERSONA =") >= 2
    assert src.count("AGENTIC_TOOLS_V2 =") >= 4
