"""Sync tests for plan-step token forwarding. No pytest-asyncio."""
import asyncio
import threading
import time

from services.plan_step_stream import (
    EDIT_TAGS,
    FILE_TAGS,
    PlanStepLive,
    body_so_far,
    stream_chat_text,
)


def test_body_so_far_missing_open_tag():
    assert body_so_far("no tags here") is None
    assert body_so_far("") is None
    assert body_so_far(None) is None


def test_body_so_far_open_tag_only_returns_partial_body():
    text = 'intro <surgical_edit>{"filename": "a.py", "new_code": "x'
    assert body_so_far(text) == '{"filename": "a.py", "new_code": "x'


def test_body_so_far_strips_close_tag_and_leading_text():
    text = (
        'noise before <surgical_edit>{"filename": "a.py"}'
        "</surgical_edit> trailing"
    )
    assert body_so_far(text) == '{"filename": "a.py"}'


def test_body_so_far_keeps_fence_inside_the_body():
    body = '```json\n{"filename": "a.py"}\n```'
    text = f"<surgical_edit>{body}</surgical_edit>"
    assert body_so_far(text) == body


def test_body_so_far_new_file_tags():
    text = '<new_file>{"filename": "b.py", "content": "hi"}</new_file>'
    assert body_so_far(text, FILE_TAGS) == '{"filename": "b.py", "content": "hi"}'
    assert body_so_far(text, EDIT_TAGS) is None


class _Live:
    def __init__(self):
        self.feeds = []
        self.closes = []
        self.discards = []

    def feed(self, key, kind, body):
        self.feeds.append((key, kind, body))
        if '"filename"' in body:
            return [{"type": "edit_live", "op": "delta", "text": body[-1:]}]
        return []

    def close(self, key, raw, kind=None):
        self.closes.append((key, raw, kind))
        return [{"type": "edit_live", "op": "close"}]

    def discard(self, key, reason):
        self.discards.append((key, reason))
        return [{"type": "edit_live", "op": "discard", "reason": reason}]


def _live_box(kind="edit"):
    loop = asyncio.new_event_loop()
    live = _Live()
    box = PlanStepLive(live, ("plan", 2), kind, loop, dlog=lambda *a, **k: None)
    return loop, live, box


def test_drain_coalesces_to_the_latest_text():
    loop, live, box = _live_box()
    try:
        for n in range(5):
            box._set(f'<surgical_edit>{{"filename": "a.py", "new_code": "{n}"}}')
        events = box.drain()
        assert len(live.feeds) == 1
        assert live.feeds[0][2].endswith('"4"}')
        assert events and events[0]["op"] == "delta"
        assert box.opened is True
        assert box.drain() == []
    finally:
        loop.close()


def test_drain_does_not_feed_before_the_open_tag():
    loop, live, box = _live_box()
    try:
        box._set("still thinking about the edit")
        assert box.drain() == []
        assert live.feeds == []
        assert box.opened is False
    finally:
        loop.close()


def test_close_and_discard_delegate():
    loop, live, box = _live_box("new_file")
    try:
        closed = box.close('{"filename": "b.py"}')
        dropped = box.discard("timed out")
        assert closed[0]["op"] == "close"
        assert live.closes[0][2] == "new_file"
        assert dropped[0]["reason"] == "timed out"
    finally:
        loop.close()


def test_on_text_from_a_worker_reaches_drain():
    async def run():
        live = _Live()
        box = PlanStepLive(live, ("plan", 0), "edit", asyncio.get_running_loop())
        def worker():
            box.on_text('<surgical_edit>{"filename": "a.py", "new_code": "z"}')
        threading.Thread(target=worker).start()
        for _ in range(50):
            events = box.drain()
            if events:
                return events, live
            await asyncio.sleep(0.02)
        return [], live

    events, live = asyncio.run(run())
    assert events
    assert live.feeds[0][0] == ("plan", 0)


class _Chunk:
    def __init__(self, content=None, finish=None, empty=False):
        if empty:
            self.choices = []
            return
        self.choices = [_Choice(content, finish)]


class _Choice:
    def __init__(self, content, finish):
        self.delta = _Delta(content)
        self.finish_reason = finish


class _Delta:
    def __init__(self, content):
        self.content = content


def test_stream_chat_text_skips_empty_choices_and_grows():
    seen = []
    calls = {}

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        calls["stream"] = stream
        calls["model"] = model
        calls["extra"] = extra
        return iter([
            _Chunk(empty=True),
            _Chunk("<surgical_"),
            _Chunk("edit>{}"),
            _Chunk(None, finish="stop"),
        ])

    def on_text(text):
        seen.append(text)

    logs = []

    async def run():
        return await stream_chat_text(
            chat_create, object(), "gpt-test", [{"role": "user", "content": "hi"}],
            {"temperature": 0}, on_text, 3.0, lambda event, **kw: logs.append(event),
        )

    text, finish = asyncio.run(run())
    assert text == "<surgical_edit>{}"
    assert finish == "stop"
    assert seen == ["<surgical_", "<surgical_edit>{}"]
    assert calls["stream"] is True
    assert calls["extra"] == {"temperature": 0}
    assert "plan_step_stream_open" in logs
    assert "plan_step_stream_done" in logs


def test_stream_chat_text_stop_ends_the_worker_thread():
    started = threading.Event()
    lock = threading.Lock()
    count = {"n": 0}

    def chat_create(client, model=None, messages=None, stream=False, **extra):
        def gen():
            started.set()
            while True:
                with lock:
                    count["n"] += 1
                yield _Chunk("a")
        return gen()

    async def run():
        task = asyncio.create_task(stream_chat_text(
            chat_create, None, "m", [], {}, lambda text: None, 1.0,
            lambda *a, **k: None,
        ))
        for _ in range(50):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    time.sleep(0.3)
    with lock:
        stopped_at = count["n"]
    time.sleep(0.3)
    with lock:
        assert count["n"] == stopped_at
        assert stopped_at > 0


def test_stream_chat_text_raises_into_the_caller():
    def chat_create(client, model=None, messages=None, stream=False, **extra):
        raise ConnectionError("down")

    async def run():
        return await stream_chat_text(
            chat_create, None, "m", [], None, lambda text: None, 1.0, None,
        )

    try:
        asyncio.run(run())
        raised = False
    except ConnectionError:
        raised = True
    assert raised
