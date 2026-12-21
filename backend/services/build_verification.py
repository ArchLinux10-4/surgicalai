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
    identity: tuple = ()
    sources: dict = field(default_factory=dict)
    candidates: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    unavailable: str = ""
    session_only: bool = False
    # Files withheld from this proposal while the rest verified clean, with the
    # rejected text and diagnostics kept so the repair step can show them.
    held_candidates: dict[str, str] = field(default_factory=dict)
    held_errors: dict[str, list[str]] = field(default_factory=dict)

    def rejected_lines(self, filename: str) -> str:
        """Show what failed, not just the old, still-clean line at that offset."""
        text = self.candidates.get(filename)
        if text is None:
            text = self.held_candidates.get(filename)
        if text is None:
            return ""
        lines = text.splitlines()
        positions = set()
        for message in list(self.errors) + list(self.held_errors.get(filename, [])):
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


def project_identity(session_id):
    from services.repositories import repository_for_session, _git
    repo = repository_for_session(session_id)
    if not repo:
        return ()
    root = repo.get('root_path')
    if not root or repo.get('missing'):
        raise RuntimeError('Project folder unavailable')
    branch = _git(root, ['symbolic-ref', '-q', 'HEAD'])
    head = _git(root, ['rev-parse', '--verify', 'HEAD'])
    return repo['id'], root, branch[:2], head[:2]


def assert_current(session_id, check):
    from services.folder_write import folder_path
    from services.repo_apply import disk_state_for
    from services.write_gate import check_write
    from database import get_db_ctx
    if not check.identity:
        return
    if check.identity != project_identity(session_id):
        raise RuntimeError('Project or branch changed during Build. Nothing written by this segment.')
    for fn, source in check.sources.items():
        row = _find_file_row(session_id, fn)
        if ((row['id'], row['content']) if row else None) != source:
            raise RuntimeError(f'{fn} changed during review. Reload before building.')
        root = check.identity[1]
        if not row and folder_path(root, fn).exists():
            raise RuntimeError(f'{fn} already exists on disk. Reload before creating.')
        if row and row.get('repo_path'):
            with get_db_ctx() as db:
                base = db.execute('SELECT base_sha FROM session_files WHERE session_id = ? AND id = ?',
                                  (session_id, row['id'])).fetchone()
            if not base or disk_state_for(fn, root, row['content'], base['base_sha']) not in ('applied', 'pending'):
                raise RuntimeError(f'{fn} changed on disk. Reload before building.')
        held = check_write(fn, source[1] if source else None, check.candidates[fn])
        if held:
            raise RuntimeError(f'Not written: {held[:300]}')


def verify_segment(session_id: str, parsed: dict, *, prior=None) -> Verification:
    """Use the same surgical editor as apply, with file_content (no disk writes)."""
    from services.repositories import repository_for_session

    result = Verification()
    files = list(_files(parsed))
    if not any(fn.lower().endswith(TS_EXTENSIONS + ('.py',)) for fn, _, _ in files):
        return result
    repo = repository_for_session(session_id)
    if not repo:
        # Uploaded snippets don't have an installed project or a local write target.
        result.session_only = any(fn.lower().endswith(TS_EXTENSIONS) for fn, _, _ in files)
        return result
    try:
        from services.project_typecheck import check_project
        from services.build_contracts import check_contracts
        result.identity = project_identity(session_id)
        if not result.identity or result.identity[:2] != (repo['id'], repo['root_path']):
            raise RuntimeError('Project changed during verification')

        if repo.get("missing") or not repo.get("root_path"):
            raise RuntimeError("Project folder unavailable")
        for fn, fd, created in files:
            if not fn.lower().endswith(TS_EXTENSIONS + (".js", ".jsx", ".mjs", ".cjs", ".py")):
                continue
            if fn in result.candidates:
                raise RuntimeError(f"Duplicate candidate for {fn}")
            if created:
                if _find_file_row(session_id, fn):
                    raise RuntimeError(f'{fn} already exists; reload before creating')
                result.sources[fn] = None
                result.candidates[fn] = fd.get("content") or ""
                continue
            row = _find_file_row(session_id, fn, fd.get("file_id") or "")
            if not row:
                raise RuntimeError(f"Reload {fn} before building")
            result.sources[fn] = (row['id'], row['content'])
            applied = apply_changes_to_file(
                file_path=fn, file_content=row["content"] or "",
                changes=[SurgicalChange(**ch) for ch in fd["changes"]],
                session_id=session_id, source="build_stage",
            )
            if any(not f.get("already_applied") for f in applied.failed_changes or []):
                raise RuntimeError(f"Cannot stage every edit in {fn}")
            result.candidates[fn] = applied.modified_content or row["content"] or ""
        # Manual Apply keeps earlier edits in the session, not the checkout.
        # Include them in the compiler overlay, never in this attempt's write set.
        combined = {fn: pair[1] for fn, pair in (prior or {}).items()
                    if fn.endswith(TS_EXTENSIONS + ('.js', '.jsx', '.mjs', '.cjs', '.py'))}
        combined.update(result.candidates)
        scripts = {fn: text for fn, text in combined.items() if not fn.endswith('.py')}
        if any(fn.lower().endswith(TS_EXTENSIONS) for fn in result.candidates):
            result.errors = check_project(repo['root_path'], scripts)
        if any(fn.endswith('.py') for fn in result.candidates):
            result.errors.extend(check_contracts(repo['root_path'], combined))
    except Exception as exc:
        # A missing compiler, timeout or failed composition is never a clean build.
        result.unavailable = str(exc)[:500] or type(exc).__name__
    return result


def hold_unverified(parsed: dict, steps: list[dict], check: Verification, only: set | None = None) -> str:
    """Never expose a rejected batch as an applicable diff or a covered step.

    With ``only`` set, withhold just those files and leave the rest of the
    proposal in place for the caller to re-verify on its own.
    """
    from services.plan_artifact import _files_compatible

    if not check.unavailable and not check.errors:
        return ""
    if check.unavailable:
        summary = f"Not written: project verification unavailable. {check.unavailable}"
    else:
        summary = f"Not written: project verification found {len(check.errors)} new error(s)."
    skips = list(parsed.get("skipped_changes") or [])
    for fn, fd, created in list(_files(parsed)):
        if only is not None and fn not in only:
            continue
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
    if only is not None:
        by_file = parsed.get("changes_by_file") or {}
        for key in [k for k, fd in by_file.items() if (fd.get("filename") or k) in only]:
            del by_file[key]
        parsed["new_files"] = [nf for nf in parsed.get("new_files") or [] if nf.get("filename") not in only]
        for key in ("plan_answered_steps", "plan_created_steps"):
            parsed[key] = [r for r in parsed.get(key) or [] if r.get("filename") not in only]
        parsed.update(skipped_changes=skips, failed_steps=skips)
        return f"Held {len(only)} file(s) that would not compile yet."
    parsed.update(changes_by_file={}, new_files=[], summary=summary,
                  plan_answered_steps=[], plan_created_steps=[], skipped_changes=skips, failed_steps=skips)
    return summary + ("\n" + "\n".join(check.errors[:24])[:5000] if check.errors else "")


def isolate_clean_subset(session_id: str, parsed: dict, steps: list[dict], check: Verification,
                         max_rounds: int = 3) -> tuple[Verification, dict[str, list[str]]]:
    """Keep every file that verifies clean; withhold only the files the compiler names.

    One bad file must not discard the unrelated files finished with it. The kept
    files are re-verified on their own, so a write is still a compiling project.
    Returns the last verification and the held files with their diagnostics. If the
    kept files do not verify clean, the caller withholds the whole proposal as before.
    """
    held: dict[str, list[str]] = {}
    for _ in range(max_rounds):
        if check.unavailable or not check.errors:
            break
        names = {fn for fn, _, _ in _files(parsed)}
        failing = {message.split(":", 1)[0] for message in check.errors}
        # An error outside the proposal, or in every file, has no clean subset.
        if not failing or not failing <= names or failing >= names:
            break
        kept_text = dict(check.held_candidates)
        for fn in failing:
            held[fn] = [m for m in check.errors if m.startswith(fn + ":")]
            if fn in check.candidates:
                kept_text[fn] = check.candidates[fn]
        hold_unverified(parsed, steps, check, only=failing)
        check = verify_segment(session_id, parsed)
        check.held_candidates = kept_text
        check.held_errors = dict(held)
    return check, held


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
