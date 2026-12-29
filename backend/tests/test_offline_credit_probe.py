"""Offline, opening or polling a credit pause never calls Anthropic."""
import asyncio
import uuid
from types import SimpleNamespace

import pytest

import database as db
from routers import chat as chat_router
from services import anthropic_billing

USER = "user-a"


@pytest.fixture()
def pause(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "probe.db"))
    db.init_db()
    db.set_setting("architect_model", "claude-sonnet-5")
    db.set_setting("ollama_enabled", "false")
    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda *a: "key")
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, 'c', ?)", (sid, USER))
        conn.commit()
    pause_id = anthropic_billing.save_credit_pause(
        session_id=sid, user_id=USER, user_request="do it", remaining_plan=[{"step": 1}])
    calls: list = []

    async def _probe(*args, **kwargs):
        calls.append(args)
        return {"ok": True}

    monkeypatch.setattr(anthropic_billing, "probe_anthropic_credits", _probe)
    return sid, pause_id, calls


def _open_and_poll(sid, pause_id):
    request = SimpleNamespace(state=SimpleNamespace(user_id=USER), headers={})
    opened = asyncio.run(chat_router.get_session_credit_pause(sid, request))
    polled = asyncio.run(chat_router.probe_credit_pause(pause_id, request))
    return opened, polled


def test_online_open_and_poll_each_check_once(pause):
    sid, pause_id, calls = pause
    opened, polled = _open_and_poll(sid, pause_id)
    assert len(calls) == 2
    assert opened["credits_ok"] is True and polled["credits_ok"] is True


def test_offline_open_and_poll_make_no_call(pause):
    sid, pause_id, calls = pause
    db.set_setting("ollama_enabled", "true")
    opened, polled = _open_and_poll(sid, pause_id)
    assert calls == []
    assert opened["active"] is True and opened["pause"]
    assert opened["credits_ok"] is False and polled["credits_ok"] is False
    assert polled["pause"]
