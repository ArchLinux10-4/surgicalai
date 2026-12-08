"""Unit tests for newest-model request-shape helpers in pipeline.py.

Imports only the lightweight helpers we added for Opus 5.5 / Fable 5.1
forced-tool downgrade and GPT-6 Sol/Luna tools effort — avoiding a full
pipeline run.
"""
from __future__ import annotations

import pathlib
import sys

_BACKEND = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(_BACKEND))


def _load_helpers():
    """Import just the helper functions without pulling the whole pipeline graph.

    pipeline.py is huge and imports many optional deps; source-exec the
    helper bodies is brittle. Prefer importing from services.pipeline when
    the env has deps; otherwise fall back to re-defining from source via
    a narrow exec of the helper section is not worth it — skip if import
    fails for missing deps and rely on the source-level tests.
    """
    try:
        from services.pipeline import (  # noqa: WPS433
            _rejects_forced_tool_choice,
            _claude_tool_choice_kwargs,
            _uses_adaptive_thinking,
            _max_output_tokens,
            NO_TEMPERATURE_MODELS,
            REASONING_EFFORT_MODELS,
            _GPT6_TOOLS_REQUIRE_NONE_EFFORT,
        )
        return {
            "rejects": _rejects_forced_tool_choice,
            "tool_kw": _claude_tool_choice_kwargs,
            "adaptive": _uses_adaptive_thinking,
            "max_out": _max_output_tokens,
            "no_temp": NO_TEMPERATURE_MODELS,
            "effort": REASONING_EFFORT_MODELS,
            "sol_luna": _GPT6_TOOLS_REQUIRE_NONE_EFFORT,
        }
    except ModuleNotFoundError as exc:  # pragma: no cover - env without full deps
        import pytest
        pytest.skip(f"dependency unavailable: {exc}")


def test_rejects_forced_tool_choice_only_for_55_and_fable_51():
    h = _load_helpers()
    assert h["rejects"]("claude-opus-5-5") is True
    assert h["rejects"]("claude-fable-5-2") is True
    assert h["rejects"]("claude-fable-5-1") is True
    assert h["rejects"]("claude-opus-5") is False
    assert h["rejects"]("claude-opus-4-8") is False
    assert h["rejects"]("claude-fable-5") is False
    assert h["rejects"]("claude-sonnet-5") is False
    assert h["rejects"]("claude-sonnet-5-5") is True
    assert h["rejects"]("claude-sonnet-5-5-20261001") is True


def test_sonnet_55_is_adaptive_128k_and_strict_schema_is_sanitised():
    h = _load_helpers()
    assert h["adaptive"]("claude-sonnet-5-5") is True
    assert h["max_out"]("claude-sonnet-5-5") == 128000
    tools = [{
        "name": "submit_file_rewrite",
        "description": "rewrite",
        "input_schema": {
            "type": "object",
            "properties": {
                "new_file_content": {"type": "string"},
                "confidence": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["new_file_content", "confidence"],
        },
    }]
    kw = h["tool_kw"]("claude-sonnet-5-5", "submit_file_rewrite", tools)
    assert kw["tool_choice"] == {"type": "auto"}
    conf = kw["tools"][0]["input_schema"]["properties"]["confidence"]
    assert "minimum" not in conf and "maximum" not in conf
    assert conf["type"] == "integer"
    # The caller's original tool list must not be mutated.
    assert tools[0]["input_schema"]["properties"]["confidence"]["minimum"] == 1
    # Forced models keep their constraints untouched.
    kw_forced = h["tool_kw"]("claude-sonnet-5", "submit_file_rewrite", tools)
    assert kw_forced["tools"][0]["input_schema"]["properties"]["confidence"]["minimum"] == 1


def test_claude_tool_choice_kwargs_downgrades_to_auto_strict():
    h = _load_helpers()
    tools = [{
        "name": "submit_file_rewrite",
        "description": "rewrite",
        "input_schema": {
            "type": "object",
            "properties": {
                "new_file_content": {"type": "string"},
                "confidence": {"type": "number"},
            },
            "required": ["new_file_content", "confidence"],
        },
    }]
    kw = h["tool_kw"]("claude-opus-5-5", "submit_file_rewrite", tools)
    assert kw["tool_choice"] == {"type": "auto"}
    assert kw["tools"][0]["strict"] is True
    assert kw["tools"][0]["input_schema"]["additionalProperties"] is False

    kw_forced = h["tool_kw"]("claude-opus-5", "submit_file_rewrite", tools)
    assert kw_forced["tool_choice"] == {"type": "tool", "name": "submit_file_rewrite"}
    assert "strict" not in kw_forced["tools"][0]


def test_adaptive_thinking_and_128k_for_opus5_family():
    h = _load_helpers()
    assert h["adaptive"]("claude-opus-5") is True
    assert h["adaptive"]("claude-opus-5-5") is True
    assert h["adaptive"]("claude-fable-5-1") is True
    assert h["adaptive"]("claude-fable-5-2") is True
    assert h["max_out"]("claude-opus-5") == 128000
    assert h["max_out"]("claude-opus-5-5") == 128000
    assert h["max_out"]("claude-fable-5-1") == 128000
    assert h["max_out"]("claude-fable-5-2") == 128000


def test_haiku_55_adaptive_not_forced_tools():
    h = _load_helpers()
    assert h["adaptive"]("claude-haiku-5-5") is True
    assert h["max_out"]("claude-haiku-5-5") == 128000
    assert h["rejects"]("claude-haiku-5-5") is False
    assert h["adaptive"]("claude-haiku-4-5") is False


def test_gpt6_in_reasoning_allowlists():
    h = _load_helpers()
    for mid in (
        "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra",
        "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
    ):
        assert mid in h["no_temp"]
        assert mid in h["effort"]
    for mid in ("gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra"):
        assert mid not in h["sol_luna"]
    assert "gpt-6-sol" in h["sol_luna"]
    assert "gpt-6-luna" in h["sol_luna"]
    assert "gpt-6-astra" not in h["sol_luna"]


def test_gpt62_none_effort_rewrite_in_chat_create_source():
    src = pathlib.Path(__file__).parent.parent.joinpath(
        "services", "pipeline.py"
    ).read_text(encoding="utf-8")
    assert "_GPT62_MODELS" in src
    assert "gpt62_none_effort_rewritten" in src
    assert 'kwargs["reasoning_effort"] = "low"' in src
    assert "_must_responses_for_tools" in src


def test_gpt55_tools_never_chat_completions_with_effort():
    try:
        from services.pipeline import _chat_rejects_tools_with_effort  # noqa: WPS433
    except ModuleNotFoundError as exc:  # pragma: no cover - env without full deps
        import pytest
        pytest.skip(f"dependency unavailable: {exc}")

    for mid in ("gpt-5.5", "gpt-5.5-2026-04-23", "gpt-5.5-mini", "gpt-5.4"):
        assert _chat_rejects_tools_with_effort(mid) is True
    for mid in ("gpt-5.2", "gpt-5", "gpt-5.1", "grok-4.1", "grok-4"):
        assert _chat_rejects_tools_with_effort(mid) is False

    src = pathlib.Path(__file__).parent.parent.joinpath(
        "services", "pipeline.py"
    ).read_text(encoding="utf-8")
    assert "_chat_rejects_tools_with_effort" in src
    assert "gpt55_stream_tools_force_none_effort" in src

    import ast
    tree = ast.parse(src)
    func_src = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_chat_create":
            func_src = ast.get_source_segment(src, node)
            break
    assert func_src is not None, "_chat_create not found in pipeline.py"

    # Non-stream: tools calls for gpt-5.4+/5.5 must route to the Responses shim.
    assert "_chat_rejects_tools_with_effort(base_model)" in func_src
    must_responses_idx = func_src.index("_must_responses_for_tools")
    reject_idx = func_src.index("_chat_rejects_tools_with_effort(base_model)")
    assert reject_idx > must_responses_idx

    # Stream + tools on models that reject effort on Chat Completions route via Responses.
    assert "_via_responses_stream" in func_src

    # GPT-6 / Grok behaviour must remain untouched by the new branches.
    assert "gpt62_none_effort_rewritten" in func_src
    assert "gpt6_sol_luna_tools_force_none_effort" in func_src


class _FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)

        class _Msg:
            content = "ok"
            tool_calls = None

        class _Choice:
            message = _Msg()
            finish_reason = "stop"

        class _Resp:
            choices = [_Choice()]

        return _Resp()


class _FakeResponses:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("tools"):
            class _FC:
                type = "function_call"
                call_id = "call_t"
                name = "t"
                arguments = "{}"

            output = [_FC()]
        else:
            class _Item:
                type = "message"

                class _Part:
                    type = "output_text"
                    text = "ok"

                content = [_Part()]

            output = [_Item()]

        class _Resp:
            id = "r1"
            status = "completed"
            incomplete_details = None

        return type("_Resp", (), {"id": "r1", "status": "completed",
                                   "output": output, "incomplete_details": None})()


class _FakeClient:
    def __init__(self):
        self.chat = type("C", (), {"completions": _FakeCompletions()})()
        self.responses = _FakeResponses()


_TOOLS = [{"type": "function", "function": {"name": "t", "description": "d",
                                            "parameters": {"type": "object", "properties": {}}}}]


def _pipeline_or_skip():
    try:
        import services.pipeline as p  # noqa: WPS433
        return p
    except ModuleNotFoundError as exc:  # pragma: no cover
        import pytest
        pytest.skip(f"dependency unavailable: {exc}")


def test_gpt55_stream_with_tools_uses_responses_api():
    p = _pipeline_or_skip()
    client = _FakeClient()
    stream = p._chat_create(client, "gpt-5.5", [{"role": "user", "content": "hi"}],
                            tools=_TOOLS, stream=True)
    assert client.responses.calls, "stream+tools on gpt-5.5 must use /v1/responses"
    assert not client.chat.completions.calls
    assert client.responses.calls[0]["reasoning"] == {"effort": "low"}
    chunks = list(stream)
    assert chunks[0].choices[0].delta.tool_calls


def test_gpt55_non_stream_with_tools_uses_responses_api():
    p = _pipeline_or_skip()
    client = _FakeClient()
    p._chat_create(client, "gpt-5.5", [{"role": "user", "content": "hi"}], tools=_TOOLS)
    assert client.responses.calls, "tools on gpt-5.5 must go to /v1/responses"
    assert not client.chat.completions.calls


def test_gpt55_without_tools_keeps_reasoning_effort():
    p = _pipeline_or_skip()
    client = _FakeClient()
    p._chat_create(client, "gpt-5.5", [{"role": "user", "content": "hi"}])
    call = client.chat.completions.calls[0]
    assert call["reasoning_effort"] == "low"


# GPT-5.6 family: OpenAI now rejects function tools + reasoning_effort on /v1/chat/completions
# for these too (400: "Function tools with reasoning_effort are not supported for gpt-5.6-luna ...").
_GPT56 = ("gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna")


def test_gpt56_is_recognised_as_rejecting_tools_with_effort():
    p = _pipeline_or_skip()
    for mid in _GPT56:
        assert p._chat_rejects_tools_with_effort(mid) is True, mid
    # neighbours that must not be re-routed
    for mid in ("gpt-5.7-x", "gpt-6-luna", "gpt-6.1-terra", "gpt-5.2", "gpt-5"):
        assert p._chat_rejects_tools_with_effort(mid) is False, mid


def test_gpt56_non_stream_with_tools_uses_responses_api():
    p = _pipeline_or_skip()
    for mid in _GPT56:
        client = _FakeClient()
        p._chat_create(client, mid, [{"role": "user", "content": "hi"}], tools=_TOOLS)
        assert client.responses.calls, f"tools on {mid} must go to /v1/responses"
        assert not client.chat.completions.calls, mid


def test_gpt56_stream_with_tools_uses_responses_api():
    p = _pipeline_or_skip()
    for mid in _GPT56:
        client = _FakeClient()
        stream = p._chat_create(client, mid, [{"role": "user", "content": "hi"}],
                                tools=_TOOLS, stream=True)
        assert client.responses.calls, f"stream+tools on {mid} must use /v1/responses"
        assert not client.chat.completions.calls, mid
        assert client.responses.calls[0]["reasoning"] == {"effort": "low"}, mid
        assert list(stream)


def test_gpt56_without_tools_keeps_reasoning_effort():
    p = _pipeline_or_skip()
    client = _FakeClient()
    p._chat_create(client, "gpt-5.6-luna", [{"role": "user", "content": "hi"}])
    assert client.chat.completions.calls[0]["reasoning_effort"] == "low"
