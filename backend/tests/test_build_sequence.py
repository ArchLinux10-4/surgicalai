"""Offline end-to-end supervisor checks: real plans, SQLite, git folder and writes."""
import asyncio
import json
import uuid

import pytest

from services import build_sequence, build_supervisor as sup
from services.task_planner import create_tasks, list_tasks
from test_agent_build_fixes import env, _open_session  # noqa: F401
from test_build_apply import _change
from tests.test_plan_build import plan_db  # noqa: F401


def setup_run(env, monkeypatch, count):
    from services.repositories import repository_for_session
    client, folder, sid = _open_session(env, 'sequence')
    rid = str(uuid.uuid4())
    repo = repository_for_session(sid)['id']
    assert client.patch(f'/api/repositories/{repo}', json={'auto_apply': True}).is_success
    paths = [f'module_{i}.py' for i in range(count)]
    create_tasks(sid, rid, [dict(title=name, detail=f'Implement {name}', source='plan',
                                 filename=name, symbol=name, kind='create') for name in paths])
    async def qa(*args, **kwargs):
        return 0
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('database.get_setting', lambda k, d=None: '1' if k in ('plan_build_qa', 'qa_enabled') else d)
    return folder, sid, rid, paths


def run(sid, rid):
    async def consume():
        assert (await sup.start_build(sid, rid, 'user-a', user_request='Original requirements'))['ok']
        return [json.loads(c[6:]) async for c in sup.tail(rid)]
    return asyncio.run(consume())


def event(name, text):
    return 'data: ' + json.dumps(dict(type='smart_result', content=json.dumps(dict(
        changes_by_file={}, new_files=[dict(filename=name, content=text, language='python')]))))


def test_26_files_one_at_a_time_repair_then_review_every_diff(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 26)
    calls, reviews = [], []

    async def generate(**kw):
        step, = kw['forced_edit_plan']
        path = step['filename']
        index = paths.index(path)
        assert all((root / n).read_text() == 'VALUE = 1\n' for n in paths[:index])
        assert not any((root / n).exists() for n in paths[index:])
        if index > 0:
            assert paths[index-1] in kw['user_request']
        bad = index == 4 and path not in calls
        if path in calls:
            assert 'Compiler diagnostics' in step['description']
        calls.append(path)
        yield event(path, 'VALUE = )\n' if bad else 'VALUE = 1\n')

    async def review(s, u, request, steps, files, history):
        assert request == 'Original requirements'
        assert [row['filename'] for row in steps] == paths
        assert list(files) == paths and all(pair == (None, 'VALUE = 1\n') for pair in files.values())
        assert any(row['state'] == 'held' for row in history)
        assert list_tasks(sid, rid)[-1]['status'] != 'done'
        reviews.append(True)
        return []

    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    events = run(sid, rid)
    assert not [e for e in events if e['type'] == 'error'], events[-3:]
    assert calls == paths[:5] + paths[4:] and reviews == [True]
    assert all(t['status'] == 'done' for t in list_tasks(sid, rid))
    assert events[-2]['coverage']['ok']


def test_failed_review_resume_does_not_regenerate_files(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    calls = []
    async def generate(**kw):
        name = kw['forced_edit_plan'][0]['filename']
        calls.append(name)
        yield event(name, 'VALUE = 1\n')
    async def unavailable(*args):
        raise RuntimeError('Reviewer unavailable')
    async def retry(*args):
        assert list(args[4]) == paths
        return []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', unavailable)
    assert 'Reviewer unavailable' in run(sid, rid)[-2]['content']
    assert [t['status'] for t in list_tasks(sid, rid)] == ['done', 'pending']
    assert all((root / n).exists() for n in paths)
    monkeypatch.setattr('services.build_final_review.review_build', retry)
    coverage = run(sid, rid)[-2]['coverage']
    assert coverage['ok'] and [s['filename'] for s in coverage['covered']] == paths
    assert calls == paths


def test_final_review_reopens_only_named_file_and_rechecks_all(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    calls, reviews = [], []
    async def generate(**kw):
        step, = kw['forced_edit_plan']
        name = step['filename']
        calls.append(name)
        if len(calls) <= 2:
            yield event(name, 'VALUE = 1\n')
        else:
            assert 'Expected 2' in step['description'] and step.get('action') != 'create'
            edit = _change('correction', name, 'VALUE = 1', 'VALUE = 2')
            yield 'data: ' + json.dumps(dict(type='smart_result', content=json.dumps(dict(
                changes_by_file={name: {'changes': [edit]}}, new_files=[]))))
    async def review(*args):
        reviews.append(dict(args[4]))
        return [dict(filename=paths[0], symbol='VALUE', reason='Expected 2')] if len(reviews) == 1 else []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    events = run(sid, rid)
    assert calls == paths + paths[:1] and len(reviews) == 2, events[-3:]
    assert reviews[-1] == {paths[0]: (None, 'VALUE = 2\n'), paths[1]: (None, 'VALUE = 1\n')}
    assert events[-2]['coverage']['ok'] and (root / paths[0]).read_text() == 'VALUE = 2\n'


def test_out_of_scope_never_writes_or_advances(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    async def generate(**kw):
        yield event(paths[1], 'VALUE = 3\n')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    assert 'outside the current step' in run(sid, rid)[-2]['content']
    assert not any((root / n).exists() for n in paths)


def test_interleaved_plan_keeps_both_prerequisites_in_order():
    steps = [dict(filename=p, symbol=str(i)) for i, p in enumerate(['a.py', 'b.py', 'a.py'])]
    assert build_sequence.schedule(steps) == [[step] for step in steps]
    with pytest.raises(RuntimeError, match='Ambiguous'):
        build_sequence.schedule(steps + [dict(filename='A.py', symbol='B')])


def test_real_focused_prompts_include_prior_receipts_and_original_plan(env, monkeypatch):
    from services.repositories import repository_for_session
    from tests import loop_harness as h
    client, root, sid = _open_session(env, 'prompts')
    repo = repository_for_session(sid)['id']
    assert client.patch(f'/api/repositories/{repo}', json={'auto_apply': True}).is_success
    rid = str(uuid.uuid4())
    prompts, tasks = [], []
    for sym in ('first', 'second'):
        name = sym + '.py'
        (root / name).write_text(f'def {sym}():\n    return 1\n')
        assert client.post(f'/api/repositories/{repo}/stage', json={'session_id':sid,'path':name}).is_success
        tasks.append(dict(filename=name, symbol=sym, kind='code', source='plan', title=sym, detail='Return two'))
        block = dict(filename=name, symbol=sym, old_code='    return 1', new_code='    return 2', description='Return two')
        prompts.append(h._text_events('<surgical_edit>'+json.dumps(block)+'</surgical_edit>'))
    create_tasks(sid, rid, tasks)
    monkeypatch.setattr('database.get_setting', lambda k,d=None: '0' if k == 'plan_build_qa' else d)
    model = h._install(monkeypatch, prompts, settings={'plan_step_followup':'false'})
    events = run(sid, rid)
    assert events[-2].get('coverage', {}).get('ok'), [(e['type'],str(e.get('content',''))[:120]) for e in events[-8:]]
    assert len(model.messages.calls) == 2
    prompt = str(model.messages.calls[1]['messages'])
    assert all(s in prompt for s in ('Original requirements', 'first.py', 'disk', 'Current file only: second.py'))
    assert all('return 2' in (root / t['filename']).read_text() for t in tasks)
@pytest.mark.parametrize('count', [1, 2])
def test_interruption_after_disk_write_recovers_without_regeneration(env, monkeypatch, count):
    from services import build_apply
    root, sid, rid, paths = setup_run(env, monkeypatch, count)
    calls, reviews = [], []
    async def generate(**kw):
        name = kw['forced_edit_plan'][0]['filename']
        calls.append(name)
        yield event(name, 'VALUE = 1\n')
    async def review(*args):
        reviews.append(list(args[4]))
        return []
    apply = build_apply.apply_segment_result
    def interrupt(*args, **kwargs):
        apply(*args, **kwargs)
        raise RuntimeError('interrupt after write')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    monkeypatch.setattr(build_apply, 'apply_segment_result', interrupt)
    assert 'interrupt after write' in run(sid, rid)[-2]['content']
    assert (root / paths[0]).read_text() == 'VALUE = 1\n'
    monkeypatch.setattr(build_apply, 'apply_segment_result', apply)
    assert run(sid, rid)[-2]['coverage']['ok']
    assert calls == paths and reviews == [paths]


def test_stop_final_review_preserves_files_and_resumes_review_only(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 1)
    calls = []
    async def generate(**kw):
        calls.append(kw['forced_edit_plan'][0]['filename'])
        yield event(paths[0], 'VALUE = 1\n')
    async def stop(*args):
        sup.request_stop(rid)
        await asyncio.sleep(10)
    async def accept(*args):
        return []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', stop)
    run(sid, rid)
    assert (root / paths[0]).exists() and list_tasks(sid, rid)[0]['status'] != 'done'
    monkeypatch.setattr('services.build_final_review.review_build', accept)
    assert run(sid, rid)[-2]['coverage']['ok'] and calls == paths
def test_typed_build_busy_does_not_fall_through_to_legacy_pipeline(plan_db, monkeypatch):
    from unittest.mock import AsyncMock
    from tests.test_online_plan_delivery import _save, _capture, _send, MODELS
    sid = plan_db['sid']
    rid, _ = _save(sid, create=True)
    calls = _capture(monkeypatch, MODELS[0], supervised=True)
    start = AsyncMock(return_value={'ok': False, 'mode': 'already_running'})
    monkeypatch.setattr(sup, 'start_build', start)
    body = asyncio.run(_send(sid, rid, 'typed-supervised'))
    start.assert_awaited_once()
    assert not calls and 'already running' in body
def test_interrupted_save_and_external_change_never_regenerates_over_user_work(env, monkeypatch):
    from services import build_apply
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    calls = []
    async def generate(**kw):
        calls.append(kw['forced_edit_plan'][0]['filename'])
        yield event(paths[0], 'VALUE = 1\n')
    apply = build_apply.apply_segment_result
    def interrupt(*args, **kwargs):
        apply(*args, **kwargs)
        raise RuntimeError('interrupt after write')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr(build_apply, 'apply_segment_result', interrupt)
    assert 'interrupt after write' in run(sid, rid)[-2]['content']
    (root / paths[0]).write_text('VALUE = 42\n')
    monkeypatch.setattr(build_apply, 'apply_segment_result', apply)
    assert 'disk readback failed' in run(sid, rid)[-2]['content']
    assert calls == paths[:1] and (root / paths[0]).read_text() == 'VALUE = 42\n'
    assert not (root / paths[1]).exists()
