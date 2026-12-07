"""Upgrading schema must not destroy existing rows (mac app updates)."""
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

SCRIPT = r"""
import os
import sqlite3
import uuid
from pathlib import Path

state = os.environ["SURGICALAI_STATE_DIR"]
os.environ["DATABASE_URL"] = ""

from database import init_db, DB_PATH

init_db()
conn = sqlite3.connect(str(DB_PATH))
cur = conn.cursor()

user_id = str(uuid.uuid4())
session_id = str(uuid.uuid4())
file_id = str(uuid.uuid4())
cur.execute(
    "INSERT INTO users (id, username, hashed_password, is_admin) VALUES (?, ?, ?, 1)",
    (user_id, "upd", "hash"),
)
cur.execute(
    "INSERT INTO settings (key, value) VALUES ('theme', 'light') "
    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
)
cur.execute(
    "INSERT INTO chat_sessions (id, title, model, user_id) VALUES (?, ?, ?, ?)",
    (session_id, "t", "gpt-4.1", user_id),
)
cur.execute(
    "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
    (str(uuid.uuid4()), session_id, "user", "hello"),
)
cur.execute(
    "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
    (str(uuid.uuid4()), session_id, "assistant", "hi"),
)
cols = [r[1] for r in cur.execute("PRAGMA table_info(session_files)").fetchall()]
if "base_sha" not in cols:
    raise SystemExit("expected base_sha column")
cur.execute(
    "INSERT INTO session_files (id, session_id, filename, content, base_sha) VALUES (?, ?, ?, ?, ?)",
    (file_id, session_id, "app.py", "print(1)", "abc"),
)
conn.commit()

snap = {
    "users": cur.execute("SELECT username, hashed_password, is_admin FROM users").fetchall(),
    "settings": cur.execute("SELECT key, value FROM settings WHERE key='theme'").fetchall(),
    "sessions": cur.execute("SELECT title, model FROM chat_sessions").fetchall(),
    "messages": sorted(cur.execute("SELECT role, content FROM chat_messages").fetchall()),
    "files": cur.execute("SELECT filename, content FROM session_files").fetchall(),
}

# mimic an older app that predates base_sha
cur.execute("ALTER TABLE session_files DROP COLUMN base_sha")
conn.commit()
conn.close()

init_db()
conn = sqlite3.connect(str(DB_PATH))
cur = conn.cursor()
cols2 = [r[1] for r in cur.execute("PRAGMA table_info(session_files)").fetchall()]
if "base_sha" not in cols2:
    raise SystemExit("base_sha not restored after init_db")

after = {
    "users": cur.execute("SELECT username, hashed_password, is_admin FROM users").fetchall(),
    "settings": cur.execute("SELECT key, value FROM settings WHERE key='theme'").fetchall(),
    "sessions": cur.execute("SELECT title, model FROM chat_sessions").fetchall(),
    "messages": sorted(cur.execute("SELECT role, content FROM chat_messages").fetchall()),
    "files": cur.execute("SELECT filename, content FROM session_files").fetchall(),
}
conn.close()

if snap["users"] != after["users"]:
    raise SystemExit(f"users changed: {snap['users']!r} -> {after['users']!r}")
if snap["settings"] != after["settings"]:
    raise SystemExit(f"settings changed")
if snap["sessions"] != after["sessions"]:
    raise SystemExit(f"sessions changed")
if snap["messages"] != after["messages"]:
    raise SystemExit(f"messages changed")
if snap["files"] != after["files"]:
    raise SystemExit(f"files changed")
print("ok")
"""


def test_init_db_preserves_rows_across_column_migration():
    with tempfile.TemporaryDirectory() as state_dir:
        env = {**os.environ, "SURGICALAI_STATE_DIR": state_dir}
        env.pop("DATABASE_URL", None)
        out = subprocess.run(
            [sys.executable, "-c", SCRIPT],
            cwd=str(BACKEND),
            env=env,
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr or out.stdout
        assert "ok" in out.stdout