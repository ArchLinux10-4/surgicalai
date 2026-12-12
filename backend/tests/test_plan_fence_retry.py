"""Plan mode must not re-run the whole stream to reformat an empty answer.

Session e83e2869 ran the Ask/Plan loop twice: the first pass returned a canned
apology, the apology has no implementation_plan fence, so the router asked the
model again and fed the apology back as its own previous turn.
"""
from services.ask_plan_empty import empty_answer_text

from tests.test_plan_questions import (  # noqa: F401  (stream_env is a fixture)
    stream_env,
    _events,
    _run_turn,
)


def test_empty_answer_is_not_retried_and_done_still_arrives(stream_env):
    stream_env["replies"]["texts"] = [empty_answer_text()]
    types = [e["type"] for e in _events(_run_turn(stream_env))]
    assert stream_env["calls"]["chat_stream"] == 1
    assert "plan_missing" in types
    assert types[-1] == "done"
    assert types.count("done") == 1


def test_refusal_text_is_not_retried_either(stream_env):
    stream_env["replies"]["texts"] = [empty_answer_text("refusal")]
    _run_turn(stream_env)
    assert stream_env["calls"]["chat_stream"] == 1


def test_a_real_fenceless_answer_is_still_retried(stream_env):
    stream_env["replies"]["texts"] = ["Here is some prose with no fence."]
    types = [e["type"] for e in _events(_run_turn(stream_env))]
    assert stream_env["calls"]["chat_stream"] == 2
    assert "plan_missing" in types


def test_retry_prompt_depends_on_whether_a_plan_body_exists(stream_env):
    from routers.chat import _PLAN_FENCE_RETRY, _PLAN_FULL_RETRY

    stream_env["replies"]["texts"] = ["Here is some prose with no fence.", "x"]
    _run_turn(stream_env)
    assert stream_env["calls"]["messages"][1][-1]["content"] == _PLAN_FULL_RETRY

    stream_env["calls"]["messages"].clear()
    stream_env["calls"]["chat_stream"] = 0
    stream_env["replies"]["texts"] = ["## Overview\nA plan with no fence.", "x"]
    _run_turn(stream_env)
    assert stream_env["calls"]["messages"][-1][-1]["content"] == _PLAN_FENCE_RETRY


def test_broken_tool_reply_stores_only_the_retried_plan(stream_env):
    from tests.test_plan_questions import PLAN_TEXT
    from tests.test_tool_markup import BROKEN_FIRST_REPLY

    stream_env["replies"]["texts"] = [BROKEN_FIRST_REPLY, PLAN_TEXT]
    events = _events(_run_turn(stream_env))
    with stream_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT markdown FROM session_plans WHERE session_id = ?",
            (stream_env["sid"],),
        ).fetchone()
        saved = conn.execute(
            "SELECT content FROM chat_messages WHERE session_id = ? AND role = 'assistant'",
            (stream_env["sid"],),
        ).fetchall()
    assert row["markdown"] == PLAN_TEXT.strip()
    assert "<repo_request>" not in row["markdown"]
    assert any(e.get("type") == "plan_ready" for e in events)
    assert all("</parameter>" not in (m["content"] or "") for m in saved)


def test_fence_only_retry_keeps_the_saved_plan(stream_env):
    from services.plan_artifact import load_session_plan, persist_plan_from_assistant_text
    from tests.test_plan_coverage import CLAUDE_STYLE
    from tests.test_tool_markup import BROKEN_FIRST_REPLY

    persist_plan_from_assistant_text(stream_env["sid"], CLAUDE_STYLE)
    before = load_session_plan(stream_env["sid"])
    fence_only = (
        "```implementation_plan\n"
        '{"steps": [{"filename": "app.py", "symbol": "main", "description": "Add banner"}]}\n'
        "```"
    )
    stream_env["replies"]["texts"] = [BROKEN_FIRST_REPLY, fence_only]
    events = _events(_run_turn(stream_env))
    after = load_session_plan(stream_env["sid"])
    assert any(
        e.get("type") == "plan_unchanged" and e.get("reason") == "no_plan_body"
        for e in events
    )
    assert after["markdown"] == before["markdown"]
    assert after["version"] == before["version"]
    assert [e["type"] for e in events].count("done") == 1
    assert events[-1]["type"] == "done"
