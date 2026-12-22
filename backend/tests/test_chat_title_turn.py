"""Titling inside a real smart_stream turn: names the chat, never costs the message.

The endpoint saves the message and names the chat before it returns the
response, so these tests call it and never read the stream (no model call).
"""
import asyncio
import uuid
from types import SimpleNamespace

import pytest

import database as db
from routers import chat as chat_router
from services import chat_titles


@pytest.fixture
def session_id(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "titles.db"))
    db.init_db()
    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda *a: "sk-test")
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, 'New Chat', 'user-a')", (sid,))
        conn.commit()
    return sid


def _send(sid, message):
    state = SimpleNamespace(user_id="user-a", username="user-a", is_admin=False)
    request = SimpleNamespace(state=state, headers={})
    body = {"session_id": sid, "message": message, "mode": "ask", "file_ids": []}
    asyncio.run(chat_router.smart_stream(body, request))


def _saved(sid):
    with db.get_db_ctx() as conn:
        title = conn.execute("SELECT title FROM chat_sessions WHERE id = ?", (sid,)).fetchone()["title"]
        rows = conn.execute("SELECT content FROM chat_messages WHERE session_id = ?", (sid,)).fetchall()
    return title, [r["content"] for r in rows]


def test_first_message_names_the_chat(session_id):
    _send(session_id, "why does the build fail")
    assert _saved(session_id) == ("why does the build fail", ["why does the build fail"])


def test_titling_failure_keeps_the_message(session_id, monkeypatch):
    def failing(conn, *args, **kwargs):
        conn.rollback()  # the Postgres wrapper rolls back on any failed statement
        raise RuntimeError("title query failed")

    monkeypatch.setattr(chat_titles, "name_session_from_prompt", failing)
    _send(session_id, "this message must survive")
    assert _saved(session_id) == ("New Chat", ["this message must survive"])


def test_attached_files_do_not_leak_into_the_title(session_id):
    # The turn prepends an "[N file(s) attached: ...]" hint to the model's copy.
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO session_files (id, session_id, filename, content) VALUES (?, ?, 'app.py', 'x = 1')",
                     (str(uuid.uuid4()), session_id))
        conn.commit()
    _send(session_id, "why does the build fail")
    assert _saved(session_id)[0] == "why does the build fail"
