"""GPT-only QA: reviewer is gpt-5.6-terra, with gpt-4.1 as the failback.

Used when there is no Anthropic key. The primary is a reasoning model, so the
call must go through ``_chat_create`` and a failed or empty reply must move on
to the failback instead of skipping QA.
"""
import types

import pytest

from services import model_roles
from services.pipeline import qa


def _resp(text):
    msg = types.SimpleNamespace(content=text)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def install(script):
        def fake(client, model, messages, temperature=0.3, session_id="", **kw):
            seen.append({"model": model, "kw": kw, "temperature": temperature})
            out = script[len(seen) - 1]
            if isinstance(out, Exception):
                raise out
            return _resp(out)
        monkeypatch.setattr(qa, "_chat_create", fake)
        return seen
    return install


def test_roles_pick_terra_then_gpt_41():
    assert model_roles.model_for("qa_openai_fallback") == "gpt-5.6-terra"
    assert model_roles.model_for("qa_openai_failback") == "gpt-4.1"


def test_primary_is_used_and_failback_is_not_called(calls):
    seen = calls(['{"verdict": "safe"}'])
    assert qa._openai_qa_json(object(), "sys", "usr") == '{"verdict": "safe"}'
    assert [c["model"] for c in seen] == ["gpt-5.6-terra"]
    assert seen[0]["kw"]["response_format"] == {"type": "json_object"}


def test_an_error_on_terra_falls_back_to_gpt_41(calls):
    seen = calls([RuntimeError("boom"), '{"verdict": "blocked"}'])
    assert qa._openai_qa_json(object(), "sys", "usr") == '{"verdict": "blocked"}'
    assert [c["model"] for c in seen] == ["gpt-5.6-terra", "gpt-4.1"]


def test_an_empty_terra_reply_falls_back_to_gpt_41(calls):
    """A reasoning model can spend its whole budget thinking and return ''."""
    seen = calls(["", '{"verdict": "safe"}'])
    assert qa._openai_qa_json(object(), "sys", "usr") == '{"verdict": "safe"}'
    assert [c["model"] for c in seen] == ["gpt-5.6-terra", "gpt-4.1"]


def test_when_both_fail_the_last_error_is_raised(calls):
    calls([RuntimeError("first"), RuntimeError("second")])
    with pytest.raises(RuntimeError, match="second"):
        qa._openai_qa_json(object(), "sys", "usr")


def test_a_setting_override_can_make_both_roles_the_same_model(calls, monkeypatch):
    """No duplicate call when someone points both roles at one model."""
    monkeypatch.setattr(qa, "model_for", lambda role: "gpt-5.6-terra")
    seen = calls([RuntimeError("only")])
    with pytest.raises(RuntimeError):
        qa._openai_qa_json(object(), "sys", "usr")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_run_qa_agent_without_anthropic_key_uses_terra_then_gpt_41(monkeypatch, calls):
    """End to end through run_qa_agent: no key -> OpenAI path; terra errors -> gpt-4.1 verdict."""
    import json

    verdict = {"verdict": "safe", "qa_score": 9, "summary": "ok",
               "risk_verdicts": [], "import_issues": [], "downstream_risks": [],
               "type_errors": [], "logic_errors": []}
    seen = calls([RuntimeError("terra down"), json.dumps(verdict)])

    def no_key(user_id=""):
        raise ValueError("Anthropic API key not configured.")

    monkeypatch.setattr(qa, "_get_anthropic_key", no_key)
    monkeypatch.setattr(qa, "_get_client", lambda user_id="": object())
    result = await qa.run_qa_agent(
        original_code="def f():\n    return 1\n",
        new_code="def f():\n    return 2\n",
        change_description="return 2", new_logic="returns 2",
        symbol_path="f", filename="a.py", other_files_context="",
        user_request="make f return 2",
    )
    assert [c["model"] for c in seen] == ["gpt-5.6-terra", "gpt-4.1"]
    assert result["verdict"] == "safe"
    assert result["qa_score"] == 9
