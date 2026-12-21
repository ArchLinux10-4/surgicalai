import sys

import pytest

from services import behavior_gate as gate
from test_agent_build_fixes import env  # noqa: F401
from test_build_sequence import event, run, setup_run


def helper(expr):
    return f'def normalize(x: str) -> str:\n    return {expr}\n'


@pytest.mark.parametrize('limits,expected', [((-1,-1),192), ((100,100),100), ((64,100),64)])
def test_mac_cap_accounts_for_preloaded_map_without_raising_limits(limits, expected):
    from services.behavior_worker import _darwin_limit
    from types import SimpleNamespace
    mapped = 400 << 30
    original = tuple(mapped + (x << 20) if x >= 0 else -1 for x in limits)
    calls = []
    resource = SimpleNamespace(RLIMIT_DATA=2, RLIM_INFINITY=-1,
        getrlimit=lambda key: calls[-1][1] if calls else original,
        setrlimit=lambda key, pair: calls.append((key, pair)))
    _darwin_limit(resource, mapped)
    assert calls == [(2, (mapped + (expected << 20),) * 2)]


def test_mac_cap_rejects_invalid_measurement_and_unconfirmed_limit():
    from services.behavior_worker import _darwin_limit
    from types import SimpleNamespace
    calls = []
    resource = SimpleNamespace(RLIMIT_DATA=2, RLIM_INFINITY=-1,
        getrlimit=lambda key: (1000,1000), setrlimit=lambda key, pair: calls.append(pair))
    for value in (None, True, 0, -2, 1000, 1 << 63):
        with pytest.raises(RuntimeError):
            _darwin_limit(resource, value)
    assert not calls
    resource.getrlimit = lambda key: (-1,-1)
    with pytest.raises(RuntimeError, match='confirm'):
        _darwin_limit(resource, 100)
    assert len(calls) == 1


def test_worker_setup_failure_never_scores_or_executes(monkeypatch, tmp_path):
    import subprocess
    from services import behavior_worker as worker
    from pathlib import Path
    import json
    marker = tmp_path / 'must-not-run'
    source = f'open({str(marker)!r}, "w").close()\n' + helper('x')
    setup = ('import runpy,sys; m=runpy.run_path(sys.argv[1]); '
             'm["_main"].__globals__["_confine"]=lambda: 1/0; m["_main"]()')
    proc = subprocess.run([sys.executable, '-I', '-B', '-S', '-c', setup, str(Path(worker.__file__).resolve())],
        input=json.dumps([source,'normalize',['ok'],False,False]).encode(), capture_output=True, timeout=8)
    assert proc.returncode == 78 and not marker.exists() and not proc.stdout
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    monkeypatch.setattr(worker.subprocess, 'run', lambda *args, **kw: proc)
    with pytest.raises(RuntimeError, match='isolation setup failed'):
        gate.failures(source,'normalize',[['ok', None]])


def test_native_mac_limit_is_installed_in_disposable_child():
    if sys.platform != 'darwin':
        pytest.skip('Requires Mach task_info and the Darwin kernel')
    import subprocess
    from services import behavior_worker as worker
    code = '''import runpy, sys, resource
m=runpy.run_path(sys.argv[1])
before=resource.getrlimit(resource.RLIMIT_DATA)
mapped=m['_darwin_mapped_bytes']()
m['_darwin_limit'](resource, mapped)
soft,hard=resource.getrlimit(resource.RLIMIT_DATA)
assert mapped < soft == hard <= mapped + (192 << 20)
assert all(soft <= n for n in before if n != resource.RLIM_INFINITY)
print('confirmed')'''
    result = subprocess.run([sys.executable,'-I','-B','-S','-c',code,worker.__file__],
                            capture_output=True,text=True,timeout=8)
    assert result.returncode == 0 and result.stdout.strip() == 'confirmed', result.stderr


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


def test_interdependent_pair_survives_two_independent_losses(isolated):
    def module(a, b, c, d):
        return f'A = {a}\nB = {b}\nC = {c}\nD = {d}\n' + helper(
            'str({"product": A*B, "left": C, "right": D}[x])')
    before, trial = module(0,0,1,1), module(2,3,0,0)
    cases = [['product','6'],['left','1'],['right','1']]
    assert set(gate.failures(before,'normalize',cases)) == {0}
    assert set(gate.failures(trial,'normalize',cases)) == {1,2}
    for rows in (cases, cases[::-1]):
        winner, reason, lost = gate.select('x.py',before,trial,rows)
        assert winner == module(2,3,1,1) and 'no losses' in reason
        assert sorted(lost) == sorted(cases[1:])
        assert not gate.failures(winner,'normalize',rows)


def test_two_edits_inside_one_function_are_separable(isolated):
    before = 'def normalize(x: str) -> str:\n    value = x\n    return value\n'
    correct = before.replace('value = x', 'value = x.strip()')
    trial = correct.replace('return value','return value.lower()')
    cases = [[' a ', 'a'], ['B', 'B']]
    picked, reason, losses = gate.select('x.py',before,trial,cases)
    assert picked == correct and reason and losses == [cases[1]]
    for unsafe in ('import math\n' + trial, trial.replace('x: str','x: str = ""'),
                   trial.replace('value = x.strip()', 'value = x.strip(); value = value')):
        assert gate.select('x.py',before,unsafe,cases) == (unsafe, '', [])


def test_unstable_subset_does_not_win(isolated):
    before = 'seen = []\nBAD = False\n' + helper('"x"')
    trial = before.replace('False','True').replace('    return "x"',
        '    seen.append(x)\n    return "wrong" if BAD else ("x" if x == "c" else str(len(seen)))')
    cases = [['a','1'],['b','2'],['c','x']]
    # A superficially better subset depends on call order.
    subset = trial.replace('True','False')
    assert not gate.failures(subset,'normalize',cases)
    assert set(gate.failures(subset,'normalize',cases[::-1])) == {2}
    assert gate.select('x.py',before,trial,cases) == (trial, '', [])


def test_archive_compares_both_on_expanded_suite_without_renewing_attempts(isolated):
    import json
    baseline, trial = helper('x'), helper('x.upper()')
    prior = helper('x.upper() if x == "a" else "bad"')
    cases = [['a','A'], ['b','B'], ['c','c']]
    old = dict(source=prior, sha=gate.digest(prior), baseline=gate.digest(baseline),
               count=7, validation_start=1, failed=[1])
    assert gate.after_review(baseline,trial,cases[:2],cases,'normalize',old) is None
    reserve = gate.reserve_draft('x.py',baseline,cases,old,trial)
    assert reserve['source'] == trial and reserve['failed'] == [2] and 'count' not in reserve
    assert gate.reserve_draft('x.py',baseline,cases,reserve,prior) == reserve
    qa = {'verdict':'safe'}
    chosen,state,_ = gate.judge('x.py',baseline,trial,cases,qa)
    assert chosen == baseline and qa['verdict'] == 'blocked'
    held = json.loads(json.dumps(dict(filename='x.py',_behavior=dict(state,reserve=reserve))))
    assert 'archived' in gate.base(held,baseline)[1]
    for key in ('source','filename','baseline','suite','sha'):
        held['_behavior']['reserve'] = dict(reserve, **{key:'stale'})
        with pytest.raises(RuntimeError):
            gate.base(held,baseline)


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


def test_redesign_requires_explicit_baseline_and_only_once(isolated, monkeypatch):
    source = helper('x.strip()')
    cases = [[' a ', 'a'], ['x', 'y']]
    row = dict(filename='x.py', state='held', pending=[{}], repair_mode='component',
               _held_creation=source, _behavior={'name':'normalize'})
    monkeypatch.delenv('SURGICALAI_REDESIGN_BASELINE', raising=False)
    assert not gate.redesign_context(row, cases, [])
    monkeypatch.setenv('SURGICALAI_REDESIGN_BASELINE', gate.digest(source))
    text = gate.redesign_context(row, cases, [])
    assert 'normalize(x: str)' in text and 'x.strip()' not in text and '["x","y"]' in text
    assert not gate.redesign_context(row, cases, [{'_redesign_of':gate.digest(source)}])
    assert not gate.redesign_context({**row,'_held_creation':source+'\n'}, cases, [])
    assert not gate.redesign_context({**row,'state':'checked'}, cases, [])
    assert not gate.redesign_context(row, [], [])
    monkeypatch.delenv('SURGICALAI_PROBE_TEXT_LIBS', raising=False)
    assert not gate.eligible('x.py','import icu\n'+source)
    monkeypatch.setenv('SURGICALAI_PROBE_TEXT_LIBS', '1')
    assert gate.eligible('x.py','import icu, sqlparse\n'+source) == 'normalize'
    assert not gate.eligible('x.py','import project\n'+source)


def test_alternative_progress_is_bounded_and_never_authorizes_write(isolated):
    base, trial = helper('x'), helper('x.upper()')
    cases = [['a', 'A'], ['b', 'B']]
    qa = dict(verdict='safe', behavior_cases=[['c','c'],['d','d']])
    selected, state, _ = gate.judge('x.py', base, trial, cases, qa)
    assert selected == base and qa['verdict'] == 'blocked'
    prior = {'count':3, 'failed':None}
    alt = gate.retain_alternative(base, trial, state['cases'], 'normalize', prior)
    assert alt['failed'] == [2,3] and alt['count'] == 4
    assert alt['baseline'] == gate.digest(base) and alt['sha'] == gate.digest(trial)
    assert gate.retain_alternative(base, trial, state['cases'], 'normalize', alt) is None
    assert gate.retain_alternative(base, trial, state['cases'], 'normalize', dict(alt,count=1)) is None
    assert cases == [['a', 'A'], ['b', 'B']]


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
    from services import build_journal
    from services.build_verification import project_identity
    files, history = build_journal.load(sid, rid, project_identity(sid))
    suite = gate.contracts(history)[paths[0]]
    assert suite['cases'] == [['a','a'],['b','Z'],['c','Z']]
    assert not gate.final_errors(history, files)
    assert gate.final_errors(history, {paths[0]: (None, drafts[0])})
    assert not any('_held_creation' in row for row in history)
    identity = project_identity(sid)
    key = (paths[0], gate.digest(drafts[2]))
    inherited = gate.prior_contracts(sid, 'next', identity, set(paths))
    assert inherited == {key: suite}
    assert (paths[0], gate.digest(drafts[0])) not in inherited
    assert not gate.prior_contracts(sid, rid, identity, set(paths))
    assert not gate.prior_contracts(sid, 'next', identity[:-1] + ('other',), set(paths))
    assert not gate.prior_contracts('other', 'next', identity, set(paths))
    assert not gate.prior_contracts(sid, 'next', (), set(paths))
    assert not gate.prior_contracts(sid, 'next', identity, {'other/' + paths[0]})
    monkeypatch.delenv('SURGICALAI_ISOLATED_PROBES')
    assert not gate.prior_contracts(sid, 'next', identity, set(paths))
    with pytest.raises(RuntimeError):
        gate.final_errors(history, files)


def test_replay_rejects_order_dependence_and_changed_contract(isolated):
    source = 'seen = []\ndef normalize(x: str) -> str:\n    seen.append(x)\n    return str(len(seen))\n'
    cases = [['a', '1'], ['b', '2']]
    state = dict(name='normalize', cases=cases, sha=gate.digest(source))
    suite = gate.contract('one.py', source, state)
    assert not gate.failures(source, 'normalize', cases)
    assert '0/2' in gate.replay('one.py', source, suite)
    for path, data in [('two.py', suite), ('one.py', dict(suite, cases=cases[:1]))]:
        with pytest.raises(RuntimeError):
            gate.replay(path, source, data)
    for bad in [dict(state, conflicts=[['a','1','3']]), dict(state, sha='stale')]:
        with pytest.raises(RuntimeError):
            gate.contract('one.py', source, bad)


def test_validation_phase_cannot_renew_or_trade_failures(isolated):
    original, trial = helper('x'), helper('x.upper()')
    known = [['a','A'],['b','B']]
    expanded = known + [['c','c'],['d','d']]
    result = gate.after_review(original, trial, known, expanded, 'normalize', {'count':4})
    assert result['validation_start'] == 2 and result['count'] == 5 and result['failed'] == [2,3]
    assert not gate.after_review(original, original, known, expanded, 'normalize', {'count':4})
    assert not gate.after_review(original, trial, known, expanded, 'normalize', result)
    assert not gate.retain_alternative(original, helper('x.lower()'), expanded, 'normalize', result)
    better = gate.retain_alternative(original, helper('x if x=="c" else x.upper()'), expanded, 'normalize', result)
    assert better['count'] == 6 and better['failed'] == [3]
    assert not gate.retain_alternative(original, trial, expanded, 'normalize', better)
    assert not gate.retain_alternative(original, trial, expanded, 'normalize', dict(better,count=7))


def test_broken_initializer_does_not_discard_independent_fix(isolated):
    before = 'import re\nPAT = re.compile("abc")\n' + helper('x')
    trial = 'import re\nPAT = re.compile("(")\n' + helper('x.upper()')
    picked, reason, discarded = gate.select('one.py', before, trial, [['a','A'],['B','B']])
    assert picked == before.replace('return x', 'return x.upper()')
    assert 'PAT' in reason and not discarded


def test_final_repair_cannot_undo_accepted_behavior(isolated, env, monkeypatch):
    import json
    from test_build_apply import _change
    root, sid, rid, paths = setup_run(env, monkeypatch, 1)
    path = paths[0]
    first = helper('x.upper()')
    calls = []
    async def generate(**kw):
        calls.append(True)
        if len(calls) == 1:
            yield event(path, first)
        else:
            assert (root/path).read_text() == first
            edit = _change('repair', path, first.rstrip(), helper('x.lower()').rstrip())
            yield 'data: ' + json.dumps(dict(type='smart_result', content=json.dumps(dict(
                changes_by_file={path: {'changes': [edit]}}, new_files=[]))))
    async def qa(s, u, parsed, **kw):
        for row in parsed.get('new_files', []):
            row['qa_result'] = dict(verdict='safe', qa_score=10, behavior_cases=[['a','A'],['b','B']])
        return 1
    async def review(*args):
        return [dict(filename=path, symbol=path, reason='Review casing')]
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream', generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa', qa)
    monkeypatch.setattr('services.build_final_review.review_build', review)
    events = run(sid,rid)
    assert len(calls) >= 2 and (root/path).read_text() == first
    assert 'Behavior regression' in str(events)


# --- the best verified draft must be the baseline for examples added by later review ---
def test_improved_baseline_rules():
    from services import behavior_gate as g
    ok = {}
    assert g.is_improved_baseline(False, 'old', 'new', 'new', ok)
    assert not g.is_improved_baseline(True, 'old', 'new', 'new', ok)          # isolated redesigns stay separate
    assert not g.is_improved_baseline(False, 'old', 'new', 'old', ok)         # old draft was kept
    assert not g.is_improved_baseline(False, 'old', 'old', 'old', ok)         # nothing new
    assert not g.is_improved_baseline(False, None, 'new', 'new', ok)          # no baseline to replace
    assert not g.is_improved_baseline(False, 'old', 'new', 'new', {'verdict': 'blocked'})


def test_later_examples_are_judged_against_the_draft_that_passed_everything_known(monkeypatch):
    """Reproduces the live loss: old baseline fails 19 known cases, new draft passes them all but fails
    three review examples added afterwards. Against the old baseline the new draft looks like a regression."""
    from services import behavior_gate as g
    monkeypatch.setattr(g, 'eligible', lambda filename, source: 'f')
    known = [[f'k{i}', 'ok'] for i in range(5)]
    old_fails, new_fails = {'k0', 'k1'}, {'n0'}

    def failures(source, name, cases):
        bad = old_fails if source == 'old' else new_fails if source == 'new' else set()
        return {i: [None] for i, (x, _) in enumerate(cases) if x in bad}
    monkeypatch.setattr(g, 'failures', failures)
    # before review: the new draft passes all known cases and is selected
    chosen, _, _ = g.judge('f.py', 'old', 'new', known, {})
    assert chosen == 'new'
    # review adds an example the new draft fails. Compared with the OLD baseline (the bug) it is rejected...
    extra = {'behavior_cases': [['n0', 'ok'], ['n1', 'ok']]}
    kept, _, _ = g.judge('f.py', 'old', 'new', known, dict(extra))
    assert kept == 'old'
    # ...compared with the draft that was just selected (the fix), the better draft is kept.
    kept, behavior, summary = g.judge('f.py', 'new', 'new', known, dict(extra))
    assert kept == 'new' and '0 regressions' in summary and len(behavior['cases']) == 7
