"""Publish scope tests use an isolated local repository and bare origin only."""
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import git_cli, release_candidate  # noqa: E402


COMMAND = 'git publish --branch feature --message "release" --title "Release"'


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, text=True, check=True,
                          capture_output=True).stdout.strip()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_AGENT_ALLOW_FILE_REMOTE', '1')
    root = tmp_path / 'work'
    root.mkdir()
    git(tmp_path, 'init', '--bare', '-b', 'main', 'remote.git')
    git(root, 'init', '-b', 'main')
    git(root, 'config', 'user.name', 'Test')
    git(root, 'config', 'user.email', 'test@example.com')
    (root / 'version').write_text('1')
    git(root, 'add', 'version')
    git(root, 'commit', '-m', 'base')
    git(root, 'remote', 'add', 'origin', str(tmp_path / 'remote.git'))
    git(root, 'push', 'origin', 'main')
    (root / 'version').write_text('2')
    return root


def preview(root):
    return git_cli._publish_candidate(str(root), COMMAND, 'main', '', '', None)


def publish(root, candidate, **kwargs):
    return git_cli.run_publish(COMMAND, root=str(root), default_branch='main',
                               candidate=candidate, **kwargs)


def unchanged(root):
    assert git(root, 'rev-parse', 'HEAD') == git(root, 'rev-parse', 'main')
    assert not git(root.parent / 'remote.git', 'branch', '--list', 'feature')


@pytest.mark.parametrize('drift', ['bytes', 'extra', 'mode', 'stage', 'switch', 'pushurl', 'rename'])
def test_revalidate_before_switch(folder, drift):
    candidate = preview(folder)
    file = folder / 'version'
    if drift == 'bytes':
        file.write_text('3')
    elif drift == 'extra':
        (folder / 'unrelated').write_text('local only')
    elif drift == 'mode':
        file.chmod(0o755)
    elif drift == 'stage':
        git(folder, 'add', 'version')
    elif drift == 'switch':
        git(folder, 'switch', '-c', 'other')
    elif drift == 'pushurl':
        git(folder, 'remote', 'set-url', '--push', 'origin', str(folder.parent / 'other.git'))
    else:
        file.rename(folder / 'renamed')
    before = git(folder, 'status', '--porcelain')
    result = publish(folder, candidate)
    assert result['exit_code'] and result['stop']
    assert git(folder, 'status', '--porcelain') == before
    assert not git(folder, 'branch', '--list', 'feature')
    unchanged(folder)


@pytest.mark.parametrize('name', ['version', 'unrelated'])
def test_mixed_staging_requires_review(folder, name):
    (folder / name).write_text('selected')
    git(folder, 'add', name)
    (folder / 'version').write_text('newer')
    with pytest.raises(release_candidate.CandidateError, match='Staged'):
        preview(folder)
    assert git(folder, 'show', ':' + name) == 'selected'
    assert (folder / 'version').read_text() == 'newer'


def test_clean_commit_and_literal_rename_deletion(folder):
    path = ':(glob)* -> new\nname'
    (folder / 'version').rename(folder / path)
    candidate = preview(folder)
    assert f'Add: {path!r}' in candidate.summary() and "Delete: 'version'" in candidate.summary()
    first = publish(folder, candidate)
    sha = git(folder, 'rev-parse', 'HEAD')
    assert first['commit'] == sha and not first['exit_code'], first
    assert git(folder.parent / 'remote.git', 'show', f'feature:{path}') == '2'
    assert not git(folder, 'status', '--porcelain')
    assert publish(folder, candidate)['exit_code']
    fresh = preview(folder)
    second = publish(folder, fresh)
    assert second['commit'] == sha and not second['exit_code'], second
    assert second['steps'][1]['skipped']
    assert 'already used' in publish(folder, fresh)['stderr']


def test_drift_during_private_staging_preserves_index(folder, monkeypatch):
    real = release_candidate._git

    def race(root, env, *args):
        if args[0] == 'add':
            (folder / 'version').write_text('later')
        return real(root, env, *args)

    monkeypatch.setattr(release_candidate, '_git', race)
    result = publish(folder, preview(folder))
    assert result['exit_code'] and result['stop']
    assert (folder / 'version').read_text() == 'later'
    assert git(folder, 'show', ':version') == '1'
    assert not (folder / '.git/index.lock').exists()
    unchanged(folder)


def test_drift_after_commit_stops_before_push(folder):
    def race(step):
        if step['name'] == 'commit':
            (folder / 'version').write_text('later')

    result = publish(folder, preview(folder), on_step=race)
    assert result['exit_code'] and result['stop']
    assert result['commit'] == git(folder, 'rev-parse', 'HEAD')
    assert git(folder, 'show', 'HEAD:version') == '2'
    assert (folder / 'version').read_text() == 'later'
    assert not git(folder.parent / 'remote.git', 'branch', '--list', 'feature')


def test_two_publishers_cannot_enter_same_worktree(folder):
    a, b = preview(folder), preview(folder)
    env = git_cli.build_child_env(str(folder))
    try:
        with a.writer(str(folder), env, a.context, COMMAND, 'main'):
            other = publish(folder, b)
            assert other['exit_code'] and 'lock' in other['stderr']
    finally:
        git_cli._cleanup_env(env)
    unchanged(folder)


def test_large_scope_is_complete_or_refused(folder):
    for index in range(255):
        (folder / f'item {index:03d}').write_text('ok')
    summary = preview(folder).summary()
    assert summary.count('Add:') == 255 and "Modify: 'version'" in summary
    (folder / 'too many').write_text('extra')
    with pytest.raises(release_candidate.CandidateError, match='Too many changes'):
        preview(folder)
    unchanged(folder)


def test_same_size_edit_at_index_timestamp(folder):
    import os
    git(folder, 'config', 'core.checkStat', 'minimal')
    git(folder, 'config', 'core.trustctime', 'false')
    path = folder / 'version'
    path.write_text('1')
    stamp = 1700000000
    os.utime(path, (stamp, stamp))
    git(folder, 'update-index', '--refresh')
    git(folder, 'switch', '-c', 'feature')
    path.write_text('2')
    os.utime(path, (stamp, stamp))
    os.utime(folder / '.git/index', (stamp, stamp))
    candidate = preview(folder)
    assert [item.path for item in candidate.changes] == ['version']
    result = publish(folder, candidate)
    assert result['commit'] == git(folder, 'rev-parse', 'HEAD'), result
    assert git(folder, 'show', 'HEAD:version') == '2'


def test_rejected_hook_cannot_stage_user_work_in_real_index(folder):
    git(folder, 'switch', '-c', 'feature')
    index = folder / '.git/index'
    hook = folder / '.git/hooks/pre-commit'
    hook.write_text('#!/bin/sh\nprintf "from hook" > hook-work\ngit add -- hook-work || exit 2\nexit 1\n')
    hook.chmod(0o755)
    candidate = preview(folder)
    before = index.read_bytes()
    result = publish(folder, candidate)
    assert result['exit_code'] and result['stop']
    assert index.read_bytes() == before
    assert not (folder / '.git/index.lock').exists()
    assert (folder / 'hook-work').read_text() == 'from hook'
    assert (folder / 'version').read_text() == '2'
    assert git(folder, 'show', ':version') == '1'
    assert git(folder, 'diff', '--cached', '--name-only') == ''
    unchanged(folder)


@pytest.mark.parametrize('action', ['edit', 'approve', 'reject'])
def test_card_does_not_authorize_a_different_scope(folder, monkeypatch, action):
    repo = {'user_id': 'u', 'root_path': str(folder), 'default_branch': 'main'}
    monkeypatch.setattr(git_cli, '_repo_for', lambda *a: (repo, ''))

    async def decide(*args, **kwargs):
        if action == 'approve':
            (folder / 'unrelated').write_text('private work')
        return {'action': action, 'command': COMMAND.replace('feature', 'different')}

    monkeypatch.setattr(git_cli, 'wait_git_decision', decide)

    async def run():
        return [event async for event in git_cli.resolve_git_call(
            COMMAND, 'edit', 0, asyncio.Queue(), user_id='u', session_id='s', timeout=2,
        )]

    events = asyncio.run(run())
    card = next(e for e in events if e['type'] == 'git_approval_needed')
    assert 'version' in card['summary']
    assert not events[-1].get('ok')
    assert git(folder, 'branch', '--show-current') == 'main'
    unchanged(folder)
