"""Typed cell values for xlsx writer (JSON → openpyxl)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Tuple

from .formula_policy import FormulaRejected, validate_formula

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def parse_cell_value(raw: Any, cell_ref: str = "") -> Tuple[Any, str, list]:
    """
    Returns (openpyxl_value, kind, warnings).
    kind: text | number | bool | date | formula
    """
    warnings: list = []
    if isinstance(raw, dict):
        if "f" in raw:
            f = validate_formula(str(raw["f"]), cell_ref)
            return f, "formula", warnings
        if "date" in raw:
            ds = str(raw["date"])
            if _ISO_DATE.match(ds):
                y, m, d = (int(x) for x in ds.split("-"))
                return date(y, m, d), "date", warnings
            if _ISO_DT.match(ds):
                return datetime.fromisoformat(ds.replace("Z", "+00:00")), "date", warnings
            warnings.append(f"{cell_ref}: date {ds!r} kept as text (use YYYY-MM-DD)")
            return ds, "text", warnings
    if isinstance(raw, bool):
        return raw, "bool", warnings
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return raw, "number", warnings
    if raw is None:
        return "", "text", warnings
    s = str(raw)
    return s, "text", warnings


def apply_to_cell(cell, raw: Any, cell_ref: str = "") -> list:
    """Write typed value to an openpyxl cell; return warnings."""
    value, kind, warnings = parse_cell_value(raw, cell_ref)
    if kind == "formula":
        cell.value = value
        return warnings
    if kind == "number":
        cell.value = value
        return warnings
    if kind == "bool":
        cell.value = value
        return warnings
    if kind == "date":
        cell.value = value
        cell.number_format = "yyyy-mm-dd"
        return warnings
    cell.value = value
    cell.data_type = "s"
    return warnings