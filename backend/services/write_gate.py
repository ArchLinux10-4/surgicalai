"""Reject an edit that leaves a file with a syntax error it did not have before."""
from __future__ import annotations

import os
from typing import Optional

_SYNTAX_WORDS = ("syntaxerror", "indentation", "unexpected indent", "unindent")


def _syntax_issues(code: str, filename: str) -> list:
    from services.preflight import collect_issues
    return [
        i for i in collect_issues(code, filename)
        if i.get("check") == "pyflakes"
        and any(w in (i.get("message") or "").lower() for w in _SYNTAX_WORDS)
    ]


def check_write(filename: str, before: Optional[str], after: str) -> Optional[str]:
    """One-line reason when `after` must not be written, else None. Never raises."""
    try:
        ext = os.path.splitext(filename or "")[1].lower()
        if ext == ".json":
            from services.build_syntax_check import _parse_error
            if before is not None and _parse_error(filename, before):
                return None
            err = _parse_error(filename, after)
            return f"{filename}: {err}" if err else None
        if ext != ".py":
            return None
        after_issues = _syntax_issues(after or "", filename)
        if not after_issues:
            return None
        if before is not None and _syntax_issues(before, filename):
            return None
        from services.preflight import collect_issues, _only_new
        before_issues = [] if before is None else collect_issues(before, filename)
        fresh = _only_new(before_issues, after_issues)
        if not fresh:
            return None
        top = fresh[0]
        line = f" line {top['line']}" if top.get("line") else ""
        return f"{filename}:{line} {top['message'].strip(': ')}"
    except Exception:
        return None
