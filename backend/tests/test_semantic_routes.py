"""GET/POST /api/settings/semantic and the folder-open trigger."""
import os
import subprocess
import sys

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _folder(path):
    path.mkdir()
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    (path / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    return path


class _Tags:
    def __init__(self, names):
        self._names = names

    def json(self):
        return {"models": [{"name": n} for n in self._names]}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(db, "DB_DIR", tmp_path / "state")      # never the real ~/.surgicalai
    db.init_db()

    from routers import repositories as repo_router
    from routers import settings as settings_router
    from services import semantic_index as sx
    from services import semantic_store as store

    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)
    store._cache.clear()
    sx._threads.clear()
    sx._cancel.clear()
    sx._dirty.clear()

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = request.headers.get("X-Test-User", "user-a")
        return await call_next(request)

    app.include_router(settings_router.router, prefix="/api/settings")
    app.include_router(repo_router.router, prefix="/api/repositories")
    started = []
    monkeypatch.setattr(sx, "start_indexing", lambda repo: started.append(repo["id"]) or True)
    return {"client": TestClient(app), "db": db, "tmp": tmp_path, "mp": monkeypatch,
            "sr": settings_router, "sx": sx, "store": store, "started": started}


def _no_ollama(env):
    def down(*a, **k):
        raise ConnectionError("down")
    env["mp"].setattr(env["sr"].httpx, "get", down)


def test_both_routes_are_404_when_hosted(env):
    env["mp"].setattr(env["sr"], "USE_POSTGRES", True)
    assert env["client"].get("/api/settings/semantic").status_code == 404
    assert env["client"].post("/api/settings/semantic", json={"enabled": True}).status_code == 404


def test_status_is_read_only_and_never_starts_ollama(env):
    import services.offline.bundled_ollama as bo
    env["mp"].setattr(bo, "ensure_started", lambda *a, **k: pytest.fail("GET must not start Ollama"))
    _no_ollama(env)
    res = env["client"].get("/api/settings/semantic")
    assert res.status_code == 200
    body = res.json()
    assert body["enabled"] is False
    assert body["ollama_reachable"] is False and body["installed"] is False
    assert body["model"] == "qwen3-embedding:0.6b" and body["size_gb"] == 0.64


def test_status_reports_reachable_and_installed(env):
    env["mp"].setattr(env["sr"].httpx, "get", lambda *a, **k: _Tags(["qwen3-embedding:0.6b"]))
    body = env["client"].get("/api/settings/semantic").json()
    assert body["ollama_reachable"] is True and body["installed"] is True
    env["mp"].setattr(env["sr"].httpx, "get", lambda *a, **k: _Tags(["qwen2.5-coder:7b"]))
    body = env["client"].get("/api/settings/semantic").json()
    assert body["ollama_reachable"] is True and body["installed"] is False


def test_post_toggles_the_setting_starts_ollama_once_and_indexes_open_folders(env):
    import services.offline.bundled_ollama as bo
    _no_ollama(env)
    opened = []
    env["mp"].setattr(bo, "ensure_started", lambda base, **k: opened.append(base) or True)
    folder = _folder(env["tmp"] / "proj")
    repo = env["client"].post("/api/repositories/open", json={"path": str(folder)}).json()
    assert env["started"] == []                              # off: opening a folder started nothing

    res = env["client"].post("/api/settings/semantic", json={"enabled": True})
    assert res.status_code == 200 and res.json()["enabled"] is True
    assert len(opened) == 1                                   # once, on the click
    assert env["started"] == [repo["id"]]
    assert env["client"].get("/api/settings/semantic").json()["enabled"] is True

    res = env["client"].post("/api/settings/semantic", json={"enabled": False})
    assert res.json()["enabled"] is False
    assert len(opened) == 1 and env["started"] == [repo["id"]]


def test_opening_a_folder_starts_indexing_only_when_the_feature_is_on(env):
    from database import set_setting
    first = _folder(env["tmp"] / "a")
    env["client"].post("/api/repositories/open", json={"path": str(first)})
    assert env["started"] == [] and env["sx"]._threads == {}

    set_setting("semantic_search_enabled", "true")
    second = _folder(env["tmp"] / "b")
    opened = env["client"].post("/api/repositories/open", json={"path": str(second)}).json()
    assert env["started"] == [opened["id"]]


def test_opening_a_folder_still_works_if_the_semantic_module_explodes(env):
    from database import set_setting
    set_setting("semantic_search_enabled", "true")
    env["mp"].setattr(env["sx"], "start_indexing", lambda repo: (_ for _ in ()).throw(RuntimeError("boom")))
    folder = _folder(env["tmp"] / "c")
    res = env["client"].post("/api/repositories/open", json={"path": str(folder)})
    assert res.status_code == 200 and res.json()["name"] == "c"


def test_status_lists_only_the_users_folders_and_never_creates_databases(env):
    folder = _folder(env["tmp"] / "d")
    repo = env["client"].post("/api/repositories/open", json={"path": str(folder)}).json()
    _no_ollama(env)
    body = env["client"].get("/api/settings/semantic").json()
    assert [r["id"] for r in body["repos"]] == [repo["id"]]
    assert body["repos"][0] == {"id": repo["id"], "name": "d", "state": "none",
                                "indexed": 0, "todo": 0, "chunks": 0}
    assert not env["store"].db_path(repo["id"]).exists()
    other = env["client"].get("/api/settings/semantic", headers={"X-Test-User": "user-b"}).json()
    assert other["repos"] == []


def test_status_reads_progress_from_the_index(env):
    folder = _folder(env["tmp"] / "e")
    repo = env["client"].post("/api/repositories/open", json={"path": str(folder)}).json()
    store = env["store"]
    conn = store.connect(repo["id"])
    store.replace_file(conn, "app.py", 1.0, 1, [(1, 2, "f", "function", "d1", store.encode([1.0, 0.0]))])
    store.meta_set(conn, "state", "indexing")
    store.meta_set(conn, "todo", 5)
    conn.commit()
    conn.close()
    _no_ollama(env)
    row = env["client"].get("/api/settings/semantic").json()["repos"][0]
    assert row["state"] == "indexing" and row["indexed"] == 1 and row["todo"] == 5 and row["chunks"] == 1


def test_status_skips_a_folder_that_is_gone(env):
    import shutil
    folder = _folder(env["tmp"] / "f")
    env["client"].post("/api/repositories/open", json={"path": str(folder)})
    shutil.rmtree(folder)
    _no_ollama(env)
    assert env["client"].get("/api/settings/semantic").json()["repos"] == []
