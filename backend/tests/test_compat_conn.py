"""CompatConn must speak the sqlite calls the app already makes.

Plan build records applied change ids with conn.executemany. sqlite3 has that
method. The Postgres wrapper did not, so a successful segment died with
'CompatConn' object has no attribute 'executemany'. These tests use a fake
psycopg2 connection and never open a real database.
"""
import types
from contextlib import contextmanager

import pytest


def _install_fake_psycopg2(monkeypatch, store):
    import database as db

    class Cursor:
        def execute(self, sql, params=None):
            store.setdefault("execute", []).append((sql, params))

        def executemany(self, sql, params):
            store.setdefault("executemany", []).append((sql, list(params)))

        def fetchone(self):
            return None

        def fetchall(self):
            return []

        rowcount = 0

    class Conn:
        def cursor(self):
            return Cursor()

        def commit(self):
            store["committed"] = store.get("committed", 0) + 1

        def rollback(self):
            store["rolled_back"] = store.get("rolled_back", 0) + 1

        def close(self):
            store["closed"] = True

    fake = types.SimpleNamespace(
        connect=lambda *a, **k: Conn(),
        extras=types.SimpleNamespace(RealDictCursor=object()),
    )
    monkeypatch.setattr(db, "psycopg2", fake, raising=False)
    return db


def test_compat_conn_exposes_executemany():
    from database import CompatConn

    assert callable(getattr(CompatConn, "executemany", None))


def test_executemany_adapts_sql_and_delegates(monkeypatch):
    store = {}
    db = _install_fake_psycopg2(monkeypatch, store)
    conn = db.CompatConn("postgresql://dummy")
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO applied_changes (session_id, change_id) VALUES (?, ?)",
            [("s1", "c1"), ("s1", "c2")],
        )
    finally:
        conn.close()

    assert store.get("execute", []) == []
    sql, rows = store["executemany"][0]
    assert "?" not in sql
    assert "%s" in sql
    assert "INSERT INTO applied_changes" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert rows == [("s1", "c1"), ("s1", "c2")]
    assert "rolled_back" not in store


def test_executemany_rolls_back_and_reraises(monkeypatch):
    import database as db

    class Cursor:
        def executemany(self, sql, params):
            raise RuntimeError("write failed")

    class Conn:
        def cursor(self):
            return Cursor()

        def rollback(self):
            rolled.append(sql_holder)

        def close(self):
            pass

    rolled = []
    sql_holder = {"n": 1}
    fake = types.SimpleNamespace(
        connect=lambda *a, **k: Conn(),
        extras=types.SimpleNamespace(RealDictCursor=object()),
    )
    monkeypatch.setattr(db, "psycopg2", fake, raising=False)
    conn = db.CompatConn("postgresql://dummy")
    with pytest.raises(RuntimeError, match="write failed"):
        conn.executemany("INSERT OR IGNORE INTO t (a) VALUES (?)", [("a",)])
    assert rolled == [sql_holder]


def test_mark_recorded_does_not_raise_on_compat_conn(monkeypatch):
    store = {}
    db = _install_fake_psycopg2(monkeypatch, store)
    monkeypatch.setattr(db, "USE_POSTGRES", True)

    @contextmanager
    def _ctx():
        conn = db.CompatConn("postgresql://dummy")
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr("routers.surgical.get_db_ctx", _ctx)
    from routers.surgical import _mark_recorded

    _mark_recorded("sid", ["a", "b"])

    sql, rows = store["executemany"][0]
    assert "?" not in sql
    assert "%s" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert rows == [("sid", "a"), ("sid", "b")]
    assert store["committed"] == 1
    assert any("applied_changes" in sql for sql, _params in store["execute"])


def test_get_db_returns_compat_conn_when_postgres(monkeypatch):
    store = {}
    db = _install_fake_psycopg2(monkeypatch, store)
    monkeypatch.setattr(db, "USE_POSTGRES", True)
    with db.get_db_ctx() as conn:
        assert isinstance(conn, db.CompatConn)
        conn.executemany(
            "INSERT OR IGNORE INTO applied_changes (session_id, change_id) VALUES (?, ?)",
            [("s", "c")],
        )
    sql, rows = store["executemany"][0]
    assert "?" not in sql
    assert rows == [("s", "c")]
    assert store["closed"] is True
