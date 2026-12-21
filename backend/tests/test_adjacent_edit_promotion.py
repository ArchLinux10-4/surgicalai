"""An edit that reaches out of its symbol into the lines next to it.

This is what text-region promotion was built for (sessions 430d9711): the symbol
is ``buildApp`` but the model's anchor also covers ``dotenv.config()`` above it
or the ``module.exports`` block below it, which the parser does not index. The
edit is promoted to a window over those lines so it applies and the reviewer
sees a real before/after.

The same promotion used to cut its window from the untouched file. Any edit
already collected for the symbol was replaced (session 53541a52), and a later
line-number edit was applied with the wrong offset. Whatever order the model
sends edits in, the shipped change must equal applying them one by one.
"""
from __future__ import annotations

import asyncio
import itertools
import json

import pytest

from loop_harness import _text_events
from qa_heal_harness import ScriptedReviewer, qa_result, run_heal_scenario
from test_file_level_edit_composition import apply_card

APP = "server/app.js"

SRC = """const express = require('express')

dotenv.config()
function buildApp(options) {
  const app = express()
  app.use(express.json())
  return app
}
module.exports = {
  buildApp,
  PORT: 3000,
}
"""

EXPECTED = """const express = require('express')

dotenv.config({ path: '.env' })
function buildApp(options) {
  const app = express({ strict: true })
  app.use(express.json({ limit: '1mb' }))
  return app
}
module.exports = {
  buildApp,
  PORT: 8080,
}
"""

# Each edit keeps the line count, so a line-number edit means the same line in any order.
ABOVE = dict(filename=APP, symbol="buildApp", description="load .env from the project root",
             old_code="dotenv.config()\nfunction buildApp(options) {",
             new_code="dotenv.config({ path: '.env' })\nfunction buildApp(options) {")
INSIDE = dict(filename=APP, symbol="buildApp", description="strict routing",
              old_code="  const app = express()",
              new_code="  const app = express({ strict: true })")
BY_LINE = dict(filename=APP, symbol="buildApp", description="cap the JSON body size",
               edit_start_line=6, edit_end_line=6,
               new_code="  app.use(express.json({ limit: '1mb' }))")
BELOW = dict(filename=APP, symbol="buildApp", description="serve on 8080",
             old_code="  return app\n}\nmodule.exports = {\n  buildApp,\n  PORT: 3000,\n}",
             new_code="  return app\n}\nmodule.exports = {\n  buildApp,\n  PORT: 8080,\n}")
EDITS = [ABOVE, INSIDE, BY_LINE, BELOW]
NAMES = ["above", "inside", "line", "below"]


def ship(monkeypatch, edits, source=SRC):
    turn = "".join("<surgical_edit>" + json.dumps(e) + "</surgical_edit>" for e in edits)
    files = [{"id": "f", "filename": APP, "content": source, "language": "javascript", "file_type": "code"}]
    reviewer = ScriptedReviewer(lambda shown: qa_result("safe", 9, "ok"))
    return asyncio.run(run_heal_scenario(
        monkeypatch, request="Tidy the server setup", files=files,
        rounds=[_text_events(turn)], reviewer=reviewer,
    ))


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))),
                         ids=lambda o: "-".join(NAMES[i] for i in o))
def test_edits_around_a_symbol_compose_in_any_order(monkeypatch, order):
    trace = ship(monkeypatch, [EDITS[i] for i in order])
    assert apply_card(trace.final_card(), APP, SRC) == EXPECTED


def test_a_chained_line_edit_after_a_promoted_edit_hits_the_line_it_names(monkeypatch):
    """Plan Build chains edits in order, so a line edit can follow a promotion.

    The promoted window starts above the symbol (``dotenv.config()`` is line 3,
    the function is line 4). The line edit must count from the window's first
    line, not the symbol's, or it overwrites the wrong line.
    """
    chain = [dict(ABOVE, _chain_seq=0), dict(BY_LINE, _chain_seq=1)]
    trace = ship(monkeypatch, chain)
    expected = (SRC.replace("dotenv.config()", "dotenv.config({ path: '.env' })")
                   .replace("app.use(express.json())", "app.use(express.json({ limit: '1mb' }))"))
    assert apply_card(trace.final_card(), APP, SRC) == expected


def test_a_line_edit_across_the_symbol_boundary_does_not_replace_earlier_edits(monkeypatch):
    """The line-number route promotes too, and must not rebuild from the untouched file."""
    across = dict(filename=APP, symbol="buildApp", description="load .env from the project root",
                  edit_start_line=3, edit_end_line=4,
                  new_code="dotenv.config({ path: '.env' })\nfunction buildApp(options) {")
    trace = ship(monkeypatch, [BY_LINE, across])
    shipped = apply_card(trace.final_card(), APP, SRC)
    assert "express.json({ limit: '1mb' })" in shipped, "the earlier edit was replaced"
    assert shipped.count("function buildApp") == 1 and shipped.count("module.exports") == 1


def test_an_adjacent_edit_alone_is_still_promoted_to_a_real_diff(monkeypatch):
    """The original behaviour stays: one edit that reaches next to the symbol shows a real diff."""
    trace = ship(monkeypatch, [BELOW])
    change = list(trace.final_card()["changes_by_file"][APP]["changes"])[0]
    assert change["symbol"]["name"].startswith("_text_region_L")
    assert "PORT: 8080" in change["new_code"]
    assert "PORT: 3000" in change["original_code"]
    assert apply_card(trace.final_card(), APP, SRC) == SRC.replace("PORT: 3000", "PORT: 8080")
