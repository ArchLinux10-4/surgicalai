"""Generated spreadsheet fixtures for DataLab / sheet tool tests."""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill


def clean_workbook_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["region", "amount", "sku"])
    for i in range(1, 21):
        ws.append(["East", str(100 * i), f"SKU{i:04d}"])
    ws2 = wb.create_sheet("Rates")
    ws2["A1"] = "Tax rate"
    ws2["B1"] = 0.08
    ws3 = wb.create_sheet("Formulas")
    ws3.append(["a", "b", "sum"])
    ws3.append([1, 2, "=SUM(A2:B2)"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def hostile_header_workbook_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(['a" VARCHAR); COPY t TO \'/tmp/pwn\' --', "val"])
    ws.append(["x", "1"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()