"""Tests for the Grok native Ask/Plan tool-calling loop (grok_ask_plan_native.py).

Proves two things with real code/data (no live network call — fake OpenAI/xAI
SDK stream chunks, same technique as
tests/test_grok_native_edit_loop_integration.py):

1. Structural fix: when Grok is given real search/file/github tools instead of
   the <search_request>/... XML tag contract, a tool-call round is correctly
   dispatched through the (unmodified) ``_ask_plan_execute_tool_round``-shaped
   callback and the model's follow-up answer is streamed back — instead of
   the tag path's failure mode (Grok narrates, tag scanner finds nothing,
   the lookup never happens).
2. The Grok-only sandwich reinforcement text is present, ASK/PLAN-labelled
   correctly, and never mutates any Claude/GPT-facing string.

Run from backend/:  pytest tests/test_grok_ask_plan_native.py
"""
import asyncio
import json

import pytest

from services import grok_ask_plan_native as gapn


# ── Fake OpenAI/xAI streaming SDK objects (same shapes used elsewhere) ─────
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
    def __init__(self, content=None, tool_calls=None, reasoning_content=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_content = reasoning_content


class _Choice:
    def __init__(self, delta=None, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta=None, finish_reason=None):
        self.choices = [_Choice(delta, finish_reason)]


def _iter_chunks_fn(stream, **_kw):
    """Test stand-in for pipeline._iter_openai_stream_chunks: just yields the
    canned chunk list unchanged (the empty-choices guard itself is already
    covered by tests/test_grok_stream_empty_choices.py)."""
    return iter(stream)


def _drain(agen):
    async def _run():
        return [x async for x in agen]
    return asyncio.run(_run())


def _sse_events(chunks_yielded):
    return [json.loads(c[6:]) for c in chunks_yielded]


def test_ask_plan_tools_are_read_only():
    """build_grok_agent_tools(mode="ask") must never include write tools —
    this is what makes the loop safe to reuse for Ask/Plan at all."""
    from services.grok_agent_tools import build_grok_agent_tools
    tools = build_grok_agent_tools(mode="ask", github_enabled=True)
    names = {t["function"]["name"] for t in tools}
    assert "write_surgical_edit" not in names
    assert "write_new_file" not in names
    assert "write_edit_plan" not in names
    assert "request_search" in names and "request_file" in names
    assert "request_github" in names  # github_enabled=True
    assert "report_blocked" in names


def test_reinforcement_text_labels_ask_and_plan_correctly():
    ask_text = gapn.build_grok_ask_plan_reinforcement("ask")
    plan_text = gapn.build_grok_ask_plan_reinforcement("plan")
    assert "ASK MODE" in ask_text
    assert "PLAN MODE" in plan_text
    assert "Edit/Agent mode" in ask_text and "Edit/Agent mode" in plan_text
    # sandwich pattern: this is a distinct, standalone reinforcement string,
    # not a mutation of the shared CHAT_PERSONA/_ASK_DIRECTIVE text.
    assert "surgical_edit" in ask_text
    assert "surgical_edit" in plan_text
    assert "Best practices" in plan_text or "code examples" in plan_text
    assert "implementation_plan" in plan_text
    assert "implementation_plan" not in ask_text


def test_dispatch_context_request_routes_search_kind_correctly():
    """The _FakeMatch/_dispatch_context_request plumbing must call the
    injected execute_tool_round_fn with sr_match set (and fr_match/gr_match
    None) when tag_kind == 'search', passing the exact JSON body through
    .group(1) unchanged."""
    captured = {}

    def _fake_execute(*, sr_match, fr_match, gr_match, **_kw):
        captured["sr_body"] = sr_match.group(1) if sr_match else None
        captured["fr_match"] = fr_match
        captured["gr_match"] = gr_match
        return ["fake search result"]

    body = json.dumps({"terms": ["handle_login"], "reason": "need it"})
    result = gapn._dispatch_context_request(
        "search", body, execute_tool_round_fn=_fake_execute,
        symbol_maps_by_name={}, file_content_lookup={},
        user_id="u", session_id="s", tool_round=0,
    )
    assert result == "fake search result"
    assert captured["sr_body"] == body
    assert captured["fr_match"] is None
    assert captured["gr_match"] is None


def test_native_loop_dispatches_search_then_streams_final_answer():
    """End-to-end (fake stream): round 1 emits a request_search tool call,
    the loop dispatches it through execute_tool_round_fn, round 2 is a plain
    text answer — proving the round-trip actually reaches a real answer
    instead of the tag path's narration-only failure mode."""
    round1_args = json.dumps({"terms": ["handle_login"], "reason": "need it"})
    round1 = [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_1", name="request_search", arguments=round1_args)])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round2 = [
        _Chunk(_Delta(content="handle_login returns 200 on success.")),
        _Chunk(finish_reason="stop"),
    ]
    rounds = [round1, round2]
    call_log = []

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        call_log.append({"messages": list(messages), "tools": tools})
        return rounds[len(call_log) - 1]

    def _fake_execute_tool_round(*, sr_match, fr_match, gr_match, **_kw):
        assert sr_match is not None
        return ["FILE search hit: def handle_login(req): return 200"]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(),
        chat_model="grok-4.5",
        all_messages=[
            {"role": "system", "content": "You are SurgicalAI."},
            {"role": "user", "content": "How does login work?"},
        ],
        mode="ask",
        gh_nat_enabled=False,
        gh_known_repos=[],
        symbol_maps_by_name={},
        file_content_lookup={},
        execute_tool_round_fn=_fake_execute_tool_round,
        chat_create_fn=_fake_chat_create,
        iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24,
        deadline_s=480,
        session_id="s", user_id="u", dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))

    assert len(call_log) == 2, "expected exactly two model rounds (tool call + final answer)"
    # No write tools ever offered.
    tool_names = {t["function"]["name"] for t in call_log[0]["tools"]}
    assert "write_surgical_edit" not in tool_names
    # Progress event fired while dispatching the tool.
    assert any(e["type"] == "progress" for e in events)
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert tokens and "handle_login returns 200" in tokens[-1]
    # The final round's outgoing messages carry the tool-result observation.
    final_round_messages = call_log[1]["messages"]
    assert any(m.get("role") == "tool" for m in final_round_messages)


def test_native_loop_plain_answer_needs_no_tool_round():
    """No files/github needed this turn: single round, plain text, done —
    same shape the legacy byte-identical no-tools path already guarantees."""
    chunks = [
        _Chunk(_Delta(content="SurgicalAI is a coding assistant.")),
        _Chunk(finish_reason="stop"),
    ]

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        return chunks

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "What is this app?"}],
        mode="plan", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: (_ for _ in ()).throw(
            AssertionError("tool round should never run")),
        chat_create_fn=_fake_chat_create, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24, deadline_s=480, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert tokens == ["SurgicalAI is a coding assistant."]


def test_native_loop_report_blocked_yields_reason_as_final_answer():
    blocked_args = json.dumps({"reason": "the referenced file was never attached"})
    chunks = [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_1", name="report_blocked", arguments=blocked_args)])),
        _Chunk(finish_reason="tool_calls"),
    ]

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        return chunks

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "Explain foo.py"}],
        mode="ask", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: [],
        chat_create_fn=_fake_chat_create, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24, deadline_s=480, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert len(tokens) == 1
    assert "the referenced file was never attached" in tokens[0]


def test_native_loop_round_cap_yields_budget_message():
    """If the model keeps calling tools forever, the round cap must still
    terminate the loop with a friendly message (mirrors the tag loop's
    budget_exhausted_rounds behavior) instead of looping unboundedly."""
    search_args = json.dumps({"terms": ["x"], "reason": "r"})

    def _always_tool_call(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        return [
            _Chunk(_Delta(tool_calls=[
                _TCDelta(0, id="call_n", name="request_search", arguments=search_args)])),
            _Chunk(finish_reason="tool_calls"),
        ]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "Loop forever"}],
        mode="ask", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: ["result"],
        chat_create_fn=_always_tool_call, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=2, deadline_s=480, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert len(tokens) == 1
    assert "lookup budget" in tokens[0]


def test_native_loop_emits_tool_named_and_reasoning_progress():
    """Real-time UX: reasoning deltas → thinking_*; tool name → progress."""
    search_args = json.dumps({"terms": ["login"], "reason": "find auth"})
    rounds = [
        [
            _Chunk(_Delta(reasoning_content="I should search for login.")),
            _Chunk(_Delta(tool_calls=[
                _TCDelta(0, id="call_1", name="request_search", arguments=search_args)])),
            _Chunk(finish_reason="tool_calls"),
        ],
        [
            _Chunk(_Delta(content="Auth is in login.py.")),
            _Chunk(finish_reason="stop"),
        ],
    ]
    call_log = []
    events_log = []

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        call_log.append(1)
        return rounds[len(call_log) - 1]

    def _dlog(event, **kw):
        events_log.append(event)

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "How does login work?"}],
        mode="ask", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: ["hit"],
        chat_create_fn=_fake_chat_create, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24, deadline_s=480, session_id="s", user_id="u",
        dlog=_dlog,
    )
    events = _sse_events(_drain(agen))
    types = [e["type"] for e in events]
    assert "thinking_start" in types
    assert "thinking" in types
    assert "thinking_end" in types
    progress = [e["content"] for e in events if e["type"] == "progress"]
    assert any("request_search" in p for p in progress)
    assert any("Next:" in p or "Looking at the code" in p for p in progress)
    assert "grok_agent_tool_named" in events_log
    assert "grok_round_end" in events_log
    assert "grok_agent_tool_progress" in events_log


def test_plan_request_matches_edit_and_retries_a_dead_stream():
    """Plan sends tool_choice auto and no temperature, and retries a stream
    that dies before any output."""
    class _Boom(Exception):
        def __init__(self):
            super().__init__(
                "Service temporarily unavailable. The model did not respond to this request."
            )
            self.status_code = 503
            self.request_id = "req_test"

    calls = []

    def _chat(client, model=None, messages=None, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            def _bad():
                raise _Boom()
                yield None
            return _bad()
        return [
            _Chunk(_Delta(content="The plan is ready.", reasoning_content="Checked the dates.")),
            _Chunk(finish_reason="stop"),
        ]

    logged = []

    def _dlog(event, **kw):
        logged.append((event, kw))

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.7",
        all_messages=[{"role": "user", "content": "Plan the model update."}],
        mode="plan", gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: (_ for _ in ()).throw(AssertionError("no tool")),
        chat_create_fn=_chat, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=4, deadline_s=30, session_id="s", user_id="u", dlog=_dlog,
    )
    events = _sse_events(_drain(agen))
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert tokens == ["The plan is ready."]
    assert len(calls) == 2
    assert calls[0]["tool_choice"] == "auto"
    assert calls[0]["stream"] is True
    assert "temperature" not in calls[0]
    assert any(event == "grok_request_built" and kw.get("temperature_set") is False
               for event, kw in logged)
    assert any(event == "grok_round_api_error" and kw.get("phase") == "stream"
               and kw.get("status_code") == 503 and kw.get("request_id") == "req_test"
               for event, kw in logged)
    assert any(event == "grok_ask_plan_pre_output_retry" for event, _kw in logged)
    assert any(event == "grok_reasoning_preview" and "Checked the dates" in kw.get("preview", "")
               for event, kw in logged)
    assert any(event == "grok_ask_plan_native_end" and kw.get("reason") == "answer"
               for event, kw in logged)


def test_ask_plan_kwargs_keep_max_tokens_for_grok():
    kwargs = gapn._ask_plan_call_kwargs("grok-4", [], lambda *_a, **_k: None, "s", "u")
    assert "max_tokens" in kwargs
    assert "max_completion_tokens" not in kwargs


def test_openai_rename_drops_max_tokens_for_luna():
    from services.pipeline import rename_openai_max_tokens
    renamed = rename_openai_max_tokens(
        {"max_tokens": 1200, "stream": True, "tools": []}, "gpt-5.6-luna",
    )
    assert renamed["max_completion_tokens"] == 1200
    assert "max_tokens" not in renamed
    assert renamed["stream"] is True


# ── Live prose: text reaches the chat as it arrives, not once per round ────
def _run_native(rounds, *, mode="ask", execute=None, max_rounds=24):
    """Drive the native loop over canned rounds; return (events, rounds_consumed_log)."""
    call_log = []

    def _chat(client, model=None, messages=None, **_kw):
        call_log.append(1)
        return rounds[len(call_log) - 1]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(), chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "How does login work?"}],
        mode=mode, gh_nat_enabled=False, gh_known_repos=[],
        symbol_maps_by_name={}, file_content_lookup={},
        execute_tool_round_fn=execute or (lambda **_kw: ["hit"]),
        chat_create_fn=_chat, iter_chunks_fn=_iter_chunks_fn,
        max_rounds=max_rounds, deadline_s=480, session_id="s", user_id="u",
        dlog=lambda *a, **k: None,
    )
    return _sse_events(_drain(agen))


def _tool_round(args=None):
    args = args or json.dumps({"terms": ["login"], "reason": "r"})
    return [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_1", name="request_search", arguments=args)])),
        _Chunk(finish_reason="tool_calls"),
    ]


def _tokens(events):
    return [e["content"] for e in events if e["type"] == "token"]


def test_final_answer_streams_as_several_token_events():
    pieces = ["Login ", "checks the ", "password ", "hash.\n"]
    events = _run_native([[*(_Chunk(_Delta(content=p)) for p in pieces),
                           _Chunk(finish_reason="stop")]])
    toks = _tokens(events)
    assert len(toks) > 1
    assert "".join(toks) == "Login checks the password hash."


def test_first_token_is_sent_before_the_model_finishes_the_round():
    consumed = []

    def _stream():
        for piece in ("First ", "second ", "third."):
            consumed.append(piece)
            yield _Chunk(_Delta(content=piece))
        consumed.append("END")
        yield _Chunk(finish_reason="stop")

    def _chat(client, model=None, messages=None, **_kw):
        return _stream()

    async def _first_token_state():
        agen = gapn.run_grok_ask_plan_native_stream(
            client=object(), chat_model="grok-4.5",
            all_messages=[{"role": "user", "content": "q"}],
            mode="ask", gh_nat_enabled=False, gh_known_repos=[],
            symbol_maps_by_name={}, file_content_lookup={},
            execute_tool_round_fn=lambda **_kw: [],
            chat_create_fn=_chat, iter_chunks_fn=_iter_chunks_fn,
            max_rounds=4, deadline_s=30, session_id="s", user_id="u",
            dlog=lambda *a, **k: None,
        )
        async for raw in agen:
            if json.loads(raw[6:])["type"] == "token":
                state = list(consumed)
                await agen.aclose()
                return state
        return None

    state = asyncio.run(_first_token_state())
    assert state is not None and "END" not in state


def test_leading_and_trailing_whitespace_never_reach_the_chat():
    events = _run_native([[_Chunk(_Delta(content="\n\n  ")),
                           _Chunk(_Delta(content="Hello")),
                           _Chunk(_Delta(content="  world  \n")),
                           _Chunk(finish_reason="stop")]])
    assert "".join(_tokens(events)) == "Hello  world"


def test_empty_answer_still_gets_the_fallback_message():
    events = _run_native([[_Chunk(_Delta(content="   ")), _Chunk(finish_reason="stop")]])
    assert "".join(_tokens(events)).startswith("I don't have anything more to add")


def test_narration_before_a_tool_call_is_shown_and_separated_from_the_answer():
    events = _run_native([
        [_Chunk(_Delta(content="Let me check the login code.")),
         *_tool_round()],
        [_Chunk(_Delta(content="It hashes the password.")),
         _Chunk(finish_reason="stop")],
    ])
    assert "".join(_tokens(events)) == (
        "Let me check the login code.\n\nIt hashes the password.")


def test_blocked_round_after_narration_does_not_repeat_the_narration():
    blocked = json.dumps({"reason": "the file was never attached"})
    events = _run_native([[
        _Chunk(_Delta(content="Checking the file.")),
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="c1", name="report_blocked", arguments=blocked)])),
        _Chunk(finish_reason="tool_calls"),
    ]])
    joined = "".join(_tokens(events))
    assert joined == "Checking the file.\n\nthe file was never attached"


def test_setting_off_keeps_one_token_per_answer(monkeypatch):
    import database
    monkeypatch.setattr(
        database, "get_setting",
        lambda key, default=None: "off" if key == "ask_plan_live_prose" else default)
    events = _run_native([[_Chunk(_Delta(content="One ")),
                           _Chunk(_Delta(content="piece.")),
                           _Chunk(finish_reason="stop")]])
    assert _tokens(events) == ["One piece."]


def test_live_prose_joined_output_equals_strip_for_any_split():
    import random
    from services.live_prose import LiveProse
    rng = random.Random(7)
    samples = ["", "   ", "a", " a ", "\n\nHello world\n", "a b\n\nc  ",
               "  lead and trail \n\t", "x" * 40 + "  " + "y" * 10 + "\n\n"]
    for text in samples:
        for _ in range(200):
            cuts = sorted(rng.sample(range(len(text) + 1), k=min(len(text) + 1, rng.randint(0, 6))))
            parts, prev = [], 0
            for c in cuts + [len(text)]:
                parts.append(text[prev:c])
                prev = c
            live = LiveProse()
            assert "".join(live.feed(p) for p in parts) == text.strip()
            assert live.emitted == len(text.strip())


def test_openai_41_family_gets_a_valid_output_cap():
    from services.pipeline import _max_output_tokens
    assert _max_output_tokens("gpt-4.1") == 32768
    assert _max_output_tokens("gpt-4.1-mini") == 32768
    assert _max_output_tokens("gpt-5.5") == 64000
