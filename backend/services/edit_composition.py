"""Rules for combining several edits to one file into one change per symbol.

The resolver keeps one running copy of each symbol's code and folds every later
edit into it. Two routes build a replacement from somewhere else: the
text-region promotion (a window cut from the *untouched* file) and the
companion operation (a find/replace on the file). A route that writes its own
text over the running copy throws away every edit collected before it.

Session 53541a52 lost five ChatPanel edits and two Sidebar edits this way, and
the reviewer was shown a file-sized change. The helpers here state the rules in
one place so the resolver, the promotion and the tests agree on them:

* ``span_touches_symbol``: a window may join a symbol only when the edit sits
  next to it. An import 1,300 lines away is not part of the function.
* ``merge_companion_ops`` and ``covers``: two operations that say the same thing (the
  model often sends an edit twice, once with more context) become one.
* ``foreign_lines``: a correctly combined symbol contains only lines that were
  already in it or that an edit wrote. Anything else came from somewhere it
  should not have.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable

# An edit this close to a symbol (blank lines, a closing brace) belongs with it.
ADJACENT_GAP_LINES = 3

# Fewer than this many unexplained lines is formatting noise; more is a block of
# code from the wrong place. A promoted window or a duplicated helper is dozens.
MIN_FOREIGN_LINES = 8

# `}`, `);`, `/>` and similar repeat legitimately and prove nothing.
_TRIVIAL_LINE_CHARS = 3


def span_touches_symbol(
    span_start: int,
    span_end: int,
    symbol_start: int,
    symbol_end: int,
    gap: int = ADJACENT_GAP_LINES,
) -> bool:
    """True when the edit span overlaps the symbol or has at most ``gap`` lines between them."""
    if not symbol_start or not symbol_end:
        return True  # nothing to compare against: keep the caller's behaviour
    return span_start <= symbol_end + gap + 1 and span_end >= symbol_start - gap - 1


def covers(big: dict, small: dict) -> bool:
    """``small`` is already satisfied by ``big``.

    ``big`` replaces a larger piece of the file, and what it writes already
    contains what ``small`` would write, so applying ``small`` afterwards
    changes nothing.
    """
    big_find, big_repl = big.get("find") or "", big.get("replace") or ""
    find, repl = small.get("find") or "", small.get("replace") or ""
    if not find:
        return False
    if (big_find, big_repl) == (find, repl):
        return True
    if find not in big_find:
        return False  # the anchor lies outside the text ``big`` rewrites
    if not repl:
        return find not in big_repl  # a deletion ``big`` also performs
    if find in repl:
        return repl in big_repl  # an insertion at an anchor: the text is already there
    return repl in big_repl and find not in big_repl  # a replacement: old text gone, new present


def merge_companion_ops(existing: Iterable[dict], incoming: Iterable[dict]) -> tuple[list, list]:
    """Add ``incoming`` file-level operations to ``existing``, dropping redundant ones.

    Returns ``(merged, dropped)``. An incoming operation that an existing one
    already covers is dropped. An existing operation that an incoming one
    covers is replaced by it, so the larger edit always wins regardless of the
    order the model sent them.
    """
    merged = [dict(op) for op in existing or []]
    dropped: list = []
    for op in incoming or []:
        if any(covers(prev, op) for prev in merged):
            dropped.append(op)
            continue
        kept = []
        for prev in merged:
            if covers(op, prev):
                dropped.append(prev)
            else:
                kept.append(prev)
        kept.append(dict(op))
        merged = kept
    return merged, dropped


def _significant(text: str) -> Counter:
    counts: Counter = Counter()
    for line in (text or "").splitlines():
        stripped = line.strip()
        if len(stripped) > _TRIVIAL_LINE_CHARS:
            counts[stripped] += 1
    return counts


def foreign_lines(new_code: str, original_code: str, written_by_edits: Iterable[str]) -> Counter:
    """Lines in ``new_code`` that neither the original symbol nor any edit accounts for.

    A line may appear in the result at most as many times as it appears in the
    original code plus the text the edits wrote. Counting each occurrence is what
    exposes a block that was pasted in twice. Whitespace at line ends is ignored.
    """
    allowed = _significant(original_code)
    for text in written_by_edits or []:
        allowed.update(_significant(text))
    return _significant(new_code) - allowed


def has_foreign_block(excess: Counter) -> bool:
    return sum(excess.values()) >= MIN_FOREIGN_LINES
