"""Deterministic syntax check after a build segment applies.

Python (ast.parse), JSON (json.loads), and JS/TS/JSX/TSX (tree-sitter via
validate_syntax). JS findings are advisory through ``syntax_notes``; the write
gate decides whether to hold (``write_gate_js=enforce``).
"""
from __future__ import annotations

import ast
import json
import os

_JS_EXT = (".ts", ".tsx", ".js", ".jsx")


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
    if ext in _JS_EXT:
        try:
            from services.write_gate import _js_mode
            if _js_mode() == "off":
                return None
        except Exception:
            pass
        try:
            from services.syntax_validator import validate_syntax
            errs = validate_syntax(content or "", filename) or []
        except Exception:
            return None
        if not errs:
            return None
        top = errs[0]
        line = top.get("line") or "?"
        msg = (top.get("message") or "syntax error").strip()
        return f"line {line}: {msg}"
    return None


def syntax_notes(
    session_id: str,
    parsed: dict,
    before_files: list[dict],
    *,
    include_clean: bool = False,
) -> str:
    """One line per file that parsed before this segment and does not now.

    When ``include_clean`` is True and at least one supported file was checked
    with no new errors, returns a short 'none found' line so the build message
    still proves the gate ran.
    """
    if not isinstance(parsed, dict):
        return ""
    from services.build_apply import _find_file_row

    lines: list[str] = []
    checked = 0
    try:
        from services.write_gate import _js_mode
        _js_on = _js_mode() != "off"
    except Exception:
        _js_on = True
    for name in _filenames_from_parsed(parsed):
        ext = os.path.splitext(name)[1].lower()
        if ext not in (".py", ".json") + _JS_EXT:
            continue
        if ext in _JS_EXT and not _js_on:
            continue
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
        checked += 1
        after_err = _parse_error(name, after if isinstance(after, str) else "")
        if after_err:
            lines.append(f"- {name}: {after_err}")
    if lines:
        return "\n".join(lines)
    if include_clean and checked:
        noun = "file" if checked == 1 else "files"
        return f"Checked {checked} {noun} for errors: none found."
    return ""
