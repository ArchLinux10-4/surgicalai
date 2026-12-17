"""Run the real rewrite router, SDK hooks, local ledger, cost and context queries.

No provider traffic: only the HTTP transport, identity and key are substituted.
"""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

try:
    import httpx2 as claude_http
except ImportError:
    claude_http = httpx

import database as db
from routers import chat, prompt_engineer as pe
from services import usage_meter as meter
from services.context_usage.last_usage import last_usage_for_session
from services.usage_context import UsageCtx

PATH = '/api/chat/prompt-engineer'
TEXT = 'Expert: Python QA\nCheck the diff and run focused regression tests.'


@pytest.fixture
def app_client(monkeypatch, tmp_path):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.setenv('USAGE_TRACKING', '1')
    monkeypatch.setattr(db, 'USE_POSTGRES', False)
    monkeypatch.setattr(db, 'DB_DIR', tmp_path)
    monkeypatch.setattr(db, 'DB_PATH', str(tmp_path / 'ledger.db'))
    monkeypatch.setattr(meter, '_SPILL_PATH', tmp_path / 'spill.jsonl')
    monkeypatch.setattr(meter, '_BATCH_WAIT_S', .015)
    db.init_db()
    meter.install()
    app = FastAPI()
    app.include_router(pe.router, prefix='/api/chat')
    app.include_router(chat.router, prefix='/api/chat')

    @app.middleware('http')
    async def identity(request, call_next):
        request.state.user_id = 'owner'
        return await call_next(request)

    monkeypatch.setattr(pe, '_resolve_key', lambda *_: 'fake-key')
    try:
        with TestClient(app) as client:
            yield client
    finally:
        meter.uninstall()


def provider_stream(monkeypatch, provider, end):
    model = pe.MODELS[provider]
    if provider == 'openai':
        transport, sdk, name = httpx, pe.openai, 'AsyncOpenAI'
        events = [{'type': 'response.output_text.delta', 'delta': TEXT, 'item_id': 'msg',
                   'output_index': 0, 'content_index': 0}]
        if end in ('completed', 'incomplete', 'failed', 'missing'):
            status = 'completed' if end == 'missing' else end
            events.append({'type': 'response.' + status, 'response': {
                'id': 'resp_test', 'object': 'response', 'model': model, 'status': status,
                'usage': None if end == 'missing' else {
                    'input_tokens': 200, 'input_tokens_details': {'cached_tokens': 50},
                    'output_tokens': 40, 'output_tokens_details': {'reasoning_tokens': 12},
                    'total_tokens': 240}}})
    else:
        transport, sdk, name = claude_http, pe.anthropic, 'AsyncAnthropic'
        events = [
            {'type': 'message_start', 'message': {'id': 'msg_test', 'type': 'message',
                'role': 'assistant', 'model': model, 'content': [], 'stop_reason': None,
                'usage': {'input_tokens': 150, 'cache_read_input_tokens': 50, 'output_tokens': 1}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': TEXT}},
        ]
        if end == 'completed':
            events.extend([{'type': 'content_block_stop', 'index': 0},
                           {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'},
                            'usage': {'output_tokens': 40}}, {'type': 'message_stop'}])

    class Bytes(transport.AsyncByteStream):
        async def __aiter__(self):
            for event in events:
                yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
            if end == 'timeout':
                await asyncio.sleep(5)

    calls = []

    def handler(req):
        calls.append(1)
        if end == 'rejected':
            return transport.Response(403, json={'error': {'message': 'unavailable'}})
        return transport.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes())

    original = getattr(sdk, name)
    monkeypatch.setattr(sdk, name, lambda **kw: original(**kw, http_client=transport.AsyncClient(
        transport=transport.MockTransport(handler))))
    if end == 'timeout':
        monkeypatch.setattr(pe, 'DEADLINE', .5)
    return calls


def rows():
    meter.flush(2)
    with db.get_db_ctx() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM llm_usage_events WHERE purpose='prompt_engineer'").fetchall()]


def test_no_paid_rewrite_without_a_session(app_client, monkeypatch):
    calls = provider_stream(monkeypatch, 'openai', 'completed')
    res = app_client.post(PATH, json={'draft': 'QA this PR', 'provider': 'openai'})
    records = rows()
    assert res.status_code == 422 and not calls and not records, (
        res.status_code, len(calls), [(r['session_id'], r['cost_nano_usd']) for r in records])


@pytest.mark.parametrize('provider,end', [
    ('openai', 'timeout'), ('anthropic', 'timeout'), ('openai', 'stop'), ('anthropic', 'stop'),
    ('openai', 'completed'), ('anthropic', 'completed'), ('openai', 'incomplete'),
    ('openai', 'missing'), ('openai', 'failed'), ('openai', 'rejected'), ('anthropic', 'rejected'),
])
def test_chat_cost_and_context(app_client, monkeypatch, provider, end):
    client = app_client
    sid = client.post('/api/chat/sessions', json={'title': 'New Chat'}).json()['id']
    model = pe.MODELS[provider]
    calls = provider_stream(monkeypatch, provider, end)
    data = {'draft': 'QA this PR', 'provider': provider, 'session_id': sid}
    if end == 'stop':
        async def stop():
            source = pe._events(pe.Rewrite(**data), 'owner', 'fake-key', pe._EDITOR)
            assert json.loads((await anext(source))[6:])['delta'] == TEXT
            await source.aclose()
        asyncio.run(stop())
    else:
        res = client.post(PATH, json=data)
        assert res.status_code == 200, res.text
        parts = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith('data: ')]
        if end == 'rejected':
            assert parts == [{'end': 'access'}] and not rows()
            return
        assert parts[0] == {'delta': TEXT}, parts
        if end == 'timeout':
            assert parts[-1] == {'end': 'timeout'}
    assert calls == [1]
    records = rows()
    assert len(records) == 1, (provider, end, 'expected one ledger row, got', len(records))
    row = records[0]
    assert row['session_id'] == sid and row['user_id'] == 'owner' and row['turn_id']
    assert row['model'] == model and row['provider'] == provider and not row['unattributed']
    assert row['cost_nano_usd'] > 0 and row['input_tokens'] > 0 and row['output_tokens'] > 0
    assert not row['unpriced'] and TEXT not in str(row)
    estimated = end in ('timeout', 'stop', 'missing')
    assert bool(row['estimated']) == estimated
    if not estimated:
        assert (row['input_tokens'], row['cache_read_tokens'], row['output_tokens']) == (150, 50, 40)
        if provider == 'openai':
            assert row['reasoning_tokens'] == 12 and row['provider_request_id'] == 'resp_test'
    cost = client.get(f'/api/chat/sessions/{sid}/cost').json()
    assert cost['calls'] == 1 and cost['estimated'] == estimated and float(cost['total_usd']) > 0
    assert cost['by_model'][0]['model'] == model
    assert cost['by_purpose'] == [{'purpose': 'prompt_engineer', 'cost_usd': cost['total_usd'],
        'input_tokens': row['input_tokens'] + row['cache_read_tokens'] + row['cache_write_tokens'],
        'output_tokens': row['output_tokens'], 'estimated': estimated}]
    assert client.get(f'/api/chat/sessions/{sid}/messages').json() == []
    assert last_usage_for_session(sid, model=model) is None
    meter.record({'provider': provider, 'model': model, 'input_tokens': 31, 'output_tokens': 12},
                 UsageCtx(sid, 'owner', 'real-chat', 'chat'))
    meter.record({'provider': provider, 'model': model, 'input_tokens': 999, 'output_tokens': 500},
                 UsageCtx(sid, 'owner', 'another-edit', 'prompt_engineer'))
    assert last_usage_for_session(sid, model=model)['input_tokens'] == 31
