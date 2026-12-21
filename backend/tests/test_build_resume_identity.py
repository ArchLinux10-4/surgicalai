"""A paused Build resumes after the project moves to a new commit, and refuses when it cannot prove it is safe.

The saved Build record is tied to the project (repository, folder, branch, commit).
Committing between a pause and a resume used to make every later resume fail with
"Build project identity mismatch; cannot resume".
"""
import subprocess

from services.task_planner import list_tasks
from test_build_sequence import event, run, setup_run  # noqa: F401
from test_agent_build_fixes import env  # noqa: F401
from tests.test_plan_build import plan_db  # noqa: F401


def git(root, *args):
    return subprocess.run(
        ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
        cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def commit_all(root, note='user commit'):
    git(root, 'add', '-A')
    git(root, 'commit', '--allow-empty', '-m', note)
    return git(root, 'rev-parse', 'HEAD')


def pause_after_files_saved(env, monkeypatch):
    """Both files are written and journaled, then the final review is unavailable."""
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    calls = []

    async def generate(**kw):
        name = kw['forced_edit_plan'][0]['filename']
        calls.append(name)
        yield event(name, 'VALUE = 1\n')

    async def unavailable(*args):
        raise RuntimeError('Reviewer unavailable')

    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', unavailable)
    assert 'Reviewer unavailable' in run(sid, rid)[-2]['content']
    assert calls == paths and all((root / n).exists() for n in paths)
    return root, sid, rid, paths, calls


def reviewer_works(monkeypatch, seen):
    async def review(*args):
        seen.append(dict(args[4]))
        return []
    monkeypatch.setattr('services.build_final_review.review_build', review)


def test_resume_after_the_user_commits_continues_without_regenerating(env, monkeypatch):
    root, sid, rid, paths, calls = pause_after_files_saved(env, monkeypatch)
    before = git(root, 'rev-parse', 'HEAD')
    assert commit_all(root) != before
    seen = []
    reviewer_works(monkeypatch, seen)
    events = run(sid, rid)
    assert not any(e['type'] == 'error' for e in events), events[-3:]
    assert events[-2]['coverage']['ok'] and calls == paths, 'finished files must not be generated again'
    assert list(seen[-1]) == paths
    assert [t['status'] for t in list_tasks(sid, rid)] == ['done', 'done']


def stored(sid, rid):
    import json
    from database import get_db_ctx
    with get_db_ctx() as conn:
        row = conn.execute('SELECT identity_hash, snapshot FROM build_journal WHERE session_id=? AND run_id=?',
                           (sid, rid)).fetchone()
    return row['identity_hash'], json.loads(row['snapshot'])


def test_record_follows_the_project_across_several_commits_and_pauses(env, monkeypatch):
    root, sid, rid, paths, calls = pause_after_files_saved(env, monkeypatch)
    for note in ('first', 'second'):
        commit_all(root, note)
        assert 'Reviewer unavailable' in run(sid, rid)[-2]['content']
    commit_all(root, 'third')
    seen = []
    reviewer_works(monkeypatch, seen)
    events = run(sid, rid)
    assert not any(e['type'] == 'error' for e in events) and events[-2]['coverage']['ok'], events[-3:]
    assert calls == paths


def test_a_record_saved_before_branch_tracking_still_resumes_after_a_commit(env, monkeypatch):
    import json
    from database import get_db_ctx
    root, sid, rid, paths, calls = pause_after_files_saved(env, monkeypatch)
    _, snap = stored(sid, rid)
    snap.pop('stable'), snap.pop('branch')
    with get_db_ctx() as conn:
        conn.execute('UPDATE build_journal SET snapshot=? WHERE session_id=? AND run_id=?',
                     (json.dumps(snap), sid, rid))
        conn.commit()
    commit_all(root)
    reviewer_works(monkeypatch, [])
    events = run(sid, rid)
    assert not any(e['type'] == 'error' for e in events) and events[-2]['coverage']['ok'], events[-3:]
    assert calls == paths and 'stable' in stored(sid, rid)[1]


def test_a_different_branch_is_refused_with_a_clear_reason_and_changes_nothing(env, monkeypatch):
    root, sid, rid, paths, calls = pause_after_files_saved(env, monkeypatch)
    old = git(root, 'symbolic-ref', 'HEAD')
    git(root, 'switch', '-c', 'other-work')
    git(root, 'commit', '--allow-empty', '-m', 'elsewhere')
    before = stored(sid, rid)
    reviewer_works(monkeypatch, [])
    events = run(sid, rid)
    message = events[-2]['content']
    assert events[-2]['type'] == 'error' and 'identity mismatch' in message
    assert 'different project folder or branch' in message and old.split('/')[-1] in message
    assert calls == paths and stored(sid, rid) == before
    git(root, 'switch', old.split('/')[-1])
    events = run(sid, rid)
    assert not any(e['type'] == 'error' for e in events) and events[-2]['coverage']['ok'], events[-3:]


def test_a_saved_file_that_changed_after_the_commit_is_refused_and_named(env, monkeypatch):
    root, sid, rid, paths, calls = pause_after_files_saved(env, monkeypatch)
    (root / paths[0]).write_text('VALUE = 999\n')
    commit_all(root)
    before = stored(sid, rid)
    reviewer_works(monkeypatch, [])
    events = run(sid, rid)
    assert events[-2]['type'] == 'error' and paths[0] in events[-2]['content']
    assert calls == paths and stored(sid, rid) == before
    assert (root / paths[0]).read_text() == 'VALUE = 999\n'
