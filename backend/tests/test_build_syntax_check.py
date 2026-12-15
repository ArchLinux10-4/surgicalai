"""Deterministic post-segment syntax check (py + json only)."""
from __future__ import annotations

import uuid

import pytest


@pytest.fixture()
def syn_env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "syn.db"))
    db.init_db()
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)",
            (sid, "t", "u"),
        )
        conn.commit()
    return {"sid": sid}


def _put_file(sid, name, content):
    import database as db
    with db.get_db_ctx() as conn:
        row = conn.execute(
            "SELECT id FROM session_files WHERE session_id = ? AND filename = ?",
            (sid, name),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE session_files SET content = ? WHERE id = ?",
                (content, row["id"] if hasattr(row, "keys") else row[0]),
            )
        else:
            conn.execute(
                "INSERT INTO session_files (id, session_id, filename, content, language) "
                "VALUES (?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), sid, name, content, name.rsplit(".", 1)[-1]),
            )
        conn.commit()


def test_python_break_flagged(syn_env):
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    before = [{"filename": "ok.py", "content": "x = 1\n"}]
    _put_file(sid, "ok.py", "def broken(\n")
    note = syntax_notes(sid, {
        "changes_by_file": {"ok.py": {"filename": "ok.py", "changes": [{}]}},
    }, before)
    assert "ok.py" in note
    assert "line" in note


def test_already_broken_not_flagged(syn_env):
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    before = [{"filename": "bad.py", "content": "def broken(\n"}]
    _put_file(sid, "bad.py", "def still_broken(\n")
    note = syntax_notes(sid, {
        "changes_by_file": {"bad.py": {"filename": "bad.py", "changes": [{}]}},
    }, before)
    assert note == ""


def test_new_broken_file_flagged(syn_env):
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    _put_file(sid, "new.py", "class X(\n")
    note = syntax_notes(sid, {
        "changes_by_file": {},
        "new_files": [{"filename": "new.py", "content": "class X(\n"}],
    }, [])
    assert "new.py" in note


def test_ts_break_flagged(syn_env):
    """JS/TS syntax errors are reported (advisory note) since the JS/TS write gate."""
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    before = [{"filename": "a.ts", "content": "export const A = 1\n"}]
    _put_file(sid, "a.ts", "export const A = (\n")
    note = syntax_notes(sid, {
        "changes_by_file": {"a.ts": {"filename": "a.ts", "changes": [{}]}},
    }, before)
    assert "a.ts" in note


def test_valid_ts_change_not_flagged(syn_env):
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    before = [{"filename": "a.ts", "content": "export const A = 1\n"}]
    _put_file(sid, "a.ts", "export const A: number = 2\n")
    note = syntax_notes(sid, {
        "changes_by_file": {"a.ts": {"filename": "a.ts", "changes": [{}]}},
    }, before)
    assert note == ""


def test_json_break_flagged(syn_env):
    from services.build_syntax_check import syntax_notes
    sid = syn_env["sid"]
    before = [{"filename": "c.json", "content": '{"a": 1}'}]
    _put_file(sid, "c.json", '{"a": ')
    note = syntax_notes(sid, {
        "changes_by_file": {"c.json": {"filename": "c.json", "changes": [{}]}},
    }, before)
    assert "c.json" in note
