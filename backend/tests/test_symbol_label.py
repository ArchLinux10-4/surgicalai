"""Which symbol a model's ``symbol`` label names, on a small file with known contents.

Session 53541a52: the label ``frontend/src/components/Sidebar.tsx`` (the filename, which the
system prompt tells the model to use for a file-level edit) resolved to the ``Sidebar``
function because the symbol's name appears inside the path. The same matcher resolved any path
to whichever symbol had a short name that occurs inside it (``src``, ``api``), a new name to the
existing symbol that shares words with it, and ``the executemany function`` to ``execute``.

The corpus test (``test_symbol_label_corpus.py``) measures this on the repo's own files. These
tests state each rule on a file small enough to read.
"""
from __future__ import annotations

import pytest

from models.schemas import SymbolInfo, SymbolMap, SymbolType
from services.symbol_label import (
    looks_like_file_label,
    resolve_symbol_by_anchor,
    resolve_symbol_for_edit,
    resolve_symbol_label,
)

FILE = "frontend/src/components/Panel.tsx"


def sym(name, start, end, parent=None, code=None, kind=SymbolType.FUNCTION):
    body = code if code is not None else "\n".join(f"line {n} of {name}" for n in range(start, end + 1))
    return SymbolInfo(name=name, symbol_type=kind, start_line=start, end_line=end, parent=parent,
                      indentation=0, code=body)


def smap(*symbols):
    return SymbolMap(file_path=FILE, language="typescript", symbols=list(symbols))


# `src` and `api` are real short names; `Panel` is the component; `render` exists in two classes.
PANEL = smap(
    sym("src", 10, 10, kind=SymbolType.VARIABLE),
    sym("api", 11, 11, kind=SymbolType.VARIABLE),
    sym("usePanelState", 20, 30),
    sym("Panel", 40, 90),
    sym("Grid", 100, 140, kind=SymbolType.CLASS),
    sym("render", 105, 120, parent="Grid"),
    sym("Table", 150, 190, kind=SymbolType.CLASS),
    sym("render", 160, 180, parent="Table"),
    sym("_helper", 200, 205),
    sym("handle_send", 210, 220),
)


def name_of(label, filename=FILE, symbols=PANEL):
    res = resolve_symbol_label(symbols, label, filename)
    return res.symbol.full_path if res.found else None


# ── a file path is a file-level edit, never a symbol ──────────────────────────

@pytest.mark.parametrize("label", [
    FILE,
    "Panel.tsx",
    "./Panel.tsx",
    "frontend/src/components/Panel",
    "src/api/client.ts",
    "backend/routers/chat.py",
    "config.json",
    "styles.css",
])
def test_a_file_path_names_no_symbol(label):
    res = resolve_symbol_label(PANEL, label, FILE)
    assert not res.found and res.reason == "file_label"


def test_a_path_whose_segments_are_symbol_names_still_names_no_symbol():
    """`src` and `api` are symbols here, and both occur inside this path."""
    assert name_of("frontend/src/api/Panel.tsx") is None


def test_the_files_own_name_without_extension_names_no_symbol_unless_a_symbol_has_it():
    assert name_of("Panel") == "Panel"  # a symbol is called that
    only = smap(sym("usePanelState", 20, 30))
    res = resolve_symbol_label(only, "Panel", FILE)
    assert not res.found and res.reason == "file_label"


def test_an_exactly_spelled_symbol_wins_over_the_file_extension_rule():
    methods = smap(sym("Response", 1, 20, kind=SymbolType.CLASS), sym("json", 5, 8, parent="Response"))
    assert name_of("Response.json", "api.ts", methods) == "Response.json"


@pytest.mark.parametrize("label,expected", [
    ("frontend/src/components/Panel.tsx::Panel", "Panel"),
    ("Panel.tsx#Panel", "Panel"),
    ("frontend/src/components/Panel.tsx:Panel", "Panel"),
    ("Panel.tsx > usePanelState", "usePanelState"),
    ("Panel.tsx Panel", "Panel"),
    ("frontend/src/components/Panel.tsx -> Grid.render", "Grid.render"),
])
def test_file_then_symbol_names_the_symbol(label, expected):
    assert name_of(label) == expected


def test_a_qualified_label_for_a_symbol_that_does_not_exist_names_nothing():
    assert name_of("Panel.tsx::usePanelActivity") is None


# ── names ─────────────────────────────────────────────────────────────────────

def test_exact_names_and_paths_resolve_as_before():
    assert resolve_symbol_label(PANEL, "Panel", FILE).method == "exact"
    assert name_of("Grid.render") == "Grid.render"
    assert resolve_symbol_label(PANEL, "usePanelState", FILE).symbol.name == "usePanelState"


def test_case_and_naming_style_do_not_matter():
    assert name_of("panel") == "Panel"
    assert name_of("handleSend") == "handle_send"
    assert name_of("HandleSend") == "handle_send"
    assert name_of("use_panel_state") == "usePanelState"


def test_a_leading_underscore_is_part_of_the_name():
    """`foo` and `_foo` are often different symbols: the public one and the helper it wraps."""
    assert name_of("helper") is None
    assert name_of("_helper") == "_helper"


@pytest.mark.parametrize("label,expected", [
    ("the Panel function", "Panel"),
    ("Panel component", "Panel"),
    ("update Panel to show the grid", "Panel"),  # lower-case `grid` is a word, not the class
    ("update Panel to show the Grid", None),     # Panel and Grid are both named
    ("Panel()", "Panel"),
    ("function Panel", "Panel"),
    ("the panel component", "Panel"),
    ("fix the usePanelState hook", "usePanelState"),
])
def test_a_phrase_names_the_symbol_it_contains_as_a_whole_word(label, expected):
    assert name_of(label) == expected


def test_a_name_inside_a_longer_word_is_not_a_match():
    """`api` is inside `rapid`, `src` inside `describe`, `Panel` inside `Panels`."""
    for label in ("a rapid change", "describe the layout", "the Panels list"):
        assert name_of(label) is None, label


def test_the_longer_symbol_does_not_lose_to_the_shorter_one():
    """`executemany function` used to resolve to `execute` because it was the smaller symbol."""
    db = smap(sym("execute", 5, 13), sym("executemany", 20, 40))
    assert name_of("the executemany function", "db.py", db) == "executemany"
    assert name_of("the execute function", "db.py", db) == "execute"


def test_two_symbols_named_in_one_phrase_is_ambiguous():
    res = resolve_symbol_label(PANEL, "move state from usePanelState into Panel", FILE)
    assert not res.found and res.reason == "ambiguous"
    assert {c.name for c in res.candidates} == {"usePanelState", "Panel"}


def test_the_same_name_in_two_classes_in_a_phrase_is_ambiguous():
    res = resolve_symbol_label(PANEL, "the render method", FILE)
    assert not res.found and res.reason == "ambiguous" and len(res.candidates) == 2


def test_dotted_names_use_the_nearest_indexed_ancestor_or_qualifier():
    assert name_of("Panel.launchFresh") == "Panel"          # a nested function the index lacks
    assert name_of("Panel.launchFresh.inner") == "Panel"
    assert name_of("Panel.render") is None or name_of("Panel.render") == "Panel"
    modules = smap(sym("get_db_connection", 3, 20))
    assert name_of("database.get_db_connection", "database.py", modules) == "get_db_connection"


def test_a_dotted_name_with_an_ancestor_and_a_different_qualifier_is_ambiguous():
    both = smap(sym("Panel", 1, 10), sym("run", 20, 30))
    res = resolve_symbol_label(both, "Panel.run", FILE)
    assert not res.found and res.reason == "ambiguous"


# ── no guessing from similarity ───────────────────────────────────────────────

@pytest.mark.parametrize("label", [
    "usePanelActivity",     # a NEW hook that shares two words with usePanelState
    "usePanel",             # a shortened name
    "usePanelStat",         # a typo
    "usePanelStaet",        # a typo
    "PanelHeader",          # a new component named after Panel
    "handle_sent",
    "the main component",
    "helper",
    "utils",
])
def test_a_name_that_only_resembles_a_symbol_names_nothing(label):
    assert name_of(label) is None


def test_a_missing_symbol_is_not_replaced_by_a_symbol_with_a_short_name_in_the_label():
    assert name_of("frontend/src/api/usePanelActivity") is None


# ── the code the edit points at decides what the name cannot ──────────────────

def test_a_file_label_is_resolved_by_the_code_it_points_at():
    res = resolve_symbol_for_edit(PANEL, FILE, FILE, old_code="line 50 of Panel")
    assert res.symbol.name == "Panel" and res.by_anchor and res.reason == "file_label"


def test_a_file_label_with_code_outside_every_symbol_is_a_file_level_edit():
    res = resolve_symbol_for_edit(PANEL, FILE, FILE, old_code="import { api } from '../api/client'")
    assert not res.found and res.reason == "file_label"


def test_a_file_label_with_a_line_inside_a_symbol_finds_it():
    assert resolve_symbol_for_edit(PANEL, FILE, FILE, edit_start_line=75, edit_end_line=75).symbol.name == "Panel"
    assert resolve_symbol_for_edit(PANEL, FILE, FILE, edit_start_line=3, edit_end_line=3).symbol is None


def test_the_innermost_symbol_holding_the_code_wins():
    nested = smap(sym("Grid", 100, 140, kind=SymbolType.CLASS,
                      code="class Grid {\n  render() {\n    return cells\n  }\n}"),
                  sym("render", 101, 103, parent="Grid", code="  render() {\n    return cells\n  }"))
    res = resolve_symbol_for_edit(nested, FILE, FILE, old_code="return cells")
    assert res.symbol.full_path == "Grid.render"


def test_an_ambiguous_label_is_narrowed_by_the_code():
    grid = PANEL.symbols[5]
    res = resolve_symbol_for_edit(
        smap(sym("render", 105, 120, parent="Grid", code="a\nneedle line\nb"),
             sym("render", 160, 180, parent="Table", code="c\nother line\nd")),
        "the render method", FILE, old_code="needle line")
    assert res.symbol.full_path == "Grid.render" and res.by_anchor and grid.name == "render"


def test_the_same_text_in_unrelated_symbols_is_not_guessed():
    twins = smap(sym("a", 1, 5, code="x\nshared line here\ny"), sym("b", 10, 15, code="p\nshared line here\nq"))
    res = resolve_symbol_for_edit(twins, FILE, FILE, old_code="shared line here")
    assert not res.found and res.reason == "ambiguous_anchor" and len(res.candidates) == 2


def test_code_and_lines_that_point_at_different_symbols_are_not_guessed():
    res = resolve_symbol_for_edit(PANEL, FILE, FILE, old_code="line 50 of Panel", edit_start_line=25, edit_end_line=25)
    assert not res.found and res.reason == "anchors_disagree"


def test_a_name_that_disagrees_with_the_code_loses_to_the_code():
    res = resolve_symbol_for_edit(PANEL, "usePanelState", FILE, old_code="line 50 of Panel")
    assert res.symbol.name == "Panel" and res.reason == "label_disagrees_with_code"


def test_a_name_around_the_code_is_kept():
    """Naming the class for an edit inside its method is the same edit."""
    nested = smap(sym("Grid", 100, 140, kind=SymbolType.CLASS, code="class Grid {\n  render() {\n    return cells\n  }\n}"),
                  sym("render", 101, 103, parent="Grid", code="  render() {\n    return cells\n  }"))
    assert resolve_symbol_for_edit(nested, "Grid", FILE, old_code="return cells").symbol.name == "Grid"


def test_the_pipeline_mode_leaves_a_named_symbol_to_its_own_cascade():
    res = resolve_symbol_for_edit(PANEL, "usePanelState", FILE, old_code="line 50 of Panel", verify_named=False)
    assert res.symbol.name == "usePanelState" and not res.by_anchor


def test_an_edit_with_no_code_and_a_label_that_names_nothing_stays_unresolved():
    res = resolve_symbol_for_edit(PANEL, FILE, FILE)
    assert not res.found and res.reason == "file_label"


# ── file labels ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("label,expected", [
    ("frontend/src/App.tsx", True),
    ("App.tsx", True),
    ("app.py", True),
    ("settings.json", True),
    ("App", False),
    ("Panel.render", False),
    ("Grid.go", False),
    ("the file", False),
    ("", False),
])
def test_looks_like_file_label(label, expected):
    assert looks_like_file_label(label, "frontend/src/App.tsx") is expected


def test_the_files_own_basename_is_a_file_label_whatever_its_extension():
    assert looks_like_file_label("Makefile", "build/Makefile")


def test_no_symbols_and_no_label_resolve_to_nothing():
    assert not resolve_symbol_label(smap(), "anything", FILE).found
    assert not resolve_symbol_label(PANEL, "", FILE).found
    assert not resolve_symbol_label(None, "Panel", FILE).found
    assert not resolve_symbol_by_anchor(smap(), "x", 1, 1).found
