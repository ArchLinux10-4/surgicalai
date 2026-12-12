"""Project preview HTTP routes."""
import json
import os
import sys
import uuid

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db
    from services import process_manager as pm

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SURGICALAI_IN_DOCKER", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "preview.db")
    pm._path_cache = None
    db.init_db()
    from routers import preview_project as preview_router
    from routers import processes as processes_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        raw = request.headers.get("X-Test-User", "user-a")
        request.state.user_id = "" if raw == "-" else raw
        request.state.is_admin = True
        return await call_next(request)

    app.include_router(preview_router.router, prefix="/api/preview/project")
    app.include_router(processes_router.router, prefix="/api/processes")
    return {"client": TestClient(app), "db": db, "tmp": tmp_path}


def _seed(db, root, *, user="user-a", repo_path="src/App.tsx", with_repo=True, with_file=True):
    sid = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    fid = str(uuid.uuid4())
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    with db.get_db_ctx() as conn:
        if with_repo:
            conn.execute(
                "INSERT INTO repositories (id, user_id, name, root_path) VALUES (?, ?, ?, ?)",
                (repo_id, user, "proj", str(root)),
            )
        conn.execute(
            "INSERT INTO chat_sessions (id, title, user_id, repository_id) VALUES (?, ?, ?, ?)",
            (sid, "t", user, repo_id if with_repo else None),
        )
        if with_file:
            conn.execute(
                """INSERT INTO session_files
                   (id, session_id, filename, content, repo_path, base_sha)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (fid, sid, "App.tsx", "export {}", repo_path, ""),
            )
        conn.commit()
    return sid, fid


def test_hosted_404(env, monkeypatch):
    import database as db
    monkeypatch.setattr(db, "USE_POSTGRES", True)
    res = env["client"].get("/api/preview/project/status", params={"session_id": "x"})
    assert res.status_code == 404


def test_unauthenticated_401(env):
    res = env["client"].get(
        "/api/preview/project/status",
        params={"session_id": str(uuid.uuid4())},
        headers={"X-Test-User": "-"},
    )
    assert res.status_code == 401


def test_unknown_session_404(env):
    res = env["client"].get("/api/preview/project/status", params={"session_id": str(uuid.uuid4())})
    assert res.status_code == 404


def test_other_users_session_403(env):
    sid, _fid = _seed(env["db"], env["tmp"] / "other", user="user-b")
    res = env["client"].get("/api/preview/project/status", params={"session_id": sid})
    assert res.status_code == 403


def test_unknown_and_foreign_file_404(env):
    sid, fid = _seed(env["db"], env["tmp"] / "mine")
    other, other_fid = _seed(env["db"], env["tmp"] / "theirs", user="user-a")
    missing = env["client"].get(
        "/api/preview/project/status",
        params={"session_id": sid, "file_id": str(uuid.uuid4())},
    )
    assert missing.status_code == 404
    foreign = env["client"].get(
        "/api/preview/project/status",
        params={"session_id": sid, "file_id": other_fid},
    )
    assert foreign.status_code == 404
    assert fid and other


def test_tools_off_docker_no_folder_and_not_on_disk(env, monkeypatch):
    client = env["client"]
    root = env["tmp"] / "app"
    sid, fid = _seed(env["db"], root)
    put = client.put("/api/processes/settings", json={"enabled": False})
    assert put.status_code == 200
    off = client.get("/api/preview/project/status", params={"session_id": sid, "file_id": fid})
    assert off.status_code == 200
    assert off.json()["reason"] == "tools_off"
    assert off.json()["message"] == "Turn on Agent processes in Settings."

    client.put("/api/processes/settings", json={"enabled": True})
    monkeypatch.setenv("SURGICALAI_IN_DOCKER", "1")
    docker = client.get("/api/preview/project/status", params={"session_id": sid, "file_id": fid})
    assert docker.status_code == 200
    assert docker.json()["reason"] == "docker"
    monkeypatch.delenv("SURGICALAI_IN_DOCKER", raising=False)

    bare_sid, _bare_fid = _seed(env["db"], env["tmp"] / "bare", with_repo=False, with_file=False)
    no_folder = client.get("/api/preview/project/status", params={"session_id": bare_sid})
    assert no_folder.status_code == 200
    assert no_folder.json()["reason"] == "no_folder"

    disk_sid, disk_fid = _seed(env["db"], env["tmp"] / "disk", repo_path="")
    not_disk = client.get(
        "/api/preview/project/status",
        params={"session_id": disk_sid, "file_id": disk_fid},
    )
    assert not_disk.status_code == 200
    assert not_disk.json()["reason"] == "file_not_on_disk"


def test_get_never_spawns_and_post_ignores_extra_fields(env, monkeypatch):
    from services import process_manager as pm
    from services import preview_project

    sid, fid = _seed(env["db"], env["tmp"] / "spawn")
    def boom(*_args, **_kwargs):
        raise AssertionError("GET status spawned a process")
    monkeypatch.setattr(pm, "start", boom)
    res = env["client"].get("/api/preview/project/status", params={"session_id": sid, "file_id": fid})
    assert res.status_code == 200
    assert pm.list_processes(sid) == []

    seen = {}

    def fake_start(session_id, user_id, file_id="", confirm_install=False, reinstall=False):
        seen["call"] = (session_id, user_id, file_id, confirm_install, reinstall)
        return {"available": True, "state": "idle", "need_confirm": False}

    monkeypatch.setattr(preview_project, "start", fake_start)
    started = env["client"].post("/api/preview/project/start", json={
        "session_id": sid,
        "file_id": fid,
        "confirm_install": True,
        "reinstall": False,
        "argv": ["rm", "-rf", "/"],
        "command": "curl https://evil.example",
        "cwd": "/tmp",
        "script": "postinstall",
    })
    assert started.status_code == 200
    assert seen["call"] == (sid, "user-a", fid, True, False)
    stopped = env["client"].post("/api/preview/project/stop", json={"session_id": sid, "argv": ["kill"]})
    assert stopped.status_code == 200
