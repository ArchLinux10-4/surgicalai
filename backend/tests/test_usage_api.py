"""HTTP-level tests for the cost endpoint and admin usage routes."""
from __future__ import annotations

import os
import queue
import sys
import threading
import uuid

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db
    import services.usage_meter as um

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("USAGE_TRACKING", "1")
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "api.db"))
    db.init_db()
    monkeypatch.setattr(um, "_SPILL_PATH", tmp_path / "spill.jsonl")
    monkeypatch.setattr(um, "_BATCH_WAIT_S", 0.05)
    um._shutdown.clear()
    um._event_queue = queue.Queue(maxsize=100)
    um._worker = threading.Thread(target=um._worker_loop, daemon=True)
    um._worker.start()

    from routers import chat as chat_router
    from routers import usage as usage_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = request.headers.get("X-Test-User", "user-a")
        request.state.username = request.state.user_id
        request.state.is_admin = request.headers.get("X-Test-Admin", "") == "1"
        return await call_next(request)

    app.include_router(chat_router.router, prefix="/api/chat")
    app.include_router(usage_router.router, prefix="/api/usage")
    yield {"client": TestClient(app), "db": db, "um": um}
    um.shutdown()


def _session(db, user_id):
    sid = str(uuid.uuid4())
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (sid, "t", user_id))
        conn.commit()
    return sid


def _record(um, sid, model, inp, out, *, purpose="chat", estimated=0, provider="openai"):
    from services.usage_context import UsageCtx

    um.record({"provider": provider, "model": model, "input_tokens": inp, "output_tokens": out,
               "estimated": estimated, "status": "ok"},
              UsageCtx(session_id=sid, user_id="user-a", turn_id="t", purpose=purpose))


def test_cost_aggregates_by_model_and_purpose(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "gpt-4.1", 1_000_000, 0)            # $2.00 at 2/M input
    _record(um, sid, "gpt-4.1", 0, 1_000_000, purpose="qa")  # $8.00 at 8/M output
    _record(um, sid, "claude-sonnet-5", 1_000_000, 0, provider="anthropic", estimated=1)
    r = client.get(f"/api/chat/sessions/{sid}/cost", headers={"X-Test-User": "user-a"})
    assert r.status_code == 200
    j = r.json()
    assert j["calls"] == 3 and j["estimated"] is True and j["unpriced_calls"] == 0
    models = {m["model"]: m for m in j["by_model"]}
    assert models["gpt-4.1"]["calls"] == 2
    assert models["gpt-4.1"]["input_tokens"] == 1_000_000 and models["gpt-4.1"]["output_tokens"] == 1_000_000
    assert float(j["total_usd"]) == pytest.approx(sum(float(m["cost_usd"]) for m in j["by_model"]), abs=1e-3)
    assert {p["purpose"] for p in j["by_purpose"]} == {"chat", "qa"}


def test_cost_for_empty_session_is_zero_and_not_free(env):
    db, client = env["db"], env["client"]
    sid = _session(db, "user-a")
    j = client.get(f"/api/chat/sessions/{sid}/cost", headers={"X-Test-User": "user-a"}).json()
    assert j["calls"] == 0 and float(j["total_usd"]) == 0 and j["only_free"] is False


def test_ollama_only_session_is_reported_free(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "ollama:qwen2.5-coder:7b", 500, 500, provider="ollama")
    j = client.get(f"/api/chat/sessions/{sid}/cost", headers={"X-Test-User": "user-a"}).json()
    assert j["only_free"] is True and float(j["total_usd"]) == 0


def test_unpriced_calls_are_counted_not_hidden(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "model-nobody-priced", 100, 100)
    j = client.get(f"/api/chat/sessions/{sid}/cost", headers={"X-Test-User": "user-a"}).json()
    assert j["unpriced_calls"] == 1 and j["calls"] == 1


def test_other_users_cannot_read_a_sessions_cost(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "gpt-4.1", 10, 10)
    r = client.get(f"/api/chat/sessions/{sid}/cost", headers={"X-Test-User": "attacker"})
    assert r.status_code in (403, 404)


def test_session_delete_keeps_ledger_rows(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "gpt-4.1", 10, 10)
    um.flush(3.0)
    assert client.delete(f"/api/chat/sessions/{sid}", headers={"X-Test-User": "user-a"}).status_code == 200
    with db.get_db_ctx() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM llm_usage_events WHERE session_id = ?", (sid,)).fetchone()["c"]
    assert n == 1  # spend history is retained by design


def test_admin_routes_require_admin(env):
    client = env["client"]
    for method, path in (("get", "/api/usage/diagnostics"), ("post", "/api/usage/reprice"),
                         ("get", "/api/usage/export")):
        assert getattr(client, method)(path).status_code == 403
        assert getattr(client, method)(path, headers={"X-Test-Admin": "1"}).status_code == 200


def test_diagnostics_reports_counts_and_flags(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    _record(um, sid, "gpt-4.1", 5, 5, estimated=1)
    _record(um, sid, "model-nobody-priced", 5, 5)
    um.record({"provider": "openai", "model": "gpt-4.1", "input_tokens": 1, "output_tokens": 1}, None)
    um.flush(3.0)
    j = client.get("/api/usage/diagnostics", headers={"X-Test-Admin": "1"}).json()
    assert j["estimated_rows"] == 1 and j["unpriced_rows"] == 1 and j["unattributed_rows"] == 1
    for k in ("installed", "queue_depth", "spill_bytes", "price_version", "tracking_enabled"):
        assert k in j


def test_export_csv_has_provider_request_id_for_audit(env):
    db, um, client = env["db"], env["um"], env["client"]
    sid = _session(db, "user-a")
    um.record({"provider": "anthropic", "model": "claude-sonnet-5", "input_tokens": 3, "output_tokens": 4,
               "provider_request_id": "msg_abc"},
              __import__("services.usage_context", fromlist=["UsageCtx"]).UsageCtx(sid, "user-a", "t", "chat"))
    r = client.get(f"/api/usage/export?session_id={sid}", headers={"X-Test-Admin": "1"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    header, row = r.text.strip().splitlines()[:2]
    assert "provider_request_id" in header and "msg_abc" in row
