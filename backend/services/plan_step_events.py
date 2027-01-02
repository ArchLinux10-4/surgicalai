"""``plan_step_result`` events: what one Build changed, for the plan panel."""
from __future__ import annotations


def _diff_line_counts(diff: str) -> tuple[int, int]:
    added = removed = 0
    for line in (diff or "").splitlines():
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def plan_step_result_events(parsed: dict, run_id: str) -> list[dict]:
    events = []
    changes_by_file = parsed.get("changes_by_file") if isinstance(parsed, dict) else None
    if isinstance(changes_by_file, dict):
        for filename, fd in changes_by_file.items():
            changes = []
            name = filename
            if isinstance(fd, dict):
                name = fd.get("filename") or filename
                changes = fd.get("changes") or []
            elif isinstance(fd, list):
                changes = fd
            for change in changes:
                if not isinstance(change, dict):
                    continue
                symbol = change.get("symbol")
                if isinstance(symbol, dict):
                    symbol = symbol.get("name") or symbol.get("full_path") or ""
                diff = str(change.get("diff") or "")
                added, removed = _diff_line_counts(diff)
                if not diff:
                    added = len(str(change.get("new_code") or "").splitlines())
                    removed = len(str(change.get("original_code") or "").splitlines())
                events.append({
                    "type": "plan_step_result",
                    "run_id": run_id,
                    "filename": name,
                    "symbol": str(symbol or ""),
                    "added": added,
                    "removed": removed,
                    "diff": diff[:8000],
                })
    for created in (parsed.get("new_files") or []) if isinstance(parsed, dict) else []:
        if not isinstance(created, dict):
            continue
        filename = str(created.get("filename") or "")
        events.append({
            "type": "plan_step_result",
            "run_id": run_id,
            "filename": filename,
            "symbol": filename,
            "added": len(str(created.get("content") or "").splitlines()),
            "removed": 0,
            "diff": "",
        })
    return events
