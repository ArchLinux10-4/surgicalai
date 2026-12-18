"""Exercise the post-Apply boundary with SQLite, actual disk edits and disposable Git."""
from contextlib import nullcontext
import json
import sqlite3
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from services import release_review as rr
from services import git_cli as cli
from tests.test_release_candidate import folder, git


@pytest.fixture
def turn(folder, monkeypatch):
    db = sqlite3.connect(':memory:')
    db.executescript('''CREATE TABLE chat_messages(id,role,content,session_id,created_at);
        CREATE TABLE session_files(id,content,base_sha,session_id,repo_path);
        CREATE TABLE applied_changes(session_id,change_id);
        INSERT INTO applied_changes VALUES ('s','change');
        INSERT INTO chat_messages VALUES ('request','user','Open a PR','s',1);''')
    result = {'changes_by_file':{'version':{'file_id':'file','changes':[{'id':'change'}]}}}
    db.execute("INSERT INTO chat_messages VALUES ('answer','assistant',?,'s',2)",
               ('__NATURAL_AND_RESULT__:'+json.dumps({'result':result}),))
    db.execute("INSERT INTO session_files VALUES ('file','2',?,'s','version')",(rr.content_sha('2'),))
    repo = dict(root_path=str(folder), user_id='u', default_branch='main', github_owner='org', github_repo='project')
    monkeypatch.setattr(rr, 'get_db_ctx', lambda: nullcontext(db))
    monkeypatch.setattr(rr, '_busy', lambda *a: False)
    monkeypatch.setattr(rr, 'is_offline_mode_enabled', lambda:False)
    monkeypatch.setattr(cli, 'git_agent_tools_enabled', lambda:True)
    monkeypatch.setattr(cli, '_repo_for', lambda *a:(repo,''))
    data = dict(request_id='request', answer_id='answer', paths=['version'], title='Update version',
                branch='feature', source='main', body='For review')
    yield folder, db, data
    db.close()


def test_review_then_one_confirm_only(turn, monkeypatch):
    root, db, data = turn
    (root/'sidebar').write_text('earlier edit')
    result = rr.review('s','u',data)
    assert result['ok'] and 'outside this edit' in result['detail'] and 'sidebar' in result['detail'], result
    assert git(root,'branch','--show-current') == 'main'
    assert not rr.confirm('s','other',result['token'])['ok']
    assert not rr.confirm('other','u',result['token'])['ok']
    # A bare local remote proves the push but cannot prove PR creation.
    out = rr.confirm('s','u',result['token'])
    assert not out['ok'] and out['commit'] == git(root.parent/'remote.git','rev-parse','feature'), out
    assert not rr.confirm('s','u',result['token'])['ok']
    assert git(root,'rev-list','--count','HEAD') == '2'


@pytest.mark.parametrize('case',['partial','undo','new_turn','offline','busy','extra','changed','branch','expired','restart','replaced'])
def test_no_stale_continuation(turn,monkeypatch,case):
    root, db, data = turn
    preview = rr.review('s','u',data)
    assert preview['ok'], preview
    if case == 'partial': db.execute('DELETE FROM applied_changes')
    if case == 'undo': db.execute("UPDATE session_files SET content='1'")
    if case == 'new_turn': db.execute("INSERT INTO chat_messages VALUES ('user2','user','Cancel','s',3)")
    if case == 'offline': monkeypatch.setattr(rr,'is_offline_mode_enabled',lambda:True)
    if case == 'busy': monkeypatch.setattr(rr,'_busy',lambda *a:True)
    if case == 'extra': (root/'other').write_text('not approved')
    if case == 'changed': (root/'version').write_text('3')
    if case == 'branch': git(root,'switch','-c','other')
    if case == 'expired': monkeypatch.setattr(rr,'time', NS(monotonic=lambda:float('inf')))
    if case == 'restart': rr._pending.clear()
    if case == 'replaced': assert rr.review('s','u',data)['ok']
    assert not rr.confirm('s','u',preview['token'])['ok']
    assert git(root,'rev-list','--count','HEAD') == '1'
    assert not git(root.parent/'remote.git','branch','--list','feature')


def test_incomplete_apply_cannot_get_review(turn):
    root,db,data = turn
    db.execute('DELETE FROM applied_changes')
    assert not rr.review('s','u',data)['ok']


def test_apply_to_verified_pr_loses_both_replies(turn, monkeypatch):
    root, db, data = turn
    bare = root.parent / 'remote.git'
    git(root, 'remote', 'set-url', 'origin', 'https://github.com/org/project.git')
    gh = Mock(full_name='org/project', default_branch='main')
    pulls, pushes = [], []
    gh.get_pulls.side_effect = lambda **kw: [p for p in pulls if p.state == kw['state']]
    gh.get_pull.side_effect = lambda n: next(p for p in pulls if p.number == n)

    def branch(name):
        if not git(bare, 'branch','--list',name):
            raise LookupError()
        return NS(name=name,commit=NS(sha=git(bare,'rev-parse',name)))

    def create(**kwargs):
        from tests.test_release_recovery import pr
        pulls.append(pr(branch=kwargs['head'],sha=branch(kwargs['head']).commit.sha))
        raise TimeoutError('lost acknowledgement')

    gh.get_branch.side_effect = branch
    gh.create_pull.side_effect = create
    monkeypatch.setattr(cli,'git_readiness',lambda *a: {'ok':True,'checks':[]})
    monkeypatch.setattr(cli,'open_github_repo',lambda *a: (gh,{'permission_tier':'read_write'},'test',''))
    real = cli._run_argv

    def transport(argv, cwd, env, timeout):
        if argv[1] not in ('push','ls-remote'):
            return real(argv,cwd,env,timeout)
        assert 'origin' in argv
        result = real([str(bare) if a == 'origin' else a for a in argv],cwd,env,timeout)
        if argv[1] == 'push':
            assert result[0] == 0, result
            pushes.append(argv)
            return 1, '', 'curl 16 Error in the HTTP2 framing layer\nEverything up-to-date'
        return result

    monkeypatch.setattr(cli,'_run_argv',transport)
    preview = rr.review('s','u',data)
    assert preview['ok'] and not pushes and not pulls, preview
    result = rr.confirm('s','u',preview['token'])
    assert result['ok'] and result['pr_url'] == pulls[0].html_url, result
    assert result['commit'] == git(bare,'rev-parse','feature') == git(root,'rev-parse','HEAD')
    assert git(bare,'show','feature:version') == '2'
    assert not rr.confirm('s','u',preview['token'])['ok']
    assert len(pushes) == gh.create_pull.call_count == 1


def test_stale_direct_push_never_runs(turn, monkeypatch):
    import asyncio
    root, _, _ = turn
    git(root,'switch','-c','feature')
    runner = Mock()
    monkeypatch.setattr(cli,'run_git_cli',runner)

    async def scenario():
        inbox = asyncio.Queue()
        async for event in cli.resolve_git_call('git push origin feature','edit',0,inbox,
                                                user_id='u',session_id='s',timeout=1):
            if event['type'] == 'git_approval_needed':
                git(root,'commit','--allow-empty','-m','other window')
                asyncio.get_running_loop().call_soon(inbox.put_nowait, {'type':'git_cli_response','action':'approve'})
        return event
    done = asyncio.run(scenario())
    assert not done['run'] and 'changed' in done['note']
    runner.assert_not_called()


@pytest.mark.parametrize('outcome',['lost','unknown','unreadable','pending','failed'])
def test_merge_is_not_replayed(monkeypatch,outcome):
    pr = NS(head=NS(sha='f'*40),base=NS(ref='main'),merged=False,merge=Mock(side_effect=TimeoutError()))
    gh = Mock()
    gh.get_pull.side_effect=[pr,NS(head=pr.head,base=pr.base,merged=outcome=='lost')]
    checks = {'unreadable':'Could not read checks: timeout','pending':'Checks still running: build','failed':'Checks failing: build'}
    monkeypatch.setattr(cli,'_check_line',lambda *a: checks.get(outcome,'Checks passing (1).'))
    if outcome == 'lost':
        assert 'Do not repeat' in cli._gh_merge(gh,7,{},(7,pr.head.sha,'main'))
    else:
        with pytest.raises(RuntimeError): cli._gh_merge(gh,7,{},(7,pr.head.sha,'main'))
    assert pr.merge.call_count == int(outcome in ('lost','unknown'))


@pytest.mark.parametrize('prompt', [
    'Check the PR', 'Push the branch and leave the PR alone', 'Open PR #39',
    'Create a PR description', 'Explain how to open a PR', 'Do not create a PR',
    'If tests pass, create a PR', 'Review this:\n> create PR', '“Open a PR”',
    'Example:\ncreate a PR', 'Read this:\ncreate a PR', 'Please draft the PR',
    'Only push, then create a PR', 'Show me the PR status?', 'Create a PR template',
    'Inspect this:\n<!--PASTED_BLOCK-->\ncreate PR', 'Check: `create a PR`',
])
def test_no_review_for_ambiguous_saved_request(turn, prompt):
    _, db, data = turn
    db.execute("UPDATE chat_messages SET content=? WHERE role='user'", (prompt,))
    assert 'token' not in rr.review('s', 'u', data)


@pytest.mark.parametrize('key', ['request_id', 'answer_id'])
def test_wrong_saved_pair(turn, key):
    _, _, data = turn
    assert 'token' not in rr.review('s', 'u', {**data, key:'other'})


@pytest.mark.parametrize('prompt', ['Bump and open a PR.', 'Please create and merge a PR',
    'create PR and merge to main, bump, give me Mac publish script', 'Push it and submit a GitHub pull request'])
def test_explicit_saved_instruction(turn, prompt):
    _, db, data = turn
    db.execute("UPDATE chat_messages SET content=? WHERE role='user'", (prompt,))
    preview = rr.review('s', 'u', data)
    assert preview['ok'], preview
    db.execute("UPDATE chat_messages SET content='Open a different PR' WHERE role='user'")
    assert not rr.confirm('s', 'u', preview['token'])['ok']


@pytest.mark.parametrize('uid,code', [('',401), ('someone',403)])
def test_release_routes_require_owner(turn, monkeypatch, uid, code):
    from fastapi import HTTPException
    from routers import chat
    from services import session_auth
    _, db, data = turn
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE chat_sessions(id,user_id,title)')
    db.execute("INSERT INTO chat_sessions VALUES ('s','u','session')")
    monkeypatch.setattr(session_auth, 'get_db_ctx', lambda: nullcontext(db))
    req = NS(state=NS(user_id=uid))
    for fn, args in [(chat.review_release,(data,)), (chat.confirm_release,({'token':'unused'},)),
                     (chat.get_release_status,('feature','a'*40))]:
        with pytest.raises(HTTPException) as error:
            fn('s',req,*args)
        assert error.value.status_code == code
