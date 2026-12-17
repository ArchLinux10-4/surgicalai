"""Real local Git + SQLite + production file endpoints. No provider or remote."""
import subprocess

import pytest

from test_agent_build_fixes import env, _open_session
from services.repo_apply import content_sha, disk_state_for


def edit(client, url, json):
    expected = client.get(url).json()['content_sha']
    response = client.put(url, json={**json, 'expected_sha': expected})
    assert response.is_success, response.text
    return response


def git(folder, *args):
    return subprocess.check_output(['git', *args], cwd=folder, text=True).strip()


@pytest.fixture()
def local(env):
    client, folder, sid = _open_session(env, 'checkout')
    from services.repositories import repository_for_session
    rid = repository_for_session(sid)['id']
    files = f'/api/chat/{sid}/files'
    def stage(name):
        response = client.post(f'/api/repositories/{rid}/stage', json={'session_id': sid, 'path': name})
        assert response.status_code == 200, response.text
        return response.json()['id']
    return client, folder, sid, rid, files, stage


def test_checkout_pull_and_later_release_do_not_offer_to_write_old_chat(local):
    from services.preview_project import unsaved_files
    from services.git_cli import unapplied_edits_note
    from services.environment_context import _file_status_lines
    client, folder, sid, rid, files, stage = local
    paths = ['desktop/package.json', 'desktop/package-lock.json', 'frontend/package.json']
    # Match the project's backup ignore rule. Include untracked files in status.
    (folder / '.gitignore').write_text('.surgicalai_backups/\n')
    for path in paths:
        (folder / path).parent.mkdir(exist_ok=True)
        (folder / path).write_text('107')
    git(folder, 'branch', '-M', 'main')
    git(folder, 'add', '.')
    git(folder, 'commit', '-m', 'before')
    git(folder, 'switch', '-qc', 'release')
    ids = [stage(path) for path in paths]
    assert client.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    for fid in ids[:2]:
        assert edit(client, f'{files}/{fid}', json={'content': '108'}).json()['written_to_disk']
    git(folder, 'commit', '-am', 'release')
    def states():
        return {r['filename']: r['disk_state'] for r in client.get(files).json()}
    git(folder, 'switch', '-q', 'main')
    switched = states()
    git(folder, 'pull', '--ff-only', '.', 'release')
    assert states() == dict.fromkeys(paths, 'applied')
    for path in paths[:2]:
        (folder / path).write_text('109')
    git(folder, 'commit', '-am', 'next release')
    assert git(folder, 'status', '--porcelain', '--untracked-files=all') == ''
    assert states() == switched == dict(zip(paths, ['outdated', 'outdated', 'applied']))
    assert unsaved_files(sid, folder, folder) == ([], 0)
    assert 'no unsaved chat edits' in unapplied_edits_note(sid, str(folder))
    assert 'no unsaved chat edits' in ' '.join(_file_status_lines(sid))
    assert not client.post(files + '/apply', json={}).json()['applied']
    assert client.get(f'{files}/{ids[0]}').json()['content'] == '108'
    assert client.post(f'{files}/{ids[0]}/reload-folder').is_success
    assert client.get(f'{files}/{ids[0]}').json()['content'] == '109'
    assert states()[paths[0]] == 'applied' and states()[paths[1]] == 'outdated'
    assert git(folder, 'status', '--porcelain', '--untracked-files=all') == ''
    assert client.get(f'{files}/{ids[0]}/versions').json()[0]['label'] == 'Before folder reload'


@pytest.mark.parametrize('base,chat,disk,expected', [
    ('old','new','new','applied'), ('old','old','new','outdated'),
    ('old','old',None,'removed'), ('old','editing',None,'missing'),
    ('old','editing','different','conflict'), ('old','editing','old','pending'),
    (None,'new',None,'pending'), (None,'new','different','conflict'),
    (None,'new','new','applied'), ('old','old','old','applied'),
])
def test_three_way(tmp_path, base, chat, disk, expected):
    if disk is not None:
        (tmp_path / 'a').write_text(disk)
    assert disk_state_for('a', str(tmp_path), chat, content_sha(base) if base else '') == expected


def test_real_pending_conflict_and_scoped_overwrite(local):
    client, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    f = folder / 'app.py'
    assert not edit(client, f'{files}/{fid}', json={'content': 'chat'}).json()['written_to_disk']
    assert client.get(files).json()[0]['disk_state'] == 'pending'
    assert not client.post(files + '/apply', json={'file_ids': []}).json()['applied']
    assert f.read_text() != 'chat'
    f.write_text('other')
    assert client.post(f'{files}/{fid}/reload-folder').status_code == 409
    assert client.get(f'{files}/{fid}').json()['content'] == 'chat'
    assert client.post(files + '/apply', json={'force': True}).status_code == 400
    def review():
        return client.post(files + '/apply', json={'file_ids':[fid]}).json()['conflicts'][0]['revision']
    def confirm(rev):
        return client.post(files + '/apply', json={'file_ids':[fid], 'force':True, 'revision':rev}).json()
    rev = review()
    f.write_text('third')
    assert not confirm(rev)['applied'] and f.read_text() == 'third'
    rev = review()
    edit(client, f'{files}/{fid}', json={'content': 'edited again'})
    assert not confirm(rev)['applied'] and f.read_text() == 'third'
    assert confirm(review())['applied'] and f.read_text() == 'edited again'
    assert client.get(files).json()[0]['disk_state'] == 'applied'


def test_created_path_collision_never_auto_overwrites(local):
    client, folder, sid, rid, files, stage = local
    original = (folder / 'app.py').read_text()
    assert client.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    r = client.post(files, json={'filename':'app.py', 'content':'unexpected', 'origin':'created'})
    assert r.is_success and (folder / 'app.py').read_text() == original
    assert client.get(files).json()[0]['disk_state'] == 'conflict'


def test_agent_reread_preserves_created_file_even_without_edited_bit(local):
    from services.repo_apply import stage_path
    client, folder, sid, rid, files, stage = local
    fid = client.post(files, json={'filename':'new.py', 'content':'unsaved', 'origin':'created'}).json()['id']
    (folder / 'new.py').write_text('external')
    result = stage_path(sid, 'user-a', rid, 'new.py')
    assert result['kept_edits'] and result['content'] == 'unsaved'
    assert client.get(f'{files}/{fid}').json()['content'] == 'unsaved'
    assert (folder / 'new.py').read_text() == 'external'


def test_agent_reread_uses_updated_disk_after_successful_save(local):
    from services.repo_apply import stage_path
    client, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    edit(client, f'{files}/{fid}', json={'content': 'saved'})
    assert save(client, files, fid)['applied']
    (folder / 'app.py').write_text('next release')
    result = stage_path(sid, 'user-a', rid, 'app.py')
    assert result['content'] == 'next release'
    assert client.get(f'{files}/{fid}').json()['content'] == 'next release'
    assert client.get(files).json()[0]['disk_state'] == 'applied'
    edit(client, f'{files}/{fid}', json={'content': 'unsaved'})
    (folder / 'app.py').write_text('a different release')
    result = stage_path(sid, 'user-a', rid, 'app.py')
    assert result['kept_edits'] and result['content'] == 'unsaved'
    assert result['base_sha'] == content_sha('next release')


def test_same_content_after_external_save_does_not_poison_next_edit(local):
    client, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    edit(client, f'{files}/{fid}', json={'content':'version two'})
    (folder / 'app.py').write_text('version two')
    assert client.get(files).json()[0]['disk_state'] == 'applied'
    edit(client, f'{files}/{fid}', json={'content':'version three'})
    assert client.get(files).json()[0]['disk_state'] == 'pending'


def test_force_uses_only_the_reviewed_revision_and_file(local):
    client, folder, sid, rid, files, stage = local
    ids = []
    for name in ['a.py', 'b.py']:
        path = folder / name
        path.write_text('original')
        fid = stage(name)
        ids.append(fid)
        edit(client, f'{files}/{fid}', json={'content': 'chat'})
        path.unlink()
    revision = client.get(files).json()[0]['disk_revision']
    for selected in [None, [], ids]:
        assert client.post(files + '/apply', json={'file_ids':selected, 'force':True, 'revision':revision}).status_code == 400
    assert not client.post(files + '/apply', json={'file_ids':[ids[1]], 'force':True, 'revision':revision}).json()['applied']
    assert client.post(files + '/apply', json={'file_ids':[ids[0]], 'force':True, 'revision':revision}).json()['applied']
    assert (folder / 'a.py').read_text() == 'chat' and not (folder / 'b.py').exists()


def test_reload_refuses_wrong_session_and_escaped_path(local, env):
    client, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    other = _open_session(env, 'other')[2]
    assert client.post(f'/api/chat/{other}/files/{fid}/reload-folder').status_code == 404
    (folder / 'app.py').unlink()
    (folder / 'app.py').symlink_to(folder.parent / 'other' / 'app.py')
    assert client.post(f'{files}/{fid}/reload-folder').status_code == 403
    assert client.get(files).json()[0]['disk_state'] == 'unavailable'


@pytest.mark.parametrize('method', ['reload', 'stage'])
@pytest.mark.parametrize('restore', [False, True])
def test_reversing_folder_refresh_never_reverts_disk(local, method, restore):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    url = f'{files}/{fid}'
    target = folder / 'app.py'
    old = target.read_text()
    target.write_text('external edit')
    if method == 'reload':
        assert c.post(url + '/reload-folder').is_success
    else:
        assert stage('app.py') == fid
    version = c.get(url + '/versions').json()[0]
    result = c.post(url + (f"/versions/{version['id']}/restore" if restore else '/undo')).json()
    assert result['disk'] == 'skipped' and result['content'] == old
    assert target.read_text() == 'external edit'
    assert c.get(files).json()[0]['disk_state'] == 'pending'


def test_stale_edit_after_reload_is_rejected_before_auto_save(local):
    c, folder, sid, rid, files, stage = local
    url = f"{files}/{stage('app.py')}"
    previous = c.get(url).json()
    assert c.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    target = folder / 'app.py'
    target.write_text('external edit')
    assert c.post(url + '/reload-folder').is_success
    for token in [previous['content_sha'], None]:
        assert c.put(url, json={'content': 'stale', 'expected_sha': token}).status_code == 409
    assert c.get(url).json()['content'] == target.read_text() == 'external edit'
    assert edit(c, url, {'content': 'reviewed'}).json()['written_to_disk']
    assert target.read_text() == 'reviewed'


def test_create_over_staged_file_and_bulk_import_preserve_work(local):
    from services.build_apply import apply_segment_result
    c, folder, sid, rid, files, stage = local
    url = f"{files}/{stage('app.py')}"
    original = (folder / 'app.py').read_text()
    edit(c, url, {'content': 'valuable'})
    assert c.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    item = {'filename': 'app.py', 'origin': 'created', 'content': 'replacement'}
    assert c.post(files, json=item).status_code == 409
    assert c.post(files, json={**item, 'content': 'valuable'}).is_success
    result = apply_segment_result(sid, {'new_files': [item]})
    assert result['failed'] and not result['created']
    assert c.get(url).json()['content'] == 'valuable'
    assert (folder / 'app.py').read_text() == original
    assert c.patch(f'/api/repositories/{rid}', json={'auto_apply': False}).is_success
    new = c.post(files, json={**item, 'filename': 'new.py'}).json()
    (folder / 'new.py').write_text('unrelated')
    assert c.post(files + '/import-folder', json={}).is_success
    assert c.get(f"{files}/{new['id']}").json()['content'] == 'replacement'


@pytest.mark.parametrize('source', ['upload', 'paste', 'github', 'github_app', 'github_tool'])
def test_other_imports_cannot_replace_folder_edits(local, source, monkeypatch):
    import base64
    from types import SimpleNamespace as NS
    from services.session_file_store import register_session_file
    c, folder, sid, rid, files, stage = local
    url = f"{files}/{stage('app.py')}"
    edit(c, url, {'content': 'only in chat'})
    remote = NS(name='app.py', content=base64.b64encode(b'other').decode(),
                decoded_content=b'other', encoding='base64', sha='abcd')
    repo = NS(get_contents=lambda *a, **kw: remote, default_branch='main')
    gh = NS(get_repo=lambda *_: repo)
    body = NS(owner='me', repo='test', session_id=sid, branch='main', paths=['other/app.py'])
    if source == 'upload':
        assert c.post(files, json={'filename':'app.py', 'content':'other'}).status_code == 409
    elif source == 'paste':
        assert register_session_file(sid, 'app.py', 'other') is None
    elif source == 'github':
        from routers.github import _fetch_and_store_file
        result, err = _fetch_and_store_file(repo, body.paths[0], body, None, {})
        assert result is None and 'folder' in err['error'].lower()
    elif source == 'github_app':
        from routers import github_app as app
        monkeypatch.setattr(app, '_get_user_id', lambda _: 'user-a')
        monkeypatch.setattr(app, '_find_installation_for_repo', lambda *_: 42)
        monkeypatch.setattr(app, '_client_for', lambda *_: gh)
        result = app.load_files(body, None)
        assert not result['loaded'] and 'folder' in result['errors'][0]['error'].lower()
    else:
        from services import github_context_tools as gct
        from services.github_natural_tag import fetch_and_register_github_file
        monkeypatch.setattr(gct, '_find_client_for_repo', lambda *_: (gh, {}, None))
        parsed = {'tool':'read_file', 'args':{'owner':'me', 'repo':'test', 'path':body.paths[0], 'ref':'main'}}
        assert fetch_and_register_github_file(parsed, 'user-a', sid) is None
    assert c.get(url).json()['content'] == 'only in chat'


def test_wrong_repository_cannot_stage_same_path(local, env):
    from services.repositories import repository_for_session
    c, folder, sid, rid, files, stage = local
    url = f"{files}/{stage('app.py')}"
    _, other, other_sid = _open_session(env, 'other')
    other_rid = repository_for_session(other_sid)['id']
    (other / 'app.py').write_text('different repo')
    assert c.post(f'/api/repositories/{other_rid}/stage', json={'session_id':sid,'path':'app.py'}).status_code == 409
    assert c.get(url).json()['content'] == (folder / 'app.py').read_text()


def test_revision_rejects_a_later_pending_edit(local):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    original = (folder / 'app.py').read_text()
    edit(c, f'{files}/{fid}', {'content':'first'})
    rev = c.get(files).json()[0]['disk_revision']
    edit(c, f'{files}/{fid}', {'content':'second'})
    result = c.post(files + '/apply', json={'file_ids':[fid], 'revisions':{fid:rev}}).json()
    assert result['conflicts'] and not result['applied']
    assert (folder / 'app.py').read_text() == original


def test_concurrent_chat_change_before_disk_reservation(local, monkeypatch):
    from services import repo_apply as ra
    from database import get_db_ctx
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    original = (folder / 'app.py').read_text()
    edit(c, f'{files}/{fid}', {'content': 'save me'})
    reserve = ra._save_snapshot
    def race(*args, **kwargs):
        with get_db_ctx() as conn:
            conn.execute('UPDATE session_files SET content = ? WHERE id = ?', ('later', fid))
            conn.commit()
        return reserve(*args, **kwargs)
    monkeypatch.setattr(ra, '_save_snapshot', race)
    out = ra.apply_files(sid, 'user-a', [fid])
    assert not out['applied'] and out['conflicts']
    assert (folder / 'app.py').read_text() == original
    row = c.get(f'{files}/{fid}').json()
    assert row['content'] == 'later' and row['base_sha'] == content_sha(original)


@pytest.mark.parametrize('timing', ['backup', 'exchange', 'publication_failure', 'fsync'])
def test_folder_race_or_failed_write_never_loses_the_other_copy(local, monkeypatch, timing):
    from services import folder_write as fw, surgical_editor as se
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    target = folder / 'app.py'
    old = target.read_text()
    edit(c, f'{files}/{fid}', {'content':'chat revision'})
    exchange = fw._exchange
    def race(left, right):
        monkeypatch.setattr(fw, '_exchange', exchange)
        target.write_text('other editor')
        exchange(left, right)
    def fail(*_):
        raise OSError('disk full')
    if timing == 'backup':
        def concurrent_backup(_):
            target.write_text('other editor')
        monkeypatch.setattr(se, '_backup_file', concurrent_backup)
    elif timing == 'fsync':
        monkeypatch.setattr(fw.os, 'fsync', fail)
    else:
        monkeypatch.setattr(fw, '_exchange', race if timing == 'exchange' else fail)
    out = save(c, files, fid)
    assert out['conflicts'] and not out['applied']
    assert target.read_text() == ('other editor' if timing in ('backup', 'exchange') else old)
    row = c.get(f'{files}/{fid}').json()
    assert row['content'] == 'chat revision' and row['base_sha'] == content_sha(old)
    assert not list(folder.glob('.sai-save-*'))


def test_atomic_publish_preserves_executable_mode_and_distinct_line_endings(local):
    c, folder, sid, rid, files, stage = local
    target = folder / 'app.py'
    target.write_bytes(b'old\r\n')
    target.chmod(0o755)
    fid = stage('app.py')
    assert c.get(f'{files}/{fid}').json()['content'] == 'old\r\n'
    edit(c, f'{files}/{fid}', {'content':'new\r\n'})
    assert save(c, files, fid)['applied']
    assert target.read_bytes() == b'new\r\n' and target.stat().st_mode & 0o777 == 0o755
    target.write_bytes(b'new\n')
    assert c.get(files).json()[0]['disk_state'] == 'outdated'


@pytest.mark.parametrize('bad', [b'\x00not text', b'\xff'])
def test_undecodable_disk_is_never_an_overwrite_option(local, bad):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    edit(c, f'{files}/{fid}', {'content':'pending'})
    (folder / 'app.py').write_bytes(bad)
    assert c.get(files).json()[0]['disk_state'] == 'unavailable'
    assert not c.post(files + '/apply', json={'file_ids':[fid]}).json()['applied']
    assert (folder / 'app.py').read_bytes() == bad


@pytest.mark.parametrize('target', ['correct', 'wrong_id', 'deleted_id', 'wrong_binding', 'changed_during_build'])
def test_build_matches_folder_file_identity_and_revision(local, monkeypatch, target):
    from test_build_apply import _change
    from services.build_apply import apply_segment_result
    from routers import session_files as sf
    c, folder, sid, rid, files, stage = local
    assert c.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    old, new = 'export const A = 1', 'export const A = 9'
    for name in ('a.ts', 'b.ts'):
        (folder / name).write_text(old + '\n')
    fid, other = stage('a.ts'), stage('b.ts')
    ref = {'wrong_id': other, 'deleted_id': 'deleted'}.get(target, fid)
    if target == 'wrong_binding':
        from database import get_db_ctx
        with get_db_ctx() as conn:
            conn.execute('UPDATE session_files SET repo_path = ? WHERE id = ?', ('b.ts', fid))
            conn.commit()
    if target == 'changed_during_build':
        update = sf._update_session_file_impl
        def race(*args, **kwargs):
            monkeypatch.setattr(sf, '_update_session_file_impl', update)
            (folder / 'a.ts').write_text('external edit')
            stage('a.ts')
            return update(*args, **kwargs)
        monkeypatch.setattr(sf, '_update_session_file_impl', race)
    result = apply_segment_result(sid, {'changes_by_file': {'a.ts': {
        'filename':'a.ts', 'file_id':ref, 'changes':[_change('id', 'A', old, new)]}}})
    if target == 'correct':
        assert result['applied_ids'] == ['id'] and not result['failed']
        assert (folder / 'a.ts').read_text().strip() == new
    else:
        assert not result['applied_ids'] and result['failed']
        assert (folder / 'a.ts').read_text().strip() == ('external edit' if target == 'changed_during_build' else old)
    assert (folder / 'b.ts').read_text().strip() == old
    assert c.get(f'{files}/{other}').json()['content'].strip() == old
    assert c.get(f'{files}/{fid}').json()['content'].strip() == (folder / 'a.ts').read_text().strip()


def test_new_file_respects_normal_creation_permissions(local):
    c, folder, sid, rid, files, stage = local
    reference = folder / 'reference.py'
    reference.write_text('reference')
    fid = c.post(files, json={'origin':'created', 'filename':'new.py', 'content':'new'}).json()['id']
    assert save(c, files, fid)['applied']
    assert (folder / 'new.py').stat().st_mode & 0o777 == reference.stat().st_mode & 0o777


def test_wrong_binding_never_writes_another_path(local):
    from database import get_db_ctx
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    old = (folder / 'app.py').read_text()
    (folder / 'other.py').write_text(old)
    edit(c, f'{files}/{fid}', {'content':'changed'})
    with get_db_ctx() as conn:
        conn.execute('UPDATE session_files SET repo_path = ? WHERE id = ?', ('other.py', fid))
        conn.commit()
    assert c.get(files).json()[0]['disk_state'] == 'unavailable'
    assert not c.post(files + '/apply', json={'file_ids':[fid]}).json()['applied']
    assert (folder / 'other.py').read_text() == old


def test_missing_file_race_never_overwrites_newly_arrived_file(local, monkeypatch):
    from services import folder_write as fw
    c, folder, sid, rid, files, stage = local
    fid = c.post(files, json={'origin':'created', 'filename':'brand.py', 'content':'ours'}).json()['id']
    link = fw.os.link
    def race(src, dst):
        dst.write_text('created by another editor')
        return link(src, dst)
    monkeypatch.setattr(fw.os, 'link', race)
    result = save(c, files, fid)
    assert not result['applied'] and result['conflicts']
    assert (folder / 'brand.py').read_text() == 'created by another editor'
    assert c.get(files).json()[0]['disk_state'] == 'conflict'


def test_local_status_reads_do_not_create_history_or_mutate_either_copy(local):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    url = f'{files}/{fid}'
    row = c.get(url).json()
    (folder / 'app.py').write_text('folder only')
    for _ in range(3):
        assert c.get(files).json()[0]['disk_state'] == 'outdated'
    assert c.get(url).json() == row and c.get(url + '/versions').json() == []
    assert (folder / 'app.py').read_text() == 'folder only'


def test_auto_apply_and_undo_after_genuine_edit(local):
    c, folder, sid, rid, files, stage = local
    url = f"{files}/{stage('app.py')}"
    target = folder / 'app.py'
    old = target.read_text()
    assert c.patch(f'/api/repositories/{rid}', json={'auto_apply': True}).is_success
    assert edit(c, url, {'content':'new'}).json()['written_to_disk']
    assert c.post(url + '/undo').json()['disk'] == 'written'
    assert target.read_text() == old and c.get(files).json()[0]['disk_state'] == 'applied'


@pytest.mark.parametrize('endpoint', ['apply', 'apply-all'])
def test_preview_and_failed_save_never_mark_an_edit_applied(local, endpoint):
    from test_build_apply import _change
    from routers import surgical
    from database import get_db_ctx
    c, folder, sid, rid, files, stage = local
    c.app.include_router(surgical.router, prefix='/api/surgical')
    old, new = 'export const A = 1', 'export const A = 9'
    path = folder / 'a.ts'
    path.write_text(old + '\n')
    url = f"{files}/{stage('a.ts')}"
    current = c.get(url).json()
    change = _change('proposal', 'A', old, new)
    def compute():
        response = c.post('/api/surgical/' + endpoint, json={
            'session_id':sid, 'file_path':'a.ts', 'file_content':current['content'],
            'change_id':'proposal', 'changes':[change], 'preview_only':True,
        })
        assert response.is_success, response.text
        return response.json()['modified_content']
    def history():
        with get_db_ctx() as conn:
            return conn.execute('SELECT COUNT(*) FROM change_history WHERE id = ? AND applied = 1', ('proposal',)).fetchone()[0]
    text = compute()
    assert text.strip() == new
    assert not surgical._recorded_ids(sid) and not history()
    payload = {'content':text, 'applied_ids':['proposal'], 'expected_sha':'stale'}
    if endpoint == 'apply':
        payload['single_change'] = change
    assert c.put(url, json=payload).status_code == 409
    assert c.get(url).json()['content'] == path.read_text() == current['content']
    assert not surgical._recorded_ids(sid) and not history()
    assert compute() == text
    assert c.put(url, json={**payload,'expected_sha':current['content_sha']}).is_success
    assert surgical._recorded_ids(sid) == {'proposal'}
    assert history() == int(endpoint == 'apply')
    assert c.get(url).json()['content'] == text and path.read_text() == current['content']
    assert c.get(files).json()[0]['disk_state'] == 'pending'


def test_folder_root_redirected_after_open_is_not_a_save_destination(local):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    old = (folder / 'app.py').read_text()
    edit(c, f'{files}/{fid}', {'content':'chat edit'})
    folder.rename(folder.parent / 'original')
    other = folder.parent / 'distinct'
    other.mkdir()
    (other / 'app.py').write_text(old)
    folder.symlink_to(other, target_is_directory=True)
    assert not c.post(files + '/apply', json={'file_ids':[fid]}).json()['applied']
    assert (other / 'app.py').read_text() == old
    assert c.get(files).json()[0]['disk_state'] == 'unavailable'


def test_unlinked_plan_cannot_import_another_folder(local):
    from database import get_db_ctx
    from services.repo_apply import stage_planned_files
    from services.repositories import repository_for_session
    c, folder, sid, rid, files, stage = local
    repo = repository_for_session(sid)
    with get_db_ctx() as conn:
        conn.execute('UPDATE chat_sessions SET repository_id = NULL WHERE id = ?', (sid,))
        conn.commit()
    assert stage_planned_files(sid, 'user-a', repo, ['app.py']) == []
    assert c.get(files).json() == []


def test_bulk_import_does_not_bind_an_unrelated_chat_attachment(local):
    c, folder, sid, rid, files, stage = local
    fid = c.post(files, json={'filename':'app.py', 'content':'a separate upload'}).json()['id']
    assert c.post(files + '/import-folder', json={}).is_success
    row = c.get(f'{files}/{fid}').json()
    assert not row['repo_path'] and row['content'] == 'a separate upload'


def test_same_text_does_not_convert_an_uploaded_attachment_to_a_disk_target(local):
    c, folder, sid, rid, files, stage = local
    fid = c.post(files, json={'filename':'app.py', 'content':(folder / 'app.py').read_text()}).json()['id']
    result = c.post(f'/api/repositories/{rid}/stage', json={'session_id':sid, 'path':'app.py'})
    assert result.status_code == 409
    assert not c.get(f'{files}/{fid}').json()['repo_path']


def test_protected_metadata_is_preserved_or_save_is_refused(local):
    import os
    if not hasattr(os, 'setxattr'):
        pytest.skip('Python xattr API unavailable')
    c, folder, sid, rid, files, stage = local
    target = folder / 'app.py'
    os.setxattr(target, 'user.sai-test', b'keep')
    fid = stage('app.py')
    edit(c, f'{files}/{fid}', {'content':'new'})
    assert save(c, files, fid)['applied']
    assert os.getxattr(target, 'user.sai-test') == b'keep'


def save(c, files, fid):
    rev = next(r['disk_revision'] for r in c.get(files).json() if r['id'] == fid)
    return c.post(files + '/apply', json={'file_ids':[fid], 'revisions':{fid:rev}}).json()


def test_manual_save_requires_the_actual_selection_and_revision(local):
    c, folder, sid, rid, files, stage = local
    target = folder / 'app.py'
    old = target.read_bytes()
    fid = stage('app.py')
    edit(c, f'{files}/{fid}', {'content':'new draft'})
    for payload in ({}, {'file_ids':[fid]}, {'file_ids':[fid], 'revisions':{}}):
        result = c.post(files + '/apply', json=payload)
        assert not result.is_success or not result.json()['applied']
        assert target.read_bytes() == old
    assert save(c, files, fid)['applied']


def test_rapid_saves_keep_both_backups(local, monkeypatch):
    from datetime import datetime
    from services import surgical_editor as se
    class Clock(datetime):
        @classmethod
        def now(cls):
            return datetime(2026, 1, 1)
    monkeypatch.setattr(se, 'datetime', Clock)
    c, folder, sid, rid, files, stage = local
    target = folder / 'app.py'
    old = target.read_text()
    fid = stage('app.py')
    for text in ('first', 'second'):
        edit(c, f'{files}/{fid}', {'content':text})
        assert save(c, files, fid)['applied']
    assert {f.read_text() for f in (folder / '.surgicalai_backups').glob('app.py.*.bak')} == {old, 'first'}


@pytest.mark.parametrize('failure', ['backup', 'metadata', 'exchange'])
def test_refused_publish_keeps_draft_disk_and_baseline(local, monkeypatch, failure):
    from services import folder_write as fw, surgical_editor as se
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    url = f'{files}/{fid}'
    target = folder / 'app.py'
    old = target.read_text()
    edit(c, url, {'content': 'draft'})
    def fail(*args):
        raise OSError('not supported')
    if failure == 'backup':
        monkeypatch.setattr(se, '_backup_file', fail)
    else:
        monkeypatch.setattr(fw, '_preserve_metadata' if failure == 'metadata' else '_exchange', fail)
    result = save(c, files, fid)
    assert not result['applied'] and result['conflicts']
    assert target.read_text() == old and not list(folder.glob('.sai-save-*'))
    row = c.get(url).json()
    assert row['content'] == 'draft' and row['base_sha'] == content_sha(old)


def test_late_write_to_the_displaced_inode_is_recoverable(local, monkeypatch):
    from services import folder_write as fw
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    target = folder / 'app.py'
    edit(c, f'{files}/{fid}', {'content':'our edit'})
    original_sync = fw._sync_directory
    with target.open('r+') as external:
        def sync(parent):
            if parent == folder:
                external.write('external edit')
                external.truncate()
                external.flush()
            original_sync(parent)
        monkeypatch.setattr(fw, '_sync_directory', sync)
        result = save(c, files, fid)
    assert not result['applied'] and result['conflicts']
    assert target.read_text() == 'our edit'
    assert [p.read_text() for p in folder.glob('.sai-save-*')] == ['external edit']


def test_getting_new_metadata_does_not_acknowledge_an_unapplied_edit(local):
    c, folder, sid, rid, files, stage = local
    fid = stage('app.py')
    edit(c, f'{files}/{fid}', {'content': 'chat only'})
    original = (folder / 'app.py').read_bytes()
    assert c.get(files).json()[0]['disk_state'] == 'pending'
    assert c.get(files).json()[0]['disk_state'] == 'pending'
    assert (folder / 'app.py').read_bytes() == original
