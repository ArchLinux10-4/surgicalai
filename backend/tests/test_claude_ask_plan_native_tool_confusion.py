"""
Claude Ask/Plan: native tool calls for tools that were never declared.

Ask/Plan gives Claude its repo/file/git tools as text tags. The only native
tool in the request is Anthropic's web_search. Seen live (Sonnet 5.5, Plan
mode): Claude answered with native tool_use blocks for tools that do not
exist, no text, and the app retried the identical request twice and gave up
with "The model returned an empty response". It also called web_search with
dummy queries ("placeholder", "noop").

These tests pin the fix, which lives only in the Claude branch of
run_chat_stream. GPT and Grok use their own tool path and must not see it.
"""
import json
import sys
import types

import pytest

sys.path.insert(0, ".")

from services import pipeline
from services.pipeline import chat_stream as cs


class _Ev:
    def __init__(self, type_, **kw):
        self.type = type_
        self.__dict__.update(kw)


class _Delta:
    def __init__(self, text=None, thinking=None):
        self.text = text
        self.thinking = thinking


class _Blk:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _text_round(text):
    return {
        "events": [_Ev("content_block_delta", delta=_Delta(text=text)),
                   _Ev("content_block_stop")],
        "final": types.SimpleNamespace(stop_reason="end_turn",
                                       content=[_Blk(type="text", text=text)]),
    }


def _undeclared_tool_round():
    blocks = [
        _Blk(type="tool_use", id="toolu_1", name="outline_file", input={"path": "a.py"}),
        _Blk(type="tool_use", id="toolu_2", name="outline_file", input={"path": "b.py"}),
    ]
    return {"events": [], "final": types.SimpleNamespace(stop_reason="tool_use", content=blocks)}


class _Ctx:
    def __init__(self, rnd):
        self._rnd = rnd

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for e in self._rnd["events"]:
            yield e

    async def get_final_message(self):
        return self._rnd["final"]


class _Messages:
    def __init__(self, rounds):
        self._rounds = list(rounds)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return _Ctx(self._rounds.pop(0))


class _Client:
    def __init__(self, rounds):
        self.messages = _Messages(rounds)


async def _collect(agen):
    out = []
    async for chunk in agen:
        out.append(json.loads(chunk[6:]))
    return out


def _mocks(monkeypatch, client):
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})
    # The global web-search toggle lives in the shared settings DB (new installs
    # seed it on, and other tests can leave it on). Pin it off so only the
    # per-message `web_search_enabled` argument decides, as these tests assume.
    real_get_setting = cs.get_setting
    monkeypatch.setattr(
        cs, "get_setting",
        lambda key, default=None: "false" if key == "web_search_enabled"
        else real_get_setting(key, default),
    )


_FILES = [{"filename": "a.py", "content": "def f():\n    return 1\n"}]


async def _run(monkeypatch, rounds, *, web=False, mode="plan"):
    client = _Client(rounds)
    _mocks(monkeypatch, client)
    events = await _collect(pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "Explain f."}],
        model="claude-fake-model", user_id="", session_id="s-native",
        mode=mode, session_files=_FILES, web_search_enabled=web,
    ))
    return client, events


@pytest.mark.asyncio
async def test_undeclared_native_tool_use_gets_error_result_not_identical_retry(monkeypatch):
    client, events = await _run(monkeypatch, [
        _undeclared_tool_round(),
        _text_round("f returns 1."),
    ])

    assert len(client.messages.calls) == 2
    second = client.messages.calls[1]["messages"]
    assert second[-2]["role"] == "assistant"
    results = second[-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_1", "toolu_2"]
    assert all(r["type"] == "tool_result" and r["is_error"] for r in results)
    assert "text tag" in results[0]["content"]

    text = "".join(e["content"] for e in events if e.get("type") == "token")
    assert "f returns 1." in text
    assert "empty response" not in text
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_undeclared_tool_use_replies_are_bounded(monkeypatch):
    client, events = await _run(monkeypatch, [_undeclared_tool_round() for _ in range(8)])
    # 1 first call + 3 error replies, then the existing empty-round retries (2) take over.
    assert len(client.messages.calls) <= 6
    assert events[-1]["type"] == "done"


def test_tool_result_helper_ignores_server_blocks_and_text():
    content = [
        _Blk(type="thinking"),
        _Blk(type="server_tool_use", id="srv_1", name="web_search"),
        _Blk(type="web_search_tool_result", tool_use_id="srv_1"),
        _Blk(type="text", text="hi"),
        _Blk(type="tool_use", id="toolu_9", name="x"),
    ]
    out = cs._claude_undeclared_tool_results(content)
    assert [r["tool_use_id"] for r in out] == ["toolu_9"]
    assert cs._claude_undeclared_tool_results(None) == []


@pytest.mark.asyncio
async def test_tag_tools_note_added_only_when_web_search_and_tools_on(monkeypatch):
    on, _ = await _run(monkeypatch, [_text_round("ok")], web=True)
    assert "never call them by name" in json.dumps(on.messages.calls[0]["system"])
    assert "web_search" in json.dumps(on.messages.calls[0]["tools"])

    off, _ = await _run(monkeypatch, [_text_round("ok")], web=False)
    assert "never call them by name" not in json.dumps(off.messages.calls[0]["system"])
    assert "tools" not in off.messages.calls[0]


def test_claude_only_code_is_confined_to_the_claude_branch():
    """The tag-tools note and the undeclared-tool reply are Claude-only. GPT and
    Grok take their own native-tool path earlier in run_chat_stream, so the new
    code must sit inside the `elif _is_claude_model(chat_model)` branch."""
    src = open(cs.__file__).read()
    claude_branch = src.index("elif _is_claude_model(chat_model):")
    for name in ("_CLAUDE_TAG_TOOLS_NOTE", "_claude_undeclared_tool_results("):
        uses = [i for i in _all_indexes(src, name)]
        # first hit is the definition; every later hit must be inside the Claude branch
        assert all(i > claude_branch for i in uses[1:]), name
        assert len(uses) >= 2, name


def _all_indexes(text, needle):
    out, start = [], 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return out
        out.append(i)
        start = i + 1
