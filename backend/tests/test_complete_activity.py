import asyncio
import json

import pytest

from services.tool_activity import ToolTracker, ToolTrail, describe_request
from services.work_notes import BackgroundNotes
from tests.test_build_supervisor import sup_env
from tests.loop_harness import _run, _OAIChunk, _OAIDelta, _TCDelta, oai_text_round


def test_unannotated_background_is_safe_and_complete():
    notes = BackgroundNotes('task')
    tracker = ToolTracker()
    for e in [tracker.start('local', 'private command'), tracker.end('private result', ok=False)]:
        notes.observe(e)
    rows = notes.rows()
    assert rows and rows[0]['status'] == 'failed' and rows[0]['task_id'] == 'task'
    assert 'private' not in json.dumps(rows)


def test_transform_and_tab():
    assert 'Transform' in describe_request('sheet', {'action': 'transform'})['label']
    assert describe_request('browser', {'tab': 0})['target'] == 'Tab 0'


def test_invalid_proposals_do_not_close_an_existing_tool():
    from services.output_activity import output_events
    tracker = ToolTracker()
    outer = tracker.start('search', ['x'])
    assert not list(output_events(tracker, files=['bad json', '{}', 'null']))
    events = list(output_events(tracker, edits=[{'filename': 'a.py', 'new_code': 'private code'}]))
    assert len(events) == 2 and events[0]['id'] == events[1]['id'] != outer['id']
    assert 'private code' not in json.dumps(events)
    assert tracker.end()['id'] == outer['id']


def test_saved_history_preserves_all_ids():
    tracker, trail = ToolTracker(), ToolTrail()
    for i in range(100):
        trail.observe(tracker.start('search', {'terms': [str(i)]}))
        trail.observe(tracker.end('hit', ok=i != 7))
    rows = trail.rows()
    assert [r['target'] for r in rows] == list(map(str, range(100)))
    assert rows[7]['status'] == 'failed'


def test_build_segment_saves_streamed_rows_once(sup_env):
    from services import build_supervisor as bs
    from database import get_db_ctx
    run = bs.BuildRun(sup_env['sid'], sup_env['run_id'], 'u')
    async def replay():
        t = ToolTracker()
        for event in [t.start('search', ['name']), t.end('hit')]:
            await bs._emit_async(run, event)
        for i in range(2):
            await bs._publish_segment(run, {}, ['segment'])
    asyncio.run(replay())
    with get_db_ctx() as db:
        rows = db.execute('SELECT metadata FROM chat_messages WHERE session_id=?', (run.session_id,)).fetchall()
    assert [r['kind'] for m in rows for r in json.loads(m['metadata']).get('tool_trail', [])] == ['search']


@pytest.mark.parametrize('family', ['gpt', 'grok'])
@pytest.mark.parametrize('name,args,kind', [
    ('write_new_file', {'filename': 'n.py', 'content': 'x=1\n'}, 'proposal'),
    ('write_surgical_edit', {'filename': 'a.py', 'old_code': 'a', 'new_code': 'b', 'symbol': 'f'}, 'proposal'),
    ('write_edit_plan', {'steps': [{'filename': 'a.py', 'symbol': 'f'}]}, 'plan_output'),
    ('show_diagram', {'title': 'Flow', 'mermaid': 'graph TD\n A-->B'}, 'diagram'),
    ('report_blocked', {'reason': 'Missing file'}, 'blocker'),
    ('read_browser', {'tab': 2}, 'browser'),
])
def test_native_rows(monkeypatch, family, name, args, kind):
    class Tab:
        async def read_for_model(self, tab):
            assert tab == 2
            return {'text': 'private page contents'}
    monkeypatch.setattr('services.inapp_browser.active', lambda: Tab())
    call = _TCDelta(0, id='one', name=name, arguments=json.dumps(args))
    first = [_OAIChunk(_OAIDelta(tool_calls=[call])), _OAIChunk(_OAIDelta(), finish_reason='tool_calls')]
    _, events = asyncio.run(_run(monkeypatch, 'check it', [first] + [oai_text_round('Done.')] * 5,
                                 family=family, is_agent_task=True))
    trail = ToolTrail()
    for e in events:
        trail.observe(e)
    row, = [r for r in trail.rows() if r['kind'] == kind]
    assert row['status'] == 'done' and 'private page' not in json.dumps(row)
