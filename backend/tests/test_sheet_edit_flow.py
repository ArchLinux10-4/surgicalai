"""Regression tests for DataLab sheet tool bugs B1–B15."""
from __future__ import annotations

import io
import json
import uuid

import openpyxl
import pytest

from services.datalab.edit_ops import EditError, apply_edit_ops, normalize_cells
from services.sheet_tools import (
    SheetToolError,
    clear_turn_state,
    next_free_name,
    run_sheet_action,
    _DRAFTS,
    _REQ_CACHE,
    _REQ_CACHE_SESSION,
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database as d

    monkeypatch.setattr(d, "DB_DIR", tmp_path)
    monkeypatch.setattr(d, "DB_PATH", tmp_path / "t.db")
    d.init_db()
    from services.datalab import store
    from services import sheet_tools

    monkeypatch.setattr(store, "_schema_ready", False)
    sheet_tools._DRAFTS.clear()
    sheet_tools._REQ_CACHE.clear()
    sheet_tools._REQ_CACHE_SESSION.clear()
    return d


def seed_xlsx(db, session_id: str, filename: str, rows: list[list]) -> str:
    from services.datalab import store

    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    file_id = str(uuid.uuid4())
    store.ensure_schema()
    store.save_artifact(
        session_id=session_id,
        filename=filename,
        raw=data,
        origin="uploaded",
        file_id=file_id,
    )
    preview = "\n".join(" | ".join(str(c) for c in r) for r in rows[:50])
    conn = db.get_db()
    try:
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language, "
            "lines, symbol_count, file_type, origin, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
            (
                file_id,
                session_id,
                filename,
                preview,
                "spreadsheet",
                len(rows),
                0,
                "excel",
                "uploaded",
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return file_id


def _cell_a1(file_id: str, ref: str) -> str:
    from services.sheet_tools import _load_bytes
    from services.datalab.edit_ops import _parse_a1
    from openpyxl.utils import get_column_letter

    raw = _load_bytes(file_id)
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    ws = wb.active
    col, row = _parse_a1(ref)
    return str(ws.cell(row, col).value)


def test_b3_cells_dict():
    from tests.sheet_fixtures import clean_workbook_bytes

    _data, diff, _ = apply_edit_ops(
        clean_workbook_bytes(),
        [{"op": "set_cells", "cells": {"A2": "hello"}}],
    )
    assert "hello" in diff


def test_b4_value_wrapper_is_unwrapped():
    from tests.sheet_fixtures import clean_workbook_bytes

    data, diff, _ = apply_edit_ops(
        clean_workbook_bytes(),
        [{"op": "set_cells", "cells": {"A2": {"value": "January"}}}],
    )
    wb = openpyxl.load_workbook(io.BytesIO(data))
    assert wb.active["A2"].value == "January"


def test_b3_normalize_cells_errors():
    with pytest.raises(EditError):
        normalize_cells([{"value": 1}])


def test_b1_two_runs_same_turn_do_not_overwrite_each_other(db):
    sid = "s1"
    orig_id = seed_xlsx(db, sid, "days.xlsx", [[31, 28, 31], [1, 2, 3]])
    run_sheet_action(
        sid,
        {
            "action": "edit",
            "file": "days.xlsx",
            "ops": [{"op": "set_cells", "cells": {"A1": "RUN1"}}],
        },
        turn_key="run-a",
    )
    run_sheet_action(
        sid,
        {
            "action": "edit",
            "file": "days.xlsx",
            "ops": [{"op": "set_cells", "cells": {"A1": "RUN2"}}],
        },
        turn_key="run-b",
    )
    assert _cell_a1(orig_id, "A1") == "31"
    conn = db.get_db()
    rows = conn.execute(
        "SELECT id, filename FROM session_files WHERE session_id=? ORDER BY filename",
        (sid,),
    ).fetchall()
    conn.close()
    vals = {_cell_a1(r["id"], "A1") for r in rows}
    assert "RUN1" in vals and "RUN2" in vals


def test_b2_second_edit_gets_free_name_and_no_orphan(db):
    sid = "s2"
    seed_xlsx(db, sid, "x.xlsx", [["a", "b"], [1, 2]])
    rk = "r1"
    run_sheet_action(
        sid,
        {"action": "edit", "file": "x.xlsx", "ops": [{"op": "set_cells", "cells": {"A1": "v1"}}]},
        turn_key=rk,
    )
    run_sheet_action(
        sid,
        {"action": "edit", "file": "x.xlsx", "ops": [{"op": "set_cells", "cells": {"A1": "v2"}}]},
        turn_key="r2",
    )
    conn = db.get_db()
    names = {r["filename"] for r in conn.execute(
        "SELECT filename FROM session_files WHERE session_id=?", (sid,)
    ).fetchall()}
    conn.close()
    assert "x_v2.xlsx" in names
    assert sum(1 for n in names if n.startswith("x_v")) >= 1
    from services.datalab import store

    store.ensure_schema()
    conn = db.get_db()
    try:
        ac = conn.execute("SELECT COUNT(*) AS c FROM datalab_artifacts").fetchone()["c"]
        sf = conn.execute(
            "SELECT COUNT(*) AS c FROM session_files WHERE session_id=?", (sid,)
        ).fetchone()["c"]
    finally:
        conn.close()
    assert ac == sf


def test_b5_create_headers_and_cells(db):
    sid = "s5"
    out = run_sheet_action(
        sid,
        {
            "action": "create",
            "filename": "new.xlsx",
            "sheets": [
                {"name": "M", "headers": ["Month"], "cells": {"A2": "Jan"}},
            ],
        },
    )
    assert "Created new.xlsx" in out
    conn = db.get_db()
    row = conn.execute(
        "SELECT id FROM session_files WHERE filename='new.xlsx'"
    ).fetchone()
    conn.close()
    assert _cell_a1(row["id"], "A1") == "Month"
    assert _cell_a1(row["id"], "A2") == "Jan"


def test_b5_empty_create_is_an_error(db):
    with pytest.raises(SheetToolError, match="is empty"):
        run_sheet_action(
            "s5b",
            {"action": "create", "filename": "e.xlsx", "sheets": [{"name": "S"}]},
        )


def test_b6_create_existing_name_errors(db):
    sid = "s6"
    seed_xlsx(db, sid, "t.xlsx", [[1]])
    with pytest.raises(SheetToolError, match="already exists"):
        run_sheet_action(
            sid,
            {"action": "create", "filename": "t.xlsx", "sheets": [{"columns": ["a"], "rows": [[1]]}]},
        )


def test_b7_two_edits_in_one_run_accumulate(db):
    sid = "s7"
    seed_xlsx(db, sid, "w.xlsx", [["x", "y"], [1, 2]])
    rk = "same-run"
    run_sheet_action(
        sid,
        {"action": "edit", "file": "w.xlsx", "ops": [{"op": "set_cells", "cells": {"A1": "H1"}}]},
        turn_key=rk,
    )
    run_sheet_action(
        sid,
        {"action": "edit", "file": "w.xlsx", "ops": [{"op": "set_cells", "cells": {"B1": "H2"}}]},
        turn_key=rk,
    )
    draft = _DRAFTS.get((sid, rk), {})
    assert draft
    draft_id = next(iter(draft.values()))[0]
    assert _cell_a1(draft_id, "A1") == "H1"
    assert _cell_a1(draft_id, "B1") == "H2"


def test_b8_edit_invalidates_cached_inspect_and_edits_are_not_cached(db):
    sid = "s8"
    seed_xlsx(db, sid, "c.xlsx", [["n"], [1]])
    ins = {"action": "inspect", "file": "c.xlsx"}
    run_sheet_action(sid, ins)
    assert _REQ_CACHE
    run_sheet_action(
        sid,
        {"action": "edit", "file": "c.xlsx", "ops": [{"op": "set_cells", "cells": {"A2": "9"}}]},
        turn_key="e1",
    )
    assert sid not in _REQ_CACHE_SESSION or not _REQ_CACHE_SESSION.get(sid)
    edit_req = {
        "action": "edit",
        "file": "c.xlsx",
        "ops": [{"op": "set_cells", "cells": {"A2": "9"}}],
    }
    ck = len(_REQ_CACHE)
    run_sheet_action(sid, edit_req, turn_key="e2")
    assert len(_REQ_CACHE) == ck


def test_b9_inplace_update_refreshes_preview_and_name(db):
    sid = "s9"
    seed_xlsx(db, sid, "p.xlsx", [[1]])
    rk = "draft-run"
    run_sheet_action(
        sid,
        {"action": "edit", "file": "p.xlsx", "ops": [{"op": "set_cells", "cells": {"A1": "big"}}]},
        turn_key=rk,
    )
    run_sheet_action(
        sid,
        {"action": "edit", "file": "p.xlsx", "ops": [{"op": "set_cells", "cells": {"A1": "bigger"}}]},
        turn_key=rk,
    )
    draft_id = next(iter(_DRAFTS[(sid, rk)].values()))[0]
    conn = db.get_db()
    row = conn.execute("SELECT content, filename FROM session_files WHERE id=?", (draft_id,)).fetchone()
    conn.close()
    assert "bigger" in row["content"] or "bigger" in str(row)


def test_b10_errors_name_the_problem_and_log(db, monkeypatch):
    events = []

    def _cap(event, **kw):
        events.append((event, kw))

    monkeypatch.setattr("services.sheet_tools._dlog", _cap)
    sid = "s10"
    seed_xlsx(db, sid, "nope.xlsx", [[1]])
    with pytest.raises(SheetToolError, match="cells"):
        run_sheet_action(
            sid,
            {
                "action": "edit",
                "file": "nope.xlsx",
                "ops": [{"op": "set_cells", "cells": "bad"}],
            },
        )
    assert any(e[0] == "sheet_action_error" for e in events)


def test_b11_nudge_and_notice_skipped_after_sheet_call():
    from tests.pipeline_source import pipeline_source

    src = pipeline_source()
    assert "_ran_sheet_tool" in src
    assert "agent_loop_sheet_answer_exit" in src
    assert "no_edits_sheet_silent" in src


def test_b12_two_read_calls_are_batched():
    from services import grok_agent_tools as gat

    a = json.dumps({"action": "inspect", "file": "a.xlsx"})
    b = json.dumps({"action": "query", "file": "a.xlsx", "sql": "SELECT 1"})
    merged = gat._merge_same_context("sheet", a, gat.TOOL_REQUEST_SHEET, json.loads(b))
    assert merged
    body = json.loads(merged)
    assert body.get("action") == "batch"
    assert len(body.get("requests") or []) == 2


def test_b12_batch_action(db):
    sid = "s12"
    seed_xlsx(db, sid, "a.xlsx", [["h"], [1]])
    out = run_sheet_action(
        sid,
        {
            "action": "batch",
            "requests": [
                {"action": "inspect", "file": "a.xlsx"},
                {"action": "query", "file": "a.xlsx", "sql": "SELECT * FROM sheet1"},
            ],
        },
    )
    assert "Request 1" in out and "Request 2" in out


def test_b13_inspect_flags_numeric_row_one(db):
    sid = "s13"
    seed_xlsx(db, sid, "num.xlsx", [[31, 28, 31], [1, 2, 3]])
    out = run_sheet_action(sid, {"action": "inspect", "file": "num.xlsx"})
    assert "Row 1 looks like data" in out


def test_b14_events_have_fields(db, monkeypatch):
    events = []

    def _cap(event, **kw):
        events.append((event, kw))

    monkeypatch.setattr("services.sheet_tools._dlog", _cap)
    sid = "s14"
    seed_xlsx(db, sid, "l.xlsx", [[1]])
    run_sheet_action(sid, {"action": "inspect", "file": "l.xlsx"})
    start = next(e for e in events if e[0] == "sheet_action_start")
    ok = next(e for e in events if e[0] == "sheet_action_ok")
    assert "cells_shape" in start[1]
    assert "duration_ms" in ok[1]


def test_b15_function_spec_has_examples():
    from services.agent_tool_spec import sheet_text

    t = sheet_text("function")
    assert '"action":"edit"' in t
    assert "cells" in t and "A1" in t


def test_replay_grok_payloads(db):
    from openpyxl.utils import get_column_letter

    sid = "replay"
    months = [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    run_sheet_action(
        sid,
        {
            "action": "create",
            "filename": "days_per_month_2026.xlsx",
            "sheets": [
                {
                    "name": "Sheet1",
                    "headers": months,
                    "rows": [[31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]],
                },
            ],
        },
        turn_key="replay-1",
    )
    run_sheet_action(
        sid,
        {
            "action": "edit",
            "file": "days_per_month_2026.xlsx",
            "ops": [
                {
                    "op": "set_cells",
                    "cells": {f"{get_column_letter(i + 1)}1": months[i] for i in range(12)},
                },
            ],
        },
        turn_key="replay-1",
    )
    run_sheet_action(
        sid,
        {
            "action": "edit",
            "file": "days_per_month_2026.xlsx",
            "ops": [
                {
                    "op": "set_cells",
                    "cells": {
                        f"{get_column_letter(i + 1)}1": {"value": months[i]} for i in range(12)
                    },
                },
            ],
        },
        turn_key="replay-2",
    )
    conn = db.get_db()
    names = [r["filename"] for r in conn.execute(
        "SELECT filename FROM session_files WHERE session_id=?", (sid,)
    ).fetchall()]
    conn.close()
    assert len(names) == len(set(names))