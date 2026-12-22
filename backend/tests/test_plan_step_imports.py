"""A plan step in a large file can see the file's imports and add one.

Session d5a49d0b: the MessageImpl step needed
``import { AssistantSummary } from './AssistantSummary'``. The step writer sees
only a window around the symbol, so it left the import out ("this edit is
limited to MessageImpl") or asked for it ("the import block ... is not in the
visible source"). The Build type check held every attempt.

Real ``run_natural_pipeline_stream``; only the models are scripted.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from models.schemas import SurgicalChange  # noqa: E402
from services import pipeline  # noqa: E402
from services.plan_artifact import forced_edit_plan_from_run, persist_plan_from_assistant_text  # noqa: E402
from services.pipeline.natural_pipeline import _build_single_edit_prompt  # noqa: E402
from services.surgical_editor import apply_changes_to_file  # noqa: E402
from tests.loop_harness import _run, _text_events  # noqa: E402
from tests.test_plan_step_followup import _safe_qa, plan_db  # noqa: E402,F401

FILE = "Big.tsx"
IMPORT = "import { AssistantSummary } from './AssistantSummary'"
IMPORTS = [
    "import { useState } from 'react'",
    "import {",
    "  AssistantMarkdown,",
    "} from './AssistantMarkdown'",
    "import './big.css'",
]
BODY = [f"  const v{i} = {i}" for i in range(700)]
SRC = "\n".join(IMPORTS + [""] + ["export function Big() {"] + BODY
                + ["  return <div>{v0}</div>", "}"]) + "\n"
OLD = "  return <div>{v0}</div>"
NEW = "  return <AssistantSummary>{v0}</AssistantSummary>"


def _edit(old=OLD, new=NEW, add=IMPORT, filename=FILE, symbol="Big"):
    block = {"filename": filename, "symbol": symbol, "description": "use the summary",
             "old_code": old, "new_code": new}
    if add is not None:
        block["add_imports"] = add
    return _text_events("<surgical_edit>" + json.dumps(block) + "</surgical_edit>")


DONE = _text_events(json.dumps({"complete": True}))


def _build(monkeypatch, plan_db, rounds, source=SRC, filename=FILE):
    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    plan = ("Do it.\n\n```implementation_plan\n" + json.dumps({"steps": [
        {"filename": filename, "symbol": "Big", "description": "Render AssistantSummary"}]}) + "\n```\n")
    ev = persist_plan_from_assistant_text(plan_db, plan)
    logs: list = []
    client, events = asyncio.run(_run(
        monkeypatch, "Implement the attached implementation_plan steps exactly.", rounds, logs=logs,
        session_files=[{"id": "f", "filename": filename, "content": source,
                        "language": "typescript", "file_type": "code"}],
        session_id=plan_db, user_id="user-a",
        forced_edit_plan=forced_edit_plan_from_run(plan_db, ev["run_id"]), plan_run_id=ev["run_id"],
        settings={"qa_enabled": "0", "qa_auto_fix_rounds": "0"}))
    cards = [json.loads(e["content"]) for e in events if e.get("type") == "smart_result"]
    changes = [c for card in cards[-1:] for fd in card["changes_by_file"].values() for c in fd["changes"]]
    return client, changes, logs


def _applied(changes, source=SRC):
    """The same apply step Build verification uses."""
    if not changes:
        return source
    out = apply_changes_to_file(file_path=FILE, file_content=source,
                                changes=[SurgicalChange(**c) for c in changes],
                                session_id="t", source="test")
    assert not out.failed_changes, out.failed_changes
    return out.modified_content or source


def _step_prompt(client):
    return client.messages.calls[0]["messages"][0]["content"]


def test_the_step_sees_the_imports_of_a_large_file(monkeypatch, plan_db):
    client, _changes, _logs = _build(monkeypatch, plan_db, [_edit(add=None), DONE])
    prompt = _step_prompt(client)
    assert "from './AssistantMarkdown'" in prompt
    assert "add_imports" in prompt


def test_a_requested_import_ships_with_the_edit(monkeypatch, plan_db):
    _client, changes, _logs = _build(monkeypatch, plan_db, [_edit(), DONE])
    code = _applied(changes)
    assert code.count(IMPORT) == 1
    assert code.index("import './big.css'") < code.index(IMPORT) < code.index("export function Big")
    assert NEW in code


def test_an_import_only_repair_is_not_thrown_away_as_unchanged(monkeypatch, plan_db):
    source = SRC.replace(OLD, NEW)
    _client, changes, _logs = _build(monkeypatch, plan_db, [_edit(old=NEW, new=NEW), DONE], source=source)
    assert _applied(changes, source).count(IMPORT) == 1


def test_an_existing_import_is_not_added_twice(monkeypatch, plan_db):
    _client, changes, _logs = _build(
        monkeypatch, plan_db, [_edit(add="import { AssistantMarkdown } from './AssistantMarkdown'"), DONE])
    code = _applied(changes)
    assert code.count("AssistantMarkdown,") == 1 and "import { AssistantMarkdown }" not in code


def test_no_import_is_added_when_the_edit_itself_does_not_apply(monkeypatch, plan_db):
    _client, changes, _logs = _build(
        monkeypatch, plan_db, [_edit(old="  this line is not in the file", new="  nope"), DONE])
    assert IMPORT not in _applied(changes)


@pytest.mark.parametrize("junk", [
    "const x = 1", IMPORT + "\nfetch('/steal')", "import('./x').then(run)", "", ["not", "a", "string"],
])
def test_only_import_statements_can_be_inserted(monkeypatch, plan_db, junk):
    _client, changes, _logs = _build(monkeypatch, plan_db, [_edit(add=junk), DONE])
    code = _applied(changes)
    assert code.split("export function Big")[0] == SRC.split("export function Big")[0]
    assert NEW in code


def test_the_loose_parser_keeps_the_field():
    raw = ('{"filename": "Big.tsx", "symbol": "Big", "old_code": "<a b="c">", '
           '"new_code": "<d e="f">", "add_imports": "' + IMPORT + '"}')
    assert pipeline._regex_extract_edit_block(raw)["add_imports"] == IMPORT


def test_small_files_and_other_languages_get_the_same_prompt_as_before():
    small = "\n".join(IMPORTS) + "\nexport function Big() {\n  return null\n}\n"
    large_py = "import os\n\ndef Big():\n" + "\n".join(f"    v{i} = {i}" for i in range(700)) + "\n"
    for name, source in (("Big.tsx", small), ("big.py", large_py)):
        _system, user = _build_single_edit_prompt(
            name, "Big", "change", source, pipeline.parser.parse(source, name), "request")
        assert "add_imports" not in user


def test_follow_up_passes_are_not_offered_a_field_they_would_ignore():
    _system, user = _build_single_edit_prompt(
        FILE, "Big", "change", SRC, pipeline.parser.parse(SRC, FILE), "request", anchored_only=True)
    assert "add_imports" not in user


def test_a_line_number_edit_carries_its_import(monkeypatch, plan_db):
    # The form Claude used in the real session.
    line = SRC.split("\n").index(OLD) + 1
    block = {"filename": FILE, "symbol": "Big", "description": "use the summary", "new_code": NEW,
             "edit_start_line": line, "edit_end_line": line, "add_imports": IMPORT}
    _client, changes, _logs = _build(
        monkeypatch, plan_db, [_text_events("<surgical_edit>" + json.dumps(block) + "</surgical_edit>"), DONE])
    code = _applied(changes)
    assert code.count(IMPORT) == 1 and NEW in code and OLD not in code


def test_the_compiler_retry_can_add_the_import_too():
    description = ("Render AssistantSummary\n\nCompiler diagnostics:\n"
                   "Big.tsx:708:11 TS2304 Cannot find name 'AssistantSummary'.")
    _system, user = _build_single_edit_prompt(
        FILE, "Big", description, SRC, pipeline.parser.parse(SRC, FILE), "request")
    assert "FILE IMPORTS" in user and "add_imports" in user
