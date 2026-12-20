"""Disposable integration fixtures only. No live session or paid calls."""
import json,uuid
import pytest
from test_agent_build_fixes import env
from test_build_sequence import setup_run,run,event
from test_build_apply import _change
from services import build_journal as journal,build_apply,behavior_gate as gate
from services.build_verification import project_identity
from services.task_planner import create_tasks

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
