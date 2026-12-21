"""Disposable integration fixtures only. No live session or paid calls."""
import json,uuid
import pytest
from test_agent_build_fixes import env
from test_build_sequence import setup_run,run,event
from test_build_apply import _change
from services import build_journal as journal,build_apply,behavior_gate as gate
from services.build_verification import project_identity
from services.task_planner import create_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['missing', 'duplicate', 'other_file', 'other_symbol', 'blank', 'oversized'])
async def test_behavior_review_requires_exact_saved_owner(monkeypatch, change):
    from services import build_qa_lab as lab, plan_build_qa as qa
    monkeypatch.setattr('database.get_setting', lambda key, default: default)
    name = 'src/helper.py'
    step = dict(filename=name, symbol=name, action='create', description='Trim surrounding spaces.')
    steps = [step]
    if change == 'missing': steps.clear()
    if change == 'duplicate': steps.append(step.copy())
    if change == 'other_file': step['filename'] = 'other/helper.py'
    if change == 'other_symbol': step['symbol'] = 'wrong'
    if change == 'blank': step['description'] = '  '
    if change == 'oversized': step['description'] = 'x' * 6001
    ctx = lab.Session('receipts only')
    ctx.filename, ctx.source = name, 'def helper(x): return x.strip()'
    parsed = dict(new_files=[dict(filename=name, content=ctx.source, summary='Everything passed')],
                  plan_created_steps=[dict(filename=name, symbol=name)])
    async def unexpected(*args):
        pytest.fail('must stop before any provider call')
    monkeypatch.setattr(lab, 'investigate', unexpected)
    with pytest.raises(RuntimeError, match='owning plan step|bind the complete'):
        await qa.run_segment_qa('s', 'u', parsed, steps=steps, evidence=ctx)
    assert 'qa_result' not in parsed['new_files'][0]


@pytest.mark.parametrize('outcome',['pass','false_approval','dispute','interrupted','invented'])
def test_native_qa_transaction_through_provider_adapter(env, monkeypatch, outcome):
    from services import plan_build_qa, pipeline
    real_review = plan_build_qa.run_segment_qa
    root,sid,rid,paths = setup_run(env,monkeypatch,1)
    monkeypatch.setattr(plan_build_qa,'run_segment_qa',real_review)
    monkeypatch.setenv('SURGICALAI_ISOLATED_PROBES','1')
    path = paths[0]
    rid = str(uuid.uuid4())
    create_tasks(sid,rid,[dict(title=path,detail='Trim surrounding spaces without changing other text.',
                              source='plan',filename=path,symbol=path,kind='create')])
    source = 'def normalize(x: str) -> str:\n    return x.strip()\n'
    if outcome == 'false_approval':
        source = source.replace('x.strip()', 'x')
    calls = []
    async def generate(**kw):
        calls.append('generate')
        envelope = json.loads(event(path, source)[6:])
        proposal = json.loads(envelope['content'])
        proposal['new_files'][0]['summary'] = 'Independent workspace: tested 1 combinations; 0 unresolved.'
        envelope['content'] = json.dumps(proposal)
        yield 'data: ' + json.dumps(envelope)
    async def final(*args):
        calls.append('final')
        return []
    def offline(*args):
        raise RuntimeError('Use only the fake OpenAI transport')
    def respond(client,system,user,*args):
        assert not (root/path).exists()
        assert 'Pyflakes' in user and gate.digest(source) in user and source.strip() in user
        assert 'Independent workspace:' not in user
        assert 'Expected behavior: Trim surrounding spaces without changing other text.' in user
        if 'designing tests' in system:
            calls.append('scout')
            return json.dumps(dict(behavior_cases=[[' X ','X'],['Y','Y']]))
        calls.append('verdict')
        assert 'test_decisions' in system and 'EXECUTED TESTS' in user
        assert ('"matched":false' in user) == (outcome == 'false_approval')
        if outcome=='interrupted' and calls.count('verdict')==1:
            return '{}'
        return json.dumps(dict(verdict='safe',qa_score=10,summary='Reviewed',test_decisions=[
            dict(id=i,status='disputed' if outcome=='dispute' else 'supported',
                 basis='Invent a new rule' if outcome=='invented' else 'Trim surrounding spaces') for i in range(2)]))
    monkeypatch.setattr(pipeline,'run_natural_pipeline_stream',generate)
    monkeypatch.setattr(pipeline.qa,'_get_anthropic_key',offline)
    monkeypatch.setattr(pipeline.qa,'_get_client',lambda *a:object())
    monkeypatch.setattr(pipeline.qa,'_openai_qa_json',respond)
    monkeypatch.setattr('services.build_final_review.review_build',final)
    events=run(sid,rid)
    files,h=journal.load(sid,rid,project_identity(sid))
    assert calls[:3]==['generate','scout','verdict'], (calls,str(events)[-700:])
    labels=[e.get('label') for e in events if e.get('phase')=='start']
    assert 'Python compile and Pyflakes' in labels and 'Isolated Python tests' in labels
    if outcome in ('interrupted','dispute','invented'):
        assert not files and not (root/path).exists() and h[-1]['_qa_probes']['cases'][0]==[' X ','X']
        # An invented (non-verbatim) basis gets exactly one correction round, then the pause is kept.
        assert calls==['generate','scout','verdict']+(['verdict'] if outcome=='invented' else []) and not any(row.get('_behavior') for row in h)
        if outcome!='interrupted':
            return
        events=run(sid,rid)
        assert calls==['generate','scout','verdict','verdict','final'], (calls,str(events)[-700:])
    elif outcome=='false_approval':
        assert not files and not (root/path).exists() and 'final' not in calls
        assert h[-1]['_behavior']['cases']==[[' X ','X'],['Y','Y']]
        return
    assert (root/path).read_text()==source
    files,h=journal.load(sid,rid,project_identity(sid))
    assert not any('_qa_probes' in item for item in h) and not gate.final_errors(h,files)


@pytest.mark.parametrize('broken,diagnostic',[('return 1\n','return'),('VALUE = undefined_value\n','undefined')])
def test_native_checks_reject_before_review_then_recheck_rewrite(env,monkeypatch,broken,diagnostic):
    from services import plan_build_qa,pipeline
    real_review=plan_build_qa.run_segment_qa
    root,sid,rid,paths=setup_run(env,monkeypatch,1)
    monkeypatch.setattr(plan_build_qa,'run_segment_qa',real_review)
    path,=paths
    calls=[]
    async def generate(**kw):
        assert not (root/path).exists()
        if calls:
            assert diagnostic in kw['forced_edit_plan'][0]['description']
        calls.append('generate')
        yield event(path,broken if len(calls)==1 else 'VALUE = 1\n')
    async def review(**kw):
        assert not (root/path).exists() and kw['new_code']=='VALUE = 1\n'
        assert gate.digest(kw['new_code']) in kw['targeted_context']
        calls.append('review');return dict(verdict='safe',qa_score=10)
    async def final(*args):
        calls.append('final');return []
    monkeypatch.setattr(pipeline,'run_natural_pipeline_stream',generate)
    monkeypatch.setattr(pipeline,'run_qa_agent',review)
    monkeypatch.setattr('services.build_final_review.review_build',final)
    events=run(sid,rid)
    assert calls==['generate','generate','review','final'],(calls,str(events)[-900:])
    assert (root/path).read_bytes()==b'VALUE = 1\n'


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['pass','timeout','malformed','blocked'])
async def test_one_composed_review_including_deletion(monkeypatch,outcome):
    import asyncio
    from services import pipeline,build_qa_lab as lab,plan_build_qa as qa
    monkeypatch.setattr('database.get_setting',lambda k,d=None:d)
    name='example.ts';before='let a=1;\nlet b=2;\n';after='let a=3;\n'
    rows=[_change('a','a','let a=1;','let a=3;'),_change('b','b','let b=2;','')]
    parsed=dict(changes_by_file={name:dict(changes=rows)})
    ctx=lab.FileReview('receipt',name,(before,after),dict(file=name,sha256=gate.digest(after)))
    calls=[]
    async def review(**kw):
        assert kw['new_code']==after and kw['original_code']==before
        assert 'change a' in kw['user_request'] and 'remove b' in kw['user_request']
        calls.append('run')
        if outcome=='timeout':
            try: await asyncio.sleep(30)
            finally: calls.append('cancelled')
        if outcome=='malformed':return dict(verdict='safe')
        return dict(verdict='blocked' if outcome=='blocked' else 'safe',qa_score=9)
    monkeypatch.setattr(pipeline,'run_qa_agent',review)
    task=qa.run_segment_qa('s','u',parsed,steps=[dict(description=x) for x in ('change a','remove b')],evidence=ctx,timeout_s=.1)
    if outcome in ('malformed','timeout'):
        with pytest.raises(RuntimeError):await task
        assert all('qa_result' not in row for row in rows)
        assert calls==(['run','cancelled'] if outcome=='timeout' else ['run'])
    else:
        assert await task==2 and calls==['run']
        assert len(qa.apply_blocked_qa_skips(parsed))==(2 if outcome=='blocked' else 0)


def test_unavailable_checker_never_pays_for_a_rewrite(env,monkeypatch):
    from services import build_verification as v
    root,sid,rid,paths=setup_run(env,monkeypatch,1)
    calls=[]
    async def generate(**kw):
        calls.append('generate');yield event(paths[0],'VALUE = 1\n')
    monkeypatch.setattr('services.pipeline.run_natural_pipeline_stream',generate)
    monkeypatch.setattr(v,'verify_segment',lambda *a,**k:v.Verification(unavailable='missing compiler'))
    events=run(sid,rid)
    assert 'missing compiler' in str(events) and calls==['generate'] and not (root/paths[0]).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['source','plan','cases','file'])
async def test_probe_resume_rejects_stale_review_before_any_call(change):
    from services import build_qa_lab as lab
    ctx=lab.Session('evidence');ctx.saved=None;ctx.request_key='plan';calls=[]
    async def call(context):
        calls.append('design');return dict(phase='probe_request',behavior_cases=[['a','A'],['b','B']])
    async def save(row):ctx.saved=row
    async def stop(*args):raise RuntimeError('interruption')
    ctx.save,ctx.run_tool=save,stop
    with pytest.raises(RuntimeError,match='interruption'):await lab.investigate(call,'a.py','draft',ctx)
    if change=='cases':ctx.saved['cases'][0][1]='C'
    if change=='plan':ctx.request_key='other'
    with pytest.raises(RuntimeError,match='checkpoint'):
        await lab.investigate(call,'b.py' if change=='file' else 'a.py','new' if change=='source' else 'draft',ctx)
    assert calls==['design']


def test_file_receipt_deltas_missing_tools_and_stale_identity(monkeypatch):
    from services import build_qa_lab as lab
    from services.build_verification import Verification
    import pyflakes.api
    before='a = unknown\n'
    after='\n'+before+'b = unknown\n'
    receipt=lab.inspect_file('a.py',(before,after),Verification())
    assert receipt['tools'][1]['new_findings']==1 and receipt['tools'][1]['first'][0][0]==3
    with pytest.raises(RuntimeError,match='verified candidate'):
        lab.inspect_file('a.py',(before,after),Verification(candidates={'a.py':before}))
    with pytest.raises(SyntaxError):
        lab.inspect_file('a.py',(None,'return 1'),Verification())
    assert 'unavailable' in lab.inspect_file('a.ts',(None,'let a=1'),Verification(session_only=True))['tools'][0]
    monkeypatch.setattr(pyflakes.api,'check',lambda *a:1)
    with pytest.raises(RuntimeError,match='Incomplete Pyflakes'):
        lab.inspect_file('a.py',(None,after),Verification())


@pytest.mark.parametrize('decisions',[None,[],[{'id':True,'basis':'x','status':'supported'}],
    [{'id':0,'basis':'','status':'supported'}],[{'id':0,'basis':'x','status':'ignore'}]])
def test_invalid_adjudication_never_promotes_examples(decisions):
    from services import build_qa_lab as lab
    with pytest.raises(ValueError):
        lab.adjudicate({'test_decisions':decisions},[dict(id=0,input='a',proposed='A',matched=True)])


@pytest.mark.parametrize('case',['disputed_pass','disputed_failure','unsupported_block','false_approval'])
def test_measured_faults_are_distinct_from_review_predictions(case):
    from services import build_qa_lab as lab
    rule='Trim surrounding spaces'
    rows=[dict(id=i,input=x,proposed=x.strip(),actual=x.strip(),matched=True) for i,x in enumerate([' a ','b',' c '])]
    if case!='unsupported_block':rows[0].update(actual=' a ',matched=False)
    decisions=[dict(id=i,status='supported',basis=rule) for i in range(3)]
    if case.startswith('disputed'):decisions[2]['status']='disputed'
    if case=='disputed_failure':rows[2].update(actual=' c ',matched=False)
    review=dict(verdict='safe' if case=='false_approval' else 'blocked',qa_score=9,
                logic_errors=['module cannot initialize'],test_decisions=decisions)
    if case in ('disputed_failure','unsupported_block'):
        with pytest.raises(ValueError):lab.adjudicate(review,rows,rule)
        return
    result=lab.adjudicate(review,rows,rule)
    assert result['verdict']=='blocked' and len(result['behavior_cases'])==(2 if case=='disputed_pass' else 3)
    assert result['logic_errors']==[json.dumps([' a ','a',' a '])]
    assert result['observations_for_review']['logic_errors']==['module cannot initialize']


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
