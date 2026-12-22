"""Private Build evidence, scoped to an already-authorized session and run.

Keep source snapshots out of task metadata, messages, and debug events. The
supervisor supplies the same project identity on every checkpoint and resume.
"""
import hashlib
import json

from database import get_db_ctx


def _log(event, **kwargs):
    """Debug event (never raises, never carries journal contents or exception text)."""
    try:
        from debug_events import emit
        emit(event, **kwargs)
    except Exception as exc:
        from services.log_safe import log_swallowed
        log_swallowed("build_journal._log", exc)


def _fingerprint(identity):
    if identity is None:
        raise RuntimeError('Build project identity unavailable')
    data = json.dumps(identity, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


class IdentityMismatch(RuntimeError):
    """The saved record belongs to a different project state than the current one.

    ``recoverable`` is true only when the saved record was made in the same
    repository, folder and branch (or predates that being recorded), so that only
    the commit moved. The caller must then prove every saved file still reads
    back exactly before it calls ``rebaseline``; nothing here trusts the record.
    """

    def __init__(self, message, *, recoverable=False, files=None, history=None, stored_hash=None):
        super().__init__(message)
        self.recoverable = recoverable
        self.files = files
        self.history = history
        self.stored_hash = stored_hash


def _stable(identity):
    """Repository, folder and branch, without the commit."""
    if not identity:
        return _fingerprint(())
    return _fingerprint(list(identity)[:3])


def _branch_name(identity):
    try:
        return str(identity[2][1]) if identity[2][0] == 0 else ''
    except (IndexError, TypeError, KeyError):
        return ''


def _validate(files, history):
    if (not isinstance(files, dict) or not isinstance(history, list)
            or not all(isinstance(row, dict) for row in history)):
        raise RuntimeError('Invalid Build journal snapshot')
    for path, pair in files.items():
        if (not isinstance(path, str) or not path
                or not isinstance(pair, (tuple, list)) or len(pair) != 2
                or not (pair[0] is None or isinstance(pair[0], str))
                or not isinstance(pair[1], str)):
            raise RuntimeError('Invalid Build journal file')


def load(session_id, run_id, identity):
    fingerprint = _fingerprint(identity)
    with get_db_ctx() as conn:
        try:
            row = conn.execute('''
                SELECT identity_hash, snapshot FROM build_journal
                WHERE session_id = ? AND run_id = ?
            ''', (session_id, run_id)).fetchone()
        except Exception:
            # get_db_ctx logs exception text; DB diagnostics may include data.
            raise RuntimeError('Cannot read Build journal') from None
    if row is None:
        return {}, []
    try:
        snapshot = json.loads(row['snapshot'])
        files, history = snapshot['files'], snapshot['history']
    except (ValueError, TypeError, KeyError):
        if row['identity_hash'] != fingerprint:
            raise IdentityMismatch('Build project identity mismatch; cannot resume') from None
        raise RuntimeError('Invalid Build journal snapshot') from None
    if row['identity_hash'] != fingerprint:
        stored = snapshot.get('stable')
        if stored is not None and stored != _stable(identity):
            _log('build_journal_identity_mismatch', session_id=session_id, run_id=run_id, recoverable=False)
            branch = snapshot.get('branch') or ''
            raise IdentityMismatch(
                'Build project identity mismatch; cannot resume. This plan was started in a different '
                'project folder or branch' + (f' ({branch})' if branch else '') + '. Switch back to it, '
                'or start a new plan for the current project.')
        _validate(files, history)
        _log('build_journal_identity_mismatch', session_id=session_id, run_id=run_id, recoverable=True)
        raise IdentityMismatch(
            'Build project identity mismatch; cannot resume', recoverable=True,
            files={path: tuple(pair) for path, pair in files.items()}, history=history,
            stored_hash=row['identity_hash'])
    _validate(files, history)
    return {path: tuple(pair) for path, pair in files.items()}, history


def rebaseline(session_id, run_id, identity, stored_hash):
    """Move a verified record to the project's current commit (one atomic update)."""
    fingerprint = _fingerprint(identity)
    with get_db_ctx() as conn:
        try:
            row = conn.execute('''
                SELECT snapshot FROM build_journal
                WHERE session_id = ? AND run_id = ? AND identity_hash = ?
            ''', (session_id, run_id, stored_hash)).fetchone()
            snapshot = json.loads(row['snapshot']) if row else None
            if snapshot is not None:
                snapshot['stable'] = _stable(identity)
                snapshot['branch'] = _branch_name(identity)
                cursor = conn.execute('''
                    UPDATE build_journal SET identity_hash = ?, snapshot = ?
                    WHERE session_id = ? AND run_id = ? AND identity_hash = ?
                ''', (fingerprint, json.dumps(snapshot, separators=(',', ':')),
                      session_id, run_id, stored_hash))
                written = cursor.rowcount
            else:
                written = 0
            conn.commit()
        except Exception:
            raise RuntimeError('Cannot save Build journal') from None
    if written != 1:
        _log('build_journal_save_rejected', session_id=session_id, run_id=run_id, written=written)
        raise RuntimeError('Build project identity mismatch or session deleted')
    _log('build_journal_rebaselined', session_id=session_id, run_id=run_id)


def save(session_id, run_id, identity, files, history):
    fingerprint = _fingerprint(identity)
    _validate(files, history)
    snapshot = json.dumps({'files': files, 'history': history, 'stable': _stable(identity),
                           'branch': _branch_name(identity)}, separators=(',', ':'))
    with get_db_ctx() as conn:
        try:
            # One atomic statement: no read/check/write race or resurrection
            # after deletion, even when SQLite foreign keys are disabled.
            cursor = conn.execute('''
                INSERT INTO build_journal (session_id, run_id, identity_hash, snapshot)
                SELECT id, ?, ?, ? FROM chat_sessions WHERE id = ?
                ON CONFLICT (session_id, run_id) DO UPDATE SET snapshot = excluded.snapshot
                WHERE build_journal.identity_hash = excluded.identity_hash
            ''', (run_id, fingerprint, snapshot, session_id))
            written = cursor.rowcount
            conn.commit()
        except Exception:
            raise RuntimeError('Cannot save Build journal') from None
    if written != 1:
        _log('build_journal_save_rejected', session_id=session_id, run_id=run_id, written=written)
        raise RuntimeError('Build project identity mismatch or session deleted')
    _log('build_journal_saved', session_id=session_id, run_id=run_id, files=len(files), history=len(history),
         last_state=(history[-1].get('state') if history and isinstance(history[-1], dict) else ''))
