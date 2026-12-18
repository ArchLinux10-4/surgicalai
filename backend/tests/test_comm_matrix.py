"""Local-only provider boundary verification with the repository's test doubles."""
import asyncio
from types import SimpleNamespace
import pytest
import database as db
from routers import chat
from tests.test_online_plan_delivery import MODELS, _capture, _texts, _save, _send, plan_db
from services.work_notes import GUIDANCE


@pytest.mark.parametrize('route', ['ask','plan','edit','button','typed','button-supervised','typed-supervised'])
@pytest.mark.parametrize('model', MODELS)
def test_payload(plan_db,monkeypatch,route,model):
    sid=plan_db['sid']
    run, text=_save(sid)
    with db.get_db_ctx() as conn:
        conn.execute('INSERT INTO session_files (id, session_id, filename, content, language, file_type) VALUES (?, ?, ?, ?, ?, ?)',
                     ('f1',sid,'a.py','def greet():\n    return 1\n','python','code'))
        conn.commit()
    calls=_capture(monkeypatch,model,supervised=route.endswith('-supervised'))
    async def send_plan():
        req=SimpleNamespace(state=SimpleNamespace(user_id='user-a'))
        response=await chat.smart_stream({'session_id':sid,'mode':'plan','message':'Trace greet and plan a change.'},req)
        return ''.join([str(chunk) async for chunk in response.body_iterator])
    body=asyncio.run(send_plan() if route=='plan' else _send(sid,run,route))
    assert calls,body[-250:]
    first='\n'.join(_texts(calls[0]))
    assert first.count(GUIDANCE.strip())==int(route in ('ask','plan','edit')),(model,route,first.count(GUIDANCE.strip()))
    if route != 'plan': assert text in first
