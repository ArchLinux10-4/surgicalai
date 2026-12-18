"""Real stream loops, simulated provider transports. No network or project writes."""
import json

import pytest

from tests.loop_harness import (_run, _text_events, _tokens, grok_repo_round,
                                oai_text_round, stub_repo, tool_turn)
from tests.test_ask_plan_tools import _FakeClient, _collect
from test_repositories import env  # noqa: F401 — isolated SQLite + real chat endpoints
from tests.test_plan_build import plan_db  # noqa: F401
from services import pipeline
from services.tool_activity import ToolTracker, ToolTrail

NOTE = "I'll trace the total back to its inputs before proposing a change."
LINE = 'Update: ' + NOTE
ANSWER = 'The total is the sum of the input amounts.'
SEARCH = '<search_request>{"terms":["compute_total"]}</search_request>'
FILES = [{'filename': 'utils.py', 'content': 'def compute_total(items):\n    return sum(items)\n'}]


def notes(events):
    return [e['public_update'] for e in events if e.get('public_update')]


@pytest.mark.asyncio
@pytest.mark.parametrize('family', ['claude', 'gpt', 'grok'])
async def test_edit_public_boundary(monkeypatch, family):
    stub_repo(monkeypatch)
    if family == 'claude':
        rounds = [tool_turn(LINE + '\n', '<search_request>', '{"terms":["compute_total"]}', '</search_request>'), _text_events(ANSWER)]
    else:
        rounds = [grok_repo_round(LINE, tool='read_repo_file', path='utils.py'), oai_text_round(ANSWER)]
    client, events = await _run(monkeypatch, 'How is the total computed?', rounds, family=family)
    calls = client.messages.calls if family == 'claude' else client.calls
    assert len(calls) == 2 and sum(e['type'] == 'done' for e in events) == 1
    assert _tokens(events).count(LINE) == 1 and ANSWER in _tokens(events)
    assert notes(events) == [NOTE]
    start = next(e for e in events if e.get('public_update'))
    assert start['type'] == 'tool_activity' and start['phase'] == 'start' and start['in_reply']
    assert json.dumps(calls[0], default=str).count('Update: [goal') == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['ask', 'plan'])
async def test_buffered_claude_round(monkeypatch, mode):
    client = _FakeClient([_text_events(LINE + '\n' + SEARCH), _text_events(ANSWER)])
    monkeypatch.setattr(pipeline, '_get_anthropic_key', lambda *a, **k: 'fake')
    monkeypatch.setattr(pipeline, 'AsyncAnthropic', lambda api_key: client)
    monkeypatch.setattr(pipeline, '_should_use_ollama', lambda *a: False)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{'role': 'user', 'content': 'Trace the calculation.'}],
        model='claude-fake-model', session_files=FILES, mode=mode))
    assert _tokens(events) == ANSWER
    assert len(client.messages.calls) == 2 and 'Search results for' in json.dumps(client.messages.calls[-1]['messages'])
    assert notes(events) == [NOTE]
    assert not any(e.get('in_reply') for e in events)
    assert json.dumps(client.messages.calls[0]['system']).count('Update: [goal') == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['ask', 'plan'])
@pytest.mark.parametrize('model', ['gpt-4.1', 'grok-4.5', 'gemini-2.5-pro'])
async def test_chat_transport(monkeypatch, mode, model):
    from tests.loop_harness import _FakeOAIClient
    from tests.test_grok_ask_plan_native import _Chunk, _Delta, _TCDelta
    native = not model.startswith('gemini')
    first = [
        _Chunk(_Delta(reasoning_content='Update: private-delta')),
        _Chunk(_Delta(content=LINE[:5])), _Chunk(_Delta(content=LINE[5:])),
        _Chunk(_Delta(tool_calls=[_TCDelta(0, id='c1', name='request_search', arguments='{"terms":[')])),
        _Chunk(_Delta(tool_calls=[_TCDelta(0, arguments='"compute_total"],"reason":"lookup"}')])),
        _Chunk(finish_reason='tool_calls')
    ] if native else oai_text_round(LINE + '\n' + SEARCH)
    client = _FakeOAIClient([first, oai_text_round(ANSWER)])
    monkeypatch.setattr(pipeline, '_get_client_for_model', lambda *a, **k: client)
    monkeypatch.setattr(pipeline, '_should_use_ollama', lambda *a: False)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{'role': 'user', 'content': 'Trace the calculation.'}],
        model=model, session_files=FILES, mode=mode))
    assert not [e for e in events if e['type'] == 'error'], events[-3:]
    assert len(client.calls) == 2 and notes(events) == [NOTE]
    assert _tokens(events) == ANSWER
    assert 'Search results for' in json.dumps(client.calls[1]['messages'])
    assert json.dumps(client.calls[0]['messages']).count('Update: [goal') == 1
    assert sum(e.get('phase') == 'start' and e.get('kind') == 'search' for e in events) == 1


@pytest.mark.parametrize('text', [None, [], '', 'unmarked', 'Update: ', 'Update: a\nb',
    'Update: ' + 'a' * 221, 'Update: <tool>', 'Update: token=example',
    'Update: https://example.org', 'Update: line\u2028two', 'Update: `code`',
    'Update: {"command":"ignored"}'])
def test_unsafe_or_unmarked_is_not_a_note(text):
    from services.work_notes import public_note
    assert public_note(text) is None


def test_optional_parser_failure_must_never_block_dispatch(monkeypatch):
    def fail(*a, **k):
        raise RuntimeError('note unavailable')
    monkeypatch.setattr('services.work_notes.public_note', fail)
    tracker = ToolTracker()
    tracker.introduce(LINE)
    start = tracker.start('search', {'terms': ['total']})
    assert start['phase'] == 'start' and 'public_update' not in start
    assert tracker.end('1 hit')['phase'] == 'end'


def test_summary_only_moves_proven_intro_lines_with_a_remaining_result():
    from services.work_notes import task_result
    row = {'public_update': NOTE, 'in_reply': True}
    for keep in (LINE, LINE[:-1], LINE + ' extra\n' + ANSWER, '```\n' + LINE + '\n```', ANSWER + '\n' + LINE):
        assert task_result(keep, [row]) == keep
    message = LINE + '\r\n\r\n' + ANSWER
    assert task_result(message, [row]) == ANSWER
    assert task_result(message, []) == message
    assert task_result(message, [dict(row, in_reply=False)]) == message


def test_wait_stop_replay_and_one_shot_metadata():
    tracker, trail = ToolTracker(), ToolTrail()
    tracker.introduce(LINE, in_reply=True)
    start = dict(tracker.start('local', 'pwd'), task_id='a')
    trail.observe(start)
    trail.observe(dict(start, public_update='replayed'))
    waiting = tracker.observe({'type': 'local_approval_needed'})
    assert waiting['status'] == 'waiting' and not notes([waiting])
    trail.observe(waiting)
    assert trail.rows()[0]['status'] == 'stopped'
    trail.observe(tracker.end('The user rejected this command'))
    trail.observe(dict(tracker.start('search', {'terms': ['two']}), task_id='b'))
    rows = json.loads(json.dumps(trail.rows()))
    assert notes(rows) == [NOTE] and rows[0]['in_reply'] and rows[0]['task_id'] == 'a'
    assert rows[0]['status'] == 'failed' and rows[1]['status'] == 'stopped'
    assert 'public_update' not in rows[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('family', ['claude', 'gpt', 'grok'])
async def test_direct_answer_not_reclassified(monkeypatch, family):
    text = 'Update: This is the literal answer.'
    rounds = [_text_events(text) if family == 'claude' else oai_text_round(text)]
    client, events = await _run(monkeypatch, 'What is the literal answer?', rounds, family=family)
    assert _tokens(events) == text and not notes(events)
    assert len(client.messages.calls if family == 'claude' else client.calls) == 1


@pytest.mark.parametrize('model', ['gpt-4.1','claude-sonnet-5-5'])
@pytest.mark.parametrize('image', [False, True])
def test_edit_context_preview_includes_guidance_once(monkeypatch, model, image):
    from services.context_usage.compose_edit import compose_edit_count_payload
    from services.work_notes import GUIDANCE
    from tests.test_online_plan_delivery import _texts
    monkeypatch.setattr('services.pipeline.llm_calls._should_use_ollama', lambda *a: False)
    files = [{'filename':'example.png', 'content':'YWJj', 'file_type':'image'}] if image else []
    payload = compose_edit_count_payload(draft='Trace greet.', chat_model=model,
        conversation_history=[], session_files=files, project_memory=None,
        session_summary='', web_search_enabled=False, user_id='', session_id='')
    preview = payload['openai_messages'] if model.startswith('gpt') else payload['claude_kwargs']['messages']
    assert '\n'.join(_texts(preview)).count(GUIDANCE.strip()) == 1


def test_native_blocked_does_not_become_a_progress_event():
    from tests.test_grok_ask_plan_native import _Chunk, _Delta, _TCDelta, _run_native
    events = _run_native([[_Chunk(_Delta(content=LINE)), _Chunk(_Delta(tool_calls=[
        _TCDelta(0, id='c1', name='report_blocked', arguments='{"reason":"missing file"}')
    ])), _Chunk(finish_reason='tool_calls')]])
    assert not notes(events) and _tokens(events).endswith('missing file')


@pytest.mark.asyncio
async def test_same_tool_and_final_text_with_or_without_intro(monkeypatch):
    stub_repo(monkeypatch)
    snapshots = []
    for intro in ('', LINE):
        logs = []
        client, events = await _run(monkeypatch, 'Trace the calculation.', [
            grok_repo_round(intro, tool='read_repo_file', path='utils.py'),
            oai_text_round('The lookup is complete.'), oai_text_round(ANSWER)],
            family='gpt', is_agent_task=True, session_files=FILES, logs=logs)
        # A code task that returns prose without edits gets exactly one existing nudge.
        assert sum(name == 'agent_loop_text_only_nudge' for name, _ in logs) == 1
        assert len(client.calls) == 3 and notes(events) == ([NOTE] if intro else [])
        assert _tokens(events).endswith(ANSWER + '\n\nNo code was changed.')
        snapshots.append([(e.get('phase'), e.get('kind'), e.get('target'), e.get('ok'))
                          for e in events if e['type'] == 'tool_activity'])
    assert snapshots[0] == snapshots[1]


@pytest.mark.parametrize('background', [False, True])
@pytest.mark.parametrize('long_run', [False, True])
def test_real_task_and_sqlite_reload(env, monkeypatch, background, long_run):
    import asyncio
    from services.task_planner import create_tasks, list_tasks
    from services.task_runner import _execute_one_task
    client = env['client']
    sid = client.post('/api/chat/sessions', json={'title': 'Task notes'}).json()['id']
    task, = create_tasks(sid, 'run-1', [{'title': 'Trace', 'detail': 'Trace the total', 'kind': 'answer'}])
    updates = [NOTE] if not long_run else [f'Step {i}: {NOTE}' for i in range(9)]
    async def simulated(*a, **k):
        tracker = ToolTracker()
        for index, note in enumerate(updates):
            line = 'Update: ' + note
            tracker.introduce(line, in_reply=True)
            for event in [{'type': 'token', 'content': ('\n\n' if index else '') + line},
                          tracker.start('search', {'terms': ['compute_total']}), tracker.end('1 hit')]:
                yield 'data: ' + json.dumps(event) + '\n\n'
        for event in [{'type': 'token', 'content': '\n\n' + ANSWER}, {'type': 'done'}]:
            yield 'data: ' + json.dumps(event) + '\n\n'
    monkeypatch.setattr(pipeline, 'run_natural_pipeline_stream', simulated)
    if background:
        assert asyncio.run(_execute_one_task(sid, 'run-1', task, 1, 'user-a')) == 'done'
    else:
        result = client.post('/api/chat/execute-task', json={
            'session_id': sid, 'run_id': 'run-1', 'task_id': task['id']})
        assert result.status_code == 200
        events = [json.loads(s[6:]) for s in result.text.splitlines() if s.startswith('data: ')]
        assert notes(events) == updates
    saved = client.get(f'/api/chat/sessions/{sid}/messages').json()
    msg = next(item for item in saved if item.get('role') == 'assistant' and ANSWER in item['content'])
    assert msg['content'] == '\n\n'.join(['Update: ' + note for note in updates] + [ANSWER])
    assert notes(msg['_tools']) == updates
    assert msg['_tools'][0]['task_id'] == task['id']
    assert msg['_tools'][0]['status'] == 'done'
    assert list_tasks(sid, 'run-1')[0]['result_summary'] == ANSWER


@pytest.mark.asyncio
async def test_real_two_edit_qa_and_completion_are_identical(monkeypatch):
    from test_gpt_native_completeness import _state_edit, _header_edit, _run as run_edits
    stub_repo(monkeypatch)
    results = []
    for intro in ('', LINE):
        trace, calls = await run_edits(monkeypatch, [
            grok_repo_round(intro, tool='read_repo_file', path='backend/main.py'),
            _state_edit(), _header_edit(), oai_text_round('Completed both edits.'),
        ])
        assert notes(trace.events) == ([NOTE] if intro else [])
        assert len(calls) == 4 and len(trace.log('agent_loop_native_check')) == 2
        assert not trace.log('agent_loop_text_only_nudge')
        assert 'WWW-Authenticate' in trace.shipped_code() and 'request.state.request_id' in trace.shipped_code()
        results.append((trace.shipped_code(), [r.new_code for r in trace.reviews]))
    assert results[0] == results[1]


@pytest.mark.asyncio
async def test_responses_local_approval_and_final_deadline(monkeypatch):
    from types import SimpleNamespace
    from services.pipeline import natural_pipeline
    now = 1000.0
    monkeypatch.setattr(natural_pipeline, 'time', SimpleNamespace(time=lambda: now))
    monkeypatch.setattr('services.local_exec.local_available', lambda *a: True)
    commands, requests = [], []
    async def resolve(*args, **kwargs):
        nonlocal now
        commands.append(args[0])
        yield {'type': 'local_approval_needed', 'command': 'ls sample'}
        yield {'type': 'local_cli', 'exit_code': 0, 'stdout': 'private output'}
        now += 478.3
        yield {'type': 'local_done', 'run': True, 'out': {'exit_code': 0, 'complete': True}, 'note': 'private output'}
    monkeypatch.setattr('services.local_exec.resolve_local_call', resolve)
    def respond(**kwargs):
        nonlocal now
        requests.append(kwargs)
        if len(requests) == 1:
            yield {'type': 'response.output_text.delta', 'delta': LINE}
            yield {'type': 'response.output_item.done', 'item': {
                'type': 'function_call', 'name': 'run_local', 'call_id': 'local_1',
                'arguments': json.dumps({'action': 'exec', 'command': 'ls sample'})}}
        else:
            now += 3.6
            yield {'type': 'response.output_text.delta', 'delta': 'too late'}
        yield {'type': 'response.completed', 'response': SimpleNamespace(output=[], status='completed')}
    _, events = await _run(monkeypatch, 'Check the local file.', [], family='gpt',
        client=SimpleNamespace(responses=SimpleNamespace(create=respond)), settings={'architect_model': 'gpt-6.2-sol'})
    assert len(requests) == 2 and len(commands) == 1
    assert notes(events) == [NOTE] and sum(e['type'] == 'local_approval_needed' for e in events) == 1
    assert any(e.get('status') == 'waiting' for e in events)
    assert 'final reply timed out' in _tokens(events) and 'private output' not in _tokens(events)
    assert sum(e['type'] == 'done' for e in events) == 1


@pytest.mark.asyncio
async def test_native_plan_keeps_updates_out_of_saved_build_input(plan_db, monkeypatch):
    import database as db
    from types import SimpleNamespace
    from routers import chat
    from tests.loop_harness import _install
    from tests.test_grok_ask_plan_native import _Chunk, _Delta, _TCDelta
    from tests.test_online_plan_delivery import DOC
    from services.plan_artifact import load_session_plan
    sid = plan_db['sid']
    with db.get_db_ctx() as conn:
        conn.execute('INSERT INTO session_files (id, session_id, filename, content, language, file_type) VALUES (?, ?, ?, ?, ?, ?)',
                     ('f1', sid, 'a.py', 'def greet():\n    return 1\n', 'python', 'code'))
        conn.commit()
    plan = DOC + '```implementation_plan\n{"steps":[{"filename":"a.py","symbol":"greet","description":"Change greeting"}]}\n```'
    first = [_Chunk(_Delta(content=c)) for c in LINE] + [
        _Chunk(_Delta(tool_calls=[_TCDelta(0, id='c1', name='request_search', arguments='{"terms":["greet"]}')])),
        _Chunk(finish_reason='tool_calls')]
    client = _install(monkeypatch, [first, oai_text_round(plan)], family='gpt',
                      settings={'architect_model':'gpt-4.1'}, has_anthropic_key=False)
    monkeypatch.setattr(pipeline, '_get_client_for_model', lambda *a, **kw: client)
    monkeypatch.setattr(chat, '_resolve_chat_key', lambda uid, provider: 'fake' if provider == 'openai' else '')
    req = SimpleNamespace(state=SimpleNamespace(user_id='user-a'))
    response = await chat.smart_stream({'session_id':sid, 'mode':'plan', 'message':'Trace greet and plan a change.'}, req)
    events = [json.loads(line[6:]) async for chunk in response.body_iterator
              for line in chunk.splitlines() if line.startswith('data: ')]
    assert notes(events) == [NOTE] and len(client.calls) == 2
    assert sum(e['type'] == 'plan_ready' for e in events) == 1
    assert load_session_plan(sid)['markdown'] == plan.strip()
    assert _tokens(events).strip() == plan.strip()


@pytest.mark.parametrize('text', ['Up', 'Update: a literal answer', 'Update: a line\nAnd a second.',
                                  'Update: ' + 'a' * 300, 'Under the heading', '👍 This is a reply.'])
def test_native_ordinary_text_is_never_lost(text):
    from tests.test_grok_ask_plan_native import _Chunk, _Delta, _run_native
    events = _run_native([[_Chunk(_Delta(content=c)) for c in text] + [_Chunk(finish_reason='stop')]])
    assert _tokens(events) == text and not notes(events)
