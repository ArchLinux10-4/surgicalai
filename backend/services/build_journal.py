"""Private Build evidence, scoped to an already-authorized session and run.

Keep source snapshots out of task metadata, messages, and debug events. The
supervisor supplies the same project identity on every checkpoint and resume.
"""
import hashlib
import json

from database import get_db_ctx


def _fingerprint(identity):
    if identity is None:
        raise RuntimeError('Build project identity unavailable')
    data = json.dumps(identity, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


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
    if row['identity_hash'] != fingerprint:
        raise RuntimeError('Build project identity mismatch; cannot resume')
    try:
        snapshot = json.loads(row['snapshot'])
        files, history = snapshot['files'], snapshot['history']
    except (ValueError, TypeError, KeyError):
        raise RuntimeError('Invalid Build journal snapshot') from None
    _validate(files, history)
    return {path: tuple(pair) for path, pair in files.items()}, history


def save(session_id, run_id, identity, files, history):
    fingerprint = _fingerprint(identity)
    _validate(files, history)
    snapshot = json.dumps({'files': files, 'history': history}, separators=(',', ':'))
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
        raise RuntimeError('Build project identity mismatch or session deleted')
