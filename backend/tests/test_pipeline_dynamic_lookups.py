"""Lock the globals().get('_finalize_snippet_apply') dynamic lookup."""
from __future__ import annotations

from pathlib import Path

import services.pipeline as pipeline

_PKG = Path(__file__).resolve().parents[1] / "services" / "pipeline"


def test_finalize_snippet_apply_shares_module_with_apply():
    apply = pipeline._apply_snippet_to_symbol
    finalize = pipeline._finalize_snippet_apply
    assert apply.__module__ == finalize.__module__
    assert "_finalize_snippet_apply" in apply.__globals__
    assert apply.__globals__["_finalize_snippet_apply"] is finalize
    if _PKG.is_dir():
        assert apply.__module__.endswith("snippet_apply")
