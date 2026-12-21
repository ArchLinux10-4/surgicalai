"""PR2 step 2: a partial-line anchor becomes a whole-line region.

Log f6f979e0 (block 8): old_code was the first 54 characters of a 196-character
import line. new_symbol_region stored that fragment as the region's code with
whole-line coordinates, and the apply path replaces whole lines, so applying the
model's edit alone left `import { newPastedId, parsePastedBlocks,` followed by
`import {`.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import edit_composition as ec  # noqa: E402
from services.surgical_editor import apply_change  # noqa: E402
from services.text_region_promotion import new_symbol_region  # noqa: E402

LINE = ("import { messageTitle, newPastedId, parsePastedBlocks, serializePastedBlocks, shouldPillPaste, "
        "stripPastedMarkers, pastedTotalChars, PASTE_WARN_CHARS, type PastedBlock } from '../lib/pastedBlocks'")
FRAG_OLD = "import { messageTitle, newPastedId, parsePastedBlocks,"
FRAG_NEW = "import { newPastedId, parsePastedBlocks,"
FILE = "import React from 'react'\n" + LINE + "\nimport {\n  appendPickedElementsContext,\n} from '../lib/picked'\n"
FULL_NEW = LINE.replace("messageTitle, ", "", 1)


def _apply_region(file_text, region_symbol, region_new):
    """Apply the way the pipeline emits it: the sentinel operation over whole lines."""
    chg = SimpleNamespace(
        id="c", new_code=region_new, original_code=region_symbol.code, symbol=region_symbol,
        operations=[{"find": region_symbol.code, "replace": region_new}], applied=False)
    return apply_change(file_text, chg)


def test_log_case_partial_line_becomes_the_whole_line():
    sym, new, ok, reason = new_symbol_region(FILE, FRAG_OLD, FRAG_NEW, "ChatPanel.tsx", "ChatPanel.tsx")
    assert ok and reason == "new_symbol_file_level"
    assert (sym.start_line, sym.end_line) == (2, 2)
    assert sym.code == LINE + "\n"
    assert new == FULL_NEW + "\n"
    assert _apply_region(FILE, sym, new) == FILE.replace(LINE, FULL_NEW, 1)


def test_the_edit_no_longer_truncates_the_import():
    sym, new, _, _ = new_symbol_region(FILE, FRAG_OLD, FRAG_NEW, "ChatPanel.tsx")
    out = _apply_region(FILE, sym, new)
    assert "serializePastedBlocks" in out and "from '../lib/pastedBlocks'" in out
    assert "type PastedBlock }" in out
    assert out.count("\nimport {\n") == 1


def test_structural_check_sees_valid_code():
    from services.syntax_validator import validate_syntax
    _, new, _, _ = new_symbol_region(FILE, FRAG_OLD, FRAG_NEW, "ChatPanel.tsx")
    assert not validate_syntax(new, "ChatPanel.tsx"), "the region the QA sees is a complete import"


def test_whole_line_match_is_unchanged():
    old = "import { AwsTerminalPanel } from './AwsTerminalPanel'"
    new_code = old + "\nimport { useDeployActivity } from '../hooks/useDeployActivity'"
    text = "import a from 'a'\n" + old + "\nimport b from 'b'\n"
    sym, new, ok, _ = new_symbol_region(text, old, new_code, "Sidebar.tsx", "Sidebar.tsx")
    assert ok and sym.code == old and new == new_code and (sym.start_line, sym.end_line) == (2, 2)


@pytest.mark.parametrize("old,new,expect", [
    ("const alpha", "const beta", "const beta = 1; // tail\n"),        # start of line
    ("= 1;", "= 2;", "const alpha = 2; // tail\n"),                   # middle
    ("// tail", "// head", "const alpha = 1; // head\n"),             # end of line
])
def test_start_middle_and_end_of_a_line(old, new, expect):
    text = "x\nconst alpha = 1; // tail\ny\n"
    sym, region, ok, _ = new_symbol_region(text, old, new, "a.ts")
    assert ok and sym.code == "const alpha = 1; // tail\n" and region == expect
    assert _apply_region(text, sym, region) == "x\n" + expect + "y\n"


def test_multiline_partial_region_keeps_both_boundary_lines():
    text = "head\nfoo(a,\n    b,\n    c)\ntail\n"
    sym, region, ok, _ = new_symbol_region(text, "a,\n    b,\n    c", "A,\n    B", "a.ts")
    assert ok and (sym.start_line, sym.end_line) == (2, 4)
    assert sym.code == "foo(a,\n    b,\n    c)\n"
    assert region == "foo(A,\n    B)\n"
    assert _apply_region(text, sym, region) == "head\nfoo(A,\n    B)\ntail\n"


def test_crlf_and_missing_final_newline():
    text = "one\r\nconst a = 1;\r\ntwo"
    sym, region, ok, _ = new_symbol_region(text, "a = 1", "a = 2", "a.ts")
    assert ok and sym.code == "const a = 1;\r\n" and region == "const a = 2;\r\n"
    sym2, region2, ok2, _ = new_symbol_region(text, "two", "three", "a.ts")
    assert ok2 and sym2.code == "two" and region2 == "three"


def test_ambiguous_or_missing_anchor_is_refused():
    assert new_symbol_region("a b a\n", "a", "x", "f")[2] is False
    assert new_symbol_region("abc\n", "zzz", "x", "f")[2] is False
    assert new_symbol_region("abc\n", "a", None, "f")[2] is False


def test_composition_check_accepts_a_large_partial_region():
    """The model's text stays `_written`; a splice leaves at most two unexplained lines (limit is 8)."""
    body = "".join(f"  step_{i}(value_{i}, other_{i})\n" for i in range(40))
    text = "prefix PREFIX_MARK(\n" + body + ")  suffix SUFFIX_MARK\n"
    old = "PREFIX_MARK(\n" + body + ")"
    new_code = "RENAMED(\n" + body.replace("value_", "val_") + ")"
    sym, region, ok, _ = new_symbol_region(text, old, new_code, "a.ts")
    assert ok
    excess = ec.foreign_lines(region, sym.code, [new_code])
    assert sum(excess.values()) <= 2 < ec.MIN_FOREIGN_LINES
    assert not ec.has_foreign_block(excess)
