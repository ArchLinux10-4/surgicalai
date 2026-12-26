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


def test_component_repair_preserves_exact_surroundings_and_signature():
    from services.component_repair import compose, available
    draft = 'A = 1\r\n# keep 🦦\r\ndef target(x: int) -> int:\r\n    return x\r\n# EOF'
    assert available('f.py', draft) and not available('f.ts', draft)
    assert not available('f.py', 'def broken(')
    raw = json.dumps(dict(filename='f.py', summary='two definitions', components=[
        dict(name='target', source='def target(x: int) -> int:\n    y = x + A\n    return y'),
        dict(name='A', source='A = 2')]))
    assert json.loads(compose(raw, 'f.py', draft))['content'] == draft.replace('A = 1', 'A = 2').replace(
        'return x', 'y = x + A\r\n    return y')


@pytest.mark.parametrize('draft,source', [
    ('x = 1', 'x = 2\ny = 3'), ('x = 1', 'y = 2'),
    ('x = 1\nx = 2', 'x = 3'), ('x = 1; y = 3', 'x = 3'), ('x = 1 # keep', 'x = 3'),
    ('x = 1', 'x = "' + '界' * 22000 + '"'), ('x = 1', 'x = ('),
    ('def x(a): pass', 'def x(b): return b'), ('def x(): pass', 'async def x(): pass'),
    ('def x(): pass', '@other\ndef x(): pass'), ('def x(): pass', 'def x():\n    break'),
    ('x = 1\nimport x', 'x = 2'), ('@d\ndef x(): pass', 'def x(): return 0'),
], ids=lambda v: v[:32])
def test_component_repair_fails_atomically(draft, source):
    from services.component_repair import compose
    raw = json.dumps(dict(filename='f.py', summary='no partial edits', components=[
        dict(name='other', source='other = 2'), dict(name='x', source=source)]))
    with pytest.raises((ValueError, SyntaxError)):
        compose(raw, 'f.py', 'other = 1\n' + draft)


@pytest.mark.asyncio
@pytest.mark.parametrize('finish,target,count', [('stop','f.py',1), ('length','f.py',1),
                                                ('stop','g.py',1), ('stop','f.py',2)])
async def test_component_transport_does_not_fall_back_to_literal_edits(finish, target, count):
    from types import SimpleNamespace as S
    from services.gpt_correction import retry_truncated_newfile_gpt
    def call(client, model, messages, response_format):
        assert 'components' in messages[0]['content'] and 'original diagram' in messages[1]['content']
        raw = json.dumps(dict(filename=target, summary='repair', components=[dict(name='x', source='x = 2')]*count))
        return S(choices=[S(message=S(content=raw), finish_reason=finish)])
    result = await retry_truncated_newfile_gpt(None, 'test', 'f.py', 'original diagram', call,
        lambda *a, **k: None, repair_draft='x = 1', component_mode=True)
    if (finish, target, count) == ('stop','f.py',1):
        assert json.loads(result)['content'] == 'x = 2'
    else:
        assert result is None


def test_long_repair_context_keeps_receipts_latest_diagnostics_and_full_final_history():
    rows = [dict(filename='f.py', state='held', attempt=i, _held_creation='private',
                 pending=[dict(reason=f'finding {i}: ' + 'a'*500)]) for i in range(36)]
    live = build_sequence.model_history(rows,'f.py')
    final = build_sequence.model_history(rows)
    assert [x['attempt'] for x in live] == list(range(36))
    assert live[0]['earlier_findings'] == 1 and live[-3:] == final[-3:]
    assert [x['pending'] for x in final] == [x['pending'] for x in rows]
    assert 'private' not in str((live, final))
    assert len(json.dumps(live)) < len(json.dumps(final)) / 2


def test_comparison_is_bounded_exact_and_private():
    from services.component_repair import comparison, comparison_prompt
    old = 'x = 1\ny = 2\nz = "' + '界'*6000 + '"\n'
    new = 'x = 3\ny = 2\nz = "ok"\n'
    evidence = comparison(old, new)
    assert evidence['prior'] == {'x':'x = 1'} and evidence['omitted'] == 1
    assert not comparison_prompt(evidence,old) and not comparison(new,new)
    assert 'x = 1' in comparison_prompt(evidence,new)
    assert not comparison('bad (',new)
    for target in (None,'f.py','g.py'):
        assert 'x = 1' not in str(build_sequence.model_history([dict(filename='f.py',_comparison=evidence)],target))


def test_component_identity_only_is_not_progress():
    from services.component_repair import compose
    raw = json.dumps(dict(filename='f.py', summary='noop', components=[dict(name='x',source='x=1')]))
    with pytest.raises(ValueError, match='No substantive change'):
        compose(raw, 'f.py', 'x = 1')


def test_repeated_failures_change_strategy_without_mutating_review_or_plan():
    import copy
    plan = 'Original plan\n```mermaid\ngraph LR\nA-->B\n```'
    history = [dict(filename='f.py', state='held', attempt=i, _held_creation='unsaved',
                    pending=[dict(reason=str(i) * 500)]) for i in range(1, 6)]
    original = copy.deepcopy(history)
    def prompt(rows, name='f.py'):
        return build_sequence.focused_request(plan, rows, name)
    assert 'Change strategy:' not in prompt(history[:1])
    assert 'Change strategy:' not in prompt(history, 'other.py')
    assert 'Change strategy:' not in prompt(history + [dict(filename='f.py', state='checked')])
    text = prompt(history)
    assert text.startswith(plan) and '5 consecutive rejections' in text and 'unsaved' not in text
    assert '1' * 500 not in text and '3' * 500 in text and '5' * 500 in text
    review = build_sequence.model_history(history)
    assert [row['pending'] for row in review] == [row['pending'] for row in original]
    assert [row['attempt'] for row in review] == list(range(1, 6))
    assert history == original and 'unsaved' not in str(review)


def test_retry_evidence_is_scoped_and_bounded():
    from services.plan_build_qa import retry_evidence, QA_INCOMPLETE_PREFIX
    step = dict(filename='src/a.py', symbol='foo')
    def row(text, **kw):
        return dict(_held_creation='PRIVATE', pending=[{**step, **kw, 'reason': QA_INCOMPLETE_PREFIX + ': ' + text}])
    history = [row('stale'), row('first'), row('other', filename='other/a.py'), row('second'),
               row('different', symbol='bar'), row('third'), row('third')]
    text = retry_evidence(history, [step])
    assert all(x not in text for x in ('PRIVATE','stale','other','different'))
    assert text.count('third') == 1 and text.index('third') < text.index('second') < text.rindex('first')
    assert not retry_evidence(history, [dict(step, symbol='missing')])
    assert 'x'*8000 in retry_evidence([row('x'*8000)], [step])


@pytest.mark.parametrize('edits', [[], [('x','z')], [('aa','z')], [('absent','z')],
    [('first','new'), ('irst','oops')], [('first','first')], [('first','last'), ('last','oops')]])
def test_private_repair_is_atomic(edits):
    from services.gpt_correction import _repair_creation
    raw = json.dumps(dict(filename='f.py', edits=[dict(old=a, new=b) for a,b in edits]))
    with pytest.raises(ValueError):
        _repair_creation(raw, 'f.py', 'first x aaa x end')


def test_identity_pairs_do_not_invalidate_or_authorize_other_repairs():
    from services.gpt_correction import _repair_creation
    def repair(*pairs):
        edits = [dict(old=a, new=b) for a, b in pairs]
        return json.loads(_repair_creation(json.dumps(dict(filename='f.py', edits=edits)),
                                           'f.py', 'a x x end'))['content']
    identity = ('    absent', '    absent')
    assert repair(('a', 'start'), identity, ('x', 'x'), ('end', 'finish')) == 'start x x finish'
    for bad in [('x', 'z'), ('absent', 'z'), ('a x', 'z'), ('', '')]:
        with pytest.raises(ValueError):
            repair(identity, ('a', 'start'), bad)
    with pytest.raises(ValueError):
        repair(identity)


@pytest.mark.asyncio
async def test_creation_repair_uses_original_spans_and_preserves_other_text():
    from types import SimpleNamespace
    from services.gpt_correction import retry_truncated_newfile_gpt
    def call(client, model, messages, response_format):
        assert response_format == {'type': 'json_object'}
        assert 'disjoint' in messages[0]['content']
        raw = json.dumps(dict(filename='f.py', edits=[dict(old='last', new='end'), dict(old='first', new='last longer')]))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason='stop')])
    for filename in ('f.py', 'other.py'):
        raw = await retry_truncated_newfile_gpt(None, 'test', filename, 'fix', call, lambda *a, **k: None,
                                               repair_draft='first\r\n# keep 🦦\r\nlast')
        if filename == 'f.py':
            assert json.loads(raw)['content'] == 'last longer\r\n# keep 🦦\r\nend'
        else:
            assert raw is None


@pytest.mark.asyncio
@pytest.mark.parametrize('reason,extra', [('length',''), ('content_filter',''), ('stop','.replace'), ('stop','{}')])
async def test_partial_or_malformed_repairs_never_apply(reason, extra):
    from services.gpt_correction import retry_truncated_newfile_gpt
    from types import SimpleNamespace as S
    raw = json.dumps(dict(filename='a', edits=[dict(old='before', new='after')]))
    def call(*args, **kwargs):
        return S(choices=[S(message=S(content=raw + extra), finish_reason=reason)])
    assert await retry_truncated_newfile_gpt(None, 'test', 'a', 'fix', call, lambda *a, **k: None,
                                             repair_draft='before') is None


@pytest.mark.parametrize('shift', [1, 6, -1])
def test_chained_line_edits_use_current_coordinates(env, monkeypatch, shift):
    from services import pipeline
    from services.repositories import repository_for_session
    from tests import loop_harness as h
    client, root, sid = _open_session(env, 'line-shift')
    repo = repository_for_session(sid)['id']
    assert client.patch(f'/api/repositories/{repo}', json={'auto_apply': True}).is_success
    rid, name = str(uuid.uuid4()), 'storage.py'
    original = ('def first():\n    x = 1\n    return x\n\n\n'
                'def second():\n    keep = 1\n    return keep\n')
    (root / name).write_text(original)
    assert client.post(f'/api/repositories/{repo}/stage', json={'session_id':sid,'path':name}).is_success
    create_tasks(sid, rid, [dict(filename=name, symbol=sym, kind='code', source='plan',
        title=sym, detail='Return two') for sym in ('first', 'second')])
    monkeypatch.setattr('database.get_setting', lambda k,d=None: '0' if k == 'plan_build_qa' else d)
    h._install(monkeypatch, [], settings={'plan_step_followup':'false'})
    replacement = '    # added\n' * (shift+1) + '    return 2'
    calls = []

    async def focus(client, model, file, symbol, description, content, *args, **kwargs):
        calls.append(symbol)
        if symbol == 'first':
            start, end, code = 2, 3, replacement
        else:
            start = end = 8 + shift
            assert content.splitlines()[start-1] == '    return keep'
            code = '    return keep + 1'
        return json.dumps(dict(filename=file, symbol=symbol, description='Return two',
                               edit_start_line=start, edit_end_line=end, new_code=code))

    monkeypatch.setattr(pipeline, '_execute_single_edit', focus)
    events = run(sid, rid)
    assert calls == ['first', 'second']
    assert events[-2]['coverage']['ok']
    assert (root / name).read_text() == original.replace('    x = 1\n    return x', replacement).replace(
        'return keep', 'return keep + 1')


def test_preserve_unrelated_schema_and_allow_explicit_removal():
    from services.plan_coordinates import check_draft, schema_loss
    before = 'def _init_sqlite():\n    cur.execute("CREATE TABLE pins (id TEXT, symbol_path TEXT)")\n'
    after = before.replace(', symbol_path TEXT', '')
    assert 'pins.symbol_path' in schema_loss(before, after, 'Add a title flag')
    assert not schema_loss(before, after, 'Drop symbol_path from pins')
    with pytest.raises(ValueError, match='pins.symbol_path'):
        check_draft(dict(old_code=before, new_code=after), before, 'Add a title flag')
    with pytest.raises(ValueError, match='pins.symbol_path'):
        check_draft(dict(edit_start_line=2, edit_end_line=2, new_code=after.splitlines()[1]), before, 'Add a title flag')


def test_ambiguous_or_changed_target_never_gets_guessed_coordinates():
    from services.plan_coordinates import resolver_block
    from types import SimpleNamespace as NS
    block = dict(filename='a.py', symbol='f', edit_start_line=3, edit_end_line=3)
    old = NS(name='f', full_path='f', symbol_type='function', start_line=1, end_line=2, code='def f():\n    pass')
    now = NS(**{**vars(old), 'start_line':2, 'end_line':3})
    before, running = old.code, '\n' + old.code
    def translate(symbols):
        return resolver_block(block, 'a.py', before, running, NS(symbols=[old]), NS(symbols=symbols))
    with pytest.raises(ValueError, match='uniquely'):
        translate([now, now])
    assert translate([now])['edit_start_line'] == 2 and block['edit_start_line'] == 3
    now.code += '  # changed'
    with pytest.raises(ValueError, match='moved and changed'):
        translate([now])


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


@pytest.mark.parametrize('size', [32001, 65536, 65537])
def test_creation_checkpoints_use_complete_utf8_bytes(size):
    text = '🌐' * (size // 4) + 'x' * (size % 4)
    parsed = dict(new_files=[dict(filename='x', content=text)])
    steps = [dict(filename='x', action='create')]
    saved = build_sequence.pending_creation(parsed, steps, {'x': (None, text)})
    expected = text if size <= 65536 else None
    assert (saved and saved['content']) == build_sequence.retained_creation(text) == expected
    assert not build_sequence.pending_creation(parsed, steps, {'x': (None, text + 'x')})


def test_rejected_creation_only_reaches_its_own_repair(env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    calls, reviews = [], []

    async def generate(**kw):
        name = kw['forced_edit_plan'][0]['filename']
        assert not (root / name).exists()
        assert ('REJECTED_VALUE' in kw['user_request']) == (len(calls) == 1)
        calls.append(name)
        yield event(name, 'REJECTED_VALUE = 0\n' if len(calls) == 1 else 'VALUE = 1\n')

    async def qa(session, user, parsed, **kw):
        if len(calls) == 1:
            parsed['new_files'][0]['qa_result'] = dict(verdict='blocked', qa_score=2, summary='Wrong value')
        if len(calls) == 3:
            assert '+VALUE = 1' in kw['evidence'] and 'REJECTED_VALUE' not in kw['evidence']
        return 1

    async def review(s, u, request, steps, files, history):
        assert 'REJECTED_VALUE' not in str((request, steps, files, history))
        reviews.append(True)
        return []

    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    events = run(sid, rid)
    assert calls == paths[:1] + paths and reviews == [True], events[-3:]
    assert events[-2]['coverage']['ok']


def test_component_pause_persists_across_restart_then_allows_explicit_recovery(env, monkeypatch):
    from services import build_journal, component_repair
    from services.build_verification import project_identity
    root, sid, rid, paths = setup_run(env, monkeypatch, 2)
    monkeypatch.setattr('database.get_setting', lambda k,d=None: 'gpt-test' if k=='architect_model' else
                        ('1' if k in ('plan_build_qa','qa_enabled') else d))
    calls = []
    async def generate(**kw):
        name = kw['forced_edit_plan'][0]['filename']
        repair = kw.get('creation_repair') or ()
        calls.append((name, len(repair)))
        if len(repair) == 3:
            assert repair == (paths[0], f'VALUE = {len(calls)-1}\n', True)
        if len(calls) in (4,5):
            assert f'VALUE = {len(calls)-2}' in kw['user_request']
        if name == paths[1]:
            assert 'Earlier definitions' not in kw['user_request']
        yield event(name, f'VALUE = {len(calls)}\n')
    async def qa(s, u, parsed, **kw):
        if len(calls) <= 4:
            parsed['new_files'][0]['qa_result'] = dict(verdict='blocked', qa_score=2, summary='Wrong value')
        return 1
    async def review(*args):
        assert '_held_creation' not in str(args[-1]) and '_comparison' not in str(args[-1])
        return []
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    for _ in range(4):
        events = run(sid, rid)
        assert not any(e['type']=='error' for e in events), events[-3:]
        if len(calls) >= 4:
            break
    assert calls == [(paths[0], n) for n in (0,2,3,3)]
    assert not any((root / p).exists() for p in paths)
    assert [t['status'] for t in list_tasks(sid, rid)] == ['blocked','pending']
    _, history = build_journal.load(sid, rid, project_identity(sid))
    assert component_repair.streak(history, paths[0], paths[0]) == (4,4,2)
    assert component_repair.streak(history, paths[0], 'other') == (0,0,0)
    assert [r['attempt'] for r in history if r['state']=='held'] == [1,2,3,4]
    assert history[-1]['_held_creation'] == 'VALUE = 4\n'
    assert history[-1]['_comparison']['prior'] == {'VALUE':'VALUE = 3'}
    assert not any('_comparison' in row for row in history[:-1])
    assert run(sid, rid)[-2]['coverage']['ok']
    assert calls[-2:] == [(paths[0],3), (paths[1],0)]
    assert [(root / p).read_text() for p in paths] == ['VALUE = 5\n','VALUE = 6\n']


def test_qa_context_separates_migrations_from_future_obligations(monkeypatch):
    from services import plan_build_qa as qa
    steps = [dict(filename='chat.py', symbol='create', description='Set eligibility')]
    queue = [[dict(filename='chat.py', symbol='save', description='Check eligibility atomically')]]
    evidence = qa.review_evidence({'db.py': ('', 'ADD COLUMN eligibility\n')}, queue, steps)
    seen = []

    async def reviewer(**kw):
        seen.append(kw)
        return dict(qa_score=4, verdict='blocked', summary='Missing current obligation')

    monkeypatch.setattr('services.pipeline.run_qa_agent', reviewer)
    monkeypatch.setattr('database.get_setting', lambda key, default=None: default)
    parsed = {'changes_by_file': {'chat.py': {'changes': [dict(symbol={'name':'create'},
              original_code='x = 1', new_code='x = 2')]}}}
    asyncio.run(qa.run_segment_qa('s', 'u', parsed, steps=steps, evidence=evidence))
    saved, later = seen[0]['targeted_context'].split('LATER STEPS')
    assert '+ADD COLUMN eligibility' in saved and 'atomically' not in saved
    assert 'NOT IMPLEMENTED' in later and 'atomically' in later
    assert 'Set eligibility' in seen[0]['user_request'] and qa.apply_blocked_qa_skips(parsed)


def test_citations_require_exact_unique_staged_code_and_related_declarations():
    step = [{'filename':'target.py', 'description':'Handle pasted context'}]
    request = 'Pasted context: `lib/source.ts:5` and `private.ts:1`'
    row = dict(filename='lib/source.ts', file_type='code', content=(
        'const OPEN = "marker"\nconst OTHER = "irrelevant"\n\n\nreturn OPEN\n'))
    context = build_sequence.cited_context(request, step, [row])
    assert 'marker' in context and 'irrelevant' not in context and 'private.ts' not in context
    for staged in ([], [row, row], [dict(row, file_type='image')], [dict(row, filename='source.ts')]):
        assert not build_sequence.cited_context(request, step, staged)


@pytest.mark.parametrize('collision', [True, False])
def test_interrupted_creation_rechecks_before_save(env, monkeypatch, collision):
    root, sid, rid, paths = setup_run(env, monkeypatch, 1)
    path = root / paths[0]
    generated, checked = [], []
    async def generate(**kw):
        generated.append(True)
        yield event(paths[0], 'VALUE = 7\n')
    async def qa(session, user, parsed, **kw):
        checked.append(parsed['new_files'][0]['content'])
        assert not path.exists()
        if len(checked) == 1:
            raise RuntimeError('interrupted')
        assert 'qa_result' not in parsed['new_files'][0]
        parsed['new_files'][0]['qa_result'] = dict(verdict='safe', qa_score=10)
        return 1
    async def final(*args):
        assert '_pending_creation' not in str(args[-1])
        return []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('services.build_final_review.review_build', final)
    run(sid, rid)
    assert not path.exists() and checked == ['VALUE = 7\n']
    if collision:
        path.write_text('LOCAL = True\n')
    events = run(sid, rid)
    assert generated == [True]
    if collision:
        assert path.read_text() == 'LOCAL = True\n' and list_tasks(sid,rid)[0]['status'] != 'done'
    else:
        assert events[-2]['coverage']['ok'] and checked == ['VALUE = 7\n'] * 2
        assert path.read_text() == checked[0]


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
