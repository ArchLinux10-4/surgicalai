"""No live calls: the transport is a bare origin or a strict GitHub double."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import subprocess

import pytest
from services import git_cli as git

SHA = 'a' * 40
OTHER = 'b' * 40
BRANCH = 'release/sidebar'


def pr(number=1, branch=BRANCH, sha=SHA, base='main', owner='org', state='open'):
    return NS(number=number, html_url=f'https://github.com/org/project/pull/{number}',
              title='Test', state=state, merged=False,
              head=NS(ref=branch, sha=sha, repo=NS(full_name=owner + '/project')),
              base=NS(ref=base, repo=NS(full_name='org/project')))


def github(*pulls):
    repo = Mock(full_name='org/project')
    repo.get_pulls.return_value = list(pulls)
    repo.get_branch.return_value = NS(name=BRANCH, commit=NS(sha=SHA))
    repo.get_pull.side_effect = lambda n: next(p for p in pulls if p.number == n)
    return repo


def test_head_filter_applied_before_limit(monkeypatch):
    repo = github(pr(1, 'wrong'), pr(2, owner='fork'), pr(3, base='other'), pr(4))
    monkeypatch.setattr(git, '_github_coords', lambda *a: ('org','project'))
    monkeypatch.setattr(git, '_origin_url', lambda *a: 'https://github.com/org/project.git')
    monkeypatch.setattr(git, 'remote_allowed', lambda *a: None)
    monkeypatch.setattr(git, 'open_github_repo', lambda *a: (repo, {}, '', ''))
    cmd = git.classify('gh pr list --head release/sidebar --base main --state all --limit 1')
    result = git._run_gh(cmd, '', 'user', {}, BRANCH, 'main')
    assert result['stdout'].startswith('#4 '), result
    repo.get_pulls.assert_called_once_with(state='all',head='org:release/sidebar',base='main')


@pytest.mark.parametrize('local,remote', [('',SHA),(SHA,''),(SHA[:7], SHA),(SHA,OTHER)])
def test_unverified_pr_is_not_success(local, remote):
    assert not git._verify_pr(github(pr(sha=remote)), 1, local)[0]


def test_read_only_status():
    for mode in ('ask','plan','edit','agent'):
        state = git.begin_git_call('git release-status', mode, 0)
        assert state['run'] and state['level'] == 'read'
    assert git.classify('git release-status other')['note']


def test_exit_zero_without_confirmation_is_not_success(monkeypatch):
    monkeypatch.setattr(git, '_run_argv', lambda *a: (0,'Everything up-to-date',''))
    monkeypatch.setattr(git, '_verify_push', lambda *a,**k: (False,'unconfirmed'))
    assert not git._publish_push('.',BRANCH,{},'','org','project')['ok']


def test_actual_push_lost_reply(tmp_path, monkeypatch):
    work = tmp_path / 'work'; work.mkdir(); origin = tmp_path / 'origin.git'
    def run(*args):
        return subprocess.check_output(['git','-C',str(work),*args],text=True).strip()
    run('init','-q','-b',BRANCH); run('init','--bare','-q',str(origin))
    run('remote','add','origin',str(origin))
    run('-c','user.name=Test','-c','user.email=test@example.com','commit','--allow-empty','-qm','candidate')
    sha = run('rev-parse','HEAD'); real = git._run_argv; pushes = []
    def lose_reply(argv, *args):
        result = real(argv,*args)
        if 'push' in argv:
            assert result[0] == 0, result
            pushes.append(argv)
            return 1, '', 'curl 16 Error in the HTTP2 framing layer\nEverything up-to-date'
        return result
    monkeypatch.setattr(git,'_run_argv',lose_reply)
    result = git._publish_push(str(work), BRANCH, git._plain_env(), '', 'org','project')
    assert result['ok'] and result['verified'] and len(pushes)==1
    assert run('ls-remote','origin','refs/heads/'+BRANCH).split()[0] == sha


def test_confirmed_push_does_not_write_twice(monkeypatch):
    monkeypatch.setattr(git, '_run_argv', lambda *a: pytest.fail('unexpected second push'))
    step = git._publish_push('.', BRANCH, {}, '', 'org', 'project', expected_sha=SHA, gh_repo=github())
    assert step['skipped'] and step['verified']


@pytest.mark.parametrize('failure', ['lost', 'unknown', 'changed', 'wrong-base', 'closed', 'existing', 'multiple'])
def test_reconcile_pr_without_reposting(failure):
    from services.release_recovery import ensure_pr
    repo = github()
    pulls = []
    repo.get_pulls.side_effect = lambda **q: [p for p in pulls if p.state == q['state']]
    if failure == 'changed': repo.get_branch.return_value.commit.sha = OTHER
    if failure == 'wrong-base': pulls.append(pr(base='other'))
    if failure == 'closed': pulls.append(pr(state='closed'))
    if failure == 'existing': pulls.append(pr())
    if failure == 'multiple': pulls.extend([pr(),pr(2)])
    def post(**kwargs):
        if failure == 'lost': pulls.append(pr())
        raise TimeoutError('no reply')
    repo.create_pull.side_effect = post
    def attempt(): return ensure_pr(repo, BRANCH, 'main', SHA, 'test', '', False, lambda: None)
    if failure in ('existing','lost'):
        assert attempt() == 1
    else:
        with pytest.raises(RuntimeError): attempt()
    assert repo.create_pull.call_count == int(failure in ('lost','unknown'))


def test_read_status_requires_current_authorized_candidate(monkeypatch):
    from services.release_recovery import status
    gh = github(pr()); opened = Mock(return_value=(gh, {}, '', ''))
    monkeypatch.setattr(git, 'open_github_repo', opened)
    monkeypatch.setattr(git, '_git', lambda *a: (0,SHA,''))
    monkeypatch.setattr(git, '_head_branch', lambda *a: BRANCH)
    monkeypatch.setattr(git, '_origin_url', lambda *a: 'https://github.com/org/project.git')
    monkeypatch.setattr(git, 'git_agent_tools_enabled', lambda: True)
    monkeypatch.setattr('services.offline.offline_client.is_offline_mode_enabled', lambda: True)
    gh.default_branch = 'main'
    repo = {'github_owner':'org','github_repo':'project'}
    def check(commit=SHA): return status('.', 'u', repo, BRANCH, commit)
    assert not check()['ok']
    monkeypatch.setattr('services.offline.offline_client.is_offline_mode_enabled', lambda: False)
    assert not check(OTHER)['ok'] and not check(SHA[:7])['ok']
    opened.assert_not_called()
    result = check()
    assert result['ok'] and 'PR #1' in result['detail']
    gh.default_branch = 'other'
    assert not check()['ok']
    gh.default_branch = 'main'
    gh.get_branch.return_value.commit.sha = OTHER
    assert not check()['ok']
    gh.get_branch.side_effect = TimeoutError('private details')
    assert 'private details' not in check()['detail'] and not check()['ok']
    gh.create_pull.assert_not_called()


@pytest.mark.parametrize('family', ['claude','gpt','grok'])
def test_git_receipt_after_complete_sentence(monkeypatch, family):
    import asyncio
    from tests import loop_harness as h
    async def failed(*a, **kw):
        yield dict(type='git_done', run=True, ok=False, command='git fetch origin',
                   note='git exit 128', detail='connection failed', out={'exit_code':128})
    monkeypatch.setattr(git,'resolve_git_call',failed)
    monkeypatch.setattr(git,'git_agent_tools_enabled',lambda:True)
    monkeypatch.setattr('services.repo_tools.session_repo', lambda sid: {'name':'project', 'root_path':'/tmp/project','default_branch':'main'})
    sentence = 'Do not run the Mac publishing script until the merge is verified.'
    if family == 'claude':
        rounds = [h.tool_turn('', '<git_cli>', 'git fetch origin', '</git_cli>'), h._text_events(sentence)]
    else:
        call = h._TCDelta(0,id='call_git',name='git_cli',arguments='{"command":"git fetch origin"}')
        rounds = [[h._OAIChunk(h._OAIDelta(tool_calls=[call])),h._OAIChunk(h._OAIDelta(),finish_reason='tool_calls')], h.oai_text_round(sentence)]
    logs = []
    _, events = asyncio.run(h._run(monkeypatch, 'Check the Git status', rounds, family=family, logs=logs))
    text = h._tokens(events)
    assert sentence in text and text.index(sentence) < text.index('**Git result**'), text
    assert text.count('**Git result**') == 1
    assert any(e == 'agent_tool_dispatch_end' and not d['ok'] and d['exit_code'] == 128 for e,d in logs)
