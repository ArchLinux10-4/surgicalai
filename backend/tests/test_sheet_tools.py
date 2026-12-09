"""Sheet tool contract tests."""
from __future__ import annotations

import pytest

from services.sheet_tools import (
    SheetToolError,
    parse_sheet_request,
    wrap_untrusted,
    run_sheet_action,
)
from tests.sheet_fixtures import clean_workbook_bytes


def test_parse_invalid_json():
    bad = parse_sheet_request("{not json")
    assert "_invalid" in bad


def test_wrap_untrusted():
    assert "UNTRUSTED FILE DATA" in wrap_untrusted("hello")


def test_inspect_lists_sheets(monkeypatch):
    monkeypatch.setattr(
        "services.sheet_tools._spreadsheet_files",
        lambda sid: [{"id": "fid1", "filename": "sales.xlsx", "file_type": "excel"}],
    )
    monkeypatch.setattr(
        "services.sheet_tools._load_bytes",
        lambda fid: clean_workbook_bytes(),
    )
    out = run_sheet_action("sess", {"action": "inspect", "file": "sales.xlsx"})
    assert "Sales" in out
    assert "UNTRUSTED" in out


def test_query_sql(monkeypatch):
    monkeypatch.setattr(
        "services.sheet_tools._spreadsheet_files",
        lambda sid: [{"id": "fid1", "filename": "sales.xlsx", "file_type": "excel"}],
    )
    monkeypatch.setattr(
        "services.sheet_tools._load_bytes",
        lambda fid: clean_workbook_bytes(),
    )
    body = run_sheet_action(
        "sess",
        {
            "action": "query",
            "file": "sales.xlsx",
            "sql": "SELECT region, COUNT(*) AS n FROM sales GROUP BY region",
        },
    )
    assert "East" in body


def test_read_only_blocks_writes():
    with pytest.raises(SheetToolError, match="not available"):
        run_sheet_action(
            "sess",
            {"action": "edit", "file": "a.xlsx", "ops": []},
            read_only=True,
        )