"""Small golden SSE sequences through run_natural_pipeline_stream (Phase 1 smoke).

Scenarios mirror existing harness tests: plain answer, tool turn, edit block,
forced plan. Event shapes store (type, sorted keys) with volatile fields masked.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

from loop_harness import _run, _text_events, stub_repo, tool_turn
from services import pipeline

_GOLDEN = Path(__file__).resolve().parent / "golden"
_UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"

A_SRC = 'def greet():\n    return "hi"\n'
A_NEW = 'def greet():\n    return "hello"\n'
B_SRC = 'def wave():\n    return "bye"\n'
B_NEW = 'def wave():\n    return "later"\n'

PLAN = """Update two functions.

```implementation_plan
{"steps": [
  {"filename": "a.py", "symbol": "greet", "description": "Update greet"},
  {"filename": "b.py", "symbol": "wave", "description": "Update wave"}
]}
```
"""


def _shape(events):
    out = []
    for e in events:
        keys = sorted(k for k in e.keys() if k not in {"ts", "elapsed", "session_id", "id", "uuid"})
        out.append([e.get("type"), keys])
    return out


def _assert_golden(name: str, events):
    path = _GOLDEN / f"natural_stream_{name}.json"
    shape = _shape(events)
    if _UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(shape, indent=1) + "\n")
        return
    assert path.is_file(), f"missing golden {path.name}; set UPDATE_GOLDEN=1 to create it"
    assert shape == json.loads(path.read_text()), (
        f"golden mismatch for {name}; set UPDATE_GOLDEN=1 to refresh"
    )


def _edit(filename, symbol, new_code):
    raw = json.dumps({
        "filename": filename,
        "symbol": symbol,
        "new_code": new_code,
        "description": f"Update {symbol}",
    })
    return _text_events(f"<surgical_edit>{raw}</surgical_edit>")


async def _safe_qa(**_kwargs):
    return {
        "verdict": "safe",
        "qa_score": 9,
        "summary": "ok",
        "import_issues": [],
        "downstream_risks": [],
        "type_errors": [],
        "plan_deviation": "",
        "risk_verdicts": [],
    }


@pytest.fixture()
def plan_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "golden_plan.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.commit()
    return {"sid": sid}


@pytest.mark.asyncio
async def test_plain_answer_golden(monkeypatch):
    _client, events = await _run(
        monkeypatch,
        "What is 2+2?",
        rounds=[_text_events("Four.")],
    )
    _assert_golden("plain_answer", events)


@pytest.mark.asyncio
async def test_tool_turn_golden(monkeypatch):
    stub_repo(monkeypatch)
    rounds = [
        tool_turn("Looking…", "<search_request>", "foo", "</search_request>"),
        _text_events("Done."),
    ]
    _client, events = await _run(monkeypatch, "find foo", rounds=rounds)
    _assert_golden("tool_turn", events)


@pytest.mark.asyncio
async def test_edit_block_golden(monkeypatch):
    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    files = [
        {"id": "f-a", "filename": "a.py", "content": A_SRC, "language": "python", "file_type": "code"},
    ]
    _client, events = await _run(
        monkeypatch,
        "Change greet so it returns hello.",
        rounds=[_edit("a.py", "greet", A_NEW)],
        session_files=files,
        settings={"qa_enabled": "0", "qa_diff_first": "0", "qa_auto_fix_rounds": "0"},
    )
    _assert_golden("edit_block", events)


@pytest.mark.asyncio
async def test_forced_plan_golden(plan_db, monkeypatch):
    from services.plan_artifact import forced_edit_plan_from_run, persist_plan_from_assistant_text

    monkeypatch.setattr(pipeline, "run_qa_agent", _safe_qa)
    ev = persist_plan_from_assistant_text(plan_db["sid"], PLAN)
    steps = forced_edit_plan_from_run(plan_db["sid"], ev["run_id"])
    files = [
        {"id": "f-a", "filename": "a.py", "content": A_SRC, "language": "python", "file_type": "code"},
        {"id": "f-b", "filename": "b.py", "content": B_SRC, "language": "python", "file_type": "code"},
    ]
    _client, events = await _run(
        monkeypatch,
        "Implement the attached implementation_plan steps exactly.",
        rounds=[_edit("a.py", "greet", A_NEW), _edit("b.py", "wave", B_NEW)],
        session_files=files,
        session_id=plan_db["sid"],
        user_id="user-a",
        forced_edit_plan=steps,
        plan_run_id=ev["run_id"],
        settings={"qa_enabled": "0", "qa_diff_first": "0", "qa_auto_fix_rounds": "0"},
    )
    _assert_golden("forced_plan", events)
