"""In-place openpyxl edit operations preserving what openpyxl can."""
from __future__ import annotations

import io
import warnings
from typing import Any, Dict, List, Optional

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string

from .cell_values import apply_to_cell
from .fidelity import fidelity_preflight


class EditError(ValueError):
    pass


_CELLS_HELP = 'e.g. "cells":[{"cell":"A1","value":"January"}] or "cells":{"A1":"January"}'


def _unwrap_value(v: Any) -> Any:
    if isinstance(v, dict) and set(v.keys()) == {"value"}:
        return v["value"]
    return v


def normalize_cells(cells) -> list:
    out: List[dict] = []
    if isinstance(cells, dict):
        for ref, val in cells.items():
            out.append({"cell": str(ref), "value": _unwrap_value(val)})
        return out
    if isinstance(cells, list):
        for i, item in enumerate(cells):
            if isinstance(item, dict):
                ref = item.get("cell") or item.get("ref") or item.get("address")
                if not ref:
                    raise EditError(f"cells[{i}] needs a cell address: {_CELLS_HELP}")
                out.append({"cell": str(ref), "value": _unwrap_value(item.get("value"))})
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                out.append({"cell": str(item[0]), "value": _unwrap_value(item[1])})
            else:
                raise EditError(f"cells[{i}] must be an object or [address, value]: {_CELLS_HELP}")
        return out
    if cells is None:
        return []
    raise EditError(f"cells must be a list or an object: {_CELLS_HELP}")


def _parse_a1(ref: str) -> tuple:
    ref = (ref or "").strip().upper()
    col, row = coordinate_from_string(ref)
    return column_index_from_string(col), int(row)


def apply_edit_ops(
    raw: bytes,
    ops: List[dict],
    *,
    allow_lossy: bool = False,
    default_sheet: Optional[str] = None,
) -> tuple:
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
        for i, op in enumerate(ops):
            if not isinstance(op, dict):
                raise EditError(f'ops[{i}] must be an object like {{"op":"set_cells",...}}')
            kind = (op.get("op") or op.get("type") or "").strip().lower()
            sheet_default = op.get("sheet") or default_sheet or wb.active.title
            if kind == "set_cells":
                sheet_name = sheet_default
                if sheet_name not in wb.sheetnames:
                    raise EditError(f"unknown sheet {sheet_name!r}")
                ws = wb[sheet_name]
                for cell_spec in normalize_cells(op.get("cells")):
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
                sheet_name = sheet_default
                if sheet_name not in wb.sheetnames:
                    raise EditError(f"unknown sheet {sheet_name!r}")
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