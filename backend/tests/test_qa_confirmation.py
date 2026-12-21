"""Unexecuted review claims may become executed probes; they can never approve or authorize a repair alone."""
import json

import pytest

from services import build_qa_lab as lab

RULE = 'Reject code-only input and return a short title for prose requests'


def _fake_gate(monkeypatch):
    def observe(source, name, inputs):
        return [[('Return ' + x[7:]) if x.startswith('return ') else x.upper()] for x in inputs]
    monkeypatch.setattr(lab.gate, 'eligible', lambda filename, source: 'title_from_prompt')
    monkeypatch.setattr(lab.gate, 'observe', observe)


def _evidence():
    ctx = lab.Session('evidence')
    ctx.saved, ctx.request_key, ctx.requirement = None, 'plan', RULE
    ctx.checkpoints, ctx.tool_labels = [], []

    async def save(row):
        ctx.checkpoints.append(json.loads(json.dumps(row)))
        ctx.saved = ctx.checkpoints[-1]

    async def run_tool(label, fn, *args):
        ctx.tool_labels.append(label)
        return fn(*args)
    ctx.save, ctx.run_tool = save, run_tool
    return ctx


def _decisions(n):
    return [dict(id=i, status='supported', basis=RULE) for i in range(n)]


def _scripted(scout_cases, second_scout=None, claims=('code trace: return x',), second_verdict_safe=False):
    calls = []

    async def call(context):
        calls.append(type(context).__name__)
        if isinstance(context, lab.ProbeRequest):
            if calls.count('ProbeRequest') == 1:
                return dict(phase='probe_request', behavior_cases=scout_cases)
            return dict(phase='probe_request', behavior_cases=second_scout)
        n = len(json.loads(str(context).rsplit('\n', 1)[1]))
        if calls.count('VerdictRequest') == 1:
            return dict(verdict='blocked', qa_score=4, logic_errors=list(claims), test_decisions=_decisions(n))
        return dict(verdict='safe' if second_verdict_safe else 'blocked', qa_score=4,
                    logic_errors=[] if second_verdict_safe else ['reproduced'], test_decisions=_decisions(n))
    return call, calls


@pytest.mark.asyncio
async def test_unconfirmed_claim_becomes_reproduced_mismatch_within_the_supervisor_example_limit(monkeypatch):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    first = [['a b', 'A B'], ['c d', 'C D']]
    second = [['return x', None], ['e f', 'E F']]
    call, calls = _scripted(first, second)
    result = await lab.investigate(call, 'a.py', 'draft', ctx)
    assert calls == ['ProbeRequest', 'VerdictRequest', 'ProbeRequest', 'VerdictRequest']
    assert result['verdict'] == 'blocked' and result['logic_errors'] == [json.dumps(['return x', None, 'Return x'])]
    assert [c[0] for c in result['behavior_cases']] == ['return x', 'e f'] and 2 <= len(result['behavior_cases']) <= 12
    assert ctx.tool_labels == ['Isolated Python tests', 'Isolated Python confirmation tests']
    assert 'confirm' in ctx.checkpoints[-1] and ctx.checkpoints[-1]['cases'] == first
    assert 'logic_errors' in result['observations_for_review']


@pytest.mark.asyncio
async def test_claims_with_no_reproduction_stay_unconfirmed_and_never_approve(monkeypatch):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    call, calls = _scripted([['a b', 'A B'], ['c d', 'C D']], [['x y', 'X Y'], ['z w', 'Z W']])
    with pytest.raises(lab.UnconfirmedFinding):
        await lab.investigate(call, 'a.py', 'draft', ctx)
    assert calls.count('ProbeRequest') == 2 and calls.count('VerdictRequest') == 2


@pytest.mark.asyncio
async def test_safe_second_verdict_never_approves(monkeypatch):
    _fake_gate(monkeypatch)
    for second, raises in (([['return x', None], ['e f', 'E F']], False), ([['x y', 'X Y'], ['z w', 'Z W']], True)):
        ctx = _evidence()
        call, _ = _scripted([['a b', 'A B'], ['c d', 'C D']], second, second_verdict_safe=True)
        if raises:
            with pytest.raises(lab.UnconfirmedFinding):
                await lab.investigate(call, 'a.py', 'draft', ctx)
        else:
            # A measured mismatch is blocked whatever the reviewer's wording; it is never approved.
            assert (await lab.investigate(call, 'a.py', 'draft', ctx))['verdict'] == 'blocked'


@pytest.mark.asyncio
@pytest.mark.parametrize('second', [[['a b', 'A B'], ['c d', 'C D']], [['only new', 'ONLY NEW']], 'bad'])
async def test_confirmation_requires_new_executable_inputs(monkeypatch, second):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    call, calls = _scripted([['a b', 'A B'], ['c d', 'C D']], second)
    with pytest.raises((lab.UnconfirmedFinding, ValueError)):
        await lab.investigate(call, 'a.py', 'draft', ctx)
    assert calls.count('VerdictRequest') == 1


@pytest.mark.asyncio
async def test_resume_reuses_saved_confirmation_probes_without_another_design_call(monkeypatch):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    first, second = [['a b', 'A B'], ['c d', 'C D']], [['return x', None], ['e f', 'E F']]
    call, calls = _scripted(first, second)
    real = ctx.run_tool
    state = {'n': 0}

    async def interrupted(label, fn, *args):
        state['n'] += 1
        if state['n'] == 2:
            raise RuntimeError('interruption')
        return await real(label, fn, *args)
    ctx.run_tool = interrupted
    with pytest.raises(RuntimeError, match='interruption'):
        await lab.investigate(call, 'a.py', 'draft', ctx)
    ctx.run_tool = real
    resumed, calls2 = _scripted(first, None)
    result = await lab.investigate(resumed, 'a.py', 'draft', ctx)
    assert calls2 == ['VerdictRequest', 'VerdictRequest'] and result['verdict'] == 'blocked'


@pytest.mark.asyncio
async def test_tampered_confirmation_checkpoint_is_rejected(monkeypatch):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    call, _ = _scripted([['a b', 'A B'], ['c d', 'C D']], [['return x', None], ['e f', 'E F']])
    real = ctx.run_tool
    state = {'n': 0}

    async def interrupted(label, fn, *args):
        state['n'] += 1
        if state['n'] == 2:
            raise RuntimeError('interruption')
        return await real(label, fn, *args)
    ctx.run_tool = interrupted
    with pytest.raises(RuntimeError):
        await lab.investigate(call, 'a.py', 'draft', ctx)
    ctx.saved['confirm']['cases'][0][1] = 'changed'
    ctx.run_tool = real
    resumed, _ = _scripted(None, None)
    with pytest.raises(RuntimeError, match='checkpoint'):
        await lab.investigate(resumed, 'a.py', 'draft', ctx)


@pytest.mark.asyncio
async def test_a_single_supported_probe_cannot_slip_past_the_example_limit(monkeypatch):
    _fake_gate(monkeypatch)
    ctx = _evidence()
    call, _ = _scripted([['a b', 'A B'], ['c d', 'C D']], [['return x', None], ['e f', 'E F']])
    original = lab.adjudicate

    def one_supported(review, rows, requirement=''):
        if rows[0]['input'] == 'return x':
            review = {**review, 'test_decisions': [dict(id=0, status='supported', basis=RULE),
                                                   dict(id=1, status='disputed', basis=RULE)]}
        return original(review, rows, requirement)
    monkeypatch.setattr(lab, 'adjudicate', one_supported)
    with pytest.raises(ValueError, match='disputed'):
        await lab.investigate(call, 'a.py', 'draft', ctx)


# --- a malformed structured answer gets exactly one correction round; judgments never do ---
def _verdict_script(bases, final_bases=None):
    calls = []

    async def call(context):
        calls.append(str(context))
        use = bases if len(calls) == 1 else (final_bases if final_bases is not None else bases)
        return dict(verdict='safe', qa_score=9, test_decisions=[dict(id=i, status='supported', basis=b) for i, b in enumerate(use)])
    return call, calls


@pytest.mark.asyncio
async def test_non_verbatim_quote_is_corrected_once_and_never_accepted():
    rows = [dict(id=i, input=str(i), proposed='x', actual='x', matched=True) for i in range(2)]
    call, calls = _verdict_script([RULE, 'Reject code-only input, and a short title'], [RULE, RULE])
    result = await lab.decide(call, lab.VerdictRequest('ctx'), rows, RULE)
    assert len(calls) == 2 and 'REJECTED BY THE VALIDATOR' in calls[1] and 'verbatim' in calls[1]
    assert len(result['behavior_cases']) == 2
    call, calls = _verdict_script([RULE, 'Reject code-only input, and a short title'])
    with pytest.raises(lab.AdjudicationFormat):
        await lab.decide(call, lab.VerdictRequest('ctx'), rows, RULE)
    assert len(calls) == 2          # one correction only, then the pause is kept


@pytest.mark.asyncio
async def test_a_judgment_is_not_retried_as_if_it_were_a_typo():
    rows = [dict(id=i, input=str(i), proposed='x', actual='x', matched=True) for i in range(2)]
    calls = []

    async def call(context):
        calls.append(1)
        return dict(verdict='blocked', qa_score=4, logic_errors=['trace'],
                    test_decisions=[dict(id=i, status='supported', basis=RULE) for i in range(2)])
    with pytest.raises(lab.UnconfirmedFinding):
        await lab.decide(call, lab.VerdictRequest('ctx'), rows, RULE)
    assert len(calls) == 1
