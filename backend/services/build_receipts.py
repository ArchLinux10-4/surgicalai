"""Read-only gates for sequential Build: compose, read back, then check together."""
from __future__ import annotations

import json

from database import get_db_ctx
from models.schemas import SurgicalChange
from services import build_verification, preflight, repositories
from services.folder_write import folder_path
from services.repo_apply import disk_state_for
from services.surgical_editor import apply_changes_to_file

Files = dict[str, tuple[str | None, str]]
_SCRIPTS = build_verification.TS_EXTENSIONS + ('.js', '.jsx', '.mjs', '.cjs')


def _row(session_id, name):
    with get_db_ctx() as db:
        rows = db.execute(
            'SELECT id, content, repo_path, base_sha FROM session_files '
            'WHERE session_id = ? AND filename = ?', (session_id, name),
        ).fetchall()
    if len(rows) > 1 or (rows and rows[0]['repo_path'] not in (None, '', name)):
        raise RuntimeError(f'{name}: ambiguous or changed file binding; reload before building.')
    return rows[0] if rows else None


def _issues(name, text):
    if text is None:
        return []
    # The existing preflight filters out style/unused imports, and checks JS
    # locally (never send uploaded source to the optional remote tsc service).
    for suffix in ('.mts', '.cts', '.mjs', '.cjs'):
        if name.lower().endswith(suffix):
            name = name[:-4] + '.' + suffix[-2:]
            break
    if name.lower().endswith('.py'):
        from services.linter_validator import linter_available
        if not linter_available(name):
            raise RuntimeError(f'{name}: Python lint unavailable (pyflakes).')
    if name.lower().endswith(_SCRIPTS):
        try:
            import tree_sitter, tree_sitter_typescript  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(f'{name}: JavaScript/TypeScript syntax check unavailable.') from exc
    issues = preflight.collect_issues(text, name)
    try:
        if name.lower().endswith('.py'):
            # compile also catches invalid control flow which ast.parse accepts.
            compile(text, name, 'exec', dont_inherit=True)
        elif name.lower().endswith('.json'):
            json.loads(text)
    except (SyntaxError, json.JSONDecodeError) as exc:
        issues.append({'check': 'syntax', 'message': exc.msg, 'line': exc.lineno or 1})
    return issues


def _diagnostics(files: Files) -> list[str]:
    errors = []
    for name, (before, after) in files.items():
        for issue in preflight._only_new(_issues(name, before), _issues(name, after)):
            if issue.get('severity', 'error') == 'error':
                errors.append(f"{name}:{issue.get('line') or 1}:1 {issue['check']}: {issue['message']}")
    return errors


def prepare(session_id: str, parsed: dict, verification: build_verification.Verification) -> Files:
    """Recompose against the actual source even for languages outside verify_segment."""
    if verification.unavailable or verification.errors:
        raise RuntimeError(verification.unavailable or '\n'.join(verification.errors[:10]))
    identity = build_verification.project_identity(session_id)
    if verification.identity and verification.identity != identity:
        raise RuntimeError('Project or branch changed since verification.')
    files = {}
    for name, fd, created in build_verification._files(parsed):
        if not name or name != name.strip() or name in files:
            raise RuntimeError(f'Invalid or duplicate Build target: {name!r}')
        row = _row(session_id, name)
        source = (row['id'], row['content']) if row else None
        if name in verification.sources and verification.sources[name] != source:
            raise RuntimeError(f'{name}: source changed since verification.')
        if created:
            if row or (identity and folder_path(identity[1], name).exists()):
                raise RuntimeError(f'{name} already exists; reload before creating.')
            before, after = None, fd.get('content') or ''
        else:
            file_id = (fd.get('file_id') or '').strip()
            if not row or (file_id and row['id'] != file_id):
                raise RuntimeError(f'{name}: stale or missing file; reload before building.')
            before = row['content'] or ''
            if row['repo_path'] and (not identity or disk_state_for(
                    name, identity[1], before, row['base_sha']) not in ('applied', 'pending')):
                raise RuntimeError(f'{name}: changed on disk; reload before building.')
            try:
                result = apply_changes_to_file(
                    file_path=name, file_content=before,
                    changes=[SurgicalChange(**change) for change in fd['changes']],
                    session_id=session_id, source='build_receipt',
                )
            except Exception as exc:
                raise RuntimeError(f'{name}: cannot compose edits: {str(exc)[:250]}') from exc
            if any(not item.get('already_applied') for item in result.failed_changes or []):
                raise RuntimeError(f'{name}: cannot stage every edit.')
            after = result.modified_content or before
        if not isinstance(after, str) or verification.candidates.get(name, after) != after:
            raise RuntimeError(f'{name}: proposed content changed since verification.')
        files[name] = before, after
    errors = _diagnostics(files)
    if errors:
        raise RuntimeError('Not written: ' + '\n'.join(errors[:10])[:3000])
    return files


def confirm(session_id: str, files: Files, identity: tuple) -> dict[str, str]:
    """Read the exact session text and distinguish pending manual saves from failed writes."""
    if build_verification.project_identity(session_id) != identity:
        raise RuntimeError('Project or branch changed during Build; reload before continuing.')
    repo = repositories.repository_for_session(session_id) if identity else None
    if identity and (not repo or (repo['id'], repo['root_path']) != identity[:2]):
        raise RuntimeError('Project unavailable or changed during Build.')
    receipts = {}
    for name, (before, expected) in files.items():
        row = _row(session_id, name)
        if not row or row['content'] != expected:
            raise RuntimeError(f'{name}: saved session content does not match the verified edit.')
        if not row['repo_path']:
            if repo and before is None:
                raise RuntimeError(f'{name}: created file not bound to the project.')
            receipts[name] = 'session'
            continue
        if not repo:
            raise RuntimeError(f'{name}: project unavailable during readback.')
        state = disk_state_for(name, repo['root_path'], expected, row['base_sha'])
        if state == 'applied':
            receipts[name] = 'disk'
        elif state == 'pending' and not repo.get('auto_apply'):
            receipts[name] = 'session'
        else:
            raise RuntimeError(f'{name}: disk readback failed ({state}); check the folder before continuing.')
    return receipts


def final_check(session_id: str, files: Files, identity: tuple) -> list[str]:
    """Check the saved union, not disk against itself. Pending manual files are overlays."""
    from services.build_contracts import check_contracts
    from services.project_typecheck import check_project

    confirm(session_id, files, identity)
    # Equality was established by readback; this immutable text also includes
    # manual-apply edits which a compiler reading the folder alone would miss.
    errors = _diagnostics(files)
    if identity:
        for trigger, extensions, check in (
            (build_verification.TS_EXTENSIONS, _SCRIPTS, check_project),
            (('.py',), ('.py',), check_contracts),
        ):
            if not any(name.lower().endswith(trigger) for name in files):
                continue
            names = [name for name in files if name.lower().endswith(extensions)]
            candidates = {name: files[name][1] for name in names}
            originals = {name: files[name][0] for name in names}
            errors.extend(check(identity[1], candidates, originals=originals))
    # The compiler can run for a while; do not certify a concurrent checkout.
    confirm(session_id, files, identity)
    return errors
