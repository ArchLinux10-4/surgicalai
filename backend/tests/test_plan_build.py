"""Edit mode builds the saved plan from storage, not from trimmed chat history."""
from __future__ import annotations

import asyncio
import os
import sys
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services.plan_artifact import (  # noqa: E402
    message_requests_plan_build,
    persist_plan_from_assistant_text,
)


def _long_plan() -> str:
    body = "A" * 5000
    return (
        f"{body}\n\n"
        "```implementation_plan\n"
        '{"steps": ['
        '{"filename": "a.py", "symbol": "alpha", "description": "one"},'
        '{"filename": "b.py", "symbol": "beta", "description": "two"}'
        "]}\n"
        "```\n"
    )


@pytest.fixture()
def plan_db(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "plan_build.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "user-a"),
        )
        conn.commit()
    return {"sid": sid}


def test_revision_keeps_create_action_separate_from_edits(plan_db):
    from services.plan_artifact import (
        current_plan_json_for_prompt, forced_edit_plan_from_run, parse_implementation_plan,
    )
    sid = plan_db["sid"]
    text = _long_plan().replace('"symbol": "beta"', '"action": "create", "symbol": "beta"')
    event = persist_plan_from_assistant_text(sid, text, user_id="user-a")
    # Only parse the actual fence, not the prose that names the fence tag.
    prompt = current_plan_json_for_prompt(sid)
    revision = parse_implementation_plan(prompt[prompt.index("\n```implementation_plan\n"):])
    assert revision == parse_implementation_plan(text)
    assert revision == forced_edit_plan_from_run(sid, event["run_id"])


def test_build_uses_saved_body_without_revision_instructions(plan_db):
    from services.plan_artifact import build_saved_plan, current_plan_markdown_for_prompt
    sid = plan_db["sid"]
    text = _long_plan()
    persist_plan_from_assistant_text(sid, text, user_id="user-a")
    revision = current_plan_markdown_for_prompt(sid)
    build = build_saved_plan(sid)["user_request"]
    assert text.strip() in revision and text.strip() in build
    assert "Revise it in full" in revision
    assert "Revise it in full" not in build
    assert "emit a FULL replacement" not in build
    assert "Implement the attached implementation_plan steps exactly" in build


def _stream(monkeypatch, sid, message):
    from routers import chat as chat_router

    calls = {}

    async def _fake_pipeline(*args, **kwargs):
        calls["kwargs"] = kwargs
        yield 'data: {"type": "done", "content": ""}\n\n'

    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda uid, provider: "k")
    monkeypatch.setattr("services.pipeline.run_natural_pipeline_stream", _fake_pipeline)

    class _Req:
        def __init__(self):
            self.state = type("S", (), {"user_id": "user-a"})()

    async def _drain(resp):
        parts = []
        async for p in resp.body_iterator:
            parts.append(p.decode() if isinstance(p, (bytes, bytearray)) else p)
        return "".join(parts)

    resp = asyncio.run(chat_router.smart_stream(
        {"session_id": sid, "message": message, "mode": "edit"},
        _Req(),
    ))
    body = asyncio.run(_drain(resp))
    return calls, body


def test_edit_build_the_plan_passes_full_plan(plan_db, monkeypatch):
    sid = plan_db["sid"]
    text = _long_plan()
    ev = persist_plan_from_assistant_text(sid, text)
    calls, body = _stream(monkeypatch, sid, "build the plan")
    kwargs = calls["kwargs"]
    steps = kwargs["forced_edit_plan"]
    # The empty first response cannot authorize advancing to beta, but
    # the focused provider must still see the complete saved plan.
    assert [(s["filename"], s["symbol"]) for s in steps] == [("a.py", "alpha")]
    assert text.strip() in kwargs["user_request"]
    assert '"symbol": "beta"' in kwargs["user_request"]
    assert 'Current file only: a.py' in kwargs["user_request"]
    assert kwargs["plan_run_id"] == ev["run_id"]
    assert len(kwargs["user_request"]) > 4000
    assert "A" * 4000 in kwargs["user_request"]
    assert "Implement the attached implementation_plan steps exactly." in kwargs["user_request"]
    assert kwargs["user_request"] != "build the plan"
    assert '"type": "plan_updated"' in body
    assert message_requests_plan_build("implement this plan") is True
    assert message_requests_plan_build("build off the plan") is True
    assert message_requests_plan_build("execute the plan") is True


def test_unrelated_edit_does_not_force_plan(plan_db, monkeypatch):
    sid = plan_db["sid"]
    persist_plan_from_assistant_text(sid, _long_plan())
    calls, _body = _stream(monkeypatch, sid, "fix the typo")
    assert not calls["kwargs"].get("forced_edit_plan")
    assert message_requests_plan_build("don't build the plan") is False
