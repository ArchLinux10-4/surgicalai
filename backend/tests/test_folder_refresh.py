"""Exercise automatic refresh on real SQLite and disposable Git checkouts."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.responses import StreamingResponse

from database import get_db_ctx
from services import build_supervisor, folder_refresh as refresh
from services.repo_apply import content_sha, STAGE_MAX_BYTES
from test_agent_build_fixes import env, _open_session
from test_folder_reconciliation import local, git, edit


def sql(query, *args):
    with get_db_ctx() as conn:
        result = conn.execute(query, args).fetchall()
        conn.commit()
        return [tuple(r) for r in result]


def post(client, files, revisions, skipped=None):
    return client.post(files + '/reconcile-folder', json={'revisions': revisions, 'skipped': skipped or []})


@pytest.fixture()
def drift(local):
    c, root, sid, _, files, stage = local
    fid = stage('app.py')
    path = root / 'app.py'
    old = path.read_text()
    path.write_bytes(b'print(2)\r\n')
    row, = c.get(files).json()
    assert row['disk_state'] == 'outdated' and 'content' not in row
    return c, sid, files, fid, path, old, {fid: row['disk_revision']}


def test_pull_updates_two_exact_paths_only_once_and_keeps_history(local):
    c, root, sid, _, files, stage = local
    paths = ['desktop/package.json', 'desktop/package-lock.json', 'frontend/package.json']
    for p in paths:
        (root / p).parent.mkdir(exist_ok=True)
        (root / p).write_text('109')
    git(root, 'add', '.')
    git(root, 'commit', '-m', 'original')
    git(root, 'branch', '-M', 'main')
    ids = [stage(p) for p in paths]
    git(root, 'switch', '-qc', 'release')
    for p in paths[:2]:
        (root / p).write_text('110')
    git(root, 'commit', '-am', 'release')
    git(root, 'switch', '-q', 'main')
    git(root, 'pull', '--ff-only', '.', 'release')
    revs = {r['id']: r['disk_revision'] for r in c.get(files).json() if r['disk_state'] == 'outdated'}
    assert set(revs) == set(ids[:2])
    assert not sql('SELECT id FROM session_file_versions')
    assert set(post(c, files, revs).json()['updated']) == set(revs)
    assert not post(c, files, revs).json()['updated']
    assert all(r['disk_state'] == 'applied' for r in c.get(files).json())
    assert [c.get(f'{files}/{fid}').json()['content'] for fid in ids] == ['110', '110', '109']
    assert sql('SELECT content,label FROM session_file_versions') == [('109', 'Before folder reload')] * 2
    assert git(root, 'status', '--porcelain', '--untracked-files=all') == ''


@pytest.mark.parametrize('what', ['removed', 'binary', 'encoding', 'large', 'link', 'late', 'revision', 'path', 'owner', 'session'])
def test_never_import_unverified_bytes(drift, what, env):
    c, sid, files, fid, path, old, revs = drift
    if what == 'removed':
        path.unlink()
    elif what == 'binary':
        path.write_bytes(b'bad\0data')
    elif what == 'encoding':
        path.write_bytes(b'\xff')
    elif what == 'large':
        path.write_bytes(b'x' * (STAGE_MAX_BYTES + 1))
    elif what == 'link':
        target = path.with_name('other.py')
        path.rename(target)
        path.symlink_to(target)
    elif what == 'late':
        path.write_text('still changing')
    elif what == 'revision':
        revs[fid] = '0' * 64
    elif what == 'path':
        sql("UPDATE session_files SET filename='other.py' WHERE id=?", fid)
    elif what == 'owner':
        sql("UPDATE repositories SET user_id='user-b'")
    elif what == 'session':
        _, _, different = _open_session(env, 'other-folder')
        files = f'/api/chat/{different}/files'
    r = post(c, files, revs)
    if what == 'owner':
        assert r.status_code == 403
    else:
        assert r.is_success and not r.json()['updated']
    assert sql('SELECT content FROM session_files WHERE id=?', fid) == [(old,)]
    assert not sql('SELECT id FROM session_file_versions')


def card(sid, flagged=False, natural=True):
    change = {'id': 'diff-1', 'diff': '@@\n-old\n+new', 'qa_result': {'verdict': 'blocked' if flagged else 'ok'}}
    data = {'changes_by_file': {'app.py': {'filename': 'app.py', 'changes': [change]}}}
    value = ('__NATURAL_AND_RESULT__:' + json.dumps({'result': data}) if natural else
             '__SURGICAL_RESULT__:' + json.dumps(data))
    sql("INSERT INTO chat_messages(id,session_id,role,content) VALUES('msg',?,'assistant',?)", sid, value)


@pytest.mark.parametrize('flagged,natural', [(True, True), (False, True), (True, False), (False, False)])
def test_proposals_held_until_decision(drift, flagged, natural):
    c, sid, files, fid, path, old, revs = drift
    card(sid, flagged, natural)
    assert post(c, files, revs).json()['held'] == [fid]
    assert sql('SELECT content FROM session_files') == [(old,)]
    if flagged:
        result = post(c, files, revs, ['diff-1'])
        assert not sql('SELECT * FROM applied_changes')
    else:
        sql("INSERT INTO applied_changes(session_id,change_id) VALUES(?,'diff-1')", sid)
        result = post(c, files, revs)
    assert result.json()['updated'] == [fid]
    assert sql('SELECT content FROM session_files') == [('print(2)\r\n',)]


def test_malformed_review_history_fails_closed(drift):
    c, sid, files, fid, path, old, revs = drift
    sql("INSERT INTO chat_messages(id,session_id,role,content) VALUES('bad',?,'assistant','__SURGICAL_RESULT__:{')", sid)
    assert post(c, files, revs).status_code == 409
    assert sql('SELECT content FROM session_files') == [(old,)]


@pytest.mark.parametrize('race', ['chat', 'proposal', 'folder', 'unlink'])
def test_race_after_first_read(drift, race, monkeypatch):
    c, sid, files, fid, path, old, revs = drift
    def concurrent(*_):
        if race == 'chat':
            sql("UPDATE session_files SET content='my draft' WHERE id=?", fid)
        elif race == 'proposal':
            card(sid)
        elif race == 'folder':
            path.write_text('third version')
        else:
            sql('UPDATE chat_sessions SET repository_id=NULL WHERE id=?', sid)
        return 0
    monkeypatch.setattr(refresh, '_count_symbols', concurrent)
    r = post(c, files, revs)
    if race == 'unlink':
        assert r.status_code == 409
    else:
        assert r.is_success and not r.json()['updated']
    assert sql('SELECT content FROM session_files') == [('my draft' if race == 'chat' else old,)]
    assert not sql('SELECT id FROM session_file_versions')


def test_history_failure_rolls_back(drift):
    c, sid, files, fid, path, old, revs = drift
    sql("CREATE TRIGGER fail BEFORE INSERT ON session_file_versions BEGIN SELECT RAISE(ABORT,'history unavailable'); END")
    with pytest.raises(sqlite3.IntegrityError, match='history unavailable'):
        refresh.reconcile(sid, 'user-a', revs, [])
    assert sql('SELECT content,base_sha FROM session_files') == [(old, content_sha(old))]
    assert path.read_bytes() == b'print(2)\r\n'


@pytest.mark.parametrize('kind', ['task', 'build', 'paused', 'resuming'])
def test_live_work_defers_then_resumes(drift, kind, monkeypatch):
    c, sid, files, fid, path, old, revs = drift
    run = SimpleNamespace(session_id=sid, done=False)
    if kind == 'task':
        sql("INSERT INTO agent_tasks(id,session_id,title,status) VALUES('t',?,'work','running')", sid)
    elif kind == 'build':
        monkeypatch.setitem(build_supervisor._runs, 'b', run)
    else:
        sql("INSERT INTO credit_pauses(id,session_id,status) VALUES('p',?,?)", sid, kind)
    assert post(c, files, revs).json() == {'busy': True, 'held': [fid], 'updated': []}
    run.done = True
    sql("UPDATE agent_tasks SET status='done'")
    sql("UPDATE credit_pauses SET status='dismissed'")
    assert post(c, files, revs).json()['updated'] == [fid]


def test_approval_disconnect_and_overlapping_turns(drift):
    c, sid, files, fid, path, old, revs = drift
    def busy():
        return refresh.reconcile(sid, 'user-a', revs, [])['busy']
    @refresh.folder_turn
    async def handler(req):
        assert busy()  # before context load
        async def events():
            yield 'approval_needed'
            yield 'done'
        return StreamingResponse(events())
    async def run():
        a = (await handler({'session_id': sid})).body_iterator
        b = (await handler(req={'session_id': sid})).body_iterator
        assert busy()
        assert await anext(a) == await anext(b) == 'approval_needed'
        await a.aclose()
        assert busy()
        assert [x async for x in b] == ['done']
    asyncio.run(run())
    assert post(c, files, revs).json()['updated'] == [fid]


def test_start_during_commit_aborts_refresh(drift, monkeypatch):
    from routers import session_files
    c, sid, files, fid, path, old, revs = drift
    snapshot = session_files._snapshot_version
    def start(*args, **kwargs):
        snapshot(*args, **kwargs)
        monkeypatch.setitem(refresh._streams, sid, 1)
    monkeypatch.setattr(session_files, '_snapshot_version', start)
    assert post(c, files, revs).json() == {'busy': True, 'updated': [], 'held': [fid]}
    assert sql('SELECT content FROM session_files') == [(old,)]
    assert not sql('SELECT id FROM session_file_versions')


def test_partial_batch_preserves_chat_draft_and_rejects_oversized_requests(drift, local):
    c, sid, files, fid, path, old, revs = drift
    other = path.with_name('other.py')
    other.write_text('v1')
    second = local[-1](other.name)
    other.write_text('v2')
    revs = {r['id']: r['disk_revision'] for r in c.get(files).json()}
    edit(c, f'{files}/{fid}', {'content': 'my draft'})
    assert post(c, files, {str(i): '0'*64 for i in range(101)}).status_code == 400
    assert post(c, files, revs).json()['updated'] == [second]
    assert dict(sql('SELECT id,content FROM session_files')) == {fid: 'my draft', second: 'v2'}
    assert path.read_bytes() == b'print(2)\r\n'


def test_does_not_expand_past_chat_limit(drift, monkeypatch):
    from middleware import file_validator
    c, sid, files, fid, path, old, revs = drift
    monkeypatch.setattr(file_validator, 'MAX_SESSION_BYTES', len(old) + 1)
    path.write_text('é' * len(old), encoding='utf-8')
    revs[fid] = c.get(files).json()[0]['disk_revision']
    assert not post(c, files, revs).json()['updated']
    assert sql('SELECT content FROM session_files') == [(old,)]


def test_2000_attached_files_in_bounded_requests(local):
    c, root, sid, _, files, _ = local
    with get_db_ctx() as conn:
        for i in range(2000):
            name = f'file-{i}.txt'
            (root / name).write_text('after')
            conn.execute('INSERT INTO session_files(id,session_id,filename,repo_path,content,base_sha) '
                         'VALUES(?,?,?,?,?,?)', (str(i), sid, name, name, 'before', content_sha('before')))
        conn.commit()
    rows = c.get(files).json()
    assert len(rows) == 2000 and all('content' not in r for r in rows)
    for i in range(0, len(rows), 100):
        revs = {r['id']: r['disk_revision'] for r in rows[i:i+100]}
        assert set(post(c, files, revs).json()['updated']) == set(revs)
    assert sql("SELECT count(*) FROM session_files WHERE content='after' AND edited=0") == [(2000,)]
    assert sql("SELECT count(*) FROM session_file_versions WHERE content='before'") == [(2000,)]
    assert all(r['disk_state'] == 'applied' for r in c.get(files).json())
