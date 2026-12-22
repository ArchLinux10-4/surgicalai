"""Claude Sonnet 5.6 is selectable and is the QA model; corrections stay on 5.5.

No live API calls. 5.6 needs the same request shape as 5.5: adaptive thinking,
explicit effort, and no forced tool_choice (the API 400s on it).
"""
import json
import pathlib
import sys

_BACKEND = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(_BACKEND))

from services import pipeline as p  # noqa: E402
from services.model_roles import model_for  # noqa: E402

S55 = "claude-sonnet-5-5"
S56 = "claude-sonnet-5-6"


def _data(name: str) -> dict:
    return json.loads((_BACKEND / "data" / name).read_text(encoding="utf-8"))["models"]


def test_picker_offers_sonnet_56_above_55():
    from routers.settings import CLAUDE_MODELS

    ids = [m["id"] for m in CLAUDE_MODELS]
    assert ids.index(S56) < ids.index(S55)
    entry = CLAUDE_MODELS[ids.index(S56)]
    assert (entry["provider"], entry["cost"]) == ("anthropic", 2)


def test_request_shape_matches_sonnet_55():
    for name in (S56, S56 + "-20261221"):
        assert p._max_output_tokens(name) == 128000
        assert p._uses_adaptive_thinking(name) is True
        assert p._rejects_forced_tool_choice(name) is True
    assert p._bounded_thinking_params(S56, 16000) == p._bounded_thinking_params(S55, 16000)
    assert p._get_effort_kwargs(S56) == {"output_config": {"effort": "medium"}}


def test_forced_tool_is_sent_as_auto_and_strict():
    tool = {"name": "report", "input_schema": {
        "type": "object", "properties": {"n": {"type": "integer", "minimum": 0}}}}
    sent = p._claude_tool_choice_kwargs(S56, "report", [tool])
    assert sent["tool_choice"] == {"type": "auto"}
    assert sent["tools"][0]["strict"] is True
    assert "minimum" not in sent["tools"][0]["input_schema"]["properties"]["n"]


def test_data_files_have_sonnet_56():
    caps = _data("model_capabilities.json")
    assert caps[S56]["effort"]["levels"] == caps[S55]["effort"]["levels"]
    # 5.6 lowered the vendor default; the app sends effort explicitly either way.
    assert caps[S56]["effort"]["vendor_default"] == "medium"
    prices = _data("model_prices.json")
    for key in ("input", "output", "cache_read", "cache_write_5m", "per_call"):
        assert prices[S56][key] == prices[S55][key], key
    assert _data("context_windows.json")[S56] == 1_000_000


def test_qa_reviewers_use_sonnet_56():
    for role in ("qa", "qa_second_opinion", "qa_integration"):
        assert model_for(role) == S56, role


def test_writers_and_refusal_fallback_are_unchanged():
    assert model_for("qa_correction") == S55
    assert model_for("plan_step") == S55
    # A permitted fallback for 5.6 refusals.
    assert model_for("qa_refusal_fallback") == "claude-sonnet-5"
