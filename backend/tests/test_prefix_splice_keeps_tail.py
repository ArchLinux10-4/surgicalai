"""A prefix edit must keep the rest of the symbol.

Session 73d118c3: the agent sent old_code covering the first lines of a 40-line
`draw` function and a new_code that added two lines at the top. The splice
checked `_new_code_supplies_symbol_return`, found that new_code did not end like
the symbol, and then promoted new_code to replace the WHOLE symbol. The user
applied it and the animation code after the prefix was gone.

Measured on this repo's own source (scripts/prefix_splice_replay.py): before the
fix 1,536 of 3,734 replayed prefix edits lost their tail (28 percent with a
comment added, 55 percent with a brace added). After: 0 of 5,601.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.pipeline import _apply_snippet_to_symbol  # noqa: E402


def _js_symbol(body_lines: int = 40) -> str:
    rows = ["function draw(t){"]
    for i in range(body_lines):
        rows.append(f"  g.step{i}(t*{i}); if (t>{i}) {{ g.flag{i}=true }}")
    rows.append("  g.restore()")
    rows.append("}")
    return "\n".join(rows) + "\n"


def _prefix(symbol: str, lines: int) -> str:
    return "\n".join(symbol.splitlines()[:lines])


def test_prefix_edit_with_a_comment_keeps_the_tail():
    symbol = _js_symbol()
    old = _prefix(symbol, 3)
    new = "function draw(elapsed){\n  // hold the opening frame\n  const t=Math.max(0,elapsed-.7)\n" + "\n".join(old.splitlines()[1:])
    result, ok, reason = _apply_snippet_to_symbol(symbol, old, new, "splash.mjs")
    assert ok, reason
    assert "g.restore()" in result
    assert result.rstrip().endswith("}")
    assert result.count("g.step20(t*20)") == 1, "the tail must not be duplicated"


def test_prefix_edit_that_adds_a_brace_block_keeps_the_tail():
    symbol = _js_symbol()
    old = _prefix(symbol, 4)
    new = old + "\n  if (!g) {\n    return\n  }"
    result, ok, reason = _apply_snippet_to_symbol(symbol, old, new, "splash.mjs")
    assert ok, reason
    assert "g.restore()" in result
    assert result.count("g.step30(t*30)") == 1
    assert result.rstrip().endswith("}")


def test_python_prefix_edit_keeps_the_final_return():
    rows = ["def build(rows):"] + [f"    x{i} = rows[{i}] * {i}" for i in range(45)] + ["    return x44"]
    symbol = "\n".join(rows) + "\n"
    old = "\n".join(rows[:3])
    new = "def build(rows):\n    # guard first\n    rows = rows or []\n" + "\n".join(rows[1:3])
    result, ok, reason = _apply_snippet_to_symbol(symbol, old, new, "build.py")
    assert ok, reason
    assert result.rstrip().endswith("return x44")
    assert result.count("x40 = rows[40] * 40") == 1


def test_a_real_whole_symbol_rewrite_with_a_short_anchor_is_still_promoted():
    """The behaviour the promotion path exists for must keep working."""
    symbol = _js_symbol()
    old = _prefix(symbol, 1)
    new = "function draw(t){\n  g.clear()\n  g.paint(t)\n  g.restore()\n}\n"
    result, ok, reason = _apply_snippet_to_symbol(symbol, old, new, "splash.mjs")
    assert ok, reason
    assert result.strip() == new.strip()
    assert "step20" not in result
