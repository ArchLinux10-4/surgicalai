"""GPT-6.3 Astra wiring, pinned to the official OpenAI pages (checked 2026-12-15):

  * https://developers.openai.com/api/docs/models/gpt-6.3-astra  (id, 1,050,000 window, prices)
  * https://developers.openai.com/api/docs/guides/reasoning      (efforts low..max, no pro mode)
  * https://developers.openai.com/api/docs/pricing               (Standard: $8/$40, >272K: $16/$60)
"""
import json
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

MID = "gpt-6.3-astra"


def test_in_the_picker_catalog_that_feeds_both_dropdowns():
    from routers.settings import OPENAI_MODELS, _with_effort
    rows = _with_effort([m for m in OPENAI_MODELS if m["id"] == MID])
    assert len(rows) == 1
    row = rows[0]
    assert row["provider"] == "openai" and row["role"] == "architect"
    assert row["effort_levels"] == ["low", "medium", "high", "xhigh", "max"]
    # the context-budget control is offered, bounded by the documented 1.05M window
    assert row["context_budget"]["model_maximum"] == 1_050_000


def test_context_window_is_the_documented_1_05m():
    from services.context_guard import context_window
    assert context_window(MID) == (1_050_000, True)


def test_cost_is_tracked_with_short_and_long_context_rates():
    from services.pricing import UsageTokens, compute_cost
    # 1M input + 1M output, short context is not possible (>272K), so use 200K/100K.
    short = compute_cost(MID, UsageTokens(input_tokens=200_000, output_tokens=100_000))
    assert short.cost_nano_usd == (200_000 * 8 + 100_000 * 40) * 1000  # $ per 1M -> nano
    long_ = compute_cost(MID, UsageTokens(input_tokens=300_000, output_tokens=100_000))
    assert long_.cost_nano_usd == (300_000 * 16 + 100_000 * 60) * 1000
    cached = compute_cost(MID, UsageTokens(input_tokens=100_000, cache_read_tokens=100_000))
    assert cached.cost_nano_usd == (100_000 * 8 + 100_000 * 0.40) * 1000


def test_capability_row_matches_official_efforts():
    from services import openai_model_caps as caps
    c = caps.CAPS[MID]
    assert c.efforts == ("low", "medium", "high", "xhigh", "max")
    assert caps.tools_chat_policy(MID) == "no"  # function calling goes through Responses
    assert caps.clamp_effort(MID, "none") == "low"
    assert caps.clamp_effort(MID, "max") == "max"


def test_request_never_carries_pro_mode_or_unsupported_effort(monkeypatch):
    import services.pipeline as p
    import services.pipeline.llm_calls as llm_calls
    from tests.test_openai_model_caps import MSGS, TOOLS, _Client
    for mod in (p, llm_calls):
        monkeypatch.setattr(mod, "get_setting", lambda k, d="": "none" if k == "reasoning_effort" else d)
    client = _Client()
    p._chat_create(client, MID, MSGS, tools=TOOLS)
    assert client.responses.calls, "tool calls must use the Responses API"
    sent = client.responses.calls[-1]
    assert sent["model"] == MID
    assert (sent.get("reasoning") or {}).get("effort") == "low"
    assert "mode" not in (sent.get("reasoning") or {})
