"""Native request_github argument normalization and early rejection."""
import asyncio
import json

import pytest

from services import grok_agent_tools as gat
from services import grok_ask_plan_native as gapn
from services.github_tool_spec import ALL_TOOL_NAMES, normalize_native_github_call


def _call(name, args, cid="call_1"):
    return {"id": cid, "name": name, "arguments": json.dumps(args)}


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


class _Choice:
    def __init__(self, delta=None, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta=None, finish_reason=None):
        self.choices = [_Choice(delta, finish_reason)]


def _iter_chunks_fn(stream, **_kw):
    return iter(stream)


def _drain(agen):
    async def _run():
        return [x async for x in agen]
    return asyncio.run(_run())


def _sse_events(chunks_yielded):
    return [json.loads(c[6:]) for c in chunks_yielded]


@pytest.mark.parametrize(
    "raw,expected_tool,expected_args,fixup_contains",
    [
        (
            {"tool": "list_prs", "args": {"owner": "a", "repo": "b", "state": "all"}},
            "list_prs",
            {"owner": "a", "repo": "b", "state": "all"},
            None,
        ),
        (
            {"name": "list_repos"},
            "list_repos",
            {},
            "tool_from:name",
        ),
        (
            {"action": "read_file", "args": {"path": "x.py"}},
            "read_file",
            {"path": "x.py"},
            "tool_from:action",
        ),
        (
            {"tool_name": "search_code", "args": {"query": "foo"}},
            "search_code",
            {"query": "foo"},
            "tool_from:tool_name",
        ),
        (
            {"list_repos": {}},
            "list_repos",
            {},
            "single_key_envelope",
        ),
        (
            {
                "tool": "list_prs",
                "owner": "acme",
                "repo": "app",
                "state": "all",
            },
            "list_prs",
            {"owner": "acme", "repo": "app", "state": "all"},
            "args_from_flat",
        ),
        (
            {
                "tool": "list_prs",
                "args": json.dumps({"owner": "a", "repo": "b"}),
            },
            "list_prs",
            {"owner": "a", "repo": "b"},
            "args_json_string",
        ),
        (
            {"tool": " LIST_PRS ", "args": {"owner": "a", "repo": "b"}},
            "list_prs",
            {"owner": "a", "repo": "b"},
            None,
        ),
        (
            {"tool": "list_pull_requests", "args": {"owner": "a", "repo": "b"}},
            "list_prs",
            {"owner": "a", "repo": "b"},
            None,
        ),
    ],
)
def test_normalize_native_github_call_repairs(raw, expected_tool, expected_args, fixup_contains):
    call, err, fixups = normalize_native_github_call(raw)
    assert err == ""
    assert call == {"tool": expected_tool, "args": expected_args}
    if fixup_contains:
        assert any(fixup_contains in f for f in fixups)


@pytest.mark.parametrize(
    "raw",
    [
        {"owner": "a", "repo": "b", "state": "all", "limit": 1},
        {},
        {"query": "x"},
    ],
)
def test_normalize_rejects_incident_shapes_without_tool(raw):
    call, err, _fixups = normalize_native_github_call(raw)
    assert call is None
    assert "no `tool`" in err
    assert "<github_request>" not in err
    for key in raw:
        assert key in err


def test_normalize_unknown_tool_native_error():
    call, err, _ = normalize_native_github_call({"tool": "not_a_real_tool", "args": {}})
    assert call is None
    assert "Unknown GitHub tool" in err
    assert "Did you mean" in err
    assert "<github_request>" not in err
    for name in ALL_TOOL_NAMES:
        assert name in err
    assert "request_github(" in err


def test_translate_rejects_bad_github_call():
    bad = {"owner": "a", "repo": "b", "state": "all", "limit": 1}
    res = gat.translate_tool_calls([_call("request_github", bad, cid="gh_bad")])
    assert res.context_request is None
    assert "gh_bad" in res.results_by_id
    assert "no `tool`" in res.results_by_id["gh_bad"]


def test_translate_accepts_good_github_call():
    res = gat.translate_tool_calls([
        _call("request_github", {"tool": "list_repos", "args": {}}),
    ])
    kind, body = res.context_request
    assert kind == "github"
    assert json.loads(body) == {"tool": "list_repos", "args": {}}


def test_translate_two_github_calls_one_turn_second_rejected():
    calls = [
        _call("request_github", {"tool": "list_repos", "args": {}}, cid="gh1"),
        _call("request_github", {"tool": "list_prs", "args": {"owner": "a", "repo": "b"}}, cid="gh2"),
    ]
    res = gat.translate_tool_calls(calls)
    assert res.context_request is not None
    assert "Only one context request" in res.results_by_id["gh2"]


def test_native_loop_malformed_github_then_list_repos():
    """Round 1: flat GitHub args without tool. Round 2: valid list_repos."""
    round1_args = json.dumps({"owner": "a", "repo": "b", "state": "all", "limit": 1})
    round2_args = json.dumps({"tool": "list_repos", "args": {}})
    round1 = [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_1", name="request_github", arguments=round1_args)])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round2 = [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_2", name="request_github", arguments=round2_args)])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round3 = [
        _Chunk(_Delta(content="Your repo is acme/app.")),
        _Chunk(finish_reason="stop"),
    ]
    rounds = [round1, round2, round3]
    call_log = []

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        call_log.append({"messages": list(messages)})
        return rounds[len(call_log) - 1]

    def _fake_execute_tool_round(*, sr_match, fr_match, gr_match, **_kw):
        assert gr_match is not None
        payload = json.loads(gr_match.group(0))
        assert payload["tool"] == "list_repos"
        return ["acme/app (default: main)"]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(),
        chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "What repos can you see?"}],
        mode="ask",
        gh_nat_enabled=True,
        gh_known_repos=[],
        symbol_maps_by_name={},
        file_content_lookup={},
        execute_tool_round_fn=_fake_execute_tool_round,
        chat_create_fn=_fake_chat_create,
        iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24,
        deadline_s=480,
        session_id="s",
        user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))

    assert len(call_log) == 3
    round2_messages = call_log[1]["messages"]
    tool_msgs = [m for m in round2_messages if m.get("role") == "tool"]
    assert tool_msgs
    assert any("no `tool`" in str(m.get("content") or "") for m in tool_msgs)
    tokens = [e["content"] for e in events if e["type"] == "token"]
    assert tokens and "acme/app" in tokens[-1]