"""A strict Plan Build review must read the verdict, not the first ``{`` in its prose.

Session 53541a52 (run 5c4c40b6, segment 4): the reviewer answered with prose that
quoted ``.catch(() => {})`` and then a fenced ``json`` verdict ("safe", 8/10).
``_extract_json_from_text`` returned ``{}`` from the quoted code, the strict
review saw no score, ``build_qa_lab.validate`` raised, and the supervisor stopped
the build with "Step review failed before application".
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from services import behavior_gate as gate
from services import build_qa_lab as lab
from services.pipeline import _extract_json_from_text, _extract_json_with_keys

LOGGED_REPLY = (Path(__file__).parent / "data" / "qa_prose_then_fenced_verdict.txt").read_text()
VERDICT = ("verdict", "qa_score")


def test_logged_reply_used_to_yield_an_empty_object():
    assert json.loads(_extract_json_from_text(LOGGED_REPLY)) == {}


def test_logged_reply_yields_the_fenced_verdict():
    data = json.loads(_extract_json_with_keys(LOGGED_REPLY, VERDICT))
    assert data["verdict"] == "safe"
    assert data["qa_score"] == 8
    assert data["logic_errors"] == []


def test_last_verdict_wins_over_a_quoted_example():
    text = 'Format: {"verdict": "blocked", "qa_score": 1}\n\nActual:\n{"verdict": "safe", "qa_score": 9}'
    assert json.loads(_extract_json_with_keys(text, VERDICT))["qa_score"] == 9


def test_nested_objects_do_not_replace_the_outer_verdict():
    text = json.dumps({"verdict": "safe", "qa_score": 9,
                       "risk_verdicts": [{"verdict": "blocked", "qa_score": 2}]})
    assert json.loads(_extract_json_with_keys(text, VERDICT))["verdict"] == "safe"


def test_no_matching_object_falls_back_to_existing_extraction():
    assert _extract_json_with_keys('{"a": 1}', VERDICT) == _extract_json_from_text('{"a": 1}')
    assert _extract_json_with_keys("no json here", VERDICT) == "no json here"


def _strict_review(monkeypatch, replies):
    from services import pipeline

    sent = []

    async def fake_call(client, **kw):
        sent.append(kw["messages"][0]["content"])
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=replies[len(sent) - 1])],
            stop_reason="end_turn",
            usage=SimpleNamespace(output_tokens=10, input_tokens=10),
        )

    async def no_sleep(*_a, **_k):
        return None

    monkeypatch.setattr(pipeline, "_safe_claude_call_refusal_fallback", fake_call)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda *_a, **_k: "test-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda **_k: object())
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    name, before, after = "src/a.ts", "const a = 1\n", "const a = 2\n"
    evidence = lab.FileReview("receipt", name, (before, after), dict(file=name, sha256=gate.digest(after)))
    result = asyncio.run(pipeline.run_qa_agent(
        original_code=before, new_code=after, change_description="Set a to 2",
        new_logic="Set a to 2", symbol_path=name, filename=name, other_files_context="",
        session_id="s1", user_id="u1", targeted_context=evidence,
    ))
    return result, sent


def test_strict_review_accepts_the_logged_reply(monkeypatch):
    result, sent = _strict_review(monkeypatch, [LOGGED_REPLY])
    assert len(sent) == 1
    assert lab.validate(result)["qa_score"] == 8


def test_strict_review_reasks_once_with_the_validation_error(monkeypatch):
    good = json.dumps({"verdict": "safe", "qa_score": 9, "summary": "ok"})
    result, sent = _strict_review(monkeypatch, ["Looks fine to me.", good])
    assert len(sent) == 2
    assert "could not be used" in sent[1] and "could not be used" not in sent[0]
    assert lab.validate(result)["qa_score"] == 9


def test_strict_review_without_a_score_reasks_then_fails_closed(monkeypatch):
    no_score = json.dumps({"verdict": "safe", "qa_score": None})
    result, sent = _strict_review(monkeypatch, [no_score, no_score])
    assert len(sent) == 2
    assert result["verdict"] == "skipped"
