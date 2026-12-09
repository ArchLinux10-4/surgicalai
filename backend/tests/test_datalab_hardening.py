"""DataLab engine hardening tests."""
from __future__ import annotations

import pytest

from services.datalab.sandbox import normalize_columns, quote_ident, run_sql, validate_sql, SqlValidationError
from services.datalab.zip_preflight import ZipPreflightError, preflight_zip
from tests.sheet_fixtures import clean_workbook_bytes, hostile_header_workbook_bytes


def test_quote_ident_doubles_quotes():
    assert quote_ident('a"b') == '"a""b"'


def test_normalize_blank_headers():
    cols, _ = normalize_columns(["March", "", "dup", "dup"])
    assert cols[1] == "col_2"
    assert len(set(cols)) == len(cols)


def test_hostile_header_sql_safe():
    cols, _ = normalize_columns(['a" VARCHAR); COPY t TO \'/tmp/pwn\' --', "val"])
    tables = {"t": (cols, [["1"]])}
    out_cols, rows = run_sql(tables, "SELECT * FROM t")
    assert out_cols
    assert rows


def test_validate_sql_rejects_copy():
    with pytest.raises(SqlValidationError):
        validate_sql("COPY t TO '/tmp/x'")


def test_clean_xlsx_preflight():
    preflight_zip(clean_workbook_bytes())


def test_loader_hostile_header():
    from services.datalab.loader import load_workbook
    raw = hostile_header_workbook_bytes()
    wb = load_workbook(raw, "hostile.xlsx")
    assert wb.sheets[0].rows