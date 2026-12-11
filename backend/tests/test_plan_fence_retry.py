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
