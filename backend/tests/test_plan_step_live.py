"""Plan-step live forwarding. Sync tests; the container has no pytest-asyncio."""
from pipeline_source import pipeline_files, pipeline_source  # noqa: E402
import asyncio
import inspect
from pathlib import Path

from services.pipeline import _execute_single_edit, _execute_single_new_file, run_natural_pipeline_stream


class _Kind:
    value = "function"


class _Sym:
    name = "run"
    full_path = "run"
    start_line = 1
    end_line = 2
    symbol_type = _Kind()


class _Map:
    symbols = [_Sym()]


_BODY = (
    '<surgical_edit>{"filename": "a.py", "symbol": "run", '
    '"new_code": "return 2"}</surgical_edit>'
)
_PARTS = ["<surgical_", "edit>", _BODY[len("<surgical_edit>"):]]
_FILE_BODY = '<new_file>{"filename": "b.py", "content": "print(1)"}</new_file>'
_FILE_PARTS = ["<new_", "file>", _FILE_BODY[len("<new_file>"):]]


class _Stream:
    def __init__(self, parts):
        self._parts = parts

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        parts = self._parts

        async def _gen():
            for part in parts:
                yield part

        return _gen()


def _client(parts, seen=None):
    class _Client:
        class messages:
            @staticmethod
            def stream(**kwargs):
                if seen is not None:
                    seen.append(kwargs)
                return _Stream(parts)

    return _Client()


def test_execute_single_edit_on_text_sees_growing_text_and_same_raw():
    seen = []

    async def run(callback):
        return await _execute_single_edit(
            _client(_PARTS), "claude-sonnet-5", "a.py", "run", "bump",
            "def run():\n    return 1\n", _Map(), "bump the return",
            on_text=callback,
        )

    raw_plain = asyncio.run(run(None))
    assert raw_plain == _BODY[len("<surgical_edit>"):-len("</surgical_edit>")]

    async def collect():
        got = []
        raw = await run(got.append)
        return raw, got

    raw, got = asyncio.run(collect())
    assert raw == raw_plain
    assert len(got) == 3
    assert got[0] == "<surgical_"
    assert got[-1] == _BODY
    assert all(got[i + 1].startswith(got[i]) for i in range(len(got) - 1))


def test_execute_single_edit_on_text_error_does_not_change_the_result():
    async def run():
        def boom(_text):
            raise RuntimeError("card failed")

        return await _execute_single_edit(
            _client(_PARTS), "claude-sonnet-5", "a.py", "run", "bump",
            "def run():\n    return 1\n", _Map(), "bump the return",
            on_text=boom,
        )

    raw = asyncio.run(run())
    assert raw == _BODY[len("<surgical_edit>"):-len("</surgical_edit>")]


def test_execute_single_new_file_on_text_sees_growing_text():
    async def run():
        got = []
        raw = await _execute_single_new_file(
            _client(_FILE_PARTS), "claude-sonnet-5", "b.py", "print one",
            "add the file", on_text=got.append,
        )
        return raw, got

    raw, got = asyncio.run(run())
    assert raw == '{"filename": "b.py", "content": "print(1)"}'
    assert got[-1] == _FILE_BODY
    assert len(got) == 3


class _Msg:
    def __init__(self, content):
        self.content = content


class _RespChoice:
    def __init__(self, content, finish_reason="stop"):
        self.message = _Msg(content)
        self.finish_reason = finish_reason


class _Usage:
    completion_tokens = 4


class _Response:
    def __init__(self, content, finish_reason="stop"):
        self.choices = [_RespChoice(content, finish_reason)]
        self.usage = _Usage()


class _StreamChoice:
    def __init__(self, content, finish):
        self.delta = type("Delta", (), {"content": content})()
        self.finish_reason = finish


class _StreamChunk:
    def __init__(self, content=None, finish=None, empty=False):
        self.choices = [] if empty else [_StreamChoice(content, finish)]


_BLOCK = '<surgical_edit>{"filename": "c.py"}</surgical_edit>'


def _logs():
    events = []

    def dlog(event, **kwargs):
        events.append(event)

    return dlog, events


def test_gpt_stream_returns_the_same_raw_as_a_finished_block():
    from services.gpt_correction import execute_single_edit_gpt

    dlog, _events = _logs()
    seen = []

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        seen.append(stream)
        assert stream is True
        return iter([
            _StreamChunk(empty=True),
            _StreamChunk("<surgical_edit>"),
            _StreamChunk('{"filename": "c.py"}</surgical_edit>', "stop"),
        ])

    async def run():
        return await execute_single_edit_gpt(
            object(), "gpt-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog, on_text=lambda text: None,
        )

    assert asyncio.run(run()) == '{"filename": "c.py"}'
    assert seen == [True]


def test_gpt_length_finish_falls_back_to_one_non_streaming_call():
    from services.gpt_correction import execute_single_edit_gpt

    dlog, events = _logs()
    plain = {"n": 0}

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        if stream:
            return iter([_StreamChunk("partial", "length")])
        plain["n"] += 1
        assert "stream" not in extra
        return _Response(_BLOCK)

    async def run():
        return await execute_single_edit_gpt(
            object(), "gpt-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog, on_text=lambda text: None,
        )

    assert asyncio.run(run()) == '{"filename": "c.py"}'
    assert plain["n"] == 1
    assert "gpt_execute_single_edit_stream_fallback" in events


def test_gpt_stream_error_falls_back():
    from services.gpt_correction import execute_single_edit_gpt

    dlog, events = _logs()

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        if stream:
            raise ConnectionError("down")
        return _Response(_BLOCK)

    async def run():
        return await execute_single_edit_gpt(
            object(), "gpt-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog, on_text=lambda text: None,
        )

    assert asyncio.run(run()) == '{"filename": "c.py"}'
    assert "gpt_execute_single_edit_stream_error" in events


def test_gpt_without_on_text_never_passes_stream():
    from services.gpt_correction import execute_single_edit_gpt

    dlog, _events = _logs()
    calls = []

    def chat_create(client, model=None, messages=None, **kwargs):
        calls.append(kwargs)
        return _Response(_BLOCK)

    async def run():
        return await execute_single_edit_gpt(
            object(), "gpt-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog,
        )

    assert asyncio.run(run()) == '{"filename": "c.py"}'
    assert calls == [{}]


def test_grok_stream_and_fallback_match_gpt_contract():
    from services.grok_correction import execute_single_edit_grok

    dlog, events = _logs()
    plain = {"n": 0}

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        if stream:
            return iter([_StreamChunk(_BLOCK, "stop")])
        plain["n"] += 1
        return _Response(_BLOCK)

    async def streamed():
        return await execute_single_edit_grok(
            object(), "grok-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog, on_text=lambda text: None,
        )

    assert asyncio.run(streamed()) == '{"filename": "c.py"}'
    assert plain["n"] == 0

    def chat_create_fail(client, model=None, messages=None, stream=False, **extra):
        if stream:
            raise ConnectionError("down")
        plain["n"] += 1
        return _Response(_BLOCK)

    async def fallback():
        return await execute_single_edit_grok(
            object(), "grok-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create_fail, dlog, on_text=lambda text: None,
        )

    assert asyncio.run(fallback()) == '{"filename": "c.py"}'
    assert plain["n"] == 1
    assert "grok_execute_single_edit_stream_error" in events


def test_grok_without_on_text_never_passes_stream():
    from services.grok_correction import execute_single_edit_grok

    dlog, _events = _logs()
    calls = []

    def chat_create(client, model=None, messages=None, **kwargs):
        calls.append("stream" in kwargs)
        return _Response(_BLOCK)

    async def run():
        return await execute_single_edit_grok(
            object(), "grok-test", "c.py", "run", "bump", "x = 1\n", None, "bump",
            chat_create, dlog,
        )

    assert asyncio.run(run()) == '{"filename": "c.py"}'
    assert calls == [False]


def _natural_source() -> str:
    src = inspect.getsource(run_natural_pipeline_stream)
    return src


def test_plan_loop_streams_steps_before_the_authoritative_diff():
    src = _natural_source()
    assert 'get_setting("stream_plan_edits", "true")' in src
    assert "PlanStepLive(" in src
    assert '"step": plan_idx' in src
    close_at = src.index("_step_stream.close(result_raw)")
    diff_at = src.index("raw_edit=result_raw", close_at)
    assert close_at < diff_at
    create_close = src.index("_step_stream.close(_created)")
    create_diff = src.index('kind="new_file"', create_close)
    assert create_close < create_diff


def test_step_stream_uses_are_guarded():
    """Each live-card use is inside a try, or is the assignment in its handler.

    The model-call block between a handler and the next drain is long, so the
    forward window is 1600 characters. A use that is itself the handler body
    counts when `except Exception` is within 250 characters before it.
    """
    src = _natural_source()
    pos = 0
    found = 0
    while True:
        at = src.find("_step_stream", pos)
        if at < 0:
            break
        found += 1
        forward = src[at:at + 1600]
        backward = src[max(0, at - 250):at]
        assert "except Exception" in forward or "except Exception" in backward, src[at:at + 120]
        pos = at + len("_step_stream")
    assert found > 10


def test_execute_task_still_forwards_live_edits_and_the_call_stays_single():
    chat = Path(__file__).resolve().parents[1].joinpath("routers", "chat.py").read_text()
    assert 'elif _ct in ("edit_live", "build_edit")' in chat
    src = pipeline_source()
    scoped = src[src.index("async def run_natural_pipeline_stream"):]
    assert scoped.count("_execute_single_edit(") == 1
    assert "_edit_task = asyncio.ensure_future(_edit_coro)" in scoped
