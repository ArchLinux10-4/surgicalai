"""A wrong label must not decide which code an edit replaces.

These run the real pipeline with scripted model output. The file has symbols whose names are
short words that occur inside its own path (``src``, ``components``), which is what a real
front-end file looks like and what made a file-path label resolve to an unrelated symbol.

Before this fix, an edit labelled with the file path and carrying no anchor replaced the
smallest symbol whose name appears in the path. A new hook named after an existing one
replaced the existing one. A phrase naming two symbols replaced the smaller.
"""
from __future__ import annotations

import asyncio
import json

from loop_harness import _text_events
from qa_heal_harness import ScriptedReviewer, qa_result, run_heal_scenario
from test_file_level_edit_composition import apply_card

PANEL = "frontend/src/components/Panel.tsx"

SRC = """import { useState } from 'react'
import { api } from '../api/client'

const src = '/assets/panel.svg'
const components = { header: 'Header', footer: 'Footer' }

export function usePanelState() {
  const [open, setOpen] = useState(false)
  return { open, setOpen }
}

export function Panel() {
  const { open, setOpen } = usePanelState()
  const icon = src
  return (
    <section>
      <img src={icon} />
      {open ? <span>open</span> : null}
    </section>
  )
}

class Grid {
  render() {
    return 'grid cells'
  }
}

class Table {
  render() {
    return 'table rows'
  }
}
"""


def ship(monkeypatch, edits, source=SRC, filename=PANEL):
    turn = "".join("<surgical_edit>" + json.dumps(e) + "</surgical_edit>" for e in edits)
    files = [{"id": "f", "filename": filename, "content": source, "language": "typescript", "file_type": "code"}]
    reviewer = ScriptedReviewer(lambda shown: qa_result("safe", 9, "ok"))
    return asyncio.run(run_heal_scenario(
        monkeypatch, request="Change the panel", files=files, rounds=[_text_events(turn)], reviewer=reviewer))


def changed_symbols(trace):
    card = trace.final_card()
    return [c["symbol"].get("full_path") or c["symbol"]["name"]
            for fd in (card.get("changes_by_file") or {}).values() for c in fd["changes"]]


# ── a wrong label never decides which code is replaced ─────────────────────────

def test_a_file_path_label_with_no_anchor_replaces_nothing(monkeypatch):
    """The whole new component as `new_code`, labelled with the path, used to replace `src`."""
    new_component = "export function Panel() {\n  return <section>new</section>\n}"
    trace = ship(monkeypatch, [dict(filename=PANEL, symbol=PANEL, description="rewrite the panel",
                                    new_code=new_component)])
    assert changed_symbols(trace) == []
    assert not trace.reviews, "no review should be spent on an edit that has nowhere to go"
    # It asked the model, showing the real symbols, instead of guessing one.
    (asked,) = trace.log("correction_prompt_sent")
    assert "usePanelState" in asked["correction_prompt"] and "Panel" in asked["correction_prompt"]
    assert asked["unresolved"][0]["s"] == PANEL


def test_a_new_name_that_resembles_an_existing_one_does_not_replace_it(monkeypatch):
    """`usePanelActivity` is a new hook. It shares two words with `usePanelState`."""
    new_hook = "export function usePanelActivity() {\n  return useState(0)\n}"
    trace = ship(monkeypatch, [dict(filename=PANEL, symbol="usePanelActivity", description="add a hook",
                                    new_code=new_hook)])
    assert "usePanelState" not in changed_symbols(trace)
    assert changed_symbols(trace) == []


def test_a_shortened_name_with_no_anchor_replaces_nothing(monkeypatch):
    trace = ship(monkeypatch, [dict(filename=PANEL, symbol="usePanel", description="x",
                                    new_code="export function usePanel() {\n  return 1\n}")])
    assert changed_symbols(trace) == []


# ── the code the edit points at decides what the label cannot ─────────────────

def test_a_file_path_label_finds_the_function_that_holds_the_code(monkeypatch):
    edit = dict(filename=PANEL, symbol=PANEL, description="label the open state",
                old_code="      {open ? <span>open</span> : null}",
                new_code="      {open ? <span>panel is open</span> : null}")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["Panel"]
    assert apply_card(trace.final_card(), PANEL, SRC) == SRC.replace("<span>open</span>", "<span>panel is open</span>")
    assert "symbol_label_resolved_by_code" in trace.log_names()


def test_a_file_path_label_with_line_numbers_finds_the_function(monkeypatch):
    line = SRC.splitlines().index("  const icon = src") + 1
    edit = dict(filename=PANEL, symbol=PANEL, description="use a constant", edit_start_line=line,
                edit_end_line=line, new_code="  const icon = src + '?v=2'")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["Panel"]
    assert apply_card(trace.final_card(), PANEL, SRC) == SRC.replace("const icon = src", "const icon = src + '?v=2'")


def test_a_wrong_new_name_with_the_code_still_edits_the_symbol_that_holds_it(monkeypatch):
    edit = dict(filename=PANEL, symbol="usePanelActivity", description="x",
                old_code="  const [open, setOpen] = useState(false)",
                new_code="  const [open, setOpen] = useState(true)")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["usePanelState"]


def test_an_import_labelled_with_the_path_is_a_file_level_change_not_an_edit_to_a_function(monkeypatch):
    edit = dict(filename=PANEL, symbol=PANEL, description="import the hook",
                old_code="import { api } from '../api/client'\n",
                new_code="import { api } from '../api/client'\nimport { useDeployActivity } from './useDeployActivity'\n")
    trace = ship(monkeypatch, [edit])
    assert apply_card(trace.final_card(), PANEL, SRC) == SRC.replace(
        "import { api } from '../api/client'\n",
        "import { api } from '../api/client'\nimport { useDeployActivity } from './useDeployActivity'\n")
    assert "Panel" not in changed_symbols(trace) and "src" not in changed_symbols(trace)


# ── names that are unambiguous still resolve ─────────────────────────────────

def test_a_phrase_that_contains_the_name_resolves_it(monkeypatch):
    edit = dict(filename=PANEL, symbol="the Panel component", description="x",
                old_code="      <img src={icon} />", new_code="      <img src={icon} alt='panel' />")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["Panel"]
    assert "symbol_label_resolved_by_code" not in trace.log_names()


def test_file_then_symbol_resolves_the_symbol(monkeypatch):
    new_hook = "export function usePanelState() {\n  const [open, setOpen] = useState(true)\n  return { open, setOpen }\n}"
    trace = ship(monkeypatch, [dict(filename=PANEL, symbol=f"{PANEL}::usePanelState", description="open by default",
                                    new_code=new_hook)])
    assert changed_symbols(trace) == ["usePanelState"]
    assert "useState(true)" in apply_card(trace.final_card(), PANEL, SRC)


def test_the_same_method_name_in_two_classes_is_decided_by_the_code(monkeypatch):
    edit = dict(filename=PANEL, symbol="the render method", description="x",
                old_code="    return 'table rows'", new_code="    return 'table rows!'")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["Table.render"]
    assert apply_card(trace.final_card(), PANEL, SRC) == SRC.replace("'table rows'", "'table rows!'")


def test_naming_the_symbol_exactly_still_works_as_before(monkeypatch):
    edit = dict(filename=PANEL, symbol="Panel", description="x",
                old_code="      <img src={icon} />", new_code="      <img src={icon} alt='panel' />")
    trace = ship(monkeypatch, [edit])
    assert changed_symbols(trace) == ["Panel"]
    assert not any(n.startswith("symbol_label") for n in trace.log_names())
