"""Pre-write verification of a Plan Build segment against its local project."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from models.schemas import SurgicalChange
from services.build_apply import _find_file_row, _sym_name
from services.plan_artifact import COMPILER_DIAGNOSTICS_PREFIX as COMPILER
from services.surgical_editor import apply_changes_to_file

TS_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts")


@dataclass
class Verification:
    candidates: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    unavailable: str = ""
    session_only: bool = False

    def rejected_lines(self, filename: str) -> str:
        """Show what failed, not just the old, still-clean line at that offset."""
        if filename not in self.candidates:
            return ""
        lines = self.candidates[filename].splitlines()
        positions = set()
        for message in self.errors:
            match = re.match(re.escape(filename) + r":(\d+):\d+ ", message)
            if match and 1 <= int(match[1]) <= len(lines):
                positions.add(int(match[1]))
        if not positions:
            return ""
        return "\nRejected lines (not current anchors):\n" + "\n".join(
            f"{n}: {lines[n - 1][:240]}" for n in sorted(positions)[:12]
        )


def _files(parsed):
    for key, fd in (parsed.get("changes_by_file") or {}).items():
        if fd.get("changes"):
            yield fd.get("filename") or key, fd, False
    for item in parsed.get("new_files") or []:
        yield item["filename"], item, True


def verify_segment(session_id: str, parsed: dict) -> Verification:
    """Use the same surgical editor as apply, with file_content (no disk writes)."""
    from services.repositories import repository_for_session

    result = Verification()
    files = list(_files(parsed))
    if not any(fn.lower().endswith(TS_EXTENSIONS) for fn, _, _ in files):
        return result
    repo = repository_for_session(session_id)
    if not repo:
        # Uploaded snippets don't have an installed project or a local write target.
        result.session_only = True
        return result
    try:
        from services.project_typecheck import check_project

        if repo.get("missing") or not repo.get("root_path"):
            raise RuntimeError("Project folder unavailable")
        for fn, fd, created in files:
            if not fn.lower().endswith(TS_EXTENSIONS + (".js", ".jsx", ".mjs", ".cjs")):
                continue
            if fn in result.candidates:
                raise RuntimeError(f"Duplicate candidate for {fn}")
            if created:
                result.candidates[fn] = fd.get("content") or ""
                continue
            row = _find_file_row(session_id, fn, fd.get("file_id") or "")
            if not row:
                raise RuntimeError(f"Reload {fn} before building")
            applied = apply_changes_to_file(
                file_path=fn, file_content=row["content"] or "",
                changes=[SurgicalChange(**ch) for ch in fd["changes"]],
            )
            if any(not f.get("already_applied") for f in applied.failed_changes or []):
                raise RuntimeError(f"Cannot stage every edit in {fn}")
            result.candidates[fn] = applied.modified_content or row["content"] or ""
        result.errors = check_project(repo["root_path"], result.candidates)
    except Exception as exc:
        # A missing compiler, timeout or failed composition is never a clean build.
        result.unavailable = str(exc)[:500] or type(exc).__name__
    return result


def hold_unverified(parsed: dict, steps: list[dict], check: Verification) -> str:
    """Never expose a rejected batch as an applicable diff or a covered step."""
    from services.plan_artifact import _files_compatible

    if not check.unavailable and not check.errors:
        return ""
    if check.unavailable:
        summary = f"Not written: project verification unavailable. {check.unavailable}"
    else:
        summary = f"Not written: TypeScript reported {len(check.errors)} new error(s)."
    skips = list(parsed.get("skipped_changes") or [])
    for fn, fd, created in _files(parsed):
        # Keep diagnostics for this file first, including when a consumer outside
        # the edited files broke. Line numbers refer to the rejected proposal.
        if check.unavailable:
            reason = summary
        else:
            ordered = sorted(check.errors, key=lambda msg: not msg.startswith(fn + ":"))
            reason = COMPILER + "\n" + "\n".join(ordered[:24])[:5000]
        targets = [(s["filename"], s["symbol"]) for s in steps if _files_compatible(fn, s["filename"])]
        if not targets:
            targets = [(fn, fn)] if created else [(fn, _sym_name(c)) for c in fd["changes"]]
        for name, sym in targets:
            skips.append({"filename": name, "symbol": sym, "reason": reason})
    parsed.update(changes_by_file={}, new_files=[], summary=summary,
                  plan_answered_steps=[], plan_created_steps=[], skipped_changes=skips, failed_steps=skips)
    return summary + ("\n" + "\n".join(check.errors[:24])[:5000] if check.errors else "")


def remove_blocked(parsed: dict, blocked: list[dict]) -> None:
    """Do not publish or write changes the reviewer explicitly rejected."""
    from services.plan_artifact import _extract_symbol, _norm_key, _text_region_target

    keys = {_norm_key(r["filename"], r["symbol"]) for r in blocked}
    by_file = parsed.get("changes_by_file") or {}
    for key, fd in list(by_file.items()):
        fn = fd.get("filename") or key
        fd["changes"] = [
            ch for ch in fd["changes"]
            if _norm_key(fn, _text_region_target(ch) or _extract_symbol(ch)) not in keys
        ]
        if not fd["changes"]:
            del by_file[key]
    parsed["new_files"] = [
        item for item in parsed.get("new_files") or []
        if not any(fn == _norm_key(item["filename"], "")[0] for fn, _ in keys)
    ]
    parsed["summary"] = f"QA withheld {len(blocked)} incomplete change(s)."
    parsed["failed_steps"] = parsed.get("skipped_changes") or []
