"""Exercise actual multi-window Edit loop with deterministic model replies."""
import asyncio
import inspect
import json
import textwrap
from types import SimpleNamespace as NS

import pytest
from services import heal_windows as heal
from services.pipeline import natural_pipeline as pipeline

_SRC = inspect.getsource(pipeline.run_natural_pipeline_stream)


def test_exact_callers_and_explicit_lines_not_all_prose_references():
    lines = ['const doStream = (text, title) => {}', 'doStream(text)',
             'await doStream?.(text)', 'doStreamHistory(text)', '// doStream(old)',
             'const ref = doStream;', 'const [chatTitle, setTitle] = state()',
             'otherThing()', 'unrelated()', 'const call = 1']
    qa = {'summary': 'doStream and chatTitle are incomplete',
          'issues': [{'message': 'lines 9–10'}], 'downstream_risks': ['otherThing']}
    assert heal.evidence_lines(qa, '\n'.join(lines), {'doStream', 'chatTitle', 'otherThing'}) == {0, 1, 2, 6, 8, 9}
    assert not heal.evidence_lines({'summary': 'lines 1-9999999'}, 'text', set())


def test_budget_charges_context_and_reserves_review_time():
    b = heal.HealBudget(calls=1)
    b.charge(100)
    with pytest.raises(TimeoutError, match='call limit'):
        b.charge(100)
    with pytest.raises(TimeoutError, match='time limit'):
        b.remaining(30)


def _stream(call, budget=None):
    # Execute the real inline async generator loop; no network, git or filesystem writes.
    src = _SRC
    start = src.index('            for _mw_pos, _mw_idx in enumerate(_multi_window_pending):')
    stop = src.index('            _dlog("qa_retry_fixed_indices"', start)
    body = textwrap.indent(textwrap.dedent(src[start:stop]), '    ')
    code = '\n'.join(f'const n{i} = {i};' for i in range(450)) + '\n'
    change = dict(filename='Panel.tsx', symbol=NS(code=code, name='Panel'),
                  new_code=code, description='fix callers', change_id='c1')
    windows = []
    for i in (20, 320):
        part = '\n'.join(code.splitlines()[i:i+45])
        windows.append(dict(window_start=i, window_end=i+44, window_line_count=45,
                            numbered_broken=part, numbered_original=part,
                            changed_line_count=1, cluster_index=len(windows)))
    env = dict(vars(pipeline), **{k: v for k, v in vars(heal).items() if not k.startswith('_')})
    env.update(_multi_window_pending=[0], _correction_window_info={0: windows},
               _multi_window_meta={0: {'targets': set()}}, _qa_diff_first=True,
               _qa_auto_fix_rounds=1, _qa_retry_round=0, _correction_history={},
               _mw_stopped=set(), _pipeline_over_budget=lambda: False,
               _pipeline_elapsed=lambda: 0, PIPELINE_DEADLINE_S=810,
               change_shells=[change], qa_results=[{'qa_score': 2}], fixed_indices=[],
               _qa_heal_correction_model=lambda *_: 'test', _qa_heal_correction_call=call,
               _dlog=lambda *a, **kw: None, aclient=None, arch_model='test',
               session_id='s', user_id='u', system_prompt='', sse=lambda x: x,
               EDIT_OPEN='<surgical_edit>', EDIT_CLOSE='</surgical_edit>')
    exec('async def stream(_mw_budget):\n' + body, env)
    return env['stream'](budget), env, windows


def test_insufficient_budget_does_not_start_an_impossible_batch():
    calls = []

    async def provider(*args, **kwargs):
        calls.append(kwargs)

    async def run():
        stream, env, _ = _stream(provider, heal.HealBudget(calls=1))
        events = [ev async for ev in stream if ev['type'] == 'qa_progress']
        assert 'Insufficient calls' in events[-1]['detail']
        assert not calls and not env['fixed_indices']

    asyncio.run(run())


@pytest.mark.parametrize('failure', [None, 'decline', 'wrong_target', 'multiple'])
def test_only_retry_rejected_region_and_never_promote_partial(failure):
    calls = []

    async def provider(*args, **kwargs):
        calls.append(kwargs['messages'][0]['content'])
        idx = 1 if len(calls) == 1 else 0
        data = {'new_code': windows[idx]['numbered_broken'].replace('const ', 'let ')}
        if len(calls) == 2:
            data['new_code'] = 'truncated'
        if len(calls) == 3 and failure == 'wrong_target':
            data['filename'] = 'Other.tsx'
        reply = '<surgical_edit>' + json.dumps(data) + '</surgical_edit>'
        if len(calls) == 3 and failure == 'decline':
            reply = 'need context'
        if len(calls) == 3 and failure == 'multiple':
            reply += reply
        return NS(content=[NS(text=reply)])

    stream, env, windows = _stream(provider)
    change = env['change_shells'][0]

    async def run():
        return [ev async for ev in stream if ev['type'] == 'qa_progress']

    events = asyncio.run(run())
    assert len(calls) == 3 and 'content-loss guard' in calls[-1]
    assert [e['window'] for e in events] == [1, 2, 2, 2]
    assert events[0]['start_line'] == 321 and events[0]['end_line'] == 365
    assert all(e['phase'] == 'fixing' and e['change_id'] == 'c1' and e['windows'] == 2 for e in events)
    if failure:
        assert events[-1]['detail'].startswith('Held')
        assert not env['fixed_indices'] and change['new_code'] == change['symbol'].code
        assert env['_mw_stopped'] == {0}
    else:
        assert env['fixed_indices'] == [0]
        assert 'let n320' in change['new_code'] and 'let n20' in change['new_code']
        assert change['new_code'].endswith('\n')


@pytest.mark.parametrize('mode', ['close', 'cancel', 'timeout'])
def test_stream_owns_inflight_provider(monkeypatch, mode):
    started, finished = asyncio.Event(), asyncio.Event()
    budget = heal.HealBudget()

    async def provider(*args, **kwargs):
        started.set()
        if mode == 'timeout':
            budget.until = 0
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    real_wait = asyncio.wait

    async def fast_wait(tasks, timeout):
        return await real_wait(tasks, timeout=min(timeout, .002))

    monkeypatch.setattr(asyncio, 'wait', fast_wait)

    async def run():
        stream, env, _ = _stream(provider, budget)
        if mode == 'cancel':
            async def consume():
                async for _ in stream:
                    pass
            task = asyncio.create_task(consume())
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            async for ev in stream:
                if mode == 'close' and ev.get('heartbeat'):
                    assert ev['window'] == 1 and ev['model'] == 'test'
                    await stream.aclose()
                    break
            if mode == 'timeout':
                assert env['_mw_stopped'] == {0}
        assert finished.is_set() and not env['fixed_indices']

    asyncio.run(run())
