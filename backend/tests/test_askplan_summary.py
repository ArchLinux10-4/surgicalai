"""Ask/Plan receives the compaction summary and can trigger compaction."""
import json
import pathlib
import types

import pytest

from services import pipeline

SRC = pathlib.Path(__file__).parent.parent.joinpath("routers", "chat.py")


class _Ev:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


class _Ctx:
    def __init__(self, events, stop_reason, content):
        self._events, self._stop, self._content = events, stop_reason, content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._events:
            yield e

    async def get_final_message(self):
        return types.SimpleNamespace(stop_reason=self._stop, content=self._content)


class _Messages:
    def __init__(self):
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(json.loads(json.dumps(kwargs, default=str)))
        events = [_Ev("content_block_delta", delta=types.SimpleNamespace(text="ok", thinking=None))]
        return _Ctx(events, "end_turn", [])


class _Client:
    def __init__(self):
        self.messages = _Messages()


def _system_text(call: dict) -> str:
    system = call.get("system") or ""
    if isinstance(system, str):
        return system
    parts = []
    for block in system:
        if isinstance(block, dict) and block.get("text"):
            parts.append(block["text"])
        elif isinstance(block, str):
            parts.append(block)
    return "\n".join(parts)


async def _drive(monkeypatch, **kwargs):
    client = _Client()
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})
    async for _chunk in pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "What does compute_total do?"}],
        model="claude-fake-model",
        user_id="",
        session_id="test-summary",
        **kwargs,
    ):
        pass
    assert client.messages.calls
    return _system_text(client.messages.calls[0])


@pytest.mark.asyncio
async def test_summary_is_in_the_system_prompt(monkeypatch):
    text = await _drive(monkeypatch, session_summary="S")
    assert "EARLIER CONVERSATION (compacted)" in text
    assert "S" in text


@pytest.mark.asyncio
async def test_empty_summary_matches_the_default_prompt(monkeypatch):
    default = await _drive(monkeypatch)
    explicit = await _drive(monkeypatch, session_summary="")
    blank = await _drive(monkeypatch, session_summary="   ")
    assert default == explicit == blank
    assert "EARLIER CONVERSATION" not in default


@pytest.mark.asyncio
async def test_compaction_stream_success(monkeypatch):
    from routers import chat as chat_router

    async def fake(session_id, user_id):
        assert session_id == "s" and user_id == "u"
        return "SUM", 4

    monkeypatch.setattr(chat_router, "_compact_session", fake)
    out: dict = {}
    lines = [line async for line in chat_router._run_compaction_stream("s", "u", out)]
    kinds = []
    for line in lines:
        if line.startswith("data: "):
            kinds.append(json.loads(line[6:]))
    assert kinds[0]["type"] == "compacting"
    assert kinds[-1]["type"] == "compacting_done"
    assert kinds[-1]["summary"] == "SUM"
    assert kinds[-1]["compacted_count"] == 4
    assert out["summary"] == "SUM"


@pytest.mark.asyncio
async def test_compaction_stream_failure_does_not_raise(monkeypatch):
    from routers import chat as chat_router

    async def fake(session_id, user_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(chat_router, "_compact_session", fake)
    out: dict = {}
    lines = [line async for line in chat_router._run_compaction_stream("s", "u", out)]
    done = json.loads(lines[-1][6:])
    assert done["type"] == "compacting_done"
    assert done["summary"] == ""
    assert done["compacted_count"] == 0
    assert "summary" not in out


def test_ask_plan_calls_pass_the_current_summary():
    src = SRC.read_text()
    calls = []
    needle = "run_chat_stream("
    start = 0
    while True:
        at = src.find(needle, start)
        if at < 0:
            break
        depth = 0
        for i, ch in enumerate(src[at:]):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    calls.append(src[at: at + i + 1])
                    start = at + i + 1
                    break
        else:
            break
    ask_plan = [c for c in calls if "mode=_eff_mode" in c]
    assert len(ask_plan) == 2
    assert all("session_summary=current_summary" in c for c in ask_plan)
    plain = [c for c in calls if "mode=_eff_mode" not in c]
    assert plain and all("session_summary" not in c for c in plain)
