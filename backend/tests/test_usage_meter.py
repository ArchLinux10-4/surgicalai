"""Unit tests for usage_meter recording and writer (no network)."""
from __future__ import annotations

import os
import queue
import sys
import threading
import uuid

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def meter_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USAGE_TRACKING", "1")
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "usage.db"))
    db.init_db()

    import services.usage_meter as um

    um._shutdown.clear()
    um._event_queue = queue.Queue(maxsize=500)
    um._worker = threading.Thread(target=um._worker_loop, name="usage-meter-test", daemon=True)
    um._worker.start()
    yield um
    um.shutdown()


def test_estimate_tokens_without_tiktoken():
    from services.usage_meter import estimate_tokens

    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") >= 1


def test_record_and_flush_persists_row(meter_env):
    from database import get_db_ctx
    from services.usage_context import UsageCtx
    from services.usage_meter import flush, record

    ctx = UsageCtx(session_id="sess-1", user_id="u1", turn_id="t1", purpose="chat")
    record(
        {
            "provider": "openai",
            "model": "gpt-5.6-sol-low",
            "requested_model": "gpt-5.6-sol-low",
            "input_tokens": 100,
            "output_tokens": 50,
            "status": "ok",
        },
        ctx,
    )
    flush(3.0)
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT session_id, purpose, input_tokens, output_tokens, unpriced, unattributed "
            "FROM llm_usage_events WHERE session_id = ?",
            ("sess-1",),
        ).fetchone()
    assert row is not None
    assert row["purpose"] == "chat"
    assert row["input_tokens"] == 100
    assert row["output_tokens"] == 50
    assert row["unattributed"] == 0


def test_record_manual_image_unattributed_session(meter_env):
    from database import get_db_ctx
    from services.usage_meter import flush, record_manual

    record_manual(
        "openai",
        "gpt-image-1",
        input_tokens=10,
        output_tokens=0,
        purpose="image",
        session_id=None,
        ctx=None,
    )
    flush(3.0)
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT purpose, session_id, unattributed FROM llm_usage_events WHERE purpose = ?",
            ("image",),
        ).fetchone()
    assert row is not None
    assert row["session_id"] is None
    assert row["unattributed"] == 1


def test_tracking_disabled_skips_insert(meter_env, monkeypatch):
    from database import get_db_ctx
    from services.usage_meter import flush, record

    monkeypatch.setenv("USAGE_TRACKING", "0")
    import services.usage_meter as um

    um._tracking_cache = (0.0, False)
    record({"provider": "x", "model": "y", "input_tokens": 1, "output_tokens": 1}, None)
    flush(1.0)
    with get_db_ctx() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM llm_usage_events").fetchone()["c"]
    assert n == 0


def test_anthropic_usage_normalization():
    from types import SimpleNamespace

    from services.usage_meter import _anthropic_usage_from_snapshot

    snap = SimpleNamespace(
        usage=SimpleNamespace(
            input_tokens=10,
            cache_read_input_tokens=3,
            cache_creation_input_tokens=2,
            output_tokens=7,
            server_tool_use=SimpleNamespace(web_search_requests=1),
            output_tokens_details=SimpleNamespace(reasoning_tokens=4),
        )
    )
    u = _anthropic_usage_from_snapshot(snap)
    assert u["input_tokens"] == 10
    assert u["cache_read_tokens"] == 3
    assert u["cache_write_tokens"] == 2
    assert u["output_tokens"] == 7
    assert u["web_search_calls"] == 1
    assert u["reasoning_tokens"] == 4