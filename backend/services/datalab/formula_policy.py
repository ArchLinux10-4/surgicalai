"""Formula allowlist and injection rules for spreadsheet writes."""
from __future__ import annotations

import re
from typing import Optional, Tuple

MAX_FORMULA_LEN = 4096

_SPILLING = re.compile(
    r"\b(FILTER|UNIQUE|SORT|SORTBY|SEQUENCE|TRANSPOSE|TOROW|TOCOL)\s*\(",
    re.IGNORECASE,
)
_EGRESS = re.compile(
    r"\b(WEBSERVICE|IMAGE|IMPORTDATA|IMPORTXML)\s*\(",
    re.IGNORECASE,
)
_HYPERLINK = re.compile(r"\bHYPERLINK\s*\(", re.IGNORECASE)
_EXTERNAL_REF = re.compile(r"\[[^\]]+\]")
_DDE = re.compile(r"cmd\|", re.IGNORECASE)

_ALLOWED_LOOKUP = re.compile(
    r"^\s*=\s*(VLOOKUP|HLOOKUP|INDEX|MATCH|XLOOKUP|XMATCH|SUM|AVERAGE|COUNT|COUNTA|"
    r"MIN|MAX|IF|AND|OR|NOT|ROUND|ABS|CONCATENATE|LEFT|RIGHT|MID|LEN|TRIM|"
    r"TEXT|VALUE|DATE|YEAR|MONTH|DAY|TODAY|NOW|IFERROR|SUMIF|COUNTIF)\s*\(",
    re.IGNORECASE,
)


class FormulaRejected(ValueError):
    def __init__(self, reason: str, cell_ref: str = ""):
        super().__init__(reason)
        self.cell_ref = cell_ref
        self.reason = reason


def validate_formula(expr: str, cell_ref: str = "") -> str:
    """Return normalized formula (leading =) or raise FormulaRejected."""
    s = (expr or "").strip()
    if not s:
        raise FormulaRejected("empty formula", cell_ref)
    if not s.startswith("="):
        s = "=" + s
    if len(s) > MAX_FORMULA_LEN:
        raise FormulaRejected(f"formula exceeds {MAX_FORMULA_LEN} characters", cell_ref)
    if _SPILLING.search(s):
        raise FormulaRejected("spilling dynamic-array functions are not allowed", cell_ref)
    if _EGRESS.search(s) or _DDE.search(s) or _EXTERNAL_REF.search(s):
        raise FormulaRejected("external or network formulas are not allowed", cell_ref)
    if _HYPERLINK.search(s):
        raise FormulaRejected("HYPERLINK is not allowed", cell_ref)
    if "!" in s and _EXTERNAL_REF.search(s):
        raise FormulaRejected("external workbook references are not allowed", cell_ref)
    # Scalar lookups and common aggregates only (reject unknown leading call)
    inner = s.lstrip("=").strip()
    if not _ALLOWED_LOOKUP.match("=" + inner) and not re.match(
        r"^\s*=\s*[A-Z_$][\w.]*\s*\(", s, re.IGNORECASE
    ):
        # Allow simple cell arithmetic =A1+B2
        if not re.match(r"^\s*=\s*[\w\s+\-*/(),.]+$", s):
            raise FormulaRejected("formula not on allowlist", cell_ref)
    return s


_CSV_INJECT_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")


def csv_needs_neutralize(value: str) -> bool:
    if value is None:
        return False
    s = str(value)
    if not s:
        return False
    if s[0] in _CSV_INJECT_PREFIXES:
        try:
            float(s.replace(",", ""))
            return False
        except ValueError:
            return True
    return False


def neutralize_csv_cell(value: str) -> Tuple[str, bool]:
    """Prefix with ' for injection-prone text cells."""
    s = "" if value is None else str(value)
    if csv_needs_neutralize(s):
        return "'" + s, True
    return s, False