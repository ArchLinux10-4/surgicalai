"""Regression cases from the f4f1dc83 multi-segment build."""
import asyncio
import json

import pytest

from services import build_supervisor as sup
from services.build_staging import Staging
from services.build_verification import Verification, assert_current, verify_segment
from services.task_planner import create_tasks, list_tasks
from test_agent_build_fixes import env  # noqa: F401
from test_plan_project_gate import project  # noqa: F401
from test_build_apply import _change
from test_release_followup import _go, _text_events


def test_retry_preserves_unrelated_python_and_only_generates_bad_file(project, monkeypatch):
    root, sid, rid = project
    from database import get_db_ctx
    [helper] = create_tasks(sid, rid, [{'title': 'Helper', 'detail': 'Create helper', 'source': 'plan',
                             'kind': 'create', 'filename': 'helper.py', 'symbol': 'helper.py'}])
    # create_tasks restarts seq at zero on each call; give helper its own slot.
    with get_db_ctx() as db:
        db.execute('UPDATE agent_tasks SET seq = -1 WHERE id = ?', (helper['id'],))
        db.commit()
    calls = []

    async def generate(**kw):
        [requested] = [s['filename'] for s in kw['forced_edit_plan']]
        calls.append(requested)
        if len(calls) == 1:
            assert not (root / 'helper.py').exists() and not (root / 'poll.ts').exists()
        elif requested == 'poll.ts':
            assert (root / 'helper.py').read_text() == 'def title(): return 1\n'
            assert not (root / 'poll.ts').exists()
        else:
            # The files that verified clean were written; only panel.ts is retried.
            assert (root / 'helper.py').exists() and (root / 'poll.ts').exists()
            assert 'false' not in (root / 'panel.ts').read_text()
        new = 'export const panel: number = ' + ('false' if calls.count('panel.ts') == 1 else '2')
        result = {'changes_by_file': {'panel.ts': {'changes': [
            _change('panel', 'panel', 'export const panel = 1', new)]}} if requested == 'panel.ts' else {},
            'new_files': [{'filename': fn, 'content': text} for fn, text in
                          [('helper.py', 'def title(): return 1\n'), ('poll.ts', 'export const poll = 1\n')]
                          if fn == requested]}
        yield 'data: ' + json.dumps({'type': 'smart_result', 'content': json.dumps(result)})

    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)

    async def run():
        await sup.start_build(sid, rid, 'user-a', user_request='Build plan')
        return [json.loads(c[6:]) async for c in sup.tail(rid)]

    events = asyncio.run(run())
    assert not [e for e in events if e['type'] == 'error'], events
    assert calls == ['helper.py', 'poll.ts', 'panel.ts', 'panel.ts']
    assert (root / 'helper.py').read_text() == 'def title(): return 1\n'
    assert (root / 'poll.ts').read_text() == 'export const poll = 1\n'
    assert (root / 'panel.ts').read_text().strip() == 'export const panel: number = 2'
    assert all(t['status'] == 'done' for t in list_tasks(sid, rid))
    assert sup.get_run(rid).attempts == {('panel.ts', 'panel'): 1}


def test_preflight_rejects_new_disk_conflict_before_other_file_is_written(project):
    root, sid, _ = project
    proposal = {'new_files': [{'filename': 'a.py', 'content': 'x=1'}, {'filename': 'b.py', 'content': 'y=1'}]}
    check = verify_segment(sid, proposal)
    assert not check.errors and not check.unavailable
    (root / 'b.py').write_text('user work')
    with pytest.raises(RuntimeError, match='exists on disk'):
        assert_current(sid, check)
    assert not (root / 'a.py').exists() and (root / 'b.py').read_text() == 'user work'


def test_cached_file_cannot_cross_branch_or_replace_fresh_output():
    stage = Staging()
    check = Verification(identity=('main',), candidates={'a.py': 'x=1', 'x.ts': 'error'},
                         errors=['x.ts:1:1 TS1234'])
    parsed = {'new_files': [{'filename': k, 'content': v} for k, v in check.candidates.items()]}
    steps = [{'action': 'create', 'filename': k, 'symbol': k} for k in check.candidates]
    stage.retain(parsed, steps, [], check)
    assert set(stage.entries) == {'a.py'}
    with pytest.raises(RuntimeError, match='branch'):
        stage.restore({}, [], ('another',))
    with pytest.raises(RuntimeError, match='changed'):
        stage.restore({}, [{'filename': 'a.py', 'id': 'user', 'content': 'y'}], check.identity)
    with pytest.raises(RuntimeError, match='replacement'):
        stage.restore(parsed, [], check.identity)


def test_stop_cancels_unfinished_qa_and_waits_for_cleanup(monkeypatch):
    monkeypatch.setattr('services.task_planner.cancel_requested_for_run', lambda *_: False)
    run = sup.BuildRun('s', 'r', 'u')
    cleaned = []

    async def review():
        try:
            run.stop = True
            await asyncio.Future()
        finally:
            cleaned.append(True)

    assert not asyncio.run(sup._review_with_stop(run, review(), 'Testing'))
    assert cleaned == [True]


def test_missing_and_cancelled_tasks_are_not_success():
    step = {'filename': 'a.py', 'symbol': 'a'}
    for tasks in ([], [{**step, 'status': 'cancelled'}]):
        assert not sup._coverage_from_tasks([step], tasks)['ok']


@pytest.mark.parametrize('request_text', ['Create a PR but do not merge it', 'stop and make the PR as-is'])
def test_pr_blocker_report_is_not_forced_into_healing(monkeypatch, request_text):
    logs = []
    client, _ = asyncio.run(_go(monkeypatch, request_text,
        [_text_events('Blocked: the database migration is missing.')], [], logs=logs))
    assert len(client.messages.calls) == 1
    assert not any(k == 'agent_loop_text_only_nudge' for k, _ in logs)
    from services.edit_intent import package_only
    assert not package_only('Fix the migration and create a PR')
