"""The capability file covers every model we offer and matches the code it replaces."""
import os
import sys

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest

import services.model_capabilities as mc
from routers.settings import CLAUDE_MODELS, GROK_MODELS, OPENAI_MODELS
from services.grok_provider import GROK_CONFIRMED_MODELS
from services.openai_model_caps import CAPS
from services.pipeline.llm_calls import _QA_REFUSAL_FALLBACK_MODEL
from services.pipeline.model_caps import (
    REASONING_EFFORT_MODELS,
    _supports_thinking,
    _uses_adaptive_thinking,
)


@pytest.fixture(autouse=True)
def _no_saved_effort(monkeypatch):
    monkeypatch.setattr(mc, "user_effort_setting", lambda: "")


def test_file_loads_and_validates():
    doc = mc.load()
    assert doc["schema_version"] == 1
    assert doc["models"]


def test_every_offered_and_sendable_id_has_a_row():
    ids = {m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS}
    ids |= set(CAPS)
    ids |= set(GROK_CONFIRMED_MODELS)
    ids |= {"claude-sonnet-5-5", "claude-sonnet-4-6", "claude-sonnet-5", _QA_REFUSAL_FALLBACK_MODEL}
    missing = sorted(mid for mid in ids if mc.row_for(mid) is None)
    assert not missing, missing


def test_thinking_rows_match_the_classifiers():
    for mid, row in mc.load()["models"].items():
        if row["provider"] != "anthropic":
            continue
        adaptive = _uses_adaptive_thinking(mid)
        manual = _supports_thinking(mid) and not adaptive
        assert (row["thinking"] == "adaptive") is adaptive, mid
        assert (row["thinking"] == "budget") is manual, mid


def test_effort_rows_match_todays_behavior():
    for mid, row in mc.load()["models"].items():
        if row["provider"] == "anthropic" and row["thinking"] == "adaptive":
            levels = row["effort"]["levels"]
            assert levels and "medium" in levels, mid
    for mid in ("claude-opus-4-6", "claude-sonnet-4-6"):
        assert "xhigh" not in mc.effort_levels(mid)
    for mid, caps in CAPS.items():
        expected = None if caps.efforts is None else list(caps.efforts)
        assert mc.row_for(mid)["effort"]["levels"] == expected, mid
    for mid in REASONING_EFFORT_MODELS:
        assert mc.app_default_effort(mid) == "low", mid


def test_clamp_never_returns_an_unlisted_level():
    assert mc.clamp("claude-opus-4-6", "xhigh") == "high"
    assert mc.clamp("claude-sonnet-5", "none") == "low"
    assert mc.clamp("grok-4.7", "none") == "low"
    assert mc.clamp("grok-4.5", "xhigh") == "high"
    for mid, row in mc.load()["models"].items():
        levels = row["effort"]["levels"]
        if not levels:
            continue
        for wanted in mc.LADDER:
            got = mc.clamp(mid, wanted)
            if row["provider"] == "openai":
                continue  # OpenAI clamp stays in openai_model_caps
            assert got in levels, (mid, wanted, got)


def test_kwargs_for_the_default_and_a_choice():
    assert mc.claude_effort_kwargs("claude-sonnet-5-5") == {"output_config": {"effort": "medium"}}
    assert mc.claude_effort_kwargs("claude-sonnet-5-5", "max") == {"output_config": {"effort": "max"}}
    assert mc.claude_effort_kwargs("claude-haiku-4-5") == {}
    assert mc.grok_effort_kwargs("grok-4.7") == {}
    assert mc.grok_effort_kwargs("grok-4.7", "xhigh") == {"reasoning_effort": "xhigh"}
    assert mc.grok_effort_kwargs("grok-4.5", "xhigh") == {"reasoning_effort": "high"}
    assert mc.effort_levels("gpt-4.1") == []


def test_settings_accept_only_real_levels_or_blank():
    from pydantic import ValidationError
    from models.schemas import SettingsUpdate
    assert SettingsUpdate(reasoning_effort="").reasoning_effort == ""
    assert SettingsUpdate(reasoning_effort="HIGH").reasoning_effort == "high"
    with pytest.raises(ValidationError):
        SettingsUpdate(reasoning_effort="bogus")


def test_model_list_effort_fields_do_not_mutate_the_catalog():
    from routers.settings import CLAUDE_MODELS, _with_effort
    before = [dict(m) for m in CLAUDE_MODELS]
    rows = _with_effort(CLAUDE_MODELS)
    assert [dict(m) for m in CLAUDE_MODELS] == before
    opus = next(m for m in rows if m["id"] == "claude-opus-4-6")
    assert "xhigh" not in opus["effort_levels"]
    assert opus["effort_default"] == "medium"


def test_grok_effort_is_injected_only_when_chosen():
    import services.model_capabilities as caps
    from services.grok_retry import grok_chat_create_with_billing_guard
    from services.pipeline.llm_calls import _chat_create

    class _Completions:
        def __init__(self):
            self.calls = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            return kwargs

    class _Chat:
        def __init__(self):
            self.completions = _Completions()

    class _Client:
        def __init__(self):
            self.chat = _Chat()

    client = _Client()
    caps.user_effort_setting = lambda: ""
    grok_chat_create_with_billing_guard(client, "grok-4.7", [{"role": "user", "content": "hi"}])
    assert "reasoning_effort" not in client.chat.completions.calls[-1]

    caps.user_effort_setting = lambda: "high"
    grok_chat_create_with_billing_guard(client, "grok-4.7", [{"role": "user", "content": "hi"}])
    assert client.chat.completions.calls[-1]["reasoning_effort"] == "high"

    caps.user_effort_setting = lambda: "none"
    grok_chat_create_with_billing_guard(client, "grok-4.7", [{"role": "user", "content": "hi"}])
    assert client.chat.completions.calls[-1]["reasoning_effort"] == "low"

    from services.pipeline.model_caps import REASONING_EFFORT_MODELS
    assert "grok-4.7" not in REASONING_EFFORT_MODELS

    client2 = _Client()
    caps.user_effort_setting = lambda: "high"
    _chat_create(client2, "grok-4.7", [{"role": "user", "content": "hi"}], temperature=0.0)
    assert client2.chat.completions.calls[-1]["reasoning_effort"] == "high"


def test_dated_snapshot_uses_the_base_row():
    assert mc.normalize_id("claude-sonnet-5-5-20261001") == "claude-sonnet-5-5"
    assert mc.effort_levels("claude-sonnet-5-5-20261001") == mc.effort_levels("claude-sonnet-5-5")
