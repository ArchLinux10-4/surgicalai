import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

import database
from services import build_final_review as review
from services.pipeline import qa
from services.usage_context import get_usage_context, usage_scope


FILES = {"src/a.py": ("old", "new"), "test/a.py": (None, "# created\n")}
PLAN = [{"filename": path, "symbol": "example", "description": "original spec"}
        for path in FILES]
HISTORY = [{"filename": "src/a.py", "attempt": n, "outcome": outcome, "reason": reason}
           for n, outcome, reason in [(1, "failed", "missing behavior"), (2, "applied", "fixed")]]
CLEAN = {"complete": True, "reviewed_paths": list(FILES), "issues": []}


def run(files=FILES):
    return asyncio.run(review.review_build("sid", "uid", "original request", PLAN, files, HISTORY))


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(database, "get_setting", lambda key, default: default)
    monkeypatch.setattr(qa, "_get_anthropic_key", Mock(side_effect=ValueError("not set")))
    monkeypatch.setattr(qa, "_get_client", Mock(return_value="fake"))
    monkeypatch.setattr(qa, "_openai_qa_json", Mock(return_value=json.dumps(CLEAN)))
    monkeypatch.setattr(qa, "AsyncAnthropic", MagicMock())
    monkeypatch.setattr(qa, "_safe_claude_call_refusal_fallback", AsyncMock())
    monkeypatch.setattr(qa, "model_for", Mock(return_value="configured-qa"))
    return qa._openai_qa_json


def test_all_evidence_and_metering(provider):
    issue = {"filename": "test/a.py", "symbol": "test_x", "reason": "Add the missing assertion"}

    def respond(client, system, text, session):
        assert (client, session) == ("fake", "sid")
        ctx = get_usage_context()
        assert (ctx.user_id, ctx.session_id, ctx.turn_id, ctx.purpose) == ("uid", "sid", "turn", "qa")
        body = json.loads(text)
        assert body["request"] == "original request"
        assert body["steps"] == PLAN and body["history"] == HISTORY
        assert set(body["diffs"]) == set(FILES)
        assert "-old\n" in body["diffs"]["src/a.py"]["diff"]
        assert "+new\n" in body["diffs"]["src/a.py"]["diff"]
        assert "+# created" in body["diffs"]["test/a.py"]["diff"]
        assert body["diffs"]["test/a.py"]["created"]
        return json.dumps({**CLEAN, "issues": [{**issue, "extra": 1}]})

    provider.side_effect = respond
    with usage_scope("sid", "uid", "plan", turn_id="turn"):
        assert run() == [issue]
        assert get_usage_context().purpose == "plan"
    qa._get_client.assert_called_once_with("uid")
    provider.assert_called_once()


@pytest.mark.parametrize("flag", ["qa_enabled", "plan_build_qa"])
def test_disabled_no_paid_call(monkeypatch, provider, flag):
    monkeypatch.setattr(database, "get_setting", lambda key, default: "off" if key == flag else default)
    assert run() == []
    qa._get_anthropic_key.assert_not_called()
    provider.assert_not_called()


def test_large_scope_never_silently_clipped(provider):
    assert run({**FILES, "src/a.py": (None, "x" * 205_000 + "tail")}) == []
    assert "tail" in provider.call_args.args[2]
    with pytest.raises(RuntimeError, match="too large"):
        run({**FILES, "src/a.py": (None, "x" * review._MAX_BYTES)})
    provider.assert_called_once()


@pytest.mark.parametrize("reply", ["{}", "not JSON", '{"complete":', json.dumps({**CLEAN, "complete": False}),
    json.dumps({**CLEAN, "reviewed_paths": ["src/a.py"]}), json.dumps({**CLEAN, "issues": None}),
    json.dumps({**CLEAN, "issues": [{"filename": "a.py", "symbol": "x", "reason": "bad"}]}),
    json.dumps({**CLEAN, "issues": [{"filename": "src/a.py", "symbol": "x", "reason": " "}]})])
def test_incomplete_never_passes(provider, reply):
    provider.return_value = reply
    with pytest.raises(RuntimeError, match="incomplete"):
        run()


@pytest.mark.parametrize("stop", ["end_turn", "refusal", "max_tokens"])
def test_configured_qa_no_provider_switch(provider, stop):
    qa._get_anthropic_key.side_effect = None
    qa._safe_claude_call_refusal_fallback.return_value = SimpleNamespace(
        content=[SimpleNamespace(), SimpleNamespace(text=json.dumps(CLEAN))], stop_reason=stop)
    if stop == "end_turn":
        assert run() == []
    else:
        with pytest.raises(RuntimeError, match="did not finish"):
            run()
    qa.model_for.assert_called_once_with("qa")
    assert qa._safe_claude_call_refusal_fallback.call_args.kwargs["model"] == "configured-qa"
    provider.assert_not_called()


def test_unavailable_is_not_a_clean_review(provider):
    provider.side_effect = TimeoutError("provider details")
    with pytest.raises(RuntimeError, match="unavailable"):
        run()
