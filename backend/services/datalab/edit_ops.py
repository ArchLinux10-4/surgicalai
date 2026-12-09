"""In-place openpyxl edit operations preserving what openpyxl can."""
from __future__ import annotations

import io
import warnings
from typing import Any, Dict, List

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string

from .cell_values import apply_to_cell
from .fidelity import fidelity_preflight


class EditError(ValueError):
    pass


def _parse_a1(ref: str) -> tuple:
    ref = (ref or "").strip().upper()
    col, row = coordinate_from_string(ref)
    return column_index_from_string(col), int(row)


def apply_edit_ops(raw: bytes, ops: List[dict], *, allow_lossy: bool = False) -> tuple:
    """
    Apply batch of ops. Returns (new_bytes, diff_summary, warnings_list).
    """
    report = fidelity_preflight(raw)
    if report.lossy and not allow_lossy:
        raise EditError(
            "edit would drop workbook features: "
            + ", ".join(report.would_lose())
            + ". Set allow_lossy:true only after telling the user what is lost."
        )
    all_warnings: List[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = load_workbook(io.BytesIO(raw))
        touched: List[str] = []
        for op in ops:
            kind = (op.get("op") or op.get("type") or "").strip().lower()
            if kind == "set_cells":
                sheet_name = op.get("sheet") or wb.active.title
                if sheet_name not in wb.sheetnames:
                    raise EditError(f"unknown sheet {sheet_name!r}")
                ws = wb[sheet_name]
                for cell_spec in op.get("cells") or []:
                    ref = cell_spec.get("cell") or cell_spec.get("ref")
                    if not ref:
                        continue
                    col, row = _parse_a1(ref)
                    cell = ws.cell(row, col)
                    before = cell.value
                    w = apply_to_cell(cell, cell_spec.get("value"), ref)
                    all_warnings.extend(w)
                    touched.append(f"{sheet_name}!{ref}: {before!r} -> {cell.value!r}")
            elif kind == "append_rows":
                sheet_name = op.get("sheet") or wb.active.title
                ws = wb[sheet_name]
                for row_vals in op.get("rows") or []:
                    ws.append(row_vals if isinstance(row_vals, list) else [row_vals])
                    touched.append(f"{sheet_name}: appended row")
            elif kind == "add_sheet":
                name = (op.get("name") or "Sheet").strip()[:31]
                wb.create_sheet(name)
                touched.append(f"added sheet {name}")
            elif kind == "rename_sheet":
                old = op.get("from") or op.get("sheet")
                new = (op.get("to") or op.get("name") or "").strip()[:31]
                if old not in wb.sheetnames:
                    raise EditError(f"unknown sheet {old!r}")
                wb[old].title = new
                touched.append(f"renamed {old} -> {new}")
            else:
                raise EditError(f"unsupported op {kind!r}")
        wb.calculation.fullCalcOnLoad = True
        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        for w in caught:
            all_warnings.append(str(w.message))
    diff = "\n".join(touched[:40])
    if len(touched) > 40:
        diff += f"\n... and {len(touched) - 40} more changes"
    return data, diff, all_warnings