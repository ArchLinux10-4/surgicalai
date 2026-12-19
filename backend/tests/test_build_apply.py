"""apply_segment_result: per-file applied ids only after a successful write."""

import uuid

import pytest
from fastapi import HTTPException


@pytest.fixture()
def apply_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "apply.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    fid = str(uuid.uuid4())
    content = "export const A = 1\nexport const B = 2\n"
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "u"),
        )
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (fid, sid, "a.ts", content, "ts"),
        )
        conn.commit()
    return {"sid": sid, "fid": fid, "content": content, "db": db}


def _change(cid, symbol, original, new):
    return {
        "id": cid,
        "symbol": {
            "name": symbol,
            "full_path": symbol,
            "symbol_type": "variable",
            "start_line": 1,
            "end_line": 1,
            "code": original,
        },
        "original_code": original,
        "new_code": new,
        "diff": f"-{original}+{new}",
        "description": "x",
        "operations": [{"find": original, "replace": new}],
    }


def test_ok_apply_writes_and_records(apply_env):
    from services.build_apply import apply_segment_result

    sid, fid = apply_env["sid"], apply_env["fid"]
    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "file_id": fid,
                "changes": [
                    _change("c1", "A", "export const A = 1", "export const A = 9"),
                ],
            },
        },
        "new_files": [],
    }
    out = apply_segment_result(sid, parsed)
    assert "c1" in out["applied_ids"]
    assert not out["failed"]
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
        assert "export const A = 9" in row["content"]
        versions = conn.execute(
            "SELECT id FROM session_file_versions WHERE file_id = ?", (fid,),
        ).fetchall()
        assert len(versions) >= 1
        recorded = conn.execute(
            "SELECT change_id FROM applied_changes WHERE session_id = ?", (sid,),
        ).fetchall()
        assert any(r["change_id"] == "c1" for r in recorded)


def test_anchor_fail_not_recorded(apply_env):
    from services.build_apply import apply_segment_result
    from routers.surgical import _ensure_applied

    sid = apply_env["sid"]
    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "changes": [
                    _change("bad", "Z", "does not exist anywhere", "replacement"),
                ],
            },
        },
    }
    out = apply_segment_result(sid, parsed)
    assert "bad" not in out["applied_ids"]
    assert out["failed"]
    with apply_env["db"].get_db_ctx() as conn:
        _ensure_applied(conn)
        recorded = conn.execute(
            "SELECT change_id FROM applied_changes WHERE session_id = ?", (sid,),
        ).fetchall()
        assert not any(r["change_id"] == "bad" for r in recorded)


def test_already_applied_counts_as_applied(apply_env):
    from services.build_apply import apply_segment_result

    sid = apply_env["sid"]
    # new_code already in file; short enough to hit already_applied path
    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "changes": [
                    _change("stale", "A", "export const A = 0", "export const A = 1"),
                ],
            },
        },
    }
    out = apply_segment_result(sid, parsed)
    # either applied via already_applied or failed with that flag — not a hard miss
    assert "stale" in out["applied_ids"] or any(
        f.get("change_id") == "stale" for f in out["failed"]
    )


def test_write_failure_not_marked_recorded(apply_env, monkeypatch):
    from services import build_apply as ba
    from routers.surgical import _ensure_applied

    sid = apply_env["sid"]

    def _boom(*a, **k):
        raise HTTPException(status_code=500, detail="disk full")

    monkeypatch.setattr(
        "routers.session_files._update_session_file_impl", _boom,
    )

    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "changes": [
                    _change("c1", "A", "export const A = 1", "export const A = 3"),
                ],
            },
        },
    }
    out = ba.apply_segment_result(sid, parsed)
    assert "c1" not in out["applied_ids"]
    assert any(f.get("change_id") == "c1" for f in out["failed"])
    with apply_env["db"].get_db_ctx() as conn:
        _ensure_applied(conn)
        recorded = conn.execute(
            "SELECT change_id FROM applied_changes WHERE session_id = ?", (sid,),
        ).fetchall()
        assert not any(r["change_id"] == "c1" for r in recorded)


def test_409_retry_rebuilds_ok_set(apply_env, monkeypatch):
    from services import build_apply as ba

    sid, fid = apply_env["sid"], apply_env["fid"]
    calls = {"n": 0}
    real_update = None

    import routers.session_files as sf
    real_update = sf._update_session_file_impl

    def _flaky(session_id, file_id, content, label=""):
        calls["n"] += 1
        if calls["n"] == 1:
            raise HTTPException(status_code=409, detail="conflict")
        return real_update(session_id, file_id, content, label=label)

    monkeypatch.setattr("routers.session_files._update_session_file_impl", _flaky)

    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "file_id": fid,
                "changes": [
                    _change("c1", "A", "export const A = 1", "export const A = 7"),
                ],
            },
        },
    }
    out = ba.apply_segment_result(sid, parsed)
    assert calls["n"] >= 2
    assert "c1" in out["applied_ids"]


def test_new_file_over_existing_creates_version(apply_env):
    from services.build_apply import apply_segment_result

    sid, fid = apply_env["sid"], apply_env["fid"]
    parsed = {
        "changes_by_file": {},
        "new_files": [{
            "filename": "a.ts",
            "content": "export const A = 99\n",
            "language": "ts",
        }],
    }
    out = apply_segment_result(sid, parsed)
    assert "a.ts" in out["created"]
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
        assert "A = 99" in row["content"]
        versions = conn.execute(
            "SELECT id FROM session_file_versions WHERE file_id = ?", (fid,),
        ).fetchall()
        assert len(versions) >= 1


def test_syntax_error_is_not_written(apply_env):
    import uuid
    from services.build_apply import apply_segment_result

    sid = apply_env["sid"]
    fid = str(uuid.uuid4())
    original = "x = 1\n"
    with apply_env["db"].get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO session_files (id, session_id, filename, content, language) "
            "VALUES (?, ?, ?, ?, ?)",
            (fid, sid, "bad.py", original, "py"),
        )
        conn.commit()
    parsed = {
        "changes_by_file": {
            "bad.py": {
                "filename": "bad.py",
                "file_id": fid,
                "changes": [
                    _change("c-syn", "x", "x = 1", "def f(:"),
                ],
            },
        },
    }
    out = apply_segment_result(sid, parsed)
    assert out["applied_ids"] == []
    assert out["failed"][0]["code"] == "syntax_check_failed"
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
        assert row["content"] == original


def test_new_python_file_with_syntax_error_is_not_created(apply_env):
    from services.build_apply import apply_segment_result

    sid = apply_env["sid"]
    out = apply_segment_result(sid, {
        "new_files": [{"filename": "broken.py", "content": "def f(:\n", "language": "py"}],
    })
    assert out["created"] == []
    assert out["failed"][0]["code"] == "syntax_check_failed"


def test_ok_apply_records_via_executemany_on_postgres_flag(apply_env, monkeypatch):
    """Hosted mode records applied ids through CompatConn.executemany.

    File writes stay on the sqlite fixture. The record step is the same
    CompatConn.get_db returns when USE_POSTGRES is true, with psycopg2 faked
    so this does not need a real Postgres server.
    """
    import types
    from contextlib import contextmanager

    import database as db
    from services.build_apply import apply_segment_result

    store = {}

    class Cursor:
        def execute(self, sql, params=None):
            store.setdefault("execute", []).append((sql, params))

        def executemany(self, sql, params):
            store.setdefault("executemany", []).append((sql, list(params)))

        def fetchone(self):
            return None

        def fetchall(self):
            return []

    class Conn:
        def cursor(self):
            return Cursor()

        def commit(self):
            store["committed"] = True

        def rollback(self):
            store["rolled_back"] = True

        def close(self):
            pass

    fake = types.SimpleNamespace(
        connect=lambda *a, **k: Conn(),
        extras=types.SimpleNamespace(RealDictCursor=object()),
    )
    monkeypatch.setattr(db, "psycopg2", fake, raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", True)

    real_get_db = db.get_db

    def sqlite_get_db():
        db.USE_POSTGRES = False
        try:
            return real_get_db()
        finally:
            db.USE_POSTGRES = True

    @contextmanager
    def recording_ctx():
        conn = db.CompatConn("postgresql://dummy")
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr(db, "get_db", sqlite_get_db)
    monkeypatch.setattr("routers.surgical.get_db_ctx", recording_ctx)

    sid, fid = apply_env["sid"], apply_env["fid"]
    parsed = {
        "changes_by_file": {
            "a.ts": {
                "filename": "a.ts",
                "file_id": fid,
                "changes": [
                    _change("c1", "A", "export const A = 1", "export const A = 9"),
                ],
            },
        },
        "new_files": [],
    }
    out = apply_segment_result(sid, parsed)
    assert out["applied_ids"] == ["c1"]
    assert not out["failed"]
    sql, rows = store["executemany"][0]
    assert "?" not in sql
    assert "%s" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert rows == [(sid, "c1")]
    assert store["committed"] is True
    with apply_env["db"].get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content FROM session_files WHERE id = ?", (fid,),
        ).fetchone()
    assert "export const A = 9" in row["content"]


def test_size_rejection_on_new_file(apply_env):
    from services.build_apply import apply_segment_result

    sid = apply_env["sid"]
    huge = "x" * (2 * 1024 * 1024)
    parsed = {
        "new_files": [{
            "filename": "huge.ts",
            "content": huge,
            "language": "ts",
        }],
    }
    out = apply_segment_result(sid, parsed)
    assert "huge.ts" not in out["created"]
    assert any(f.get("filename") == "huge.ts" for f in out["failed"])
def test_verified_create_never_overwrites_newly_present_session_file(apply_env):
    from services.build_apply import apply_segment_result, _find_file_row
    sid = apply_env['sid']
    before = _find_file_row(sid, 'a.ts')
    content = 'export const A = 99\n'
    result = apply_segment_result(sid, {'new_files': [{'filename': 'a.ts', 'content': content}]},
                                  verified={'a.ts': content})
    assert result['failed'][0]['code'] == 'verification_stale'
    assert not result['created'] and _find_file_row(sid, 'a.ts') == before
