"""
Ask/Plan mode tool-loop test (search_request / file_request).

Evidence for this fix: run_chat_stream (used by Ask/Plan mode) had zero
tag-handling for ANY model, so Claude could never search the codebase or
pull a full file when answering a question — it only saw a 300-line
preview of one file. This test proves the new bounded tool-round loop
(reusing the proven _resolve_search_multifile / _parse_filereq_content
helpers from the Edit pipeline) actually executes a search_request,
feeds results back to the model, and emits a clean final answer with no
raw tag markup — using a fully mocked Anthropic client (no live API call).
"""
import json
import sys
import types
import pytest

sys.path.insert(0, ".")

from services import pipeline


class _FakeEvent:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


class _FakeDelta:
    def __init__(self, text=None, thinking=None):
        self.text = text
        self.thinking = thinking


def _text_events(text):
    """Simulate a Claude stream emitting one big text delta then stopping."""
    return [
        _FakeEvent("content_block_delta", delta=_FakeDelta(text=text)),
        _FakeEvent("content_block_stop"),
    ]


class _FakeStreamCtx:
    def __init__(self, events):
        self._events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._events:
            yield e


class _FakeMessages:
    def __init__(self, rounds):
        self._rounds = list(rounds)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        events = self._rounds.pop(0)
        return _FakeStreamCtx(events)


class _FakeClient:
    def __init__(self, rounds):
        self.messages = _FakeMessages(rounds)


async def _collect(agen):
    out = []
    async for chunk in agen:
        assert chunk.startswith("data: ")
        out.append(json.loads(chunk[6:]))
    return out


@pytest.mark.asyncio
async def test_ask_plan_search_request_round_trip(monkeypatch):
    session_files = [
        {"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"},
        {"filename": "main.py", "content": "from utils import compute_total\n\ndef run():\n    return compute_total([1, 2, 3])\n"},
    ]

    round1_text = '<search_request>{"terms": ["compute_total"]}</search_request>'
    round2_text = "compute_total sums a list of items. No tags here."

    fake_client = _FakeClient([_text_events(round1_text), _text_events(round2_text)])

    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: fake_client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="claude-fake-model",
        user_id="",
        session_id="test-session-123",
        session_files=session_files,
    ))

    # Two model calls happened: initial + one tool round.
    assert len(fake_client.messages.calls) == 2

    # Second call's messages must include the tool (search) results, proving
    # the search was actually executed and fed back — not just dropped.
    second_call_msgs = fake_client.messages.calls[1]["messages"]
    joined = json.dumps(second_call_msgs)
    assert "Search results for" in joined
    assert "compute_total" in joined

    # Final token event must be clean prose with no raw tag markup leaked
    # to the user, and must not contain the round-1 tag text.
    token_events = [e for e in events if e.get("type") == "token"]
    assert token_events, "expected at least one token event"
    final_text = "".join(e["content"] for e in token_events)
    assert "<search_request>" not in final_text
    assert "compute_total sums a list" in final_text

    # Progress event shown to the user while the tool round executes.
    assert any(e.get("type") == "progress" for e in events)

    # Stream must always end with a done event.
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_ask_plan_gpt_search_request_round_trip(monkeypatch):
    """GPT Ask/Plan runs the NATIVE tool loop (grok_ask_plan_native, routed in
    chat_stream.run_chat_stream), not the XML tag loop Claude/Gemini use.
    Round 1 is a native ``request_search`` tool call; the loop must execute
    it against the session files, feed the result back as a ``role: tool``
    message, and stream the round-2 answer with no raw markup."""
    session_files = [
        {"filename": "utils.py", "content": "def compute_total(items):\n    return sum(items)\n"},
        {"filename": "main.py", "content": "from utils import compute_total\n\ndef run():\n    return compute_total([1, 2, 3])\n"},
    ]

    class _Fn:
        def __init__(self, name=None, arguments=None):
            self.name = name
            self.arguments = arguments

    class _TCDelta:
        def __init__(self, index, id=None, name=None, arguments=None):
            self.index = index
            self.id = id
            self.function = _Fn(name, arguments)

    class _Delta:
        def __init__(self, content=None, tool_calls=None):
            self.content = content
            self.tool_calls = tool_calls
            self.reasoning_content = None

    class _Choice:
        def __init__(self, delta=None, finish_reason=None):
            self.delta = delta
            self.finish_reason = finish_reason

    class _Chunk:
        def __init__(self, delta=None, finish_reason=None):
            self.choices = [_Choice(delta, finish_reason)]

    round1 = [
        _Chunk(_Delta(tool_calls=[_TCDelta(
            0, id="call_1", name="request_search",
            arguments=json.dumps({"terms": ["compute_total"], "reason": "find it"}),
        )])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round2 = [
        _Chunk(_Delta(content="compute_total sums a list of items.")),
        _Chunk(finish_reason="stop"),
    ]
    rounds = [round1, round2]
    calls = []

    def _fake_chat_create(client, model=None, messages=None, **kwargs):
        calls.append({"messages": list(messages), "tools": kwargs.get("tools")})
        return iter(rounds[len(calls) - 1])

    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_client_for_model", lambda model, user_id="", session_id="": object())
    monkeypatch.setattr(pipeline, "_chat_create", _fake_chat_create)

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="gpt-4.1",
        user_id="",
        session_id="test-session-gpt",
        session_files=session_files,
    ))

    # Two model calls: the tool call, then the answer.
    assert len(calls) == 2
    tool_names = {t["function"]["name"] for t in calls[0]["tools"]}
    assert "request_search" in tool_names
    assert not tool_names & {"write_surgical_edit", "write_new_file", "write_edit_plan"}
    # The search really ran against the session files and came back as a tool message.
    tool_msgs = [m for m in calls[1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs, "expected the search result fed back as a tool message"
    assert "compute_total" in json.dumps(tool_msgs)

    token_events = [e for e in events if e.get("type") == "token"]
    assert token_events, "expected at least one token event"
    final_text = "".join(e["content"] for e in token_events)
    assert "<search_request>" not in final_text
    assert "compute_total sums a list" in final_text
    assert any(e.get("type") == "progress" for e in events)
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_ask_plan_ollama_unchanged(monkeypatch):
    """Ollama is the one deliberate exclusion (it runs a fully separate
    offline streaming path that never reaches the tag protocol either
    way). This proves the exclusion and the legacy behavior are both
    still exactly what they were before this patch, even when
    session_files is supplied."""
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: True)
    monkeypatch.setattr("services.offline.ollama_models.tools_supported", lambda _m: False)

    captured = {}

    async def _fake_chunks(messages, model):
        captured["messages"] = messages
        captured["model"] = model
        yield {"message": {"content": "plain ollama answer, no tools"}, "done": True}

    monkeypatch.setattr(
        "services.offline.offline_client.iter_ollama_chat_chunks",
        _fake_chunks,
    )

    session_files = [{"filename": "a.py", "content": "x = 1\n"}]

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "hi"}],
        model="ollama:qwen2.5-coder:7b",
        user_id="",
        session_id="s-ollama",
        session_files=session_files,
    ))

    system_msg = next(m["content"] for m in captured["messages"] if m["role"] == "system")
    assert "search_request" not in system_msg
    assert "Session Files (index only)" not in system_msg
    assert "x = 1" in system_msg
    assert captured["model"] == "qwen2.5-coder:7b"
    assert any(e.get("type") == "token" and "plain ollama answer" in e.get("content", "") for e in events)


_PLAN_ID = "11111111-2222-4333-8444-555555555555"
_PLAN_LINE = f'- [Billing retries](#plan/{_PLAN_ID}) · chat "Billing" · updated today · 1/3 steps done'


def _enable_plans(monkeypatch):
    monkeypatch.setattr("services.plan_search.user_has_plans", lambda user_id: True)
    monkeypatch.setattr("services.plan_search.execute_plans_request", lambda user_id, req: _PLAN_LINE)


@pytest.mark.asyncio
async def test_ask_plan_claude_plans_request_records_a_row_with_hits(monkeypatch):
    """Proven gap: Ask and Plan ran the lookup but never recorded a plans row, so
    the app had nothing to draw an Open plan card from."""
    _enable_plans(monkeypatch)
    fake_client = _FakeClient([
        _text_events('<plans_request>{"action":"search","query":"billing"}</plans_request>'),
        _text_events("It is the Billing retries plan."),
    ])
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: fake_client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})

    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "find my billing plan"}],
        model="claude-fake-model", user_id="u1", session_id="s1", session_files=[],
    ))

    assert _PLAN_ID in json.dumps(fake_client.messages.calls[1]["messages"])
    starts = [e for e in events if e.get("type") == "tool_activity" and e.get("phase") == "start"]
    ends = [e for e in events if e.get("type") == "tool_activity" and e.get("phase") == "end"]
    assert len(starts) == 1 and starts[0]["kind"] == "plans"
    assert len(ends) == 1 and ends[0]["id"] == starts[0]["id"]
    assert ends[0]["plans"][0]["id"] == _PLAN_ID


def _png_upload():
    # Valid synthetic PNG; match the incident's 1,873,810-character wrapped file.
    import base64
    import io
    from PIL import Image, PngImagePlugin

    def encode(padding):
        meta = PngImagePlugin.PngInfo()
        meta.add_text('fixture', 'x' * padding)
        out = io.BytesIO()
        Image.new('RGB', (64, 64), 'blue').save(out, format='PNG', pnginfo=meta)
        return out.getvalue()

    data = encode(1_405_293 - len(encode(0)))
    return 'data:image/png;base64,' + base64.b64encode(data).decode('ascii')


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['plan', 'ask'])
async def test_native_requested_screenshot_is_vision_not_tool_text(monkeypatch, mode):
    from types import SimpleNamespace as NS

    name = 'Screenshot 2026-12-18 at 1.00.04\u202fPM.png'
    url = _png_upload()
    calls = []

    def create(**kwargs):
        calls.append(kwargs['input'])
        item = (NS(type='function_call', name='request_file', call_id='call_1',
                   arguments=json.dumps({'filenames': [name]})) if len(calls) == 1 else
                NS(type='message', content=[NS(type='output_text', text='Final answer')]))
        return NS(id='resp_1', output=[item], status='completed', incomplete_details=None)

    client = NS(responses=NS(create=create))
    monkeypatch.setattr(pipeline, '_get_client_for_model', lambda *a, **kw: client)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{'role': 'user', 'content': 'Inspect the screenshot'}],
        model='gpt-6.2-sol', mode=mode, session_id='image-replay',
        session_files=[{'filename': name, 'content': url, 'file_type': 'image'}]))
    assert len(calls) == 2
    assert 'base64,' not in json.dumps(calls[0]) + json.dumps(events)
    wire = calls[1]
    result, = [m for m in wire if m.get('type') == 'function_call_output']
    assert result['call_id'] == 'call_1'
    size = len(result['output'])
    assert size < 200
    assert name in result['output']
    assert [p['image_url'] for m in wire if isinstance(m.get('content'), list)
            for p in m['content'] if p['type'] == 'input_image'] == [url]
    assert json.dumps(wire).count('base64,') == 1
    assert any(e.get('content') == 'Final answer' for e in events)


@pytest.mark.asyncio
async def test_claude_mixed_file_request_no_duplicate_or_unrequested_pixels(monkeypatch):
    url = _png_upload()
    client = _FakeClient([
        _text_events('<file_request>["a.png", "a.py", "bad.png"]</file_request>'),
        _text_events('<file_request>["a.png"]</file_request>'),
        _text_events('Done.'),
    ])
    monkeypatch.setattr(pipeline, '_get_anthropic_key', lambda user_id='': 'fake-key')
    monkeypatch.setattr(pipeline, 'AsyncAnthropic', lambda api_key: client)
    monkeypatch.setattr(pipeline, '_get_thinking_kwargs', lambda *a, **kw: {})
    monkeypatch.setattr(pipeline, '_get_effort_kwargs', lambda *a, **kw: {})
    events = await _collect(pipeline.run_chat_stream(
        messages=[{'role': 'user', 'content': 'Read the files'}],
        model='claude-fake-model', mode='plan', session_id='img-claude', session_files=[
            {'filename': 'a.png', 'file_type': 'image', 'content': url},
            {'filename': 'other.png', 'file_type': 'image', 'content': url},
            {'filename': 'bad.png', 'file_type': 'image', 'content': 'data:image/png;base64,INVALID'},
            {'filename': 'a.py', 'content': 'x = 123'},
        ]))
    assert len(client.messages.calls) == 3
    msgs = client.messages.calls[-1]['messages']
    blocks = [p for m in msgs if isinstance(m['content'], list) for p in m['content']]
    images = [p['source'] for p in blocks if p['type'] == 'image']
    assert images == [{'type': 'base64', 'media_type': 'image/png', 'data': url.split(',')[1]}]
    text = json.dumps(msgs)
    assert 'x = 123' in text and 'unreadable' in text and 'already attached' in text
    assert 'INVALID' not in text and 'base64,' not in json.dumps(events)


def test_file_images_ambiguous_name_never_picks_first_image():
    from services.ask_file_images import RequestedImages
    from services.pipeline.chat_stream import _ask_plan_execute_tool_round
    images = RequestedImages()
    url = _png_upload()
    result = _ask_plan_execute_tool_round(
        sr_match=None, gr_match=None, fr_match=types.SimpleNamespace(group=lambda ix: '["a.png"]'),
        file_content_lookup={'x/a.png': url, 'y/a.png': url}, symbol_maps_by_name={},
        user_id='', session_id='', tool_round=0, requested_images=images)
    assert 'Ambiguous' in result[0] and not images.take()


def test_correction_request_keeps_text_without_dumping_image():
    from services.pipeline.file_context import _fetch_requested_files_context
    result = _fetch_requested_files_context(
        '<file_request>["a.png", "a.py"]</file_request>',
        {'a.png': _png_upload(), 'a.py': 'answer = 42'})
    assert len(result) < 400
    assert 'a.png' in result and 'answer = 42' in result and 'base64,' not in result


def test_offline_preview_excludes_image_and_preserves_following_text():
    from services.offline.offline_pipeline import ask_file_block
    text = ask_file_block([{'filename': 'a.png', 'file_type': 'image', 'content': _png_upload()},
                           {'filename': 'notes.txt', 'content': 'important notes'}], None)
    assert len(text) < 400
    assert 'a.png' in text and 'important notes' in text and 'base64,' not in text


@pytest.mark.asyncio
async def test_edit_reread_does_not_repeat_image_in_text(monkeypatch):
    from loop_harness import _run, _text_events
    url = _png_upload()
    files = [{'filename': 'assets/screen.png', 'id': 'im', 'file_type': 'image', 'content': url}]
    rounds = [_text_events('<file_request>["screen.png"]</file_request>')]
    rounds.extend(_text_events('Finished checking.') for _ in range(5))
    client, _ = await _run(monkeypatch, 'Check the layout.', is_agent_task=True,
                           session_files=files, rounds=rounds)
    assert len(client.messages.calls) >= 2
    msgs = client.messages.calls[1]['messages']
    assert any(p.get('type') == 'image' and p['source']['data'] == url.split(',')[1]
               for m in msgs if isinstance(m['content'], list) for p in m['content'])
    count = json.dumps(msgs).count(url.split(',')[1])
    assert count == 1


@pytest.mark.ollama_down
@pytest.mark.asyncio
async def test_offline_rewrite_does_not_send_or_save_an_image(monkeypatch):
    from services.offline import offline_pipeline as op
    from routers import session_files as api
    sent, saves = [], []

    async def stream(messages, **kwargs):
        sent.append(len(str(messages)))
        yield f'{op.FILE_REWRITE_START}\ntext\n{op.FILE_REWRITE_END}'

    monkeypatch.setattr(op, 'get_offline_config', lambda: {'model': 'qwen2.5-coder:7b'})
    monkeypatch.setattr(op, 'ollama_chat_stream', stream)
    monkeypatch.setattr(api, '_update_session_file_impl', lambda *a: saves.append(a[1]) or {'ok': True})
    events = await _collect(op.run_offline_stream(
        session_files=[{'id': 'pic', 'filename': 'screen.png', 'file_type': 'image', 'content': _png_upload()}],
        conversation_history=[], user_request='Update screen.png', mode='edit'))
    assert (sent, saves) == ([], [])
    assert 'image' in str(events).lower() and events[-1]['type'] == 'done'


@pytest.mark.parametrize('action', ['edit', 'write'])
def test_offline_text_tools_reject_session_images(action):
    from services.offline import offline_tools as ot
    url = 'data:image/png;base64,iVBORw0KGgo='
    changes, lookup = {}, {'a.png': url}
    kwargs = dict(mode='edit', file_content_lookup=lookup, repo_root='', changes_by_file=changes,
                  session_files=[{'id': 'a', 'filename': 'a.png', 'file_type': 'image', 'content': url}])
    if action == 'write':
        note = ot._handle_write_file_call({'path': 'a.png', 'content': 'replacement'},
                                          session_names={'a.png'}, new_file_proposals=[], **kwargs)
    else:
        note = ot._handle_edit_file_call({'path': 'a.png', 'old_string': 'png', 'new_string': 'jpg'}, **kwargs)
    assert not changes and lookup['a.png'] == url and 'image' in note.lower()


def test_untyped_image_is_not_previewed_or_searched_as_source():
    from services.pipeline.file_context import _build_natural_file_context, _resolve_search_multifile
    sf = {'filename': 'a.png', 'content': _png_upload()}
    maps = {'a.png': (None, sf)}
    preview = _build_natural_file_context([sf], maps, 'a.png', mark_shown=False)[0]
    search = _resolve_search_multifile(['base64'], maps, {'a.png': sf['content']})
    assert 'base64,' not in preview + search


@pytest.mark.parametrize('source', ['/9j/ is a marker', 'data:image/png;base64,abc\nMore notes',
                                    'const icon = "data:image/png;base64,abc";'])
def test_text_with_an_image_reference_is_still_text(source):
    from services.pipeline.file_requests import resolve_chat_file
    assert resolve_chat_file('notes', {'notes': source})[1] == source
