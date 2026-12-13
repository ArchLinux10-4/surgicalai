"""Regression tests for the Plan -> Agent build fixes (stress test, Dec 2026).

Each test pins one behavior that failed against the real packaged backend.
"""
import asyncio
import json
import types

import pytest

import database as db
from routers.chat import _eval_task_result, _extract_edit_summary
from services.qa_notes import merge_qa_notes


# ── QA heal reaches the card (diff-first early card vs final code) ──────────
def _early_result():
    return {
        "changes_by_file": {"backend/main.py": {"changes": [
            {"id": "c1", "new_code": "response = call_next(request)", "diff": "old", "operations": [], "qa_result": None},
            {"id": "c2", "new_code": "keep", "diff": "keep", "operations": [], "qa_result": None},
        ]}},
        "new_files": [], "qa_status": "pending",
    }


def test_merge_qa_notes_applies_healed_change_over_the_early_card():
    notes = [
        {"change_id": "c1", "level": "safe", "qa_result": {"verdict": "safe", "qa_score": 9},
         "healed_change": {"new_code": "response = await call_next(request)", "diff": "healed", "operations": [{"find": "a", "replace": "b"}]}},
        {"change_id": "c2", "level": "safe", "qa_result": {"verdict": "safe", "qa_score": 9}},
    ]
    out = merge_qa_notes(_early_result(), notes, [])
    c1, c2 = out["changes_by_file"]["backend/main.py"]["changes"]
    assert c1["new_code"] == "response = await call_next(request)"
    assert c1["diff"] == "healed" and c1["operations"] == [{"find": "a", "replace": "b"}]
    assert c1["qa_result"]["qa_score"] == 9
    assert c2["new_code"] == "keep"
    assert "qa_status" not in out


def test_merge_qa_notes_without_heal_leaves_code_alone():
    notes = [{"change_id": "c1", "level": "safe", "qa_result": {"verdict": "safe", "qa_score": 9}}]
    out = merge_qa_notes(_early_result(), notes, [])
    assert out["changes_by_file"]["backend/main.py"]["changes"][0]["new_code"] == "response = call_next(request)"


# ── Agent tasks that only create files still get a score and verdict ────────
def test_eval_task_result_counts_new_files():
    parsed = {"changes_by_file": {}, "new_files": [
        {"filename": "a.py", "qa_result": {"verdict": "safe", "qa_score": 9}},
        {"filename": "b.py", "qa_result": {"verdict": "warning", "qa_score": 6}},
    ]}
    assert _eval_task_result(parsed) == (6, "warning")


def test_eval_task_result_blocked_new_file_blocks_the_task():
    parsed = {"changes_by_file": {}, "new_files": [{"filename": "a.py", "qa_result": {"verdict": "blocked", "qa_score": 2}}]}
    assert _eval_task_result(parsed) == (2, "blocked")


def test_edit_summary_lists_new_files():
    assert "backend/x.py (new file)" in _extract_edit_summary({"changes_by_file": {}, "new_files": [{"filename": "backend/x.py"}]})


# ── Planner receives the saved plan ─────────────────────────────────────────
class _FakeMessages:
    def __init__(self, sink):
        self.sink = sink

    async def create(self, **kw):
        self.sink.update(kw)
        block = types.SimpleNamespace(type="text", text=json.dumps({"preamble": "p", "tasks": [{"title": "t", "detail": "d", "kind": "code"}]}))
        return types.SimpleNamespace(content=[block], stop_reason="end_turn", usage=types.SimpleNamespace(output_tokens=1))


def _run_plan(monkeypatch, **kw):
    import anthropic
    import services.task_planner as tp
    sink = {}
    monkeypatch.setattr(tp, "_get_anthropic_key", lambda uid: "sk-test")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda api_key=None: types.SimpleNamespace(messages=_FakeMessages(sink)))
    asyncio.run(tp.plan_tasks("Build the plan we just made.", [], "u", **kw))
    return sink


def test_planner_gets_saved_plan_and_build_rules(monkeypatch):
    sent = _run_plan(monkeypatch, plan_context="## Steps\n1. backend/middleware/request_id.py (new)")
    assert "backend/middleware/request_id.py (new)" in sent["messages"][0]["content"]
    assert "Saved plan:" in sent["messages"][0]["content"]
    assert "authoritative spec" in sent["system"]


def test_planner_without_plan_context_is_unchanged(monkeypatch):
    import services.task_planner as tp
    sent = _run_plan(monkeypatch)
    assert "Saved plan:" not in sent["messages"][0]["content"]
    assert sent["system"] == tp._PLANNER_SYSTEM


# ── Isolated DB + app (same wiring as tests/test_repositories.py) ───────────
@pytest.fixture()
def env(monkeypatch, tmp_path):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init_db()
    from routers import chat as chat_router
    from routers import repositories as repo_router
    from routers import session_files as sf_router

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = "user-a"
        request.state.is_admin = True
        return await call_next(request)

    app.include_router(chat_router.router, prefix="/api/chat")
    app.include_router(sf_router.router, prefix="/api/chat")
    app.include_router(repo_router.router, prefix="/api/repositories")
    return {"client": TestClient(app), "tmp": tmp_path}


def _git_repo(path):
    import subprocess
    path.mkdir()
    for args in (("init",), ("config", "user.email", "t@e.com"), ("config", "user.name", "T")):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    (path / "app.py").write_text("print('one')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "i"], cwd=path, check=True, capture_output=True)
    return path


def _open_session(env, name):
    client = env["client"]
    folder = _git_repo(env["tmp"] / name)
    opened = client.post("/api/repositories/open", json={"path": str(folder)}).json()
    sid = client.post("/api/chat/sessions", json={"title": name, "repository_id": opened["id"]}).json()["id"]
    return client, folder, sid


# ── AI-created files reach the open folder ──────────────────────────────────
def test_created_file_is_bound_to_the_open_folder_and_applied(env):
    from services.repo_apply import apply_files
    client, folder, sid = _open_session(env, "createdrepo")
    for name in ("pkg/new_mod.py", "../escape.py", "/abs_escape.py"):
        r = client.post(f"/api/chat/{sid}/files", json={"filename": name, "content": "X = 1\n", "origin": "created"})
        assert r.status_code == 200, r.text
    rows = {f["filename"]: f for f in client.get(f"/api/chat/{sid}/files").json()}
    assert rows["pkg/new_mod.py"]["repo_path"] == "pkg/new_mod.py"
    assert rows["pkg/new_mod.py"]["disk_state"] == "pending"
    assert not rows["../escape.py"]["repo_path"]
    assert not rows["/abs_escape.py"]["repo_path"]
    result = apply_files(sid, "user-a", None, force=False)
    assert [a["filename"] for a in result["applied"]] == ["pkg/new_mod.py"]
    assert (folder / "pkg" / "new_mod.py").read_text(encoding="utf-8") == "X = 1\n"
    assert not (folder.parent / "escape.py").exists()
    assert not (folder / "abs_escape.py").exists()


def test_plain_upload_is_not_bound_to_disk(env):
    client, _folder, sid = _open_session(env, "uploadrepo")
    client.post(f"/api/chat/{sid}/files", json={"filename": "loose.py", "content": "x\n"})
    rows = {f["filename"]: f for f in client.get(f"/api/chat/{sid}/files").json()}
    assert not rows["loose.py"]["repo_path"]


# ── Memory rewrite is never saved when truncated, and has room to finish ────
def _memory_row(uid):
    with db.get_db_ctx() as conn:
        return conn.execute("SELECT content FROM user_memory WHERE user_id = ?", (uid,)).fetchone()


def _run_memory(monkeypatch, stop_reason):
    import anthropic
    import routers.chat as chat
    import services.user_memory as um
    seen = {}

    class _M:
        async def create(self, **kw):
            seen.update(kw)
            block = types.SimpleNamespace(type="text", text="- complete bullet")
            return types.SimpleNamespace(stop_reason=stop_reason, content=[block])

    monkeypatch.setattr(chat, "_resolve_chat_key", lambda uid, prov: "sk-test" if prov == "anthropic" else "")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda api_key=None: types.SimpleNamespace(messages=_M()))
    asyncio.run(um._extract_and_save("u-mem", "s1", "hello", "world"))
    return seen, um


def test_memory_keeps_previous_text_when_rewrite_is_truncated(env, monkeypatch):
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO user_memory (user_id, content, enabled) VALUES ('u-mem', '- old', 1)")
        conn.commit()
    seen, um = _run_memory(monkeypatch, "max_tokens")
    assert seen["max_tokens"] == um._MEMORY_MAX_TOKENS and um._MEMORY_MAX_TOKENS >= 3000
    assert _memory_row("u-mem")["content"] == "- old"


def test_memory_saves_complete_rewrite(env, monkeypatch):
    with db.get_db_ctx() as conn:
        conn.execute("INSERT INTO user_memory (user_id, content, enabled) VALUES ('u-mem', '- old', 1)")
        conn.commit()
    _run_memory(monkeypatch, "end_turn")
    assert _memory_row("u-mem")["content"] == "- complete bullet"


# ── DB live-connection counter is exact for raw and context-managed closes ──
def test_db_live_count_tracks_raw_close_ctx_close_and_double_close(env):
    base = db._open_conn_count
    raw = db.get_db()
    assert db._open_conn_count == base + 1
    with db.get_db_ctx():
        assert db._open_conn_count == base + 2
    assert db._open_conn_count == base + 1
    raw.close()
    raw.close()  # idempotent
    assert db._open_conn_count == base
    with pytest.raises(ValueError):
        with db.get_db_ctx():
            raise ValueError("boom")
    assert db._open_conn_count == base


# ── Both runners treat "only created files" as real work, not no_edits ──────
def test_parsed_has_edits_counts_edits_and_new_files():
    from routers.chat import _parsed_has_edits
    assert _parsed_has_edits({"changes_by_file": {"a.py": {"changes": [{"id": "c"}]}}}) is True
    assert _parsed_has_edits({"changes_by_file": {}, "new_files": [{"filename": "a.py"}]}) is True
    assert _parsed_has_edits({"changes_by_file": {"a.py": {"changes": []}}, "new_files": []}) is False
    assert _parsed_has_edits({}) is False
    assert _parsed_has_edits(None) is False


def test_server_runner_uses_the_shared_has_edits_check():
    import inspect
    import services.task_runner as tr
    src = inspect.getsource(tr)
    assert "has_edits = _parsed_has_edits(parsed)\n        if is_answer:\n            verdict = \"skipped\"" in src


# ── The agent is told which edited/created files are really on disk ─────────
def test_environment_block_reports_applied_staged_and_changed_files(env):
    from services.environment_context import environment_block
    from services.repo_apply import apply_files
    client, folder, sid = _open_session(env, "statusrepo")
    assert "File status" not in environment_block(None, sid)  # nothing edited yet: prompt unchanged

    def make(name):
        r = client.post(f"/api/chat/{sid}/files", json={"filename": name, "content": "X = 1\n", "origin": "created"})
        assert r.status_code == 200, r.text

    make("pkg/saved.py")
    make("pkg/changed.py")
    apply_files(sid, "user-a", None, force=False)
    make("pkg/staged.py")
    (folder / "pkg" / "changed.py").write_text("X = 2\n", encoding="utf-8")  # edited on disk afterwards

    lines = {l.split(":", 1)[0]: l.split(":", 1)[1] for l in environment_block(None, sid).splitlines() if ": " in l}
    applied = next(v for k, v in lines.items() if k.startswith("Applied to disk"))
    staged = next(v for k, v in lines.items() if k.startswith("Staged in the chat, not applied"))
    changed = next(v for k, v in lines.items() if k.startswith("Changed on disk since"))
    assert "pkg/saved.py" in applied and "pkg/staged.py" not in applied
    assert "pkg/staged.py" in staged and "pkg/saved.py" not in staged
    assert "pkg/changed.py" in changed


def test_environment_block_status_is_hosted_safe_and_capped(env, monkeypatch):
    import services.environment_context as ec
    monkeypatch.setattr(ec, "_STATUS_FILE_CAP", 2)
    client, _folder, sid = _open_session(env, "caprepo")
    for n in ("a.py", "b.py", "c.py"):
        client.post(f"/api/chat/{sid}/files", json={"filename": n, "content": "x\n", "origin": "created"})
    text = ec.environment_block(None, sid)
    assert "a.py, b.py and 1 more" in text
    monkeypatch.setattr(db, "USE_POSTGRES", True)
    assert ec.environment_block(None, sid) == ""
