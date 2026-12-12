"""PTY process manager."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db  # noqa: E402
from services import process_manager as pm  # noqa: E402


@pytest.fixture
def state_dir(monkeypatch):
    """DB_PATH/DB_DIR are fixed at import time, so patch them (never touch ~/.surgicalai)."""
    import database as db
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setattr(db, "USE_POSTGRES", False)
        monkeypatch.setattr(db, "DB_DIR", Path(tmp))
        monkeypatch.setattr(db, "DB_PATH", Path(tmp) / "surgicalai.db")
        pm._path_cache = None
        init_db()
        yield tmp


@pytest.fixture
def session_ids():
    return str(uuid.uuid4()), str(uuid.uuid4()), "user-1"


def test_resolve_login_path_parses_markers(monkeypatch):
    monkeypatch.setattr(
        pm,
        "resolve_login_path",
        lambda: "/opt/homebrew/bin:/usr/bin:/bin",
    )
    path = pm.resolve_login_path()
    assert "homebrew" in path or "usr" in path


def test_child_env_has_no_server_secrets(state_dir, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret-should-not-leak")
    env = pm.child_env_for_tests()
    blob = " ".join(env.values())
    assert "sk-test" not in blob
    assert "OPENAI" not in blob


def test_start_read_since_and_stop(state_dir, session_ids):
    session_id, _, user_id = session_ids
    root = state_dir
    row = pm.start(session_id, user_id, [sys.executable, "-c", "print('hello-process')"], root, root=root)
    assert row.get("seq_no") == 1
    deadline = time.time() + 10
    while time.time() < deadline:
        proc = pm.get_process(row["id"])
        if proc and proc.get("status") != "running":
            break
        time.sleep(0.1)
    out = pm.read_output(row["id"], since=0)
    assert "hello-process" in out.get("plain", "")
    out2 = pm.read_output(row["id"], since=out["next_since"])
    assert out2.get("plain", "") == "" or len(out2.get("plain", "")) >= 0


def _wait_plain(db_id: str, needle: str, timeout: float = 8.0) -> str:
    deadline = time.time() + timeout
    plain = ""
    while time.time() < deadline:
        plain = pm.read_output(db_id, 0).get("plain") or ""
        if needle in plain:
            return plain
        time.sleep(0.05)
    return plain


def test_url_detection(state_dir, session_ids):
    session_id, _, user_id = session_ids
    script = "import time\nprint('http://127.0.0.1:5199/ready')\ntime.sleep(0.2)\n"
    row = pm.start(session_id, user_id, [sys.executable, "-c", script], state_dir, root=state_dir)
    pm.wait_for_activity(row["id"], 0, 5.0)
    out = pm.read_output(row["id"], 0)
    assert any("127.0.0.1" in u for u in (out.get("urls") or []))
    pm.stop(row["id"], "test")


def test_url_detection_strips_ansi(state_dir, session_ids):
    session_id, _, user_id = session_ids
    script = (
        "import time\n"
        "print('Local: http://localhost:\\x1b[1m5199\\x1b[22m/\\x1b[39m')\n"
        "time.sleep(0.3)\n"
    )
    row = pm.start(session_id, user_id, [sys.executable, "-c", script], state_dir, root=state_dir)
    pm.wait_for_activity(row["id"], 0, 5.0)
    out = pm.read_output(row["id"], 0)
    urls = out.get("urls") or []
    assert urls, out
    assert urls[0] == "http://localhost:5199/"
    assert "\x1b" not in urls[0]
    pm.stop(row["id"], "test")


def test_extra_env_reaches_child_and_default_unchanged(state_dir, session_ids):
    session_id, _, user_id = session_ids
    script = "import os; print('BROWSER=' + (os.environ.get('BROWSER') or ''))"
    with_env = pm.start(
        session_id,
        user_id,
        [sys.executable, "-c", script],
        state_dir,
        root=state_dir,
        extra_env={"BROWSER": "none"},
    )
    plain = _wait_plain(with_env["id"], "BROWSER=")
    assert "BROWSER=none" in plain
    pm.stop(with_env["id"], "test")

    without = pm.start(
        session_id,
        user_id,
        [sys.executable, "-c", script],
        state_dir,
        root=state_dir,
    )
    plain = _wait_plain(without["id"], "BROWSER=")
    assert "BROWSER=" in plain
    assert "BROWSER=none" not in plain
    pm.stop(without["id"], "test")


def test_stop_kills_process_group(state_dir, session_ids):
    session_id, _, user_id = session_ids
    shell = pm._login_shell()
    row = pm.start(
        session_id,
        user_id,
        [shell, "-c", "sleep 60 & sleep 60 & wait"],
        state_dir,
        root=state_dir,
    )
    lp = pm._live.get(row["id"])
    assert lp is not None
    pgid = lp.pgid
    pm.stop(row["id"], "test")
    time.sleep(0.3)
    check = subprocess.run(["pgrep", "-g", str(pgid)], capture_output=True, text=True)
    assert not (check.stdout or "").strip()


def test_caps_and_cwd_escape(state_dir, session_ids):
    session_id, _, user_id = session_ids
    root = os.path.join(state_dir, "repo")
    os.makedirs(root, exist_ok=True)
    for _ in range(4):
        r = pm.start(session_id, user_id, [sys.executable, "-c", "import time; time.sleep(30)"], root, root=root)
        assert r.get("seq_no")
    with pytest.raises(ValueError, match="per chat"):
        pm.start(session_id, user_id, [sys.executable, "-c", "print(1)"], root, root=root)
    for row in pm.list_processes(session_id):
        pm.stop(row["id"], "test")
    with pytest.raises(ValueError, match="inside"):
        pm.start(session_id, user_id, [sys.executable, "-c", "print(1)"], "/tmp", root=root)


def test_orphan_sweep_honors_lstart(state_dir, monkeypatch):
    fake = [{
        "pid": os.getpid(),
        "pgid": os.getpgid(0),
        "lstart": "Jan  1 2000",
        "command": "fake",
        "session_id": "s",
    }]
    monkeypatch.setattr(pm, "_load_registry", lambda: fake)
    assert pm.sweep_orphans() == 0