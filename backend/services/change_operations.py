"""One place that builds the operation list of a change.

A change is the original symbol replacement (the "sentinel" operation) plus any
companion operations a correction attached (for example a file-level import
fix). Four places used to build this list inline with ``[sentinel] + extras``,
which kept both operations even when a companion rewrote the same text, and the
pair then failed to apply ("Operation 2: expected one anchor, found 0").
``merge_companion_ops`` keeps the larger operation when it already contains what
the smaller one writes.
"""
from __future__ import annotations

from typing import Iterable, Optional

from services.edit_composition import merge_companion_ops


def build_operations(symbol_code: str, new_code: str, extra_ops: Optional[Iterable[dict]]) -> tuple[list, list]:
    """Return ``(operations, dropped)``.

    ``dropped`` lists operations that were redundant. When the sentinel itself
    is in it, a companion replaced the original edit and the change's displayed
    ``diff`` no longer describes what applies.
    """
    sentinel = {"find": symbol_code, "replace": new_code}
    extras = [dict(op) for op in (extra_ops or []) if isinstance(op, dict)]
    if not extras:
        return [sentinel], []
    return merge_companion_ops([sentinel], extras)


def sentinel_dropped(dropped: Iterable[dict], symbol_code: str, new_code: str) -> bool:
    return any(op.get("find") == symbol_code and op.get("replace") == new_code for op in dropped or [])
