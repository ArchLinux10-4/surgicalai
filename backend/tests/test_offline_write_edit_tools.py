"""Offline write_file / edit_file tools (whole overwrite + unique match)."""
from __future__ import annotations

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from services.offline import offline_tools as ot
from services.offline.offline_tools import (
    TOOL_EDIT_FILE,
    TOOL_WRITE_FILE,
    TOOL_WRITE_NEW_FILE,
    build_local_tools,
    local_tool_instructions,
)


def test_build_local_tools_edit_includes_write_and_edit_file():
    tools = build_local_tools(
        "edit", repo_enabled=True, local_enabled=False, git_enabled=False,
    )
    names = [t["function"]["name"] for t in tools]
    assert TOOL_WRITE_FILE in names
    assert TOOL_EDIT_FILE in names
    assert TOOL_WRITE_NEW_FILE in names
    # write_file before write_new_file in the Edit order
    assert names.index(TOOL_WRITE_FILE) < names.index(TOOL_WRITE_NEW_FILE)


def test_build_local_tools_ask_omits_write_tools():
    tools = build_local_tools(
        "ask", repo_enabled=True, local_enabled=False, git_enabled=False,
    )
    names = [t["function"]["name"] for t in tools]
    assert TOOL_WRITE_FILE not in names
    assert TOOL_EDIT_FILE not in names
    assert TOOL_WRITE_NEW_FILE not in names


def test_ask_instructions_omit_write_tools():
    ask = local_tool_instructions(
        "ask", repo_enabled=False, local_enabled=False, git_enabled=False, file_index="",
    )
    edit = local_tool_instructions(
        "edit", repo_enabled=False, local_enabled=False, git_enabled=False, file_index="",
    )
    assert "write_file" not in ask
    assert "edit_file" not in ask
    assert "write_file" in edit
    assert "edit_file" in edit
    assert "SEARCH/REPLACE" in edit


def test_apply_unique_edit_success_and_errors():
    src = "def a():\n    return 1\n\ndef b():\n    return 2\n"
    ok, err = ot._apply_unique_edit(src, "return 1", "return 42", replace_all=False)
    assert err is None
    assert "return 42" in ok
    assert src.count("return 1") == 1

    miss, err = ot._apply_unique_edit(src, "return 99", "x", replace_all=False)
    assert miss is None
    assert "0 occurrences" in err

    multi_src = "x = 1\nx = 1\n"
    multi, err = ot._apply_unique_edit(multi_src, "x = 1", "x = 2", replace_all=False)
    assert multi is None
    assert "2 locations" in err

    all_ok, err = ot._apply_unique_edit(multi_src, "x = 1", "x = 2", replace_all=True)
    assert err is None
    assert all_ok == "x = 2\nx = 2\n"


_NESTED = "def a(x):\n    if x:\n        y = 1\n    return y\n"


def test_edit_reindents_replacement_by_the_matched_shift():
    out, err = ot._apply_unique_edit(
        _NESTED, "if x:\n    y = 1", "if x:\n    y = 2\nelse:\n    y = 3", replace_all=False)
    assert err is None
    assert out == (
        "def a(x):\n    if x:\n        y = 2\n    else:\n        y = 3\n    return y\n")
    compile(out, "a.py", "exec")


def test_edit_removes_extra_indentation_and_keeps_newline():
    out, err = ot._apply_unique_edit(
        "if x:\n    y = 1\nz = 2\n", "    if x:\n        y = 1\n",
        "    if x:\n        y = 5\n", replace_all=False)
    assert err is None
    assert out == "if x:\n    y = 5\nz = 2\n"


def test_edit_rejects_inconsistent_indentation():
    out, err = ot._apply_unique_edit(
        _NESTED, "if x:\n  y = 1", "if x:\n  y = 2", replace_all=False)
    assert out is None
    assert "0 occurrences" in err
    assert "3|         y = 1" in err


def test_edit_rejects_two_reindented_matches_and_replace_all():
    twice = "def a():\n    x = 1\n    y = 2\n\ndef b():\n    x = 1\n    y = 2\n"
    out, err = ot._apply_unique_edit(twice, "x = 1\ny = 2", "x = 3\ny = 2", replace_all=False)
    assert out is None and "0 occurrences" in err
    out, err = ot._apply_unique_edit(
        _NESTED, "if x:\n    y = 1", "pass", replace_all=True)
    assert out is None and "0 occurrences" in err


def test_edit_rejects_shift_the_replacement_cannot_take():
    # The replacement has a line shallower than the indentation being removed.
    out, _ = ot._apply_unique_edit(
        "x = 1\ny = 2\n", "    x = 1\n    y = 2", "x = 3", replace_all=False)
    assert out is None
    # Adding spaces in front of a tab-indented line would mix the two.
    out, _ = ot._apply_unique_edit(
        "    a = 1\n    b = 2\n", "a = 1\nb = 2", "a = 1\n\tb = 2", replace_all=False)
    assert out is None


def test_write_file_overwrites_session_file_into_changes_by_file():
    lookup = {"app.py": "print('a')\n"}
    names = {"app.py"}
    proposals = []
    changes = {}
    msg = ot._handle_write_file_call(
        {"path": "app.py", "content": "print('b')\n", "summary": "bump"},
        mode="edit",
        file_content_lookup=lookup,
        session_files=[{"filename": "app.py", "content": "print('a')\n", "id": "42"}],
        session_names=names,
        repo_root="",
        new_file_proposals=proposals,
        changes_by_file=changes,
    )
    assert "Recorded whole-file update" in msg
    assert proposals == []
    assert "app.py" in changes
    assert changes["app.py"]["file_id"] == "42"
    ch = changes["app.py"]["changes"][0]
    assert ch["original_code"] == "print('a')\n"
    assert ch["new_code"] == "print('b')\n"
    assert ch["operations"][0]["find"] == "print('a')\n"
    assert lookup["app.py"] == "print('b')\n"


def test_write_file_creates_new_via_new_files():
    lookup = {}
    names = set()
    proposals = []
    changes = {}
    msg = ot._handle_write_file_call(
        {"filename": "util.py", "content": "X = 1\n", "summary": "util"},
        mode="edit",
        file_content_lookup=lookup,
        session_files=[],
        session_names=names,
        repo_root="",
        new_file_proposals=proposals,
        changes_by_file=changes,
    )
    assert "Recorded new file" in msg
    assert changes == {}
    assert proposals[0]["filename"] == "util.py"
    assert proposals[0]["content"] == "X = 1\n"


def test_write_new_file_still_refuses_existing():
    err = ot._validate_new_file(
        {"filename": "app.py", "content": "x"},
        session_filenames={"app.py"},
        proposals=[],
        mode="edit",
    )
    assert "already exists" in err


def test_edit_file_unique_match_proposal():
    lookup = {"app.py": "alpha\nbeta\ngamma\n"}
    changes = {}
    msg = ot._handle_edit_file_call(
        {"path": "app.py", "old_string": "beta", "new_string": "BETA", "summary": "caps"},
        mode="edit",
        file_content_lookup=lookup,
        session_files=[{"filename": "app.py", "id": "7", "content": lookup["app.py"]}],
        repo_root="",
        changes_by_file=changes,
    )
    assert "Recorded edit" in msg
    assert changes["app.py"]["changes"][0]["new_code"] == "alpha\nBETA\ngamma\n"
    assert lookup["app.py"] == "alpha\nBETA\ngamma\n"


def test_edit_file_zero_match_tool_error():
    lookup = {"app.py": "only this\n"}
    changes = {}
    msg = ot._handle_edit_file_call(
        {"path": "app.py", "old_string": "missing", "new_string": "x"},
        mode="edit",
        file_content_lookup=lookup,
        session_files=[{"filename": "app.py", "id": "1"}],
        repo_root="",
        changes_by_file=changes,
    )
    assert "0 occurrences" in msg
    assert changes == {}


def test_ask_mode_rejects_write_and_edit():
    assert "Ask mode" in ot._handle_write_file_call(
        {"path": "a.py", "content": "x"},
        mode="ask",
        file_content_lookup={},
        session_files=[],
        session_names=set(),
        repo_root="",
        new_file_proposals=[],
        changes_by_file={},
    )
    assert "Ask mode" in ot._handle_edit_file_call(
        {"path": "a.py", "old_string": "a", "new_string": "b"},
        mode="ask",
        file_content_lookup={"a.py": "a"},
        session_files=[],
        repo_root="",
        changes_by_file={},
    )


def test_write_file_from_open_folder(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    f = root / "mod.py"
    f.write_text("v = 1\n", encoding="utf-8")
    lookup = {}
    changes = {}
    msg = ot._handle_write_file_call(
        {"path": "mod.py", "content": "v = 2\n", "summary": "bump"},
        mode="edit",
        file_content_lookup=lookup,
        session_files=[],
        session_names=set(),
        repo_root=str(root),
        new_file_proposals=[],
        changes_by_file=changes,
    )
    assert "Recorded whole-file update" in msg
    assert changes["mod.py"]["changes"][0]["original_code"] == "v = 1\n"
    assert changes["mod.py"]["changes"][0]["new_code"] == "v = 2\n"


def _risks(original, *versions, filename="app.py"):
    changes = [{"original_code": before, "new_code": after}
               for before, after in zip((original, *versions), versions)]
    return ot._proposal_risks({filename: {"changes": changes}}, [])


def test_lint_reports_a_syntax_error_and_passes_clean_code():
    [risk] = _risks("x = 1\n", "def a(:\n    pass\n")
    assert risk.startswith("app.py:1: ") and "SyntaxError" in risk
    assert _risks("x = 1\n", "x = 2\n") == []
    assert _risks("x\n", "def a(:\n", filename="notes.md") == []


def test_lint_skips_findings_the_file_already_had():
    assert _risks("print(missing)\n", "y = 1\nprint(missing)\n") == []


def test_lint_reports_one_finding_once_across_two_edits():
    risks = _risks("x = 1\n", "x = missing\n", "x = missing\ny = 2\n")
    assert risks == ["app.py:1: undefined name 'missing'"]


def test_lint_checks_new_files():
    risks = ot._proposal_risks({}, [{"filename": "n.py", "content": "print(nope)\n"}])
    assert risks == ["n.py:1: undefined name 'nope'"]
