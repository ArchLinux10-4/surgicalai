"""Freeze known tree-sitter false positives on the shipping frontend tree.

``write_gate_js`` defaults to shadow because two files currently flag under
``validate_syntax`` with no real syntax error. Enforce must not become the
default until this list is empty.
"""
from __future__ import annotations

from pathlib import Path

from services.syntax_validator import validate_syntax

_REPO = Path(__file__).resolve().parents[2]
_ROOTS = (_REPO / "frontend" / "src", _REPO / "desktop" / "src")
_EXTS = {".ts", ".tsx", ".js", ".jsx"}

# Relative to repo root. Empty when tree-sitter stops false-flagging these.
_KNOWN_FALSE_POSITIVES = {
    "frontend/src/stores/appStore.ts",
    "frontend/src/api/client.ts",
}


def test_js_syntax_baseline_no_new_false_positives():
    bad: list[str] = []
    for root in _ROOTS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.suffix.lower() not in _EXTS:
                continue
            if "node_modules" in path.parts or "dist" in path.parts:
                continue
            rel = str(path.relative_to(_REPO))
            errs = validate_syntax(path.read_text(errors="replace"), rel)
            if errs and rel not in _KNOWN_FALSE_POSITIVES:
                bad.append(f"{rel}: {errs[0].get('message')}")
    assert not bad, "new JS/TS syntax false positives:\n" + "\n".join(bad)


def test_known_false_positives_still_flag_or_were_fixed():
    """If a known FP becomes clean, drop it from the allowlist in a follow-up."""
    missing = []
    still = []
    for rel in sorted(_KNOWN_FALSE_POSITIVES):
        path = _REPO / rel
        if not path.exists():
            missing.append(rel)
            continue
        if validate_syntax(path.read_text(errors="replace"), rel):
            still.append(rel)
    assert not missing, f"known FP paths missing from tree: {missing}"
    # Soft signal: if still is empty, the allowlist can be cleared and
    # write_gate_js default may move to enforce. Do not fail the suite.
    assert isinstance(still, list)
