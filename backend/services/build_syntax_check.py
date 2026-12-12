"""Deterministic syntax check after a build segment applies.

Only Python (ast.parse) and JSON (json.loads). Other languages are skipped —
tree-sitter / ASTParser false-flag valid TS and silently swallow SyntaxError.
"""
from __future__ import annotations

import ast
import json
import os


def _filenames_from_parsed(parsed: dict) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    by_file = parsed.get("changes_by_file") or {}
    if isinstance(by_file, dict):
        for fd in by_file.values():
            if not isinstance(fd, dict):
                continue
            name = (fd.get("filename") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    for nf in parsed.get("new_files") or []:
        if not isinstance(nf, dict):
            continue
        name = (nf.get("filename") or "").strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _before_content(before_files: list[dict], filename: str) -> str | None:
    base = os.path.basename(filename)
    for f in before_files or []:
        if not isinstance(f, dict):
            continue
        fn = f.get("filename") or ""
        if fn == filename or os.path.basename(fn) == base:
            return f.get("content")
    return None


def _parse_error(filename: str, content: str) -> str | None:
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".py":
        try:
            ast.parse(content or "")
            return None
        except SyntaxError as e:
            line = e.lineno or "?"
            msg = (e.msg or str(e)).strip()
            return f"line {line}: {msg}"
    if ext == ".json":
        try:
            json.loads(content or "")
            return None
        except json.JSONDecodeError as e:
            return f"line {e.lineno}: {e.msg}"
    return None


def syntax_notes(session_id: str, parsed: dict, before_files: list[dict]) -> str:
    """One line per file that parsed before this segment and does not now. '' if none."""
    if not isinstance(parsed, dict):
        return ""
    from services.build_apply import _find_file_row

    lines: list[str] = []
    for name in _filenames_from_parsed(parsed):
        before = _before_content(before_files, name)
        is_new = before is None
        if not is_new:
            before_err = _parse_error(name, before if isinstance(before, str) else "")
            if before_err:
                continue  # pre-existing breakage — do not blame this segment
        after_row = _find_file_row(session_id, name)
        after = (after_row or {}).get("content") if after_row else None
        if after is None:
            continue
        after_err = _parse_error(name, after if isinstance(after, str) else "")
        if after_err:
            lines.append(f"- {name}: {after_err}")
    return "\n".join(lines)
