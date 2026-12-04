"""Additive build-run SSE payloads.

Pure helpers. Callers wrap every use in try/except so a preview can never
break a build. `build_edit_event` returns None when the edit cannot be diffed.
"""
from __future__ import annotations

import difflib
import json
from typing import Any, Callable

MAX_ROWS = 400
MAX_LINE = 400
NEW_FILE_ROWS = 120
CONTEXT = 3


def build_steps_event(steps: list[dict]) -> dict:
    return {"type": "build_steps", "steps": list(steps)}


def execution_steps(items: list, grouped: dict | None = None) -> list[dict]:
    """Steps the plan loop will actually run.

    `id` is the index in the effective plan (the same `plan_idx` the loop
    uses). Items with no filename or symbol are omitted, so ids can have gaps.
    `merged` is how many original plan items were folded into this step.
    """
    steps: list[dict] = []
    groups = grouped if isinstance(grouped, dict) else {}
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        raw_fn = item.get("filename") or ""
        raw_sym = item.get("symbol") or ""
        filename = raw_fn.strip()
        symbol = raw_sym.strip()
        if not filename or not symbol:
            continue
        group = groups.get((raw_fn, raw_sym)) or []
        steps.append({
            "id": index,
            "filename": filename,
            "symbol": symbol,
            "merged": len(group) if group else 1,
        })
    return steps


def build_step_event(step_id: int, status: str, kind: str, reason: str = "") -> dict:
    event: dict[str, Any] = {
        "type": "build_step",
        "id": int(step_id),
        "status": status,
        "kind": kind,
    }
    if reason:
        event["reason"] = reason
    return event


def build_edit_event(
    *,
    step: int,
    filename: str,
    symbol: str,
    raw_edit: Any,
    file_before: str = "",
    repair: Callable[[str], str] | None = None,
    kind: str = "edit",
) -> dict | None:
    data = _parse_edit(raw_edit, repair)
    if not isinstance(data, dict):
        return None
    if kind == "new_file":
        content = data.get("content")
        if not isinstance(content, str):
            return None
        return _new_file_event(step, filename, symbol, content)
    resolved = _resolve_span(data, file_before or "")
    if resolved is None:
        return None
    old_lines, new_lines, start_line = resolved
    hunks, added, removed = _diff_hunks(old_lines, new_lines, start_line)
    hunks, truncated = _clip_hunks(hunks, MAX_ROWS)
    return {
        "type": "build_edit",
        "id": f"b{int(step)}",
        "step": int(step),
        "filename": filename,
        "symbol": symbol,
        "kind": "edit",
        "hunks": hunks,
        "added": added,
        "removed": removed,
        "truncated": truncated,
    }


def _parse_edit(raw_edit: Any, repair: Callable[[str], str] | None) -> dict | None:
    if isinstance(raw_edit, dict):
        return raw_edit
    if not isinstance(raw_edit, str) or not raw_edit.strip():
        return None
    try:
        data = json.loads(raw_edit)
    except Exception:
        data = None
    if isinstance(data, dict):
        return data
    if repair is None:
        return None
    try:
        fixed = repair(raw_edit)
    except Exception:
        return None
    if isinstance(fixed, dict):
        return fixed
    if not isinstance(fixed, str) or not fixed.strip():
        return None
    try:
        again = json.loads(fixed)
    except Exception:
        return None
    return again if isinstance(again, dict) else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value.strip())
        except Exception:
            return None
    return None


def _resolve_span(data: dict, file_before: str) -> tuple[list[str], list[str], int] | None:
    new_code = data.get("new_code")
    if new_code is None:
        return None
    if not isinstance(new_code, str):
        return None
    new_lines = new_code.splitlines()
    lines = file_before.splitlines()
    start = _as_int(data.get("edit_start_line"))
    end = _as_int(data.get("edit_end_line"))
    if start is not None and end is not None:
        si = start - 1
        ei = end
        if 0 <= si < len(lines) and si < ei <= len(lines):
            return lines[si:ei], new_lines, start
    old_code = data.get("old_code")
    if isinstance(old_code, str) and old_code and old_code in file_before:
        idx = file_before.find(old_code)
        start_line = file_before[:idx].count("\n") + 1
        return old_code.splitlines(), new_lines, start_line
    return None


def _diff_hunks(old_lines: list[str], new_lines: list[str], start_line: int):
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    hunks: list[dict] = []
    added = 0
    removed = 0
    for group in matcher.get_grouped_opcodes(CONTEXT):
        rows: list[dict] = []
        old_start = start_line + group[0][1]
        new_start = start_line + group[0][3]
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for k, line in enumerate(old_lines[i1:i2]):
                    rows.append({
                        "t": "ctx",
                        "o": start_line + i1 + k,
                        "n": start_line + j1 + k,
                        "x": line,
                    })
            elif tag == "delete":
                removed += i2 - i1
                for k, line in enumerate(old_lines[i1:i2]):
                    rows.append({
                        "t": "del",
                        "o": start_line + i1 + k,
                        "n": None,
                        "x": line,
                    })
            elif tag == "insert":
                added += j2 - j1
                for k, line in enumerate(new_lines[j1:j2]):
                    rows.append({
                        "t": "add",
                        "o": None,
                        "n": start_line + j1 + k,
                        "x": line,
                    })
            elif tag == "replace":
                removed += i2 - i1
                added += j2 - j1
                for k, line in enumerate(old_lines[i1:i2]):
                    rows.append({
                        "t": "del",
                        "o": start_line + i1 + k,
                        "n": None,
                        "x": line,
                    })
                for k, line in enumerate(new_lines[j1:j2]):
                    rows.append({
                        "t": "add",
                        "o": None,
                        "n": start_line + j1 + k,
                        "x": line,
                    })
        if any(row["t"] != "ctx" for row in rows):
            hunks.append({"old_start": old_start, "new_start": new_start, "rows": rows})
    return hunks, added, removed


def _clip_hunks(hunks: list[dict], limit: int) -> tuple[list[dict], bool]:
    truncated = False
    kept: list[dict] = []
    remaining = limit
    for hunk in hunks:
        rows = []
        for row in hunk["rows"]:
            if remaining <= 0:
                truncated = True
                break
            text = row["x"] if isinstance(row["x"], str) else str(row["x"])
            if len(text) > MAX_LINE:
                text = text[:MAX_LINE]
                truncated = True
            rows.append({**row, "x": text})
            remaining -= 1
        if rows:
            kept.append({**hunk, "rows": rows})
        if remaining <= 0:
            break
    return kept, truncated


def _new_file_event(step: int, filename: str, symbol: str, content: str) -> dict:
    lines = content.splitlines()
    truncated = len(lines) > NEW_FILE_ROWS
    shown = lines[:NEW_FILE_ROWS]
    rows = []
    for i, line in enumerate(shown):
        text = line
        if len(text) > MAX_LINE:
            text = text[:MAX_LINE]
            truncated = True
        rows.append({"t": "add", "o": None, "n": i + 1, "x": text})
    return {
        "type": "build_edit",
        "id": f"b{int(step)}",
        "step": int(step),
        "filename": filename,
        "symbol": symbol,
        "kind": "new_file",
        "hunks": [{"old_start": 0, "new_start": 1, "rows": rows}],
        "added": len(lines),
        "removed": 0,
        "truncated": truncated,
    }
