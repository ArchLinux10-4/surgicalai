"""Ask/Plan native loop: show_diagram tool round-trips."""
import asyncio
import json

from services import grok_ask_plan_native as gapn
from services import grok_agent_tools as gat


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


def test_show_diagram_in_ask_not_plan():
    ask = {t["function"]["name"] for t in gat.build_grok_agent_tools("ask", diagram_enabled=True)}
    plan = {t["function"]["name"] for t in gat.build_grok_agent_tools("plan", diagram_enabled=True)}
    assert gat.TOOL_SHOW_DIAGRAM in ask
    assert gat.TOOL_SHOW_DIAGRAM not in plan


def test_translate_show_diagram_ok_and_bad():
    good = gat.translate_tool_calls([
        {"id": "d1", "name": "show_diagram", "arguments": json.dumps({
            "mermaid": 'flowchart TD\n  A["x"] --> B["y"]',
            "title": "Login",
        })},
    ])
    assert good.diagram_fences
    assert "Diagram shown" in good.results_by_id["d1"]

    bad = gat.translate_tool_calls([
        {"id": "d2", "name": "show_diagram", "arguments": json.dumps({"mermaid": "not valid"})},
    ])
    assert not bad.diagram_fences
    assert "d2" in bad.results_by_id


def test_native_ask_loop_diagram_then_answer():
    mermaid = 'flowchart TD\n  A["login"] --> B["ok"]'
    round1_args = json.dumps({"mermaid": mermaid, "title": "Login"})
    round1 = [
        _Chunk(_Delta(tool_calls=[
            _TCDelta(0, id="call_1", name="show_diagram", arguments=round1_args)])),
        _Chunk(finish_reason="tool_calls"),
    ]
    round2 = [
        _Chunk(_Delta(content="Here is how login flows.")),
        _Chunk(finish_reason="stop"),
    ]
    rounds = [round1, round2]
    call_log = []

    def _fake_chat_create(client, model=None, messages=None, temperature=None,
                          tools=None, stream=None, **_extra):
        call_log.append({"messages": list(messages)})
        return rounds[len(call_log) - 1]

    agen = gapn.run_grok_ask_plan_native_stream(
        client=object(),
        chat_model="grok-4.5",
        all_messages=[{"role": "user", "content": "Draw a flowchart of login"}],
        mode="ask",
        gh_nat_enabled=False,
        gh_known_repos=[],
        symbol_maps_by_name={},
        file_content_lookup={},
        execute_tool_round_fn=lambda **_kw: [],
        chat_create_fn=_fake_chat_create,
        iter_chunks_fn=_iter_chunks_fn,
        max_rounds=24,
        deadline_s=480,
        session_id="s",
        user_id="u",
        dlog=lambda *a, **k: None,
    )
    events = _sse_events(_drain(agen))
    assert any("```mermaid" in (e.get("content") or "") for e in events if e.get("type") == "token")
    assert len(call_log) == 2
    tool_msgs = [m for m in call_log[1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs