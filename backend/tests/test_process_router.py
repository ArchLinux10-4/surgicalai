"""Process API routes."""
import os
import sys

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "proc.db")
    db.init_db()
    from routers import processes as processes_router
    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = request.headers.get("X-Test-User", "user-a")
        request.state.is_admin = True
        return await call_next(request)

    app.include_router(processes_router.router, prefix="/api/processes")
    return {"client": TestClient(app), "db": db}


def test_hosted_404(env, monkeypatch):
    import database as db
    monkeypatch.setattr(db, "USE_POSTGRES", True)
    res = env["client"].get("/api/processes/settings")
    assert res.status_code == 404


def test_settings_round_trip(env):
    client = env["client"]
    res = client.get("/api/processes/settings")
    assert res.status_code == 200
    assert res.json()["enabled"] is True
    put = client.put("/api/processes/settings", json={"enabled": False})
    assert put.json()["enabled"] is False