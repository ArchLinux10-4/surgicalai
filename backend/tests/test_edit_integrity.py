"""Regression cases for compound Apply, recovered tokens and new-file QA."""
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from models.schemas import SurgicalChange, SurgicalApplyRequest
from services.surgical_editor import apply_changes_to_file
from services.preflight import collect_issues
from services.repo_lints import lint_paths
from services.pipeline import qa


OLD = 'def size(x):\n    return x'
NEW = 'def size(x):\n    return ceil(x)'
IMPORT = 'from math import floor'
VALID = IMPORT + '\n\n' + OLD + '\n'
STALE = VALID.replace('floor', 'sqrt')


def compound():
    return SurgicalChange(id='size', symbol=dict(name='size', code=OLD, start_line=3, end_line=4),
                          original_code=OLD, new_code=NEW, diff='', description='Round up',
                          operations=[dict(find=OLD, replace=NEW), dict(find=IMPORT, replace=IMPORT + ', ceil')])


def apply(text, *changes):
    return apply_changes_to_file('size.py', list(changes), file_content=text)


def test_compound_success_and_replay():
    expected = VALID.replace(OLD, NEW).replace(IMPORT, IMPORT + ', ceil')
    for text in (VALID, expected, VALID.replace(OLD, NEW), VALID.replace(IMPORT, IMPORT + ', ceil')):
        result = apply(text, compound())
        assert result.modified_content == expected
        assert (result.applied_count, result.failed_count) == (1, 0)


@pytest.mark.parametrize('text', [STALE, STALE.replace(OLD, NEW), VALID.replace(OLD, 'def other(): pass'),
                                  VALID + IMPORT + '\n'])
def test_stale_or_ambiguous_operation_holds_the_entire_change(text):
    change = compound()
    result = apply(text, change)
    assert result.modified_content == text and not change.applied
    assert (result.applied_count, result.failed_count) == (0, 1)
    assert not result.failed_changes[0]['already_applied']


def test_other_change_survives():
    other = SurgicalChange(id='other', symbol=dict(name='flag', code='flag = 0', start_line=5, end_line=5),
                           original_code='flag = 0', new_code='flag = 1', diff='', description='flag')
    result = apply(STALE + 'flag = 0\n', compound(), other)
    assert result.modified_content == STALE + 'flag = 1\n'
    assert (result.applied_count, result.failed_count) == (1, 1)


@pytest.mark.parametrize('endpoint', ['apply', 'apply_all'])
def test_router_does_not_rescue_or_record_an_incomplete_change(monkeypatch, endpoint):
    from routers import surgical
    db = Mock()
    monkeypatch.setattr(surgical, 'get_db_ctx', lambda: nullcontext(db))
    monkeypatch.setattr(surgical, '_recorded_ids', lambda *_: set())
    recorded = []
    monkeypatch.setattr(surgical, '_mark_recorded', lambda _, ids: recorded.extend(ids))
    monkeypatch.setattr(surgical, 'rescue_failed_changes', lambda **kw: pytest.fail('partial rescue'))
    req = SurgicalApplyRequest(file_path='size.py', file_content=STALE, changes=[compound()], change_id='size')
    result = getattr(surgical, endpoint)(req, SimpleNamespace(state=SimpleNamespace()))
    assert result.failed_count == 1 and result.modified_content == STALE
    assert not recorded and not db.execute.called


@pytest.mark.parametrize('early', [False, True])
@pytest.mark.asyncio
async def test_resolved_operations_survive_diff_and_apply(monkeypatch, early):
    from loop_harness import _run
    from qa_heal_harness import surgical_edit, qa_result
    from test_qa_heal_loop import FILES
    from services import pipeline
    async def review(*args, **kwargs):
        return qa_result('safe', 9, 'ok')
    monkeypatch.setattr(pipeline, 'run_qa_agent', review)
    before = 'from fastapi import FastAPI, Request'
    after = before + ', Response'
    block = surgical_edit(filename='backend/main.py', symbol='auth_middleware', old_code=before,
                          new_code=after, edit_start_line=900, edit_end_line=901, description='Add Response',
                          _extra_ops=[{'find': 'app = FastAPI()', 'replace': 'app = None'}])
    _, events = await _run(monkeypatch, 'Add Response to the import in backend/main.py', rounds=[block],
                           session_files=FILES, settings={'qa_enabled': '1', 'qa_diff_first': str(int(early))})
    card = next(json.loads(e['content']) for e in events if e['type'] == 'smart_result')
    assert (card.get('qa_status') == 'pending') == early
    change = SurgicalChange(**card['changes_by_file']['backend/main.py']['changes'][0])
    assert len(change.operations) == 2
    original = FILES[0]['content']
    assert apply(original, change).modified_content == original.replace(before, after)


@pytest.mark.parametrize('ext', ['js', 'jsx', 'ts', 'tsx'])
@pytest.mark.parametrize('bad,token', [('function f() { return 1;', '}'), ('const x = (1 + 2;', ')')])
def test_missing_tokens_reach_preflight_and_lints(tmp_path, ext, bad, token):
    name = 'sample.' + ext
    (tmp_path / name).write_text(bad)
    expected = f'Missing {token!r}'
    assert any(expected in e['message'] for e in collect_issues(bad, name))
    assert expected in lint_paths({'root_path': str(tmp_path)}, [name])
    assert not collect_issues('function f() { return (1 + 2); }', name)


@pytest.mark.parametrize('claude', [True, False])
@pytest.mark.asyncio
async def test_full_file_or_explicit_partial_review(monkeypatch, claude):
    prompts = []
    verdict = {'verdict': 'safe', 'qa_score': 9, 'summary': 'OK'}
    def client(**kw):
        if not claude:
            raise ValueError('OpenAI only')
        return object()
    async def capture(_, **kw):
        prompts.append(kw['messages'][0]['content'])
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(verdict))], stop_reason='end_turn')
    def openai(_, system, prompt):
        prompts.append(prompt)
        return json.dumps(verdict)
    monkeypatch.setattr(qa, 'AsyncAnthropic', client)
    monkeypatch.setattr(qa, '_get_anthropic_key', lambda *_: 'test')
    monkeypatch.setattr(qa, '_safe_claude_call_refusal_fallback', capture)
    monkeypatch.setattr(qa, '_get_client', lambda *_: object())
    monkeypatch.setattr(qa, '_openai_qa_json', openai)
    async def review(text):
        return await qa._run_qa_for_new_file({'filename': 'example.py', 'content': text}, '', user_request='Use 64')
    for limit in (64, 640):
        text = '#' + 'a' * 5998 + '\nMAX_REQUEST_ID_LEN = ' + str(limit) + '\n'
        assert (await review(text))['verdict'] == 'safe'
        assert text in prompts[-1]
    assert prompts[0] != prompts[1]
    huge = 'START\n' + '🧪' * 60000 + '\nEND'
    result = await review(huge)
    assert result['verdict'] == 'warning' and result['qa_score'] is None
    assert result['omitted_chars'] == 60000 - prompts[-1].count('🧪')
    assert all(t in prompts[-1] for t in ('START', 'END', 'Partial QA'))
    assert '�' not in prompts[-1]
    verdict.update(verdict='blocked', qa_score=2)
    assert (await review(huge))['verdict'] == 'blocked'
    from services import context_guard
    monkeypatch.setattr(context_guard, 'saved_context_budget', lambda *args: 1)
    assert (await review('x' * 30000))['omitted_chars'] > 0
