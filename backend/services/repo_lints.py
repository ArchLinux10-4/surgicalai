"""Check open-folder files for real errors the agent can fix mid-loop.

Called as the request_repo sub-tool ``read_lints``. Read-only: never stages
into the chat, never writes disk. Python uses pyflakes filtered to the same
high-signal set as the preflight gate; JS/TS/JSX use tree-sitter syntax.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from database import _dlog
from services.pipeline.qa import diff_introduced_errors
from services.limits import LINT_SCAN_LIMIT
from services.preflight import _PYFLAKES_KEEP
from services.repositories import resolve_inside
from services.repo_tools import _unreadable_reason

_MAX_PATHS = 10
_MAX_FINDINGS = 8
_MAX_NOTE_CHARS = 4000
_PATH_CLIP = 400
_BUDGET_S = 6.0
_CACHE_MAX = 512
_PY_EXT = {".py"}
_JS_EXT = {".js", ".jsx", ".ts", ".tsx"}

_EMPTY_PATHS = "read_lints needs paths (up to 10 files)."
_FOOTER = (
    "Checked {n} file(s). Not checked: types, imports across the project, "
    "other languages, edits not yet applied."
)
_FIX_HINT = (
    "Fix the ones your edit introduced. Leave older ones unless they block the task."
)
_REPEAT_PREFIX = "No change since your last check of this file."

# Keys are hashes only (no source or findings text is kept in memory).
_seen: "OrderedDict[tuple, bool]" = OrderedDict()
_seen_lock = threading.Lock()


def _hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()


def _cache_get(key: tuple) -> bool:
    with _seen_lock:
        if key not in _seen:
            return False
        _seen.move_to_end(key)
        return True


def _cache_put(key: tuple) -> None:
    with _seen_lock:
        _seen[key] = True
        _seen.move_to_end(key)
        while len(_seen) > _CACHE_MAX:
            _seen.popitem(last=False)


def clear_lint_cache() -> None:
    """Test helper: drop the repeat cache."""
    with _seen_lock:
        _seen.clear()


def _keep_pyflakes(errors: List[Dict]) -> List[Dict]:
    kept = []
    for err in errors or []:
        message = err.get("message") or ""
        if any(token in message.lower() for token in _PYFLAKES_KEEP):
            kept.append(err)
    return kept


def _lint_text(code: str, filename: str) -> List[Dict]:
    ext = Path(filename).suffix.lower()
    if ext in _PY_EXT:
        from services.linter_validator import validate_linters
        return _keep_pyflakes(validate_linters(code or "", filename, limit=LINT_SCAN_LIMIT))
    if ext in _JS_EXT:
        from services.syntax_validator import validate_syntax
        return list(validate_syntax(code or "", filename, max_errors=LINT_SCAN_LIMIT) or [])
    return []


def _fmt_message(err: Dict) -> str:
    msg = (err.get("message") or "").strip()
    if msg.startswith(":"):
        msg = msg[1:].strip()
    return msg or "error"


def _fmt_findings(rel: str, errors: List[Dict]) -> List[str]:
    if not errors:
        return [f"{rel}: no errors found"]
    shown = errors[:_MAX_FINDINGS]
    lines = []
    for err in shown:
        line = err.get("line") or 0
        lines.append(f"{rel}:{line}: {_fmt_message(err)}")
    if len(errors) > _MAX_FINDINGS:
        lines.append(f"{rel}: (showing first {_MAX_FINDINGS} of {len(errors)})")
    return lines


def _read_disk(target: Path) -> str:
    return target.read_text(encoding="utf-8", errors="replace")


def _lookup_chat(content_lookup: Optional[dict], rel: str) -> Optional[str]:
    if not isinstance(content_lookup, dict):
        return None
    # Exact repo-relative path only. A basename match could be a different file
    # (two index.js in different folders) and would lint the wrong content.
    value = content_lookup.get(rel)
    return value if isinstance(value, str) else None


def _normalize_paths(paths: Any) -> tuple[List[str], bool]:
    """Return (paths_upto_10, truncated). Accepts a list or a single string."""
    raw: List[str] = []
    if isinstance(paths, str):
        raw = [paths]
    elif isinstance(paths, list):
        raw = [p for p in paths if isinstance(p, str)]
    cleaned: List[str] = []
    seen = set()
    for item in raw:
        rel = item.strip()[:_PATH_CLIP]
        if not rel or rel in seen:
            continue
        seen.add(rel)
        cleaned.append(rel)
    truncated = len(cleaned) > _MAX_PATHS
    return cleaned[:_MAX_PATHS], truncated


def _check_one(
    repo: dict,
    rel: str,
    content_lookup: Optional[dict],
    session_id: str = "",
) -> tuple[str, int]:
    """Return (note_block, finding_count). finding_count is 0 for skips/clean."""
    root = repo["root_path"]
    try:
        target = resolve_inside(root, rel)
    except HTTPException:
        return f"{rel}: that path is outside the open folder", 0
    if not target.is_file():
        return f"{rel}: no such file", 0
    why = _unreadable_reason(target)
    if why == "too_large":
        return f"{rel}: too large to check (over 1 MB)", 0
    if why == "binary":
        return f"{rel}: looks binary, not checked", 0
    if why == "unreadable":
        return f"{rel}: could not be read", 0

    ext = target.suffix.lower()
    if ext not in _PY_EXT and ext not in _JS_EXT:
        return f"{rel}: not checked (type not supported)", 0

    try:
        disk = _read_disk(target)
    except OSError:
        return f"{rel}: could not be read", 0

    chat = _lookup_chat(content_lookup, rel)
    checked = disk if chat is None else chat
    findings = _lint_text(checked, rel)

    if chat is not None and chat != disk:
        baseline = _lint_text(disk, rel)
        # Align shapes for the multiset diff (syntax_validator has no "code").
        for err in findings:
            err.setdefault("code", "")
        for err in baseline:
            err.setdefault("code", "")
        findings = diff_introduced_errors(baseline, findings)

    body = "\n".join(_fmt_findings(rel, findings))
    # Scoped to this chat: another chat on the same folder never checked this file,
    # so it must not be told "no change since your last check".
    key = (
        str(session_id or ""),
        str(repo.get("id") or ""),
        rel,
        _hash(checked),
        _hash(disk if chat is not None and chat != disk else ""),
    )
    if _cache_get(key):
        return f"{_REPEAT_PREFIX}\n{body}", len(findings)
    _cache_put(key)
    return body, len(findings)


def lint_paths(
    repo: dict,
    paths: Any,
    content_lookup: Optional[dict] = None,
    *,
    session_id: str = "",
    budget_s: float = _BUDGET_S,
    clock=time.monotonic,
) -> str:
    """Lint up to 10 paths. Always returns text. Never raises. Never mutates."""
    try:
        cleaned, truncated = _normalize_paths(paths)
        if not cleaned:
            return _EMPTY_PATHS

        lines: List[str] = []
        if truncated:
            lines.append(f"Only the first {_MAX_PATHS} paths were checked.")

        started = clock()
        checked = 0
        findings_total = 0
        remaining: List[str] = []
        for i, rel in enumerate(cleaned):
            if i > 0 and (clock() - started) >= budget_s:
                remaining = cleaned[i:]
                break
            block, n = _check_one(repo, rel, content_lookup, session_id)
            lines.append(block)
            findings_total += n
            checked += 1

        if remaining:
            listed = ", ".join(remaining[:5])
            more = "" if len(remaining) <= 5 else f" (+{len(remaining) - 5} more)"
            lines.append(f"Not checked, time limit: {listed}{more}")

        note = "\n".join(lines)
        note = note + "\n" + _FOOTER.format(n=checked)
        if findings_total:
            note = note + "\n" + _FIX_HINT
        if len(note) > _MAX_NOTE_CHARS:
            note = note[: _MAX_NOTE_CHARS - 20].rstrip() + "\n… (truncated)"

        _dlog(
            "repo_tool_read_lints",
            session_id=session_id or "",
            files=checked,
            findings=findings_total,
            truncated=bool(truncated or remaining),
        )
        return note
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        return f"read_lints failed: {detail}"
