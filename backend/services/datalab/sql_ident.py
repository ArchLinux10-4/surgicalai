"""Safe SQL identifiers for DuckDB table/column names from untrusted headers."""
from __future__ import annotations

import re
from typing import Dict, List, Tuple


def quote_ident(name: str) -> str:
    """Double-quote an identifier; reject NUL."""
    s = "" if name is None else str(name)
    if "\x00" in s:
        raise ValueError("identifier contains NUL")
    return '"' + s.replace('"', '""') + '"'


def _safe_base(name: str, fallback: str) -> str:
    ident = re.sub(r"[^0-9a-zA-Z_]", "_", (name or "").strip())
    if not ident or not re.match(r"^[a-zA-Z_]", ident):
        ident = fallback
    return ident.lower()


def normalize_columns(columns: List[str]) -> Tuple[List[str], Dict[str, str]]:
    """Stable SQL-safe column names; map sql_name -> original header."""
    out: List[str] = []
    mapping: Dict[str, str] = {}
    used: Dict[str, int] = {}
    for i, raw in enumerate(columns):
        original = "" if raw is None else str(raw).strip()
        if not original:
            base = f"col_{i + 1}"
        else:
            base = _safe_base(original, f"col_{i + 1}")
        ident = base
        k = 2
        while ident in used:
            ident = f"{base}_{k}"
            k += 1
        used[ident] = 1
        out.append(ident)
        mapping[ident] = original if original else f"(blank column {i + 1})"
    return out, mapping


def table_names_for(sheet_names: List[str]) -> Dict[str, str]:
    """Map sheet display names → safe SQL identifiers (dedup-safe)."""
    out: Dict[str, str] = {}
    used = set()
    for i, sn in enumerate(sheet_names):
        ident = _safe_base(str(sn or ""), f"sheet{i + 1}")
        base = ident
        k = 2
        while ident in used:
            ident = f"{base}_{k}"
            k += 1
        used.add(ident)
        out[str(sn)] = ident
    return out