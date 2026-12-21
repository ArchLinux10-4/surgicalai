"""A promoted window may only join the symbol the edit sits next to.

Session 53541a52 promoted an import at line 8 together with a function at line
1334. The window was the 80,000 characters in between, and it replaced every
other edit to the function. The union with the symbol exists for an edit that
reaches out of the symbol into the lines beside it; it must not stretch across a
file.
"""
from __future__ import annotations

import pytest

from models.schemas import SymbolInfo, SymbolType
from services.edit_composition import ADJACENT_GAP_LINES, span_touches_symbol
from services.text_region_promotion import promote_to_text_region_edit

# 40 numbered lines; the symbol is lines 20-24.
LINES = [f"line {n}\n" for n in range(1, 41)]
FILE = "".join(LINES)
SYMBOL = SymbolInfo(name="target", symbol_type=SymbolType.FUNCTION, start_line=20, end_line=24,
                    parent=None, indentation=0, code="".join(LINES[19:24]))


def promote(first: int, last: int):
    old = "".join(LINES[first - 1:last])
    return promote_to_text_region_edit(
        file_content=FILE, resolved_symbol=SYMBOL, new_code=old.upper(), located_old_code=old,
        filename="f.py", symbol_name="target", site="test",
    )


def test_an_edit_overlapping_the_symbol_gets_the_union_window():
    symbol, new, ok, reason = promote(22, 27)
    assert ok and (symbol.start_line, symbol.end_line) == (20, 27)
    assert symbol.code == "".join(LINES[19:27])


def test_an_edit_inside_the_symbol_keeps_the_symbol_window():
    symbol, _, ok, _ = promote(21, 22)
    assert ok and (symbol.start_line, symbol.end_line) == (20, 24)


def test_an_edit_that_starts_above_the_symbol_and_reaches_in_gets_the_union_window():
    symbol, _, ok, _ = promote(17, 20)
    assert ok and (symbol.start_line, symbol.end_line) == (17, 24)


@pytest.mark.parametrize("first,last", [
    (24 + ADJACENT_GAP_LINES + 2, 34),                        # one line too far below
    (20 - ADJACENT_GAP_LINES - 4, 20 - ADJACENT_GAP_LINES - 2),  # one line too far above
])
def test_an_edit_beyond_the_gap_is_not_promoted(first, last):
    symbol, new, ok, reason = promote(first, last)
    assert not ok and symbol is None and new is None
    assert reason.startswith("span_not_adjacent_to_symbol")


def test_an_edit_with_the_full_gap_below_the_symbol_is_promoted():
    first = 24 + ADJACENT_GAP_LINES + 1  # exactly ADJACENT_GAP_LINES lines between
    symbol, _, ok, _ = promote(first, first + 2)
    assert ok and (symbol.start_line, symbol.end_line) == (20, first + 2)


def test_an_edit_far_from_the_symbol_is_declined_whatever_the_file_size():
    symbol, _, ok, reason = promote(2, 3)
    assert not ok and reason.startswith("span_not_adjacent_to_symbol")


@pytest.mark.parametrize("span,symbol,expected", [
    ((10, 12), (20, 24), False),
    ((10, 16), (20, 24), True),    # 3 lines between (17, 18, 19)
    ((10, 15), (20, 24), False),   # 4 lines between
    ((28, 30), (20, 24), True),    # 3 lines between (25, 26, 27)
    ((29, 30), (20, 24), False),   # 4 lines between
    ((1, 100), (20, 24), True),    # contains the symbol
    ((21, 22), (20, 24), True),    # inside the symbol
])
def test_span_touches_symbol(span, symbol, expected):
    assert span_touches_symbol(*span, *symbol) is expected


def test_a_symbol_without_a_line_range_keeps_the_old_behaviour():
    assert span_touches_symbol(1, 2, 0, 0) is True
