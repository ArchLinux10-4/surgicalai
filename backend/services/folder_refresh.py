"""Bounded, read-only-on-disk refresh for local folder chats (SQLite only)."""
from collections import Counter
from contextlib import aclosing
from weakref import finalize
from functools import wraps
import json
import os
import stat
from threading import Lock

from fastapi import HTTPException
from database import get_db_ctx
from services.folder_write import folder_path
from services.repo_apply import STAGE_MAX_BYTES, content_sha, refresh_revision, _count_symbols
from services.repositories import repository_for_session

_streams = Counter()
_lock = Lock()


def _release(sid):
    with _lock:
        _streams[sid] -= 1
        if not _streams[sid]:
            del _streams[sid]


def folder_turn(fn):
    """Protect context loading, HTTP/WS streaming and all tool approval waits.

    The desktop launcher runs a single local Uvicorn process. Hosted sessions
    have no local repositories. A discarded, never-started response must not
    leave a permanent busy flag; normal completion and aclose release eagerly.
    """
    @wraps(fn)
    async def guarded(*args, **kwargs):
        payload = args[0] if args else kwargs.get('req', kwargs.get('body'))
        sid = payload.get('session_id') if isinstance(payload, dict) else None
        if not isinstance(sid, str) or not sid:
            return await fn(*args, **kwargs)
        with _lock:
            _streams[sid] += 1
        try:
            response = await fn(*args, **kwargs)
            source = response.body_iterator

            async def tracked():
                try:
                    async with aclosing(source):
                        async for event in source:
                            yield event
                finally:
                    release()

            stream = tracked()
            response.body_iterator = stream
            release = finalize(stream, _release, sid)
            return response
        except BaseException:
            _release(sid)
            raise
    return guarded


def _busy(conn, sid):
    from services.build_supervisor import session_build_active
    with _lock:
        if _streams[sid]:
            return True
    return session_build_active(sid) or bool(conn.execute(
        "SELECT 1 FROM agent_tasks WHERE session_id = ? AND status = 'running' LIMIT 1", (sid,)
    ).fetchone() or conn.execute(
        "SELECT 1 FROM credit_pauses WHERE session_id=? AND status IN ('paused','resuming') LIMIT 1", (sid,)
    ).fetchone())


def _review_paths(conn, sid, skipped):
    try:
        return _stored_cards(conn, sid, skipped)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        raise HTTPException(409, 'Cannot verify pending edits. Chat files were preserved.') from exc


def _stored_cards(conn, sid, skipped):
    """Check every stored card, even before the UI loads history.

    Local skips only exclude a proposal from review on this client. Never
    persist them as approvals, or use them to override changed chat text.
    """
    # A clean install can open Files before any diff card has been visited.
    from routers.surgical import _ensure_applied
    _ensure_applied(conn)
    done = skipped | {r[0] for r in conn.execute('SELECT change_id FROM applied_changes WHERE session_id=?', (sid,))}
    # A change the user skipped or dismissed, or that a proof showed is already in the file or
    # contained in another change, is no longer pending review. None of these count as applied.
    from services import change_resolutions as _cr
    _cr.ensure(conn)
    done |= {r[0] for r in conn.execute('SELECT change_id FROM change_resolutions WHERE session_id=?', (sid,))}
    # An older option the user replaced is not waiting for review either.
    from services import change_set
    done |= {cid for cid, status in change_set.statuses(sid).items()
             if status not in ('ready', 'blocked', 'unknown', 'no_fit')}
    pending = set()
    for (content,) in conn.execute(
        "SELECT content FROM chat_messages WHERE session_id=? AND role='assistant' "
        "AND (content GLOB '__NATURAL_AND_RESULT__:*' OR content GLOB '__SURGICAL_RESULT__:*') "
        "ORDER BY created_at DESC, rowid DESC", (sid,)
    ):
        prefix, _, raw = content.partition(':')
        data = json.loads(raw)
        if prefix == '__NATURAL_AND_RESULT__':
            data = data['result']
        if not isinstance(data, dict) or 'raw' in data:
            raise ValueError('Unrecognized result')
        groups = data.get('changes_by_file', {})
        if not isinstance(groups, dict):
            raise ValueError('Unrecognized file list')
        for key, group in groups.items():
            path = group.get('filename') or key
            if not isinstance(path, str) or not path or not isinstance(group.get('changes', []), list):
                raise ValueError('Unrecognized edit')
            for change in group.get('changes') or []:
                if not isinstance(change, dict) or not isinstance(change.get('diff', ''), str):
                    raise ValueError('Unrecognized change')
                if change.get('id') not in done and any(
                    line.startswith(('+', '-')) and not line.startswith(('+++', '---'))
                    for line in (change.get('diff') or '').splitlines()
                ):
                    pending.update((path, key))
                    break
    return pending


def _read(root, rel):
    """No following a replaced link, opening a pipe, or importing binary text."""
    path = folder_path(root, rel)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > STAGE_MAX_BYTES:
        raise ValueError('Not a supported file')
    with open(path, 'rb', opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        if not os.path.samestat(before, os.fstat(f.fileno())):
            raise ValueError('File changed')
        data = f.read(STAGE_MAX_BYTES + 1)
        after = os.fstat(f.fileno())
    if (b'\0' in data or len(data) != before.st_size or before.st_mtime_ns != after.st_mtime_ns
            or not os.path.samestat(after, folder_path(root, rel).lstat())):
        raise ValueError('Unsafe or changing file')
    return data.decode('utf-8')


def reconcile(sid, user, revisions, skipped):
    from routers.session_files import _snapshot_version
    from middleware.file_validator import MAX_SESSION_BYTES
    if (not isinstance(revisions, dict) or not 1 <= len(revisions) <= 100
            or any(not isinstance(key, str) or not key or len(key) > 128 or not isinstance(v, str) or len(v) != 64
                   for key, v in revisions.items()) or not isinstance(skipped, list)
            or len(skipped) > 10000 or any(not isinstance(x, str) or not x or len(x) > 256 for x in skipped)):
        raise HTTPException(400, 'Expected a bounded selection of folder revisions')
    repo = repository_for_session(sid)
    if not user or not repo or repo.get('missing') or repo.get('user_id') != user:
        raise HTTPException(403, 'Folder unavailable for this session')
    root = repo['root_path']
    updated, held = [], []
    ids = list(revisions)
    with get_db_ctx() as conn:
        if _busy(conn, sid):
            return {'updated': [], 'held': ids, 'busy': True}
        # Read history once per request. Re-check if a different connection
        # changed it during file parsing, before touching any snapshot.
        version = conn.execute('PRAGMA data_version').fetchone()[0]
        pending = _review_paths(conn, sid, set(skipped))
        total = None
        for start in range(0, len(ids), 16):
            batch = ids[start:start + 16]
            rows = conn.execute(
                'SELECT id, repo_path, content, base_sha, lines, symbol_count FROM session_files '
                'WHERE session_id=? AND filename=repo_path AND id IN (' + ','.join('?' for _ in batch) + ')',
                (sid, *batch)).fetchall()
            prepared = []
            for row in rows:
                rel, fid, base = row['repo_path'], row['id'], row['base_sha']
                if not rel or not base or content_sha(row['content']) != base:
                    continue
                if rel in pending:
                    held.append(fid)
                    continue
                try:
                    text = _read(root, rel)
                except (OSError, ValueError, HTTPException):
                    continue
                digest = content_sha(text)
                if digest != base and refresh_revision(repo, sid, fid, rel, base, digest) == revisions[fid]:
                    prepared.append((row, text, digest, _count_symbols(text, rel)))
            if not prepared:
                continue
            # Keep expensive parsing outside SQLite's write lock. Every short
            # commit includes both history and content, or neither, on failure.
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM chat_sessions s JOIN repositories r ON s.repository_id=r.id '
                                'WHERE s.id=? AND (s.user_id=? OR s.user_id IS NULL) AND r.id=? AND r.user_id=? '
                                'AND r.root_path=? AND r.removed_at IS NULL',
                                (sid, user, repo['id'], user, root)).fetchone():
                raise HTTPException(409, 'The linked folder changed')
            if _busy(conn, sid):
                return {'updated': updated, 'held': list(revisions.keys() - set(updated)), 'busy': True}
            now = conn.execute('PRAGMA data_version').fetchone()[0]
            if now != version:
                pending = _review_paths(conn, sid, set(skipped))
                version = now
                total = None
            if total is None:
                total = conn.execute('SELECT COALESCE(SUM(length(CAST(content AS BLOB))),0) '
                                     'FROM session_files WHERE session_id=?', (sid,)).fetchone()[0]
            committed = []
            for row, text, digest, symbols in prepared:
                rel, fid = row['repo_path'], row['id']
                if rel in pending:
                    held.append(fid)
                    continue
                try:
                    if _read(root, rel) != text:
                        continue
                except (OSError, ValueError, HTTPException):
                    continue
                delta = len(text.encode('utf-8')) - len(row['content'].encode('utf-8'))
                if delta > 0 and total + delta > MAX_SESSION_BYTES:
                    continue
                changed = conn.execute(
                    'UPDATE session_files SET content=?,base_sha=?,lines=?,symbol_count=?,updated_at=CURRENT_TIMESTAMP '
                    'WHERE id=? AND session_id=? AND filename=? AND repo_path=? AND base_sha=? AND content=?',
                    (text, digest, len(text.splitlines()), symbols, fid, sid, rel, rel, row['base_sha'], row['content']))
                if changed.rowcount:
                    _snapshot_version(conn, sid, fid, row['content'], row['lines'], row['symbol_count'],
                                      label='Before folder reload', required=True)
                    committed.append(fid)
                    total += delta
            # A new stream can register during reads or history inserts. Its
            # context must see either the entire commit or none of it.
            with _lock:
                if _streams[sid]:
                    conn.rollback()
                    return {'updated': updated, 'held': list(revisions.keys() - set(updated)), 'busy': True}
                conn.commit()
            updated.extend(committed)
    return {'updated': updated, 'held': held, 'busy': False}
