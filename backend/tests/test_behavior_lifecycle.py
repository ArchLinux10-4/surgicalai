"""Disposable integration fixtures only. No live session or paid calls."""
import json,uuid
import pytest
from test_agent_build_fixes import env
from test_build_sequence import setup_run,run,event
from test_build_apply import _change
from services import build_journal as journal,build_apply,behavior_gate as gate
from services.build_verification import project_identity
from services.task_planner import create_tasks


def test_selected_subset_is_reviewed_before_exact_write(env, monkeypatch):
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    root,sid,rid,paths = setup_run(env,monkeypatch,1)
    monkeypatch.setattr('database.get_setting', lambda k,d=None: 'gpt-test' if k=='architect_model' else
                        ('1' if k in ('plan_build_qa','qa_enabled') else d))
    path = paths[0]
    base = 'def normalize(x: str) -> str:\n    value = x\n    return value\n'
    winner = base.replace('value = x','value = x.strip()')
    mixed = winner.replace('return value','return value.lower()')
    calls, reviews, finals = [], [], []
    async def generate(**kw):
        assert not (root/path).exists()
        calls.append(kw.get('creation_repair'))
        yield event(path,[base,base.replace('return value','return value.lower()'),mixed][len(calls)-1])
    async def qa(s,u,parsed,**kw):
        assert not (root/path).exists()
        row, = parsed['new_files']
        reviews.append(row['content'])
        row['qa_result'] = dict(verdict='safe',qa_score=10,behavior_cases=[[' a ','a'],['B','B']])
        return 1
    async def final(*args):
        finals.append((root/path).read_text())
        return []
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream',generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',qa)
    monkeypatch.setattr('services.build_final_review.review_build',final)
    for _ in range(3):
        events = run(sid,rid)
        if len(calls) >= 3:
            break
    assert calls[-1] == (path,base,True) and len(calls) == 3, str(events)[-900:]
    assert reviews == [base,winner] and finals == [winner]
    assert (root/path).read_bytes() == winner.encode()
    files,h = journal.load(sid,rid,project_identity(sid))
    assert files[path][1] == winner and not gate.final_errors(h,files)


def test_exhausted_redesign_survives_review_restart_without_promotion(env, monkeypatch):
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    root,sid,rid,paths = setup_run(env,monkeypatch,1)
    path = paths[0]
    base = 'def normalize(x: str) -> str:\n    return x\n'
    trial = base.replace('return x','return x.upper()')
    prior = base.replace('return x','return x.upper() if x == "a" else "bad"')
    known = [['a','A'],['b','B']]
    calls = []
    async def generate(**kw):
        calls.append('generate')
        yield event(path,trial)
    async def interrupt(*args,**kwargs):
        raise RuntimeError('test interruption before review')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream',generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',interrupt)
    run(sid,rid)
    identity = project_identity(sid)
    files,h = journal.load(sid,rid,identity)
    pending = h[-1]
    assert pending['_pending_creation']['content'] == trial
    _,state,_ = gate.judge(path,None,base,known,{})
    alt = gate.retain_alternative(base,prior,known,'normalize',dict(count=6,validation_start=1,failed=None))
    assert alt['count'] == 7
    h.insert(-1,dict(state='held',steps=pending['steps'],filename=path,attempt=1,
                     _held_creation=base,_behavior=state,_challenger=alt,repair_mode='component'))
    pending['repair_mode']='component'
    journal.save(sid,rid,identity,files,h)
    async def qa(s,u,parsed,**kw):
        calls.append('review')
        row, = parsed['new_files']
        assert row['content'] == trial
        row['qa_result'] = dict(verdict='safe',qa_score=10,behavior_cases=[['c','c'],['d','D']])
        return 1
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',qa)
    events = run(sid,rid)
    files,h = journal.load(sid,rid,identity)
    assert calls == ['generate','review'] and not files and not (root/path).exists(), str(events)[-900:]
    row = h[-1]
    assert row['state'] == 'held' and '_challenger' not in row and row['_held_creation'] == base
    assert row['_behavior']['reserve']['source'] == trial and row['_behavior']['reserve']['failed'] == [2]
    assert gate.base(row,base)[0] == known + [['c','c'],['d','D']]
    # A new explicit Build uses only the archived design. Crash before its
    # independent review, then resume without regenerating or writing early.
    monkeypatch.setattr('database.get_setting', lambda k,d=None: 'gpt-test' if k=='architect_model' else
                        ('1' if k in ('plan_build_qa','qa_enabled') else d))
    fixed = trial.replace('x.upper()', 'x if x == "c" else x.upper()')
    async def repair(**kw):
        calls.append('transaction')
        assert kw['creation_repair'] == (path,trial,True)
        assert 'Independent repair transaction' in kw['user_request']
        assert trial in kw['user_request'] and base not in kw['user_request']
        yield event(path,fixed)
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream',repair)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',interrupt)
    events = run(sid,rid)
    files,h = journal.load(sid,rid,identity)
    assert not files and not (root/path).exists() and h[-1].get('_workspace_parent') == gate.digest(trial), str(events)[-900:]
    assert h[-1]['_pending_creation']['content'] == fixed
    async def approve(s,u,parsed,**kw):
        calls.append('independent')
        item, = parsed['new_files']
        assert item['content'] == fixed and not (root/path).exists()
        item['qa_result'] = dict(verdict='safe',qa_score=10,behavior_cases=[['e','E'],['f','F']])
        return 1
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',approve)
    run(sid,rid)
    assert calls == ['generate','review','transaction','independent']
    assert (root/path).read_text() == fixed
    files,h = journal.load(sid,rid,identity)
    assert len(gate.contracts(h)[path]['cases']) == 6 and not gate.final_errors(h,files)


def test_review_quotes_only_unambiguous_staged_dependency_pins(monkeypatch):
    from services.repair_workspace import dependency_evidence
    monkeypatch.setenv('SURGICALAI_PROBE_TEXT_LIBS','1')
    row = dict(filename='backend/requirements.txt',content='# private notes\nicukit-pyicu==78.3.1 # private\n')
    def evidence(rows, source='import icu'):
        return dependency_evidence('backend/services/example.py',source,rows)
    report = evidence([row])
    assert 'requirements.txt:2' in report and 'private' not in report and 'not proof' in report
    assert not evidence([row,row]) and not evidence([]) and not evidence([row],'import re')
    assert not evidence([dict(row,filename='elsewhere/requirements.txt')])
    assert not evidence([dict(row,content='icukit-pyicu==78.3.10')])
    monkeypatch.delenv('SURGICALAI_PROBE_TEXT_LIBS')
    assert not evidence([row])


def test_branch_transactions_preserve_passes_and_reject_scope_drift(monkeypatch):
    from services import repair_workspace as ws
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    source = 'A = 0\nB = 0\nC = 1\ndef normalize(x: str) -> str:\n    return str(A*B if x else C)\n'
    winner = source.replace('A = 0','A = 2').replace('B = 0','B = 3')
    mixed = winner.replace('C = 1','C = 0')
    cases = [['x','6'],['','1']]
    bad = gate.failures(source,'normalize',cases)
    assert set(bad) == {0}
    assert ws.solve('a.py',source,mixed,cases,bad)[0] == winner
    assert ws.solve('a.py',source,mixed,cases,bad,seconds=0)[0] == source
    assert ws.solve('a.py',source,source.replace('C = 1','C = 0'),cases,bad)[0] == source
    with pytest.raises(RuntimeError,match='escaped'):
        ws.solve('a.py',source,mixed+'\nEXTRA = 1\n',cases,bad)

@pytest.mark.parametrize('mutate',['equivalent', 'spaces_only', 'lowercase'])
def test_restart_and_later_build(env,monkeypatch,mutate):
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    folder,sid,rid,paths=setup_run(env,monkeypatch,1);name=paths[0]
    original='def normalize(x: str) -> str:\n    return x.strip()\n'
    replacement=original.replace('x.strip()', {'equivalent': 'str.strip(x)', 'spaces_only': 'x.strip(" ")', 'lowercase': 'x.lower()'}[mutate])
    calls=[];reviews=[]
    async def generate(**kw):
        calls.append(kw['plan_run_id'])
        if calls[-1]==rid:
            yield event(name,original)
        else:
            edit=_change('next',name,original.rstrip(),replacement.rstrip())
            yield 'data: '+json.dumps(dict(type='smart_result',content=json.dumps(dict(changes_by_file={name:{'changes':[edit]}},new_files=[]))))
    async def qa(s,u,parsed,**kw):
        for row in parsed.get('new_files',[]):
            row['qa_result']=dict(verdict='safe',qa_score=10,behavior_cases=[[' A ','A'],['B','B'],['\tC\n','C']])
        return 1
    async def review(*args):
        reviews.append(True);return []
    apply=build_apply.apply_segment_result
    def interrupt(*args,**kw):
        apply(*args,**kw);raise RuntimeError('interrupted after exact write')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream',generate)
    monkeypatch.setattr('services.plan_build_qa.run_segment_qa',qa)
    monkeypatch.setattr('services.build_final_review.review_build',review)
    monkeypatch.setattr(build_apply,'apply_segment_result',interrupt)
    assert 'interrupted after exact write' in str(run(sid,rid))
    assert (folder/name).read_text()==original
    assert journal.load(sid,rid,project_identity(sid))[1][-1]['_contract']['name']=='normalize'
    monkeypatch.setattr(build_apply,'apply_segment_result',apply)
    assert run(sid,rid)[-2]['coverage']['ok'] and calls==[rid] and reviews==[True]
    _,h=journal.load(sid,rid,project_identity(sid));assert gate.contracts(h)[name]['name']=='normalize'
    second=str(uuid.uuid4());create_tasks(sid,second,[dict(title=name,detail='Refactor normalization',source='plan',filename=name,symbol=name,kind='edit')])
    events=run(sid,second);assert calls[-1]==second
    if mutate != 'equivalent':
        assert 'Behavior regression' in str(events) and (folder/name).read_text()==original
        assert reviews==[True]
    else:
        assert events[-2]['coverage']['ok'] and (folder/name).read_text()==replacement
        assert reviews==[True,True]
        assert gate.contracts(journal.load(sid,second,project_identity(sid))[1])==gate.contracts(h)
