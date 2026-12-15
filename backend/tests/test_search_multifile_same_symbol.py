"""A session-file search must never say "not found" for text that is in the file.

Session 5f3fb45a, final turn ("Is the code correct now?"). The agent searched the
saved InlineDiffCard.tsx for ['compact', '<ConfidenceBadge', '<QABadge',
'<BlastRadius', 'reviewPending']. The first hit inside FileChangeCard (L1569)
printed a window of that symbol. Every later term whose first match was in
FileChangeCard was skipped because the symbol had been "seen", and then reported
as "NOT FOUND: '<QABadge' — not in any uploaded file." although `<QABadge` is at
L1572 and `reviewPending` is on L849, L1467, L1473, L1747 and L1753. The agent
saw the contradiction, said the search was unreliable, and gave a long answer
that never settled whether the header was built.
"""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.pipeline.common import parser  # noqa: E402
from services.pipeline.file_context import _resolve_search_multifile  # noqa: E402

FN = "Card.tsx"


def _component(extra: dict) -> str:
    """One 1000-line component. `extra` maps 0-based body line -> text."""
    body = [f"  const v{i} = {i}" for i in range(1000)]
    for i, text in extra.items():
        body[i] = text
    return "function Card() {\n" + "\n".join(body) + "\n  return null\n}\n"


def _search(src: str, terms: list) -> str:
    smap = parser.parse(src, FN)
    return _resolve_search_multifile(terms, {FN: (smap, {"file_type": "code"})}, {FN: src})


SRC = _component({
    100: "  const reviewPending = compute()",
    600: "  const zzFirst = <Alpha />",
    620: "  const zzSecond = <QABadge />",      # inside the window printed for zzFirst
    950: "  const zzThird = <BlastRadius />",   # far outside that window
})


def test_a_term_far_from_an_earlier_hit_in_the_same_symbol_is_found():
    out = _search(SRC, ["zzFirst", "zzThird"])
    assert "NOT FOUND" not in out, out
    assert "zzThird" in out
    assert "<BlastRadius />" in out, "the second term's own region was never shown"


def test_a_term_inside_an_already_shown_window_is_not_reported_missing():
    out = _search(SRC, ["zzFirst", "<QABadge"])
    assert "NOT FOUND" not in out, out
    assert "<QABadge" in out


def test_a_term_that_is_really_absent_is_still_reported_missing():
    out = _search(SRC, ["zzFirst", "doesNotExistAnywhere"])
    assert "NOT FOUND: 'doesNotExistAnywhere'" in out


def test_the_same_window_is_not_printed_twice():
    out = _search(SRC, ["zzFirst", "<QABadge"])
    assert out.count("const zzFirst = <Alpha />") == 1
