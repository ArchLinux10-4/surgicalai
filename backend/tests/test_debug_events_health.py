"""L3: the debug event writer reports what it loses."""
import importlib
import os
import sys
import tempfile
from pathlib import Path

_TMP_HOME = tempfile.mkdtemp(prefix="sai_test_health_")
os.environ["HOME"] = _TMP_HOME
os.environ.pop("DATABASE_URL", None)

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import database  # noqa: E402
importlib.reload(database)
database.init_db()

import debug_events  # noqa: E402


def _reset():
    for k in ("dropped_full", "failed_batches", "failed_rows"):
        debug_events._stats[k] = 0
    debug_events._stats["last_error"] = ""


def test_full_queue_is_counted_not_silent(monkeypatch):
    _reset()
    import queue
    tiny = queue.Queue(maxsize=1)
    tiny.put("x")
    monkeypatch.setattr(debug_events, "_log_queue", tiny)
    debug_events.emit("overflow_probe")
    debug_events.emit("overflow_probe")
    assert debug_events.stats()["dropped_full"] == 2
    assert debug_events.stats()["queue_depth"] == 1


def test_failed_insert_is_retried_once_then_counted(monkeypatch):
    _reset()
    calls = {"n": 0}

    def boom(records, lines):
        calls["n"] += 1
        raise RuntimeError("database is locked")

    monkeypatch.setattr(debug_events, "_insert_records", boom)
    monkeypatch.setattr(debug_events, "_RETRY_DELAY_S", 0)
    debug_events._write_batch([{"event": "x", "ts": "t"}])
    assert calls["n"] == 2
    st = debug_events.stats()
    assert st["failed_batches"] == 1
    assert "database is locked" in st["last_error"]


def test_a_transient_failure_is_recovered_by_the_retry(monkeypatch):
    _reset()
    real = debug_events._insert_records
    calls = {"n": 0}

    def flaky(records, lines):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("locked once")
        return real(records, lines)

    monkeypatch.setattr(debug_events, "_insert_records", flaky)
    monkeypatch.setattr(debug_events, "_RETRY_DELAY_S", 0)
    debug_events._write_batch([{"event": "retry_probe", "ts": "t", "session_id": "s"}])
    assert debug_events.stats()["failed_batches"] == 0
    with database.get_db_ctx() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM debug_events WHERE event='retry_probe'").fetchone()["c"]
    assert n == 1


def test_unserializable_record_is_counted(monkeypatch):
    _reset()
    monkeypatch.setattr(debug_events, "_insert_records", lambda r, l: None)

    class Bad:
        def __str__(self):
            raise ValueError("no")

    debug_events._write_batch([{"event": "bad", "x": Bad()}])
    assert debug_events.stats()["failed_rows"] == 1


def test_health_event_only_when_counters_changed(monkeypatch):
    _reset()
    sent = []
    monkeypatch.setattr(debug_events, "emit", lambda event, **kw: sent.append((event, kw)))
    debug_events._health_state.update(at=0.0, sig=(0, 0, 0))
    debug_events._maybe_emit_health()
    assert sent == []
    debug_events._stats["dropped_full"] = 3
    debug_events._maybe_emit_health()
    assert sent and sent[0][0] == "debug_events_health" and sent[0][1]["dropped_full"] == 3
    debug_events._maybe_emit_health()          # unchanged -> silent
    assert len(sent) == 1
