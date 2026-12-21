"""Drop a change that a sibling change already contains (pure).

Log bd721882: a line splice over 88-148 rewrote two functions, and a second block rewrote one
of them again. Both became cards; QA judged the second before the file-level companions existed,
blocked it, and nothing could clear it. The per-symbol merge in the resolution loop is keyed by
symbol, so the two never met.

A change is dropped only when BOTH hold: its span lies inside the other change's span, and its
normalized new code occurs inside the other change's new code. Anything else (partial overlap, a
contained span with different code) is kept and left to the composed apply check.
"""
from __future__ import annotations

import re

_WS = re.compile(r"\s+")


def _norm(text) -> str:
    return _WS.sub(" ", str(text or "")).strip()


def collapse_contained(resolved_edits: list, dlog=None, **ctx) -> list:
    """``resolved_edits`` without entries proven to be contained in another entry of the same file."""
    drop: set = set()
    by_file: dict = {}
    for entry in resolved_edits:
        by_file.setdefault(entry.get("filename"), []).append(entry)
    for fname, items in by_file.items():
        for b in items:
            nb = _norm((b.get("edit_data") or {}).get("new_code"))
            if not nb:
                continue
            for a in items:
                if a is b or id(a) in drop:
                    continue
                sa, sb = a.get("symbol"), b.get("symbol")
                if sa is None or sb is None:
                    continue
                if not (sa.start_line <= sb.start_line and sb.end_line <= sa.end_line):
                    continue
                if (sa.start_line, sa.end_line) == (sb.start_line, sb.end_line) and sa.name == sb.name:
                    continue  # same symbol: the per-symbol merge owns this case
                if nb in _norm((a.get("edit_data") or {}).get("new_code")):
                    drop.add(id(b))
                    if dlog:
                        dlog("change_superseded_by_overlap", filename=fname, kept=sa.name, dropped=sb.name,
                             kept_span=f"{sa.start_line}-{sa.end_line}", dropped_span=f"{sb.start_line}-{sb.end_line}",
                             **ctx)
                    break
    return [e for e in resolved_edits if id(e) not in drop]
