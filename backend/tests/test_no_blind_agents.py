"""A model gets the whole input, is told what it does not have, and can read it."""
from __future__ import annotations

import asyncio
import json
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import model_context as mc  # noqa: E402
from services import pipeline  # noqa: E402
from services.context_resolver import resolve_context_requests  # noqa: E402
from services.pipeline.natural_pipeline import _build_single_edit_prompt  # noqa: E402
from tests.loop_harness import _FakeStreamCtx, _text_events  # noqa: E402

BODY = [f"  const v{i} = {i};" for i in range(700)]
BIG = "\n".join(["export function Big() {"] + BODY + ["  return v0;", "}"]) + "\n"
LONG = "\n".join(f"line {i}" for i in range(1, 2001))
SOURCES = {"a.py": (None, {"content": LONG})}


def _smap():
    return pipeline.parser.parse(BIG, "Big.jsx")


def test_the_editor_is_shown_the_whole_symbol():
    _system, user = _build_single_edit_prompt(
        "Big.jsx", "Big", "change v5", BIG, _smap(), "change it", model="claude-sonnet-5-5")
    assert "const v0 = 0;" in user and "const v699 = 699;" in user
    assert "shown complete" in user


def test_a_partial_view_says_so_and_how_to_read_the_rest(monkeypatch):
    monkeypatch.setattr("services.pipeline.natural_pipeline.budget_chars", lambda *a, **k: 100)
    system, user = _build_single_edit_prompt(
        "Big.jsx", "Big", "change v5", BIG, _smap(), "change it", model="x")
    assert "need_context" in system and "need_context" in user


def test_fit_keeps_text_that_fits_and_names_what_it_leaves_out():
    assert mc.fit(LONG, label="x", budget=len(LONG)) == LONG
    cut = mc.fit(LONG, label="the file", budget=200)
    assert "INCOMPLETE VIEW of the file: lines" in cut and "of 2000 are not shown" in cut
    assert cut.endswith("line 2000")


def test_fit_items_never_cuts_json():
    out = mc.fit_items([{"i": i} for i in range(50)], label="cases", budget=40)
    head = out.split(" [INCOMPLETE")[0]
    assert json.loads(head)
    assert "entries are not shown" in out


def test_a_clamped_line_read_says_which_lines_are_missing():
    out = resolve_context_requests([{"type": "lines", "file": "a.py", "start": 1, "end": 900}], SOURCES)
    assert "Lines 401-900 of a.py are not shown" in out


def test_a_read_that_was_not_answered_is_named():
    out = resolve_context_requests(
        [{"type": "lines", "file": "a.py", "start": 1, "end": 400},
         {"type": "lines", "file": "a.py", "start": 900, "end": 950}], SOURCES)
    assert "NOT ANSWERED" in out


def test_grep_inside_a_huge_symbol_shows_the_match():
    out = resolve_context_requests(
        [{"type": "grep", "pattern": "v600 = 600", "file": "Big.jsx"}],
        {"Big.jsx": (_smap(), {"content": BIG})})
    assert "const v600 = 600;" in out


def test_the_editor_reads_then_edits():
    edit = "<surgical_edit>" + json.dumps({"filename": "Big.jsx"}) + "</surgical_edit>"
    ask = json.dumps({"need_context": [{"type": "lines", "file": "other.js", "start": 1, "end": 1}]})
    replies, seen = [ask, edit], []

    class _Messages:
        def stream(self, **kw):
            seen.append(kw["messages"][0]["content"])
            return _FakeStreamCtx(_text_events(replies.pop(0)))

    class _Client:
        messages = _Messages()

    raw = asyncio.run(pipeline._execute_single_edit(
        _Client(), "claude-sonnet-5-5", "Big.jsx", "Big", "use the colour", BIG, _smap(), "do it",
        read_sources={"other.js": (None, {"content": "export const COLOUR = 'navy';"})},
    ))
    assert raw == json.dumps({"filename": "Big.jsx"})
    assert "COLOUR = 'navy'" in seen[1]


def test_reads_stop_and_an_undecided_reply_stays_undecided():
    ask = json.dumps({"need_context": [{"type": "lines", "file": "a.py", "start": 1, "end": 2}]})
    calls = []

    async def _model(user):
        calls.append(user)
        return ask

    reply = asyncio.run(mc.run_with_reads(_model, "judge", sources=SOURCES, budget=50_000, rounds=3))
    assert len(calls) == 4
    assert "last read" in calls[-1]
    assert mc.parse_need_context(reply)


def test_qa_reads_before_it_gives_a_verdict(monkeypatch):
    ask = json.dumps({"need_context": [{"type": "grep", "pattern": "COLOUR"}]})
    verdict = json.dumps({"verdict": "safe", "qa_score": 9, "summary": "ok"})
    replies, seen = [ask, verdict], []

    def _reply(client, system, user, session_id=""):
        seen.append(user)
        return replies.pop(0)

    monkeypatch.setattr("services.pipeline.qa._openai_qa_json", _reply)
    monkeypatch.setattr("services.pipeline.qa._get_anthropic_key", _no_key)
    monkeypatch.setattr("services.pipeline.qa._get_client", lambda *a: None)
    result = asyncio.run(pipeline.run_qa_agent(
        original_code="a = 1", new_code="a = 2", change_description="d", new_logic="d",
        symbol_path="a", filename="a.py", other_files_context="",
        read_sources={"other.js": (None, {"content": "export const COLOUR = 'navy';"})}))
    assert result["qa_score"] == 9
    assert "COLOUR = 'navy'" in seen[1]


def _no_key(*_a, **_k):
    raise ValueError("no key")


def test_a_long_mcp_result_can_be_read_to_the_end(monkeypatch):
    from services import mcp_client as m
    full = "a" * m.MAX_RESULT_CHARS + "THE-END"
    first = m.format_result("s", "t", full)
    assert "THE-END" not in first and '"read_from": ' in first
    offset = int(first.split('"read_from": ')[1].split(".")[0])
    assert "THE-END" in m.format_result("s", "t", full, offset=offset)
