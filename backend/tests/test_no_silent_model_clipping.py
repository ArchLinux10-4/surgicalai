"""New code may not cut text on its way to a model without saying so.

Every large slice in the backend is listed in ``data/model_clip_allowlist.txt``.
For text a model reads, use ``services.model_context.fit`` / ``fit_items``.
For logs, errors or UI text, add the line to the allowlist.
"""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ALLOWLIST = BACKEND / "tests" / "data" / "model_clip_allowlist.txt"
_SLICE = re.compile(r"\[:\s*(\d[\d_]{3,}|[A-Z_]*(MAX|BUDGET|LIMIT)[A-Z_]*)\s*\]")


def _found() -> set[str]:
    rows = set()
    for folder in ("services", "routers"):
        for path in sorted((BACKEND / folder).rglob("*.py")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if _SLICE.search(line):
                    rows.add(f"{path.relative_to(BACKEND)}: {line.strip()}")
    return rows


def test_every_large_slice_is_listed():
    allowed = set(ALLOWLIST.read_text(encoding="utf-8").splitlines())
    new = sorted(_found() - allowed)
    assert not new, "Unlisted slices (use model_context.fit for model input):\n" + "\n".join(new)
