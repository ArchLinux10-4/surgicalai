"""PR1 step 4: Apply and Apply All explain failures and carry the session id."""
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP_HOME = tempfile.mkdtemp(prefix="sai_test_applylog_")
os.environ["HOME"] = _TMP_HOME
os.environ.pop("DATABASE_URL", None)
_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import database  # noqa: E402
importlib.reload(database)
database.init_db()
import debug_events  # noqa: E402

TEXT = "alpha beta gamma\n"
BAD_OPS = [{"find": "alpha beta", "replace": "X"}, {"find": "beta gamma", "replace": "Y"}]


def _change(cid="c1", ops=None):
    return {
        "id": cid,
        "symbol": {"name": "f", "full_path": "f", "start_line": 1, "end_line": 1, "code": TEXT.strip(), "symbol_type": "function"},
        "original_code": TEXT.strip(), "new_code": "X", "diff": "", "description": "d",
        "operations": ops if ops is not None else BAD_OPS,
    }


@pytest.fixture()
def client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routers import surgical
    app = FastAPI()
    app.include_router(surgical.router, prefix="/api/surgical")
    return TestClient(app)


def _events(name, sid):
    debug_events.flush()
    with database.get_db_ctx() as conn:
        rows = conn.execute("SELECT data FROM debug_events WHERE event = ? AND session_id = ?", (name, sid)).fetchall()
    return [json.loads(r["data"]) for r in rows]


def test_apply_all_failure_is_explained_in_the_session_log(client):
    sid = "sess-" + os.urandom(3).hex()
    r = client.post("/api/surgical/apply-all", json={
        "file_path": "x.txt", "file_content": TEXT, "session_id": sid, "changes": [_change()]})
    assert r.status_code == 200
    result, = _events("change_apply_result", sid)
    assert result["applied_count"] == 0 and result["failed_count"] == 1
    failure, = result["failures"]
    assert failure["atomic"] is True and failure["code"] == "anchor_not_found"
    assert failure["reason"].startswith("Operation 2")
    # the editor-level events used to carry no session id, so a session export never had them
    assert _events("apply_all_change_failed", sid)
    assert _events("apply_mode", sid)[0]["source"] == "user_apply"


def test_preview_is_logged_and_marked_as_preview(client):
    sid = "sess-" + os.urandom(3).hex()
    client.post("/api/surgical/apply", json={
        "file_path": "x.txt", "file_content": TEXT, "session_id": sid, "preview_only": True,
        "changes": [_change(ops=[{"find": "alpha", "replace": "A"}])], "change_id": "c1"})
    ev, = _events("change_apply_result", sid)
    assert ev["preview_only"] is True and ev["applied_count"] == 1


def test_recorded_id_short_circuit_is_logged(client):
    sid = "sess-" + os.urandom(3).hex()
    with database.get_db_ctx() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS applied_changes (session_id TEXT NOT NULL, change_id TEXT NOT NULL, "
                     "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (session_id, change_id))")
        conn.execute("INSERT INTO applied_changes (session_id, change_id) VALUES (?, ?)", (sid, "c1"))
        conn.commit()
    r = client.post("/api/surgical/apply", json={
        "file_path": "x.txt", "file_content": TEXT, "session_id": sid, "changes": [_change()], "change_id": "c1"})
    assert r.json()["failed_changes"][0]["code"] == "already_applied"
    ev, = _events("change_apply_result", sid)
    assert ev["error"] == "recorded_ids_short_circuit"
