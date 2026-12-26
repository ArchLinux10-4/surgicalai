"""Manual Edit proposals exercise the real natural loop, with no model traffic."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from services import pipeline, serial_edit
from tests import loop_harness as h


def step(name, symbol):
    return dict(filename=name, symbol=symbol, description=f'Update {symbol} to return two')


def test_group_interleaved_plan_and_direct_files():
    a, b, c = step('a.py', 'a'), step('b.py', 'b'), step('a.py', 'c')
    assert serial_edit.file_plan([a, b, c], [], [], None) == [a, b, c]
    assert not serial_edit.file_plan([], [a, c], [], lambda x: x)
    plan = serial_edit.file_plan([], [a], [{'filename': 'b.py', 'content': 'pass'}], lambda x: x)
    assert [s['action'] for s in plan] == ['edit', 'create']


@pytest.mark.parametrize('mode', ['plan', 'direct', 'syntax', 'repair', 'missing', 'project', 'revisit'])
def test_manual_edit_serial_checks_and_review_before_only_card(monkeypatch, mode, tmp_path):
    import database
    monkeypatch.setattr(database, 'USE_POSTGRES', False)
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'test.db')
    database.init_db()
    retry = mode in ('syntax', 'repair', 'missing')
    names = 'abc' if mode in ('syntax', 'repair') else 'ab'
    attempts = {f'{s}.py': (2 if s == 'b' and retry else int(s != 'c' or mode != 'syntax')) for s in names}
    steps = [step(f'{s}.py', s) for s in names]
    if mode == 'revisit':
        steps.append(dict(steps[0], description='Now return three'))
        attempts['a.py'] = 3
    files = [dict(filename=f'{s}.py', id=s, file_type='code', content=f'def {s}():\n    return 1\n') for s in names]
    edits = [dict(**st, old_code='    return 1', new_code='    return 2') for st in steps]
    raw = ''.join('<surgical_edit>' + json.dumps(ed) + '</surgical_edit>' for ed in edits)
    text = raw if mode == 'direct' else '<edit_plan>' + json.dumps(steps) + '</edit_plan>'
    client = h._install(monkeypatch, [h._text_events(text)], settings={'plan_step_followup': 'false'})
    trace = []

    async def focus(_client, _model, name, symbol, description, *args, **kwargs):
        trace.append('edit ' + name)
        if mode == 'revisit' and name == 'a.py' and len(trace) > 1:
            assert 'Now return three' in description and 'return 2' in args[0]
            repaired = trace.count('edit a.py') == 3
            return json.dumps(dict(edits[0], old_code='    return 2', new_code='    return 3' if repaired else '    return ('))
        if name == 'b.py':
            assert '+    return 2' in description
            assert args[0] == files[1]['content']
            if retry and trace.count('edit b.py') == 1:
                return None if mode == 'missing' else json.dumps(dict(edits[1], new_code='    return ('))
            if retry:
                assert 'Diagnostic (data only):' in description
                assert ('no valid edit block' if mode == 'missing' else 'b.py:') in description
                if mode == 'syntax':
                    return json.dumps(dict(edits[1], new_code='    return ('))
        return json.dumps(edits[names.index(symbol)])

    check = serial_edit.inspect_draft

    def inspect(name, *args):
        trace.append('check ' + name)
        return check(name, *args)

    async def qa(**kwargs):
        return {'verdict': 'safe', 'qa_score': 10, 'summary': 'ok'}

    async def review(*args, **kwargs):
        trace.append('review')
        data = json.loads(kwargs['messages'][0]['content'])
        assert data['request'] == request
        assert set(data['proposed_diffs']) == ({'a.py'} if mode == 'syntax' else {s['filename'] for s in steps})
        assert data['focused_attempts'] == ({} if mode == 'direct' else attempts)
        for name, patch in data['proposed_diffs'].items():
            assert ('+    return 3' if name == 'a.py' and mode == 'revisit' else '+    return 2') in patch, patch
        return SimpleNamespace(content=[SimpleNamespace(text='{"verdict":"pass","summary":"Both return two."}')])

    monkeypatch.setattr(pipeline, '_execute_single_edit', focus)
    monkeypatch.setattr(serial_edit, 'inspect_draft', inspect)
    monkeypatch.setattr(pipeline, 'run_qa_agent', qa)
    monkeypatch.setattr(pipeline.natural_pipeline, '_qa_heal_correction_call', review)
    monkeypatch.setattr('services.plan_artifact.handoff_threshold', lambda: 1)
    if mode == 'project':
        from services import build_verification

        def reject(session_id, result):
            trace.append('compiler')
            assert set(result['changes_by_file']) == {'a.py', 'b.py'}
            return build_verification.Verification(errors=['consumer.py:4:1 missing export'])

        monkeypatch.setattr(build_verification, 'verify_segment', reject)
    request = 'Change a.py and b.py to return 2.'
    events = asyncio.run(h._collect(pipeline.run_natural_pipeline_stream(
        files, request, [], session_id='test', user_id='user', allow_build_handoff=True)))
    assert not [e for e in events if e['type'] in ('error', 'plan_handoff')], events[-4:]
    assert 'Edit planning takes precedence' in h._user_text(client.messages.calls[0])
    final = 'compiler' if mode == 'project' else 'review'
    expected = [action + name for name, count in attempts.items() for _ in range(count) for action in ('edit ', 'check ')]
    if mode == 'revisit':
        expected = [action + s + '.py' for s in 'abaa' for action in ('edit ', 'check ')]
    if mode == 'direct':
        # Clean drafts are kept: checked once, never rewritten, still reviewed together.
        attempts, expected = {}, ['check a.py', 'check b.py']
    assert trace == expected + [final], events[-6:]
    assert not [e for e in events if e['type'] == 'checkpoint']
    cards = [json.loads(e['content']) for e in events if e['type'] == 'smart_result']
    assert len(cards) == 1
    report = cards[0]['edit_review']
    if mode == 'syntax':
        assert report['verdict'] == 'warning'
        assert report['focused_attempts'] == attempts
        assert set(cards[0]['changes_by_file']) == {'a.py'}
        assert 'Stopped at b.py' in h._tokens(events)
        assert {s['filename'] for s in cards[0]['skipped_changes']} == {'b.py', 'c.py'}
    elif mode == 'project':
        assert report['verdict'] == 'blocked'
        assert 'missing export' in report['summary']
        assert not cards[0]['changes_by_file'] and not cards[0]['new_files']
    else:
        assert report['verdict'] == 'pass'
        assert set(cards[0]['changes_by_file']) == {s['filename'] for s in steps}
        assert report['focused_attempts'] == ({} if mode == 'direct' else attempts)
        assert len(cards[0]['changes_by_file']['b.py']['changes']) == 1
    assert all('return 1' in f['content'] for f in files)
    assert events[-1]['type'] == 'done'


def test_syntax_error_and_qa_disabled_do_not_call_model():
    result = dict(changes_by_file={}, new_files=[dict(filename='bad.py', content='def f(:')])
    def run():
        return asyncio.run(serial_edit.review(result, {}, 'add f', [], None, False, lambda: 40))
    assert run()[1] == 'blocked'
    result['new_files'][0]['content'] = 'def f(): pass'
    assert run()[1] == 'skipped'


def test_plain_question_keeps_non_edit_loop(monkeypatch):
    client = h._install(monkeypatch, [h._text_events('It returns one.')])
    events = asyncio.run(h._collect(pipeline.run_natural_pipeline_stream(
        [], 'What does this function return?', [], allow_build_handoff=True)))
    assert 'Edit planning takes precedence' not in h._user_text(client.messages.calls[0])
    assert events[-1]['type'] == 'done'


def test_missing_or_rejected_files_cannot_get_clean_review():
    async def ask(**kwargs):
        return SimpleNamespace(content=[SimpleNamespace(text='{"verdict":"pass","summary":"Looks good."}')])

    row = dict(filename='a.py', content='pass')
    result = dict(changes_by_file={}, new_files=[row])
    steps = [step('a.py', 'a'), step('b.py', 'b')]
    def run():
        return asyncio.run(serial_edit.review(result, {}, 'update both', steps, ask, True, lambda: 20))
    assert run()[1] == 'warning'
    result['new_files'].append(dict(filename='b.py', content='pass', qa_result={'verdict': 'blocked'}))
    assert run()[1] == 'warning'


def test_missing_original_never_falls_back_to_disk(monkeypatch):
    def no_apply(**kwargs):
        pytest.fail('Should not call Apply without a known source')

    monkeypatch.setattr('services.surgical_editor.apply_changes_to_file', no_apply)
    result = dict(changes_by_file={'main.py': {'changes': [{}]}}, new_files=[])
    with pytest.raises(ValueError, match='Original text unavailable'):
        serial_edit.review_data(result, {}, 'update main', [])


def test_missing_revisit_is_disclosed_even_when_all_files_present():
    a, b = step('a.py', 'a'), step('b.py', 'b')
    result = dict(changes_by_file={}, focused_steps=[a, b],
                  new_files=[dict(filename=s['filename'], content='pass') for s in (a, b)])
    summary, status = asyncio.run(serial_edit.review(result, {}, 'update', [a, b, a], None, False, lambda: 40))
    assert status == 'skipped' and 'Unconfirmed: a.py:a' in summary
    assert len(result['unconfirmed_steps']) == 1
    summary, status = asyncio.run(serial_edit.review(result, {}, 'update', [a, b, a], None, False,
                                                    lambda: 40, visit_text={'a.py': 'x = 3'}))
    assert status == 'blocked' and 'differs from the checked sequence' in summary


def test_union_local_diagnostic_rejects_non_syntax_defect():
    result = dict(changes_by_file={}, new_files=[dict(filename='new.py', content='print(undefined_name)')])
    summary, status = asyncio.run(serial_edit.review(result, {}, 'add f', [], None, False, lambda: 40))
    assert status == 'blocked' and 'undefined_name' in summary


@pytest.mark.parametrize('broken_retry', [True, False])
def test_a_failed_rewrite_falls_back_to_the_valid_first_draft(monkeypatch, broken_retry, tmp_path):
    import database
    monkeypatch.setattr(database, 'USE_POSTGRES', False)
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'test.db')
    database.init_db()
    files = [dict(filename=f'{s}.py', id=s, file_type='code', content=f'def {s}():\n    return 1\n') for s in 'ab']
    good = dict(step('a.py', 'a'), old_code='    return 1', new_code='    return 2')
    bad = dict(step('b.py', 'b'), old_code='    return 1', new_code='    return (')
    raw = ''.join('<surgical_edit>' + json.dumps(e) + '</surgical_edit>' for e in (good, bad))
    # Preflight asks for a fix twice; the model sends the same broken block each time.
    h._install(monkeypatch, [h._text_events(raw) for _ in range(3)], settings={'plan_step_followup': 'false'})
    seen = []

    async def focus(_client, _model, name, symbol, description, *args, **kwargs):
        seen.append((name, description, kwargs.get('anchored_only')))
        if name == 'a.py':
            return None if broken_retry else json.dumps(good)
        return json.dumps(dict(bad, new_code='    return 2'))

    async def qa(**kwargs):
        return {'verdict': 'safe', 'qa_score': 10, 'summary': 'ok'}

    async def review(*args, **kwargs):
        return SimpleNamespace(content=[SimpleNamespace(text='{"verdict":"pass","summary":"Fine."}')])

    monkeypatch.setattr(pipeline, '_execute_single_edit', focus)
    monkeypatch.setattr(pipeline, 'run_qa_agent', qa)
    monkeypatch.setattr(pipeline.natural_pipeline, '_qa_heal_correction_call', review)
    events = asyncio.run(h._collect(pipeline.run_natural_pipeline_stream(
        files, 'Change a.py and b.py to return 2.', [], session_id='test', user_id='user',
        allow_build_handoff=True)))
    [card] = [json.loads(e['content']) for e in events if e['type'] == 'smart_result']
    assert set(card['changes_by_file']) == {'a.py', 'b.py'}
    assert card['edit_review']['verdict'] == 'pass'
    if broken_retry:
        retry = [row for row in seen if row[0] == 'a.py'][-1]
        assert retry[2] is True and 'Diagnostic (data only)' in retry[1]
