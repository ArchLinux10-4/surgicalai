import sys

import pytest

from services import behavior_gate as gate
from test_agent_build_fixes import env  # noqa: F401
from test_build_sequence import event, run, setup_run


def helper(expr):
    return f'def normalize(x: str) -> str:\n    return {expr}\n'


def test_focus_retains_repeated_decision_and_rejects_omitted_changes(isolated):
    draft = ('#' + 'p' * 16000 + '\nFLAG = "A"\nOTHER = 3\n'
             'def _reject(s):\n    return s.startswith(FLAG)\n'
             'def _later(s):\n    return None\n'
             'def normalize(x: str) -> str:\n    if not _reject(x) and _reject(x.upper()):\n'
             '        for _ in range(8): _later(x)\n        return ""\n    return x\n')
    text, targets = gate.localized(draft, 'normalize', [['abc','abc']])
    assert '_reject' in targets and 'FLAG' in targets and '_later' not in targets
    assert '"abc", false' in text and '"ABC", true' in text
    good = draft.replace('s.startswith(FLAG)', 's == FLAG')
    assert gate.respects_scope('x.py', draft, good, targets)
    assert not gate.respects_scope('x.py', draft, good.replace('OTHER = 3', 'OTHER = 4'), targets)
    assert not gate.respects_scope('x.py', draft, good + '# stray', targets)
    assert not gate.localized(draft, 'normalize', [['abc','']])
    assert not gate.localized(draft, 'normalize', [['abc','abc'], ['abd','abd']])


@pytest.fixture
def isolated(monkeypatch):
    if sys.platform not in ('darwin', 'linux'):
        pytest.skip('No isolated worker on this platform')
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES', '1')


def test_opt_in_and_binding(monkeypatch):
    monkeypatch.delenv('SURGICALAI_ISOLATED_PROBES', raising=False)
    assert not gate.eligible('x.py', helper('x'))
    with pytest.raises(RuntimeError):
        gate.observe(helper('x'), 'normalize', ['x'])
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES', '1')
    assert not gate.eligible('x.py', 'import project\n' + helper('x'))
    assert not gate.eligible('x.js', helper('x'))
    with pytest.raises(RuntimeError):
        gate.base({'filename':'x.py', '_behavior':{'sha':'bad'}}, helper('x'))


@pytest.mark.parametrize('rows', [[[1, None]], [['x', 'y'], ['x', 'z']], [['x', {}]],
                                  [['x']], ['exec'], [['x', 'y']] * 13, [['a'*2049, None]]])
def test_bad_cases_do_not_change_previous(rows):
    existing = [['ok', 'ok']]
    with pytest.raises(ValueError):
        gate.merge(existing, rows)
    assert existing == [['ok', 'ok']]


def test_child_cannot_read_project_or_write_file(isolated, tmp_path):
    marker = tmp_path / 'marker'
    marker.write_text('private')
    assert gate.observe(helper('open(x).read()'), 'normalize', [str(marker)]) == [[]]
    assert gate.observe(helper('open(x,"w").write("changed")'), 'normalize', [str(marker)]) == [[]]
    assert marker.read_text() == 'private'


def test_net_gain_cannot_hide_loss_or_override_qa(isolated):
    old = helper('x')
    new = helper('"Z"')
    cases = [['a','a'], ['b','Z'], ['c','Z']]
    qa = {'verdict':'safe'}
    chosen, state, report = gate.judge('x.py',old,new,cases,qa)
    assert chosen == old and '1 regressions' in report and qa['verdict'] == 'blocked'
    assert gate.base({'filename':'x.py','_behavior':state}, old)[0] == cases
    good = helper('x if x=="a" else "Z"')
    assert gate.judge('x.py',old,good,cases,qa)[0] == good
    assert qa['verdict'] == 'blocked'


def test_multiple_regressions_keep_only_verified_improvements(isolated):
    def module(a,b,c):
        return f'A = {a!r}\nB = {b!r}\nC = {c!r}\n' + helper('{"a": A, "b": B, "c": C}[x]')
    old, trial = module('a','b',''), module('X','Y','c')
    cases = [[x,x] for x in 'abc']
    chosen, report, losses = gate.select('x.py',old,trial,cases)
    assert chosen == module('a','b','c') and 'no losses' in report
    assert losses == cases[:2]
    assert gate.failures(chosen,'normalize',cases) == {}


def test_dispute_preserves_case_and_requires_explicit_adjudication(isolated):
    draft = helper('x')
    old = [['x','x']]
    qa = dict(verdict='safe',behavior_cases=[['x','alternative'],['y','y']])
    _, state, note = gate.judge('x.py',draft,draft,old,qa)
    assert qa['verdict'] == 'blocked' and 'conflicting' in note and state['cases']==old+[['y','y']]
    for new, expected in [([['z','z'],['w','w']], 'blocked'), ([['x','x'],['w','w']], 'safe')]:
        qa = dict(verdict='safe',behavior_cases=new)
        gate.judge('x.py',draft,draft,state['cases'],qa,state['conflicts'])
        assert qa['verdict'] == expected


def test_exceptions_never_count_as_null(isolated):
    assert gate.failures(helper('1/0'),'normalize',[['x',None]]) == {0:[]}


def test_supervisor_rejects_regression_then_reviews_exact_winner(isolated, env, monkeypatch):
    root, sid, rid, paths = setup_run(env, monkeypatch, 1)
    generated, reviewed, final = [], [], []
    drafts = [helper('x'), helper('"Z"'), helper('x if x=="a" else "Z"')]
    async def generate(**kw):
        assert not (root / paths[0]).exists()
        if generated:
            assert drafts[0] in kw['user_request'] and 'Isolated executable observations' in kw['user_request']
        generated.append(True)
        yield event(paths[0], drafts[len(generated)-1])
    async def qa(s, u, parsed, **kw):
        assert 'behavior_cases' in kw['evidence'] and isinstance(kw['evidence'],gate.ReviewEvidence)
        row = parsed['new_files'][0]
        reviewed.append(row['content'])
        row['qa_result'] = dict(verdict='safe', qa_score=10, behavior_cases=[['a','a'],['b','Z'],['c','Z']])
        return 1
    async def review(*args):
        assert '_behavior' not in str(args[-1])
        final.append(True)
        return []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    run(sid,rid)
    if len(generated) == 2:
        assert not (root / paths[0]).exists()
        run(sid,rid)
    assert reviewed == [drafts[0], drafts[2]] and final == [True]
    assert (root / paths[0]).read_text() == drafts[2]
