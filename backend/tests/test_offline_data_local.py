"""Offline mode keeps chat data on the machine; online mode is unchanged.

The cloud fakes record every construction and call. Compaction and memory
extraction swallow exceptions, so a fake that merely raised would let a leak pass.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

import database as db
from routers import chat as chat_router
from routers import context as context_router
from services import pipeline, user_memory
from services.model_roles import model_for
from services.offline import offline_client, offline_compaction

USER = "user-a"


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "offline_local.db"))
    db.init_db()
    db.set_setting("architect_model", "gpt-4.1")
    db.set_setting("ollama_enabled", "false")
    return db


def _offline(on: bool = True):
    db.set_setting("ollama_enabled", "true" if on else "false")


@pytest.fixture()
def cloud(monkeypatch):
    """Record every cloud client and request. Returns the record."""
    record: list = []

    class _Anthropic:
        def __init__(self, api_key=None):
            record.append(("anthropic_client", None))
            self.messages = self

        async def create(self, **kwargs):
            record.append(("anthropic", kwargs["model"]))
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="- from claude")],
                stop_reason="end_turn",
            )

    class _OpenAI:
        def __init__(self, api_key=None):
            record.append(("openai_client", None))
            self.chat = SimpleNamespace(completions=self)

        async def create(self, **kwargs):
            record.append(("openai", kwargs["model"]))
            choice = SimpleNamespace(
                message=SimpleNamespace(content="- from gpt"), finish_reason="stop")
            return SimpleNamespace(choices=[choice])

    monkeypatch.setattr("anthropic.AsyncAnthropic", _Anthropic)
    monkeypatch.setattr("openai.AsyncOpenAI", _OpenAI)
    monkeypatch.setattr(chat_router._openai_mod, "AsyncOpenAI", _OpenAI)
    monkeypatch.setattr(chat_router, "_resolve_chat_key", lambda _uid, _kind: "key")
    return record


def _local_model(monkeypatch, *replies, finished=True, truncated=False):
    """Fake Ollama stream. ``finished=False`` ends without the done chunk."""
    calls: list = []
    queue = list(replies)

    async def _stream(messages, **kwargs):
        calls.append(messages)
        yield queue.pop(0) if queue else "- local fact"
        if finished:
            kwargs["status"]["truncated"] = truncated

    monkeypatch.setattr(offline_compaction, "ollama_chat_stream", _stream)
    return calls


def _session(summary=None, *, local_only=0, title="Chat"):
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id, session_summary, local_only) "
            "VALUES (?, ?, ?, ?, ?)",
            (sid, title, USER, summary, local_only),
        )
        conn.commit()
    return sid


def _add_messages(sid, count, size=20):
    with db.get_db_ctx() as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO chat_messages (id, session_id, role, content, created_at) "
                "VALUES (?, ?, 'user', ?, ?)",
                (str(uuid.uuid4()), sid, f"{i:03d} " + "x" * size,
                 f"2026-01-01 00:{i // 60:02d}:{i % 60:02d}"),
            )
        conn.commit()


def _state(sid):
    with db.get_db_ctx() as conn:
        summary = conn.execute(
            "SELECT session_summary FROM chat_sessions WHERE id = ?", (sid,)
        ).fetchone()["session_summary"]
        marked = conn.execute(
            "SELECT COUNT(*) AS n FROM chat_messages WHERE session_id = ? AND is_compacted = 1",
            (sid,),
        ).fetchone()["n"]
    return summary or "", marked


def _memory():
    with db.get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content, offline_content FROM user_memory WHERE user_id = ?", (USER,)
        ).fetchone()
    return (row["content"], row["offline_content"]) if row else None


# ── Compaction ────────────────────────────────────────────────────────────

@pytest.mark.ollama_down
def test_offline_compaction_uses_only_the_local_model(temp_db, cloud, monkeypatch):
    _offline()
    calls = _local_model(monkeypatch, "local summary")
    sid = _session()
    _add_messages(sid, 16)
    assert asyncio.run(chat_router._compact_session(sid, USER)) == ("local summary", 4)
    assert len(calls) == 1
    assert cloud == []


@pytest.mark.ollama_down
def test_offline_compaction_saves_nothing_when_the_stream_breaks(temp_db, cloud, monkeypatch):
    _offline()
    _local_model(monkeypatch, "half a summ", finished=False)
    sid = _session()
    _add_messages(sid, 16)
    assert asyncio.run(chat_router._compact_session(sid, USER)) == ("", 0)
    assert _state(sid) == ("", 0)
    assert cloud == []


@pytest.mark.ollama_down
def test_offline_compaction_keeps_a_finished_truncated_summary(temp_db, cloud, monkeypatch):
    _offline()
    _local_model(monkeypatch, "cut but useful", truncated=True)
    sid = _session()
    _add_messages(sid, 16)
    assert asyncio.run(chat_router._compact_session(sid, USER)) == ("cut but useful", 4)
    assert cloud == []


@pytest.mark.ollama_down
def test_offline_extraction_drops_a_truncated_reply(temp_db, cloud, monkeypatch):
    _local_model(monkeypatch, "- half a fac", truncated=True)
    asyncio.run(user_memory._extract_and_save(USER, "s", "hi", "there", local=True))
    assert _memory() is None


@pytest.mark.ollama_down
def test_offline_compaction_takes_one_batch_of_a_long_history(temp_db, cloud, monkeypatch):
    _offline()
    calls = _local_model(monkeypatch, "batch summary")
    monkeypatch.setattr(offline_compaction, "local_limit", lambda: 7000)
    sid = _session()
    _add_messages(sid, 30, size=3000)
    _summary, count = asyncio.run(chat_router._compact_session(sid, USER))
    assert count == 2
    assert _state(sid) == ("batch summary", 2)
    sent = calls[0][1]["content"]
    assert "000 " in sent and "001 " in sent and "002 " not in sent
    assert cloud == []


@pytest.mark.ollama_down
def test_offline_summary_over_the_local_limit_is_kept_whole(temp_db, cloud, monkeypatch):
    _offline()
    calls = _local_model(monkeypatch, "new chunk", "junk")
    monkeypatch.setattr(offline_compaction, "local_limit", lambda: 1000)
    earlier = "old fact\n" * 2000
    sid = _session(earlier)
    _add_messages(sid, 14)
    summary, count = asyncio.run(chat_router._compact_session(sid, USER))
    assert count == 2
    assert len(calls) == 1
    assert summary.startswith(earlier.rstrip()) and summary.endswith("new chunk")
    assert cloud == []


@pytest.mark.parametrize("anthropic_key, kind, model", [
    ("key", "anthropic", None),
    ("", "openai", "gpt-4.1-mini"),
])
def test_online_compaction_still_calls_the_same_cloud_model(
    temp_db, cloud, monkeypatch, anthropic_key, kind, model
):
    local = _local_model(monkeypatch)
    monkeypatch.setattr(
        chat_router, "_resolve_chat_key",
        lambda _uid, which: anthropic_key if which == "anthropic" else "key")
    sid = _session()
    _add_messages(sid, 16)
    assert asyncio.run(chat_router._compact_session(sid, USER))[1] == 4
    assert (kind, model or model_for("compaction")) in cloud
    assert local == []


# ── Memory ────────────────────────────────────────────────────────────────

@pytest.mark.ollama_down
def test_offline_extraction_writes_only_offline_memory(temp_db, cloud, monkeypatch):
    calls = _local_model(monkeypatch, "Sure:\n- likes tabs\nHope that helps")
    asyncio.run(user_memory._extract_and_save(USER, "s", "hi", "there", local=True))
    assert _memory() == ("", "- likes tabs")
    assert len(calls) == 1
    assert cloud == []


@pytest.mark.ollama_down
def test_offline_extraction_saves_nothing_when_the_stream_breaks(temp_db, cloud, monkeypatch):
    _local_model(monkeypatch, "- half a fac", finished=False)
    asyncio.run(user_memory._extract_and_save(USER, "s", "hi", "there", local=True))
    assert _memory() is None
    assert cloud == []


def test_online_extraction_still_calls_the_same_cloud_model(temp_db, cloud, monkeypatch):
    local = _local_model(monkeypatch)
    asyncio.run(user_memory._extract_and_save(USER, "s", "hi", "there"))
    assert ("anthropic", model_for("memory")) in cloud
    assert _memory() == ("- from claude", "")
    assert local == []


@pytest.mark.parametrize("started_offline, offline_now, expected", [
    (True, False, True),
    (False, True, True),
    (False, False, False),
])
def test_extraction_is_local_if_the_turn_or_the_setting_is_offline(
    temp_db, monkeypatch, started_offline, offline_now, expected
):
    _offline(offline_now)
    seen = []

    async def _fake(*_args, local=False):
        seen.append(local)

    monkeypatch.setattr(user_memory, "_extract_and_save", _fake)

    async def _run():
        user_memory.schedule_memory_update(USER, "s", "hi", "there", local=started_offline)
        await asyncio.sleep(0)

    asyncio.run(_run())
    assert seen == [expected]


def test_cloud_recall_excludes_offline_memory_and_local_only_chats(temp_db):
    cloud_bullets = "\n".join(f"- cloud {i}" for i in range(25))
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO user_memory (user_id, content, offline_content) VALUES (?, ?, ?)",
            (USER, cloud_bullets, "- offline secret"),
        )
        conn.commit()
    _session("cloud summary", title="Cloud chat")
    _session("private summary", local_only=1, title="Offline chat")
    current = _session()

    online = user_memory.load_user_memory_block(USER, current, "hello")
    assert "cloud summary" in online
    assert "private summary" not in online and "Offline chat" not in online
    assert "offline secret" not in online

    local = user_memory.load_user_memory_block(USER, current, "hello", local=True)
    assert "cloud 24" in local and "offline secret" in local
    assert "cloud summary" in local and "private summary" in local


def test_clear_empties_both_lists(temp_db, monkeypatch):
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO user_memory (user_id, content, offline_content) VALUES (?, 'a', 'b')",
            (USER,),
        )
        conn.commit()
    request = SimpleNamespace(state=SimpleNamespace(user_id=USER), headers={})
    before = context_router.get_user_memory(request)
    assert (before["content"], before["offline_content"]) == ("a", "b")
    context_router.clear_user_memory(request)
    assert _memory() == ("", "")


# ── Turn start ────────────────────────────────────────────────────────────

def _send(sid, message="why does the build fail"):
    state = SimpleNamespace(user_id=USER, username=USER, is_admin=False)
    request = SimpleNamespace(state=state, headers={})
    body = {"session_id": sid, "message": message, "mode": "ask", "file_ids": []}
    return chat_router.smart_stream(body, request)


def _local_only(sid):
    with db.get_db_ctx() as conn:
        return conn.execute(
            "SELECT local_only FROM chat_sessions WHERE id = ?", (sid,)
        ).fetchone()["local_only"]


def test_an_offline_turn_marks_the_chat_for_good(temp_db, cloud):
    sid = _session()
    asyncio.run(_send(sid))
    assert _local_only(sid) == 0
    _offline()
    asyncio.run(_send(sid))
    assert _local_only(sid) == 1
    _offline(False)
    asyncio.run(_send(sid))
    assert _local_only(sid) == 1


def test_switching_offline_off_mid_reply_still_extracts_locally(temp_db, cloud, monkeypatch):
    _offline()
    scheduled = []
    monkeypatch.setattr(
        user_memory, "schedule_memory_update",
        lambda *a, **k: scheduled.append(k.get("local")))

    async def _chunks(_messages, _model):
        _offline(False)
        yield {"message": {"content": "local reply"}, "done": True}

    monkeypatch.setattr(offline_client, "iter_ollama_chat_chunks", _chunks)
    sid = _session()

    async def _run():
        response = await _send(sid)
        async for _ in response.body_iterator:
            pass

    asyncio.run(_run())
    assert scheduled == [True]


# ── Ask/Plan with a Gemini setting ────────────────────────────────────────

def test_offline_ask_with_a_gemini_setting_goes_to_ollama(temp_db, monkeypatch):
    _offline()
    gemini: list = []
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: True)
    monkeypatch.setattr(pipeline, "HAS_GOOGLE_GENAI", True)
    monkeypatch.setattr(pipeline, "_get_gemini_key", lambda *a: gemini.append("key"))
    monkeypatch.setattr(pipeline, "_get_client_for_model", lambda *a, **k: gemini.append("client"))

    async def _chunks(_messages, _model):
        yield {"message": {"content": "from ollama"}, "done": True}

    monkeypatch.setattr(offline_client, "iter_ollama_chat_chunks", _chunks)

    async def _run():
        return [chunk async for chunk in pipeline.run_chat_stream(
            messages=[{"role": "user", "content": "hello"}],
            model="gemini-3-pro", user_id="", session_id="s")]

    out = "".join(asyncio.run(_run()))
    assert "from ollama" in out
    assert gemini == []


# ── Upgrade ───────────────────────────────────────────────────────────────

def test_an_old_database_gains_the_columns_and_is_backfilled(temp_db):
    by_message, by_usage, cloud_only = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("ALTER TABLE chat_sessions DROP COLUMN local_only")
        conn.execute("ALTER TABLE user_memory DROP COLUMN offline_content")
        for sid, model in ((by_message, "ollama:qwen2.5-coder:7b"),
                           (by_usage, "gpt-4.1"), (cloud_only, "gpt-4.1")):
            conn.execute("INSERT INTO chat_sessions (id, title) VALUES (?, 'c')", (sid,))
            conn.execute(
                "INSERT INTO chat_messages (id, session_id, role, content, metadata) "
                "VALUES (?, ?, 'assistant', 'a', ?)",
                (str(uuid.uuid4()), sid, json.dumps({"model": model})),
            )
        conn.execute(
            "INSERT INTO llm_usage_events (id, session_id, provider) VALUES ('e', ?, 'ollama')",
            (by_usage,),
        )
        conn.execute("INSERT INTO user_memory (user_id, content) VALUES (?, 'kept')", (USER,))
        conn.commit()

    db.init_db()

    assert [_local_only(s) for s in (by_message, by_usage, cloud_only)] == [1, 1, 0]
    assert _memory() == ("kept", "")
