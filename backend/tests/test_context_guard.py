"""Unit tests for the client-side context guard. No network."""
import json

import pytest

from services import context_guard as cg
from services.steering import _INTRO, fold_steer_into_messages, format_steer_block


def _logs():
    events = []

    def dlog(event, **fields):
        events.append((event, fields))

    return events, dlog


def _env(monkeypatch, mode="1", trigger=None):
    monkeypatch.setenv("CONTEXT_GUARD", mode)
    if trigger is None:
        monkeypatch.delenv("CONTEXT_TRIGGER_TOKENS", raising=False)
    else:
        monkeypatch.setenv("CONTEXT_TRIGGER_TOKENS", str(trigger))


def _result(text, marker=True):
    body = text if text.endswith("\n") else text
    return body + ("\nContinue." if marker else "")


def test_default_mode_acts(monkeypatch):
    monkeypatch.delenv("CONTEXT_GUARD", raising=False)
    assert cg.guard_mode() == "1"


def test_window_lookup():
    assert cg.context_window("claude-opus-4-8") == (1_000_000, True)
    assert cg.context_window("claude-opus-4-5") == (200_000, False)
    assert cg.context_window("grok-4.5") == (500_000, True)
    assert cg.context_window("not-a-real-model") == (128_000, False)
    # Dated snapshot resolves to the longest documented id, not the shorter prefix.
    assert cg.context_window("gpt-5.4-2026-03-05") == (1_050_000, True)
    assert cg.context_window("gpt-5-2025-08-07") == (400_000, True)


def test_limits_subtract_reserved_output():
    wide = cg.limits("claude-opus-4-8", max_output=128_000)
    assert wide.window == 1_000_000
    assert wide.usable == 872_000
    assert wide.trigger == 436_000
    assert wide.hard == 784_800
    assert wide.known is True

    narrow = cg.limits("claude-opus-4-5", max_output=64_000)
    assert narrow.window == 200_000
    assert narrow.usable == 136_000
    assert narrow.known is False


def test_below_trigger_returns_same_list_and_logs_nothing(monkeypatch):
    _env(monkeypatch, "1")
    events, dlog = _logs()
    messages = [{"role": "user", "content": "hello"}]
    result = cg.fit_messages(
        messages, model="claude-opus-4-8", base_len=0, max_output=128_000,
        result_marker="Continue.", where="unit", dlog=dlog,
    )
    assert result.messages is messages
    assert result.acted is False
    assert events == []


def _loop_messages():
    # Over the 5,000-token minimum free, at 3 chars per token.
    big = "R" * 20000
    short = "ok"
    listed = [{"type": "text", "text": "L" * 5000}]
    return [
        {"role": "user", "content": "base question " + ("B" * 5000)},
        {"role": "assistant", "content": "a1", "tool_calls": [{"id": "c1", "name": "search"}]},
        {"role": "user", "content": listed},
        {"role": "user", "content": _result(big), "tool_call_id": "c1"},
        {"role": "tool", "content": _result("nope"), "tool_call_id": "bare"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": _result(big), "tool_call_id": "c2"},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": _result(big), "tool_call_id": "c3"},
        {"role": "assistant", "content": "a4"},
        {"role": "user", "content": _result(big), "tool_call_id": "c4"},
    ]


def test_clearing_keeps_recent_turns_base_and_non_strings(monkeypatch):
    _env(monkeypatch, "1", trigger=10)
    events, dlog = _logs()
    messages = _loop_messages()
    before = json.dumps(messages)
    result = cg.fit_messages(
        messages, model="claude-opus-4-8", base_len=1, max_output=128_000,
        result_marker="Continue.", where="unit", dlog=dlog,
    )
    assert json.dumps(messages) == before
    assert result.acted is True
    assert result.cleared == 1
    assert len(result.messages) == len(messages)
    assert [m["role"] for m in result.messages] == [m["role"] for m in messages]
    assert result.messages[0] is messages[0]
    assert result.messages[2]["content"] == messages[2]["content"]
    assert result.messages[3]["content"].startswith(cg.STUB_PREFIX)
    assert result.messages[3]["tool_call_id"] == "c1"
    assert result.messages[1]["tool_calls"] == messages[1]["tool_calls"]
    # The unmarked short tool message and the last three assistant regions stay.
    assert result.messages[4]["content"] == messages[4]["content"]
    for i in (6, 8, 10):
        assert result.messages[i]["content"] == messages[i]["content"]
    assert any(name == "context_guard_trim" for name, _ in events)
    again = cg.fit_messages(
        result.messages, model="claude-opus-4-8", base_len=1, max_output=128_000,
        result_marker="Continue.", where="unit", dlog=dlog,
    )
    assert json.dumps(again.messages) == json.dumps(result.messages)


def test_marker_required_when_set(monkeypatch):
    _env(monkeypatch, "1", trigger=10)
    messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "N" * 20000},
        {"role": "assistant", "content": "a2"},
        {"role": "assistant", "content": "a3"},
        {"role": "assistant", "content": "a4"},
    ]
    result = cg.fit_messages(
        messages, model="grok-4.7", base_len=1, max_output=16_000,
        result_marker="Continue.", where="unit",
    )
    assert result.acted is False
    assert result.messages[2]["content"] == messages[2]["content"]

    messages[2] = {"role": "user", "content": _result("Y" * 20000)}
    result = cg.fit_messages(
        messages, model="grok-4.7", base_len=1, max_output=16_000,
        result_marker="Continue.", where="unit",
    )
    assert result.messages[2]["content"].startswith(cg.STUB_PREFIX)


def test_steering_text_survives_the_stub(monkeypatch):
    _env(monkeypatch, "1", trigger=10)
    prefix = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a1"},
            {"role": "user", "content": _result("Z" * 20000)},
    ]
    folded = fold_steer_into_messages(
        prefix, format_steer_block([{"text": "please also rename the helper"}]),
    )
    messages = folded + [
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "small\nContinue."},
        {"role": "assistant", "content": "a3"},
        {"role": "user", "content": "small\nContinue."},
        {"role": "assistant", "content": "a4"},
        {"role": "user", "content": "small\nContinue."},
    ]
    result = cg.fit_messages(
        messages, model="claude-sonnet-4-6", base_len=1, max_output=32_000,
        result_marker="Continue.", where="unit",
    )
    stubbed = result.messages[2]["content"]
    assert stubbed.startswith(cg.STUB_PREFIX)
    assert _INTRO in stubbed
    assert "please also rename the helper" in stubbed


def test_modes_and_fail_open(monkeypatch):
    messages = _loop_messages()
    snapshot = json.dumps(messages)

    _env(monkeypatch, "0", trigger=10)
    off = cg.fit_messages(
        messages, model="claude-opus-4-8", base_len=1, max_output=128_000,
        result_marker="Continue.", where="unit",
    )
    assert off.messages is messages
    assert off.acted is False

    _env(monkeypatch, "log", trigger=10)
    events, dlog = _logs()
    dry = cg.fit_messages(
        messages, model="claude-opus-4-8", base_len=1, max_output=128_000,
        result_marker="Continue.", where="unit", dlog=dlog,
    )
    assert dry.messages is messages
    assert dry.acted is False
    assert events[0][0] == "context_guard_dry_run"
    assert json.dumps(messages) == snapshot

    def _boom(*_a, **_k):
        raise RuntimeError("boom")

    _env(monkeypatch, "1", trigger=10)
    monkeypatch.setattr(cg, "estimate_tokens", _boom)
    events, dlog = _logs()
    failed = cg.fit_messages(
        messages, model="claude-opus-4-8", base_len=1, max_output=128_000,
        result_marker="Continue.", where="unit", dlog=dlog,
    )
    assert failed.messages is messages
    assert failed.acted is False
    assert events[0][0] == "context_guard_error"
    assert json.dumps(messages) == snapshot


@pytest.mark.parametrize(
    "text, expected",
    [
        ("prompt is too long: 1050500 tokens > 1000000 maximum", True),
        ("Error code: 400 - context_length_exceeded", True),
        ("This model's maximum context length is 128000 tokens", True),
        ("rate limit", False),
        ("overloaded", False),
        ("prompt is too long: 1,050,500 tokens", True),
        ("HTTP 500 internal", False),
    ],
)
def test_is_context_overflow(text, expected):
    assert cg.is_context_overflow(RuntimeError(text)) is expected
