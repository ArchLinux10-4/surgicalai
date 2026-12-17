"""Inspect provider requests without a network call or a real key."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from routers import chat, settings
from services import pipeline
from services.plan_artifact import persist_plan_from_assistant_text
from tests.loop_harness import _install
from tests.test_plan_build import plan_db  # noqa: F401

MODELS = [m['id'] for m in settings.CLAUDE_MODELS + settings.OPENAI_MODELS + settings.GROK_MODELS]
DOC = ('# Delivery probe\n## Overview\n' + 'detail ' * 900 +
       '\n## Flow\n```mermaid\nflowchart LR\nA["Read"] --> B["Render"]\n```\n'
       '## Steps\nChange greet.\n```python\nreturn "hello"\n```\n## Risks\nKeep the tail marker.\n')


def _save(sid, create=False):
    step = ({'filename': 'new.py', 'symbol': 'new.py', 'action': 'create', 'description': 'Create greeting'}
            if create else {'filename': 'a.py', 'symbol': 'greet', 'description': 'Change greeting'})
    text = DOC + '```implementation_plan\n' + json.dumps({'steps': [step]}) + '\n```'
    ev = persist_plan_from_assistant_text(sid, text, user_id='user-a')
    return ev['run_id'], text


def _capture(monkeypatch, model, supervised=False, reply=None):
    family = model.split('-')[0]
    calls = []

    def capture(**kwargs):
        calls.append(kwargs)
        if reply:
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply), finish_reason='stop')])
        raise RuntimeError('offline probe: stop at SDK boundary')

    client = SimpleNamespace(messages=SimpleNamespace(stream=capture),
                             chat=SimpleNamespace(completions=SimpleNamespace(create=capture)),
                             responses=SimpleNamespace(create=capture))
    _install(monkeypatch, [], family=family, settings={'architect_model': model, 'qa_enabled': '0'},
             has_anthropic_key=family == 'claude')
    monkeypatch.setattr(pipeline, 'AsyncAnthropic', lambda **kw: client)
    for name in ('_get_client', '_get_client_for_model', 'get_grok_client'):
        monkeypatch.setattr(pipeline, name, lambda *a, **kw: client)
    key = {'gpt': 'openai', 'claude': 'anthropic', 'grok': 'grok'}[family]
    monkeypatch.setattr(chat, '_resolve_chat_key', lambda uid, provider: 'fake' if provider == key else '')
    monkeypatch.setattr('services.build_supervisor.build_continuation_enabled', lambda: supervised)
    return calls


async def _send(sid, run, route, message='Explain the flow in this plan.'):
    req = SimpleNamespace(state=SimpleNamespace(user_id='user-a'))
    if route.startswith('button'):
        response = await chat.implement_plan({'session_id': sid, 'run_id': run}, req)
    else:
        response = await chat.smart_stream({'session_id': sid, 'mode': 'ask' if route == 'ask' else 'edit',
            'message': 'build from plan' if route.startswith('typed') else message}, req)
    return ''.join([str(chunk) async for chunk in response.body_iterator])


@pytest.mark.parametrize('model', MODELS)
def test_edit_guides_at_provider(plan_db, monkeypatch, model):
    from services.domain_guides import GUIDES
    calls = _capture(monkeypatch, model, supervised=False)
    body = asyncio.run(_send(plan_db['sid'], None, 'edit',
        'Add a Stripe webhook that updates customer subscriptions in Supabase. Merge #378.'))
    assert calls, body[-650:]
    assert calls[0]['model'] == model
    payload = '\n'.join(_texts(calls[0]))
    for guide in GUIDES:
        assert payload.count(guide.body.strip()) == int(guide.id != 'frontend_ux'), guide.id


def _texts(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in obj:
            yield from _texts(item)
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from _texts(value)


@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('route', ['ask', 'edit', 'button', 'typed', 'button-supervised', 'typed-supervised'])
def test_saved_plan_at_provider(plan_db, monkeypatch, model, route):
    sid = plan_db['sid']
    run, text = _save(sid)
    import database as db
    with db.get_db_ctx() as conn:
        conn.execute('INSERT INTO session_files (id, session_id, filename, content, language, file_type) '
                     'VALUES (?, ?, ?, ?, ?, ?)', ('f1', sid, 'a.py', 'def greet():\n    return 1\n', 'python', 'code'))
        conn.commit()
    calls = _capture(monkeypatch, model, supervised=route.endswith('-supervised'))
    body = asyncio.run(_send(sid, run, route))
    assert calls, body[-650:]
    if route in ('ask', 'edit'):
        assert calls[0]['model'] == model
        assert any('reference only, not authorization' in part for part in _texts(calls[0]))
    else:
        from services.model_roles import model_for
        expected = model if model.startswith('grok') else model_for(
            'plan_step' if model.startswith('claude') else 'qa_correction_openai')
        assert calls[0]['model'] == expected
        assert any('this list is authoritative' in part for part in _texts(calls[0]))
    assert any(text in part for part in _texts(calls[0])), (route, model, calls[0]['model'])


@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('route', ['button', 'typed'])
def test_create_step_at_provider(plan_db, monkeypatch, model, route):
    sid = plan_db['sid']
    run, text = _save(sid, create=True)
    calls = _capture(monkeypatch, model, supervised=True)
    body = asyncio.run(_send(sid, run, route))
    assert calls, body[-650:]
    assert any(text in part for part in _texts(calls[0]))


@pytest.mark.parametrize('model', ['gpt-6.3-astra', 'grok-4.7'])
def test_create_fallback_returns_actual_file(plan_db, monkeypatch, model):
    sid = plan_db['sid']
    run, text = _save(sid, create=True)
    reply = '<new_file>' + json.dumps({'filename': 'new.py', 'content': 'print(12345)',
                                      'language': 'python', 'summary': 'Greeting'}) + '</new_file>'
    calls = _capture(monkeypatch, model, reply=reply)
    body = asyncio.run(_send(sid, run, 'typed'))
    assert any(text in part for part in _texts(calls[0]))
    assert 'new.py created' in body and 'print(12345)' in body


def test_reference_is_current_and_scoped(plan_db):
    from services.plan_artifact import with_saved_plan_reference
    sid = plan_db['sid']
    assert with_saved_plan_reference('ask', sid, 'user-a') == 'ask'
    _, text = _save(sid)
    assert with_saved_plan_reference('ask', sid, 'other') == 'ask'
    assert with_saved_plan_reference('ask', '', 'user-a') == 'ask'
    updated = text.replace('Keep the tail marker.', 'Revised requirement.')
    persist_plan_from_assistant_text(sid, updated, user_id='user-a')
    prompt = with_saved_plan_reference('ask', sid, 'user-a')
    assert updated in prompt and text not in prompt and prompt.endswith('ask')


@pytest.mark.parametrize('model', MODELS)
def test_ask_without_attached_files_remains_read_only(plan_db, monkeypatch, model):
    from services.plan_artifact import latest_plan_run
    sid = plan_db['sid']
    run, text = _save(sid)
    calls = _capture(monkeypatch, model)
    asyncio.run(_send(sid, run, 'ask'))
    assert calls[0]['model'] == model
    assert any(text in part for part in _texts(calls[0]))
    assert latest_plan_run(sid)['phase'] == 'ready'
