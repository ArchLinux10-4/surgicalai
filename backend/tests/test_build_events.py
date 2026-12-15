"""Build-run preview events: diff payload + pipeline hook presence."""
from __future__ import annotations

from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import json
import os

from services.build_events import (
    build_edit_event,
    build_step_event,
    build_steps_event,
    execution_steps,
)

# _PIPELINE migrated — use pipeline_source()
_CHAT = os.path.join(os.path.dirname(__file__), "..", "routers", "chat.py")


def _file(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def test_steps_events_keep_ids_and_optional_reason():
    steps = build_steps_event([
        {"id": 0, "filename": "a.py", "symbol": "run", "merged": 2},
    ])
    assert steps["type"] == "build_steps"
    assert steps["steps"][0]["merged"] == 2
    running = build_step_event(0, "running", "edit")
    assert running == {"type": "build_step", "id": 0, "status": "running", "kind": "edit"}
    blocked = build_step_event(3, "blocked", "create", "timed out")
    assert blocked["reason"] == "timed out"
    assert "reason" not in running


def test_execution_steps_skip_blanks_and_count_merged_items():
    grouped = {
        ("a.py", "run"): [{"filename": "a.py"}, {"filename": "a.py"}],
        ("b.py", "main"): [{"filename": "b.py"}],
    }
    steps = execution_steps([
        {"filename": "a.py", "symbol": "run"},
        {"filename": " ", "symbol": ""},
        {"filename": "b.py", "symbol": "main"},
    ], grouped)
    assert [step["id"] for step in steps] == [0, 2]
    assert steps[0]["merged"] == 2
    assert steps[1]["merged"] == 1


def test_replace_uses_line_range_and_absolute_numbers():
    before = "alpha\nbeta\ngamma\n"
    # edit_end_line is the inclusive 1-based end, matching the plan-loop
    # chain splice (`lines[start-1:end]`).
    raw = json.dumps({
        "edit_start_line": 2,
        "edit_end_line": 2,
        "old_code": "beta",
        "new_code": "beta2",
    })
    event = build_edit_event(
        step=4, filename="a.py", symbol="run", raw_edit=raw, file_before=before,
    )
    assert event is not None
    assert event["id"] == "b4"
    assert event["kind"] == "edit"
    assert event["added"] == 1
    assert event["removed"] == 1
    assert event["truncated"] is False
    rows = event["hunks"][0]["rows"]
    deleted = [row for row in rows if row["t"] == "del"]
    added = [row for row in rows if row["t"] == "add"]
    assert deleted[0]["x"] == "beta" and deleted[0]["o"] == 2 and deleted[0]["n"] is None
    assert added[0]["x"] == "beta2" and added[0]["n"] == 2 and added[0]["o"] is None


def test_insert_and_delete():
    before = "a\nb\nc\n"
    inserted = build_edit_event(
        step=0, filename="a.py", symbol="s",
        raw_edit=json.dumps({"old_code": "a\n", "new_code": "a\nX\n"}),
        file_before=before,
    )
    assert inserted is not None
    assert inserted["added"] == 1 and inserted["removed"] == 0
    assert any(row["t"] == "add" and row["x"] == "X" for hunk in inserted["hunks"] for row in hunk["rows"])
    deleted = build_edit_event(
        step=1, filename="a.py", symbol="s",
        raw_edit=json.dumps({
            "edit_start_line": 2, "edit_end_line": 2, "new_code": "",
        }),
        file_before=before,
    )
    assert deleted is not None
    assert deleted["removed"] == 1 and deleted["added"] == 0


def test_multi_hunk_when_changes_are_far_apart():
    lines = [f"L{i}" for i in range(1, 31)]
    new_lines = list(lines)
    new_lines[1] = "L2b"
    new_lines[19] = "L20b"
    event = build_edit_event(
        step=0, filename="a.py", symbol="s",
        raw_edit=json.dumps({
            "edit_start_line": 1,
            "edit_end_line": 30,
            "new_code": "\n".join(new_lines),
        }),
        file_before="\n".join(lines) + "\n",
    )
    assert event is not None
    assert len(event["hunks"]) == 2
    assert event["added"] == 2 and event["removed"] == 2


def test_old_code_fallback_when_line_range_is_outside_the_file():
    before = "keep\ntarget\nrest\n"
    event = build_edit_event(
        step=2, filename="a.py", symbol="s",
        raw_edit=json.dumps({
            "edit_start_line": 40,
            "edit_end_line": 50,
            "old_code": "target",
            "new_code": "target2",
        }),
        file_before=before,
    )
    assert event is not None
    deleted = next(row for hunk in event["hunks"] for row in hunk["rows"] if row["t"] == "del")
    assert deleted["o"] == 2
    assert deleted["x"] == "target"


def test_invalid_json_returns_none_unless_repair_works():
    assert build_edit_event(
        step=0, filename="a.py", symbol="s", raw_edit="{not json", file_before="a\n",
    ) is None
    repaired = build_edit_event(
        step=0, filename="a.py", symbol="s", raw_edit="{not json", file_before="a\n",
        repair=lambda _text: json.dumps({"old_code": "a", "new_code": "b"}),
    )
    assert repaired is not None
    assert repaired["added"] == 1


def test_line_and_row_caps_set_truncated_and_keep_true_counts():
    long_line = "x" * 500
    capped = build_edit_event(
        step=0, filename="a.py", symbol="s",
        raw_edit=json.dumps({"old_code": "a", "new_code": long_line}),
        file_before="a\n",
    )
    assert capped is not None and capped["truncated"] is True
    added_row = next(row for hunk in capped["hunks"] for row in hunk["rows"] if row["t"] == "add")
    assert len(added_row["x"]) == 400
    old = "\n".join(f"o{i}" for i in range(450))
    new = "\n".join(f"n{i}" for i in range(450))
    wide = build_edit_event(
        step=0, filename="a.py", symbol="s",
        raw_edit=json.dumps({
            "edit_start_line": 1, "edit_end_line": 450, "new_code": new,
        }),
        file_before=old + "\n",
    )
    assert wide is not None
    shown = sum(len(hunk["rows"]) for hunk in wide["hunks"])
    assert shown == 400
    assert wide["truncated"] is True
    assert wide["added"] == 450 and wide["removed"] == 450


def test_new_file_caps_rows_and_preserves_true_count():
    content = "\n".join(f"line {i}" for i in range(150))
    raw = json.dumps({"filename": "New.tsx", "content": content, "language": "tsx", "summary": ""})
    event = build_edit_event(
        step=1, filename="New.tsx", symbol="New", raw_edit=raw, kind="new_file",
    )
    assert event is not None
    assert event["kind"] == "new_file"
    assert event["added"] == 150 and event["removed"] == 0
    assert event["truncated"] is True
    assert len(event["hunks"][0]["rows"]) == 120
    assert event["hunks"][0]["old_start"] == 0
    assert event["hunks"][0]["rows"][0]["n"] == 1
    assert build_edit_event(
        step=0, filename="a.py", symbol="s", raw_edit="{}", kind="new_file",
    ) is None


def test_unicode_and_crlf_anchor():
    before = "café\r\nライン\r\nend\r\n"
    event = build_edit_event(
        step=0, filename="a.py", symbol="s",
        raw_edit=json.dumps({"old_code": "ライン", "new_code": "線"}),
        file_before=before,
    )
    assert event is not None
    deleted = next(row for hunk in event["hunks"] for row in hunk["rows"] if row["t"] == "del")
    assert deleted["x"] == "ライン"
    assert deleted["o"] == 2


def test_pipeline_hooks_are_present_and_guarded():
    src = pipeline_source()
    assert 'get_setting("build_ux_events", "true")' in src
    assert "def _build_step(" in src
    # 9 sites at 221c103/e9863c1, 10th added by 4a23d43 (oversize-file block).
    # Every site is checked below, so count only guards against losing hooks.
    n_sites = src.count("_bs = _build_step(")
    assert n_sites >= 10
    assert "yield sse(build_steps_event" in src
    assert src.count("build_edit_event(") >= 2
    # The seed and every call site sit in their own try/except, and the
    # closure itself swallows errors. A preview must not break the loop.
    assert src.count("yield sse(build_steps_event") == 1
    seed_at = src.index("yield sse(build_steps_event")
    seed_window = src[max(0, seed_at - 400):seed_at + 200]
    assert "try:" in seed_window and "except Exception:" in seed_window
    close_at = src.index("def _build_step(")
    close_window = src[close_at:close_at + 500]
    assert "except Exception:" in close_window
    rest = src
    for _ in range(n_sites):
        at = rest.index("_bs = _build_step(")
        window = rest[max(0, at - 120):at + 420]
        assert "try:" in window
        assert "except Exception:" in window
        rest = rest[at + len("_bs = _build_step("):]
    chat = _file(_CHAT)
    assert 'elif _ct in ("edit_live", "build_edit")' in chat
