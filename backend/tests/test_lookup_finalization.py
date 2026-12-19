"""Regression for 7ece0955: one search, one synthesis, no blind restart."""
import json
import pytest
from tests.test_grok_ask_plan_native import (
    _Chunk, _Delta, _TCDelta, _drain, _iter_chunks_fn, _sse_events,
)
from tests.test_plan_questions import PLAN_TEXT, stream_env, _events, _run_turn
from services.grok_ask_plan_native import run_grok_ask_plan_native_stream


def replay(limit, *, answer_at=None, model='gpt-6.2-sol', mode='plan', **extra):
    requests, reads = [], []
    def create(client, messages, **kw):
        n = len(requests)
        requests.append((list(messages), kw))
        if n == answer_at:
            return [_Chunk(_Delta(content=PLAN_TEXT)), _Chunk(finish_reason='stop')]
        args = json.dumps({'terms': [str(n)], 'reason': 'verify'})
        call = _TCDelta(0, id=f'call_{n}', name='request_search', arguments=args)
        return [_Chunk(_Delta(tool_calls=[call])), _Chunk(finish_reason='tool_calls')]
    def read(**kw):
        reads.append(kw['tool_round'])
        return [f'evidence-{len(reads)}.']
    events = _sse_events(_drain(run_grok_ask_plan_native_stream(
        client=object(), chat_model=model, all_messages=[{'role':'user','content':'verify'}],
        mode=mode, gh_nat_enabled=False, gh_known_repos=[], symbol_maps_by_name={},
        file_content_lookup={}, execute_tool_round_fn=read, chat_create_fn=create,
        iter_chunks_fn=_iter_chunks_fn, max_rounds=limit, deadline_s=480,
        session_id='s', user_id='u', dlog=lambda *a, **kw: None, **extra)))
    return requests, reads, events


@pytest.mark.parametrize('model,mode', [('gpt-6.2-sol','plan'), ('grok-4.5','ask')])
def test_last_result_is_seen_before_final_answer(model, mode):
    requests, reads, events = replay(60, answer_at=60, model=model, mode=mode)
    assert len(requests) == 61 and len(reads) == 60
    messages, kw = requests[-1]
    assert kw['tool_choice'] == 'none'
    assert all(f'evidence-{n}.' in str(messages) for n in range(1,61))
    assert PLAN_TEXT.strip() in ''.join(e['content'] for e in events if e['type']=='token')


def test_large_project_can_go_past_old_boundary(monkeypatch):
    from services.lookup_budget import max_lookups
    monkeypatch.delenv('AGENT_MAX_TURNS', raising=False)
    requests, reads, _ = replay(max_lookups(), answer_at=67)
    assert len(requests)==68 and len(reads)==67
    assert requests[-1][1]['tool_choice']=='auto'
    assert requests[1][1]['parallel_tool_calls'] is False
    monkeypatch.setenv('AGENT_MAX_TURNS','7')
    assert max_lookups()==7


def test_terminal_refused_tool_is_not_dispatched():
    requests, reads, events = replay(2)
    assert len(requests)==3 and reads==[0,1]
    assert 'lookup budget' in str(events)


@pytest.mark.parametrize('text,reason', [('No plan available','rounds'),(PLAN_TEXT,'incomplete')])
def test_terminal_turn_does_not_restart_or_replace_prior_plan(stream_env,monkeypatch,text,reason):
    from routers import chat
    stream_env['replies']['texts']=[PLAN_TEXT]
    _run_turn(stream_env)
    def saved():
        with stream_env['db'].get_db_ctx() as db:
            return tuple(db.execute('SELECT markdown,version FROM session_plans WHERE session_id=?',(stream_env['sid'],)).fetchone())
    before=saved()
    calls=[]
    async def terminal(*args,**kw):
        calls.append(1)
        for obj in [{'type':'token','content':text},{'type':'done','lookup_end':reason}]:
            yield 'data: '+json.dumps(obj)+'\n\n'
    monkeypatch.setattr(chat,'run_chat_stream',terminal)
    events=_events(_run_turn(stream_env))
    assert len(calls)==1 and saved()==before
    assert [e['type'] for e in events].count('done')==1
    assert any(e['type']=='plan_missing' for e in events)


def test_limit_note_on_valid_plan_matches_reloaded_message(stream_env, monkeypatch):
    async def terminal(*args, **kw):
        for obj in [{'type':'token','content':PLAN_TEXT},{'type':'done','lookup_end':'rounds'}]:
            yield 'data: '+json.dumps(obj)+'\n\n'
    monkeypatch.setattr(stream_env['chat'], 'run_chat_stream', terminal)
    events = _events(_run_turn(stream_env))
    note = next(e['note'] for e in events if e['type']=='plan_ready')
    assert note['lookup_end']=='rounds'
    with stream_env['db'].get_db_ctx() as db:
        messages = db.execute("SELECT metadata FROM chat_messages WHERE session_id=? AND role='assistant'",(stream_env['sid'],)).fetchall()
    assert len(messages)==1 and json.loads(messages[0]['metadata'])['plan_update']==note


def test_deadline_and_provider_mapping():
    from services.lookup_budget import boundary
    from services.gpt_reasoning import _build_responses_kwargs
    assert boundary(60,100,148.9,480)==''
    assert boundary(36,100,360,480)=='time'
    assert boundary(36,100,480,480)=='expired'
    requests, _, _ = replay(1,answer_at=1)
    for i,(messages, kwargs) in enumerate(requests):
        kw=dict(kwargs)
        model=kw.pop('model')
        kw['max_completion_tokens']=kw.pop('max_tokens',4096)
        mapped=_build_responses_kwargs(model,messages,kw,lambda *a,**k:None)
        assert mapped and mapped['tools']
        if not i:
            assert mapped['parallel_tool_calls'] is False
        else:
            assert mapped['tool_choice']=='none'
            assert 'evidence-1.' in str(mapped['input'])


@pytest.mark.asyncio
@pytest.mark.parametrize('answer', [PLAN_TEXT, '<search_request>{"terms":["again"]}</search_request>'])
async def test_tag_boundary_never_dispatches_an_extra_lookup(monkeypatch, answer):
    from services import pipeline
    from tests.test_ask_plan_tools import _FakeClient, _text_events, _collect
    from tests.test_ask_plan_github_tool import _common_monkeypatch
    monkeypatch.setenv('AGENT_MAX_TURNS','1')
    fake=_FakeClient([_text_events('<search_request>{"terms":["hello"]}</search_request>'),_text_events(answer)])
    _common_monkeypatch(monkeypatch,fake)
    events=await _collect(pipeline.run_chat_stream(messages=[{'role':'user','content':'verify'}],
        model='claude-fake-model',mode='plan',session_files=[{'filename':'x.py','content':'hello = 1'}]))
    assert len(fake.messages.calls)==2
    final=fake.messages.calls[-1]
    assert 'Research is closed' in str(final['messages']) and 'Search results for' in str(final['messages'])
    assert 'tools' not in final
    assert events[-1]['lookup_end']==('rounds' if answer==PLAN_TEXT else 'incomplete')


@pytest.mark.parametrize('finish', ['stop', 'length'])
def test_gpt_router_through_real_search_and_plan_storage(stream_env, monkeypatch, finish):
    from services import pipeline
    monkeypatch.setenv('AGENT_MAX_TURNS','1')
    monkeypatch.setattr(pipeline,'_should_use_ollama',lambda *a:False)
    monkeypatch.setattr(pipeline,'_get_client_for_model',lambda *a,**kw:object())
    calls=[]
    def create(client,model,messages,**kwargs):
        calls.append((list(messages),kwargs))
        if len(calls)==1:
            call=_TCDelta(0,id='call_find',name='request_search',arguments=json.dumps({'terms':['find_me']}))
            return iter([_Chunk(_Delta(tool_calls=[call])),_Chunk(finish_reason='tool_calls')])
        return iter([_Chunk(_Delta(content=PLAN_TEXT)),_Chunk(finish_reason=finish)])
    monkeypatch.setattr(pipeline,'_chat_create',create)
    async def real_stream(messages, **kw):
        kw['session_files']=[{'filename':'app.py','content':'def find_me(): return 42'}]
        async for chunk in pipeline.run_chat_stream(messages,model='gpt-6.2-sol',**kw):
            yield chunk
    monkeypatch.setattr(stream_env['chat'],'run_chat_stream',real_stream)
    events=_events(_run_turn(stream_env, message='Review the current implementation'))
    assert len(calls)==2 and calls[1][1]['tool_choice']=='none'
    assert any(m['role']=='tool' and 'find_me' in str(m) for m in calls[1][0])
    assert [e['type'] for e in events].count('done')==1
    assert events[-1]['lookup_end']==('rounds' if finish=='stop' else 'incomplete')
    with stream_env['db'].get_db_ctx() as db:
        docs=db.execute('SELECT markdown FROM session_plans WHERE session_id=?',(stream_env['sid'],)).fetchall()
    assert [r['markdown'] for r in docs]==([PLAN_TEXT.strip()] if finish=='stop' else [])
