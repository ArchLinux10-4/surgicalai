"""Retired picker ids resolve on read. The stored row is never rewritten."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from routers.settings import CLAUDE_MODELS, GROK_MODELS, OPENAI_MODELS  # noqa: E402
from services import model_capabilities as mc  # noqa: E402
from services.pricing import resolve as resolve_price  # noqa: E402

CLAUDE_IDS = [
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-fable-5",
    "claude-opus-4-8",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5",
    "claude-opus-4-7",
    "claude-sonnet-4-6",
    "claude-opus-4-6",
    "claude-haiku-5-5",
]
RETIRED = ("claude-sonnet-4-5", "claude-opus-4-1", "claude-opus-4-5", "claude-haiku-4-5")
DATED = {
    "claude-opus-4-1-20250805": "claude-opus-4-8",
    "claude-sonnet-4-5-20250929": "claude-sonnet-5-5",
    "gpt-5-2025-08-07": "gpt-6.2-sol",
    "gpt-4.1-2025-04-14": "gpt-6-luna",
}

STARTUP = r"""
import os
import sqlite3

os.environ["DATABASE_URL"] = ""
from database import init_db, DB_PATH, get_setting

init_db()
conn = sqlite3.connect(str(DB_PATH))
fresh = conn.execute("SELECT value FROM settings WHERE key='architect_model'").fetchone()[0]
conn.execute(
    "INSERT INTO settings (key, value) VALUES ('architect_model', 'gpt-5') "
    "ON CONFLICT(key) DO UPDATE SET value='gpt-5'"
)
conn.execute(
    "INSERT INTO settings (key, value) VALUES ('surgeon_model', 'claude-sonnet-5') "
    "ON CONFLICT(key) DO UPDATE SET value='claude-sonnet-5'"
)
conn.commit()
conn.close()

init_db()
conn = sqlite3.connect(str(DB_PATH))
raw_arch = conn.execute("SELECT value FROM settings WHERE key='architect_model'").fetchone()[0]
raw_surg = conn.execute("SELECT value FROM settings WHERE key='surgeon_model'").fetchone()[0]
conn.close()
if fresh != "gpt-6-luna":
    raise SystemExit(f"fresh seed {fresh}")
if raw_arch != "gpt-5":
    raise SystemExit(f"startup rewrote architect_model to {raw_arch}")
if raw_surg != "claude-sonnet-5":
    raise SystemExit(f"startup rewrote surgeon_model to {raw_surg}")
if get_setting("architect_model") != "gpt-6.2-sol":
    raise SystemExit("stored gpt-5 did not resolve")
print("ok")
"""


@pytest.fixture()
def env(monkeypatch, tmp_path):
    import database as db

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(db, "USE_POSTGRES", False)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    db.init_db()

    from routers import settings as settings_router
    monkeypatch.setattr(settings_router, "USE_POSTGRES", False)

    app = FastAPI()

    @app.middleware("http")
    async def _stamp(request: Request, call_next):
        request.state.user_id = "user-a"
        request.state.is_admin = True
        return await call_next(request)

    app.include_router(settings_router.router, prefix="/api/settings")
    return {"client": TestClient(app), "db": db}


def _raw(db, key):
    with db.get_db_ctx() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def test_every_legacy_id_and_dated_snapshot_resolves():
    for src, dst in mc._PICKER_LEGACY_REPLACEMENTS.items():
        assert mc.resolve_legacy_picker_id(src) == dst
        assert mc.resolve_legacy_picker_id(src.upper()) == dst
    for src, dst in DATED.items():
        assert mc.resolve_legacy_picker_id(src) == dst


def test_current_ollama_empty_and_unknown_ids_pass_through():
    catalog = [m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS]
    for mid in catalog:
        assert mc.resolve_legacy_picker_id(mid) == mid
    assert mc.resolve_legacy_picker_id("ollama:qwen2.5-coder:7b") == "ollama:qwen2.5-coder:7b"
    assert mc.resolve_legacy_picker_id("") == ""
    assert mc.resolve_legacy_picker_id(None) is None
    assert mc.resolve_legacy_picker_id("not-a-model") == "not-a-model"
    assert mc.resolve_legacy_picker_id("o1-mini") == "o1-mini"


def test_replacements_are_priced_catalog_rows_with_no_chains():
    catalog = {m["id"] for m in CLAUDE_MODELS + OPENAI_MODELS + GROK_MODELS}
    mapping = mc._PICKER_LEGACY_REPLACEMENTS
    assert not (set(mapping) & catalog)
    assert not (set(mapping.values()) & set(mapping))
    for src, dst in mapping.items():
        assert dst in catalog
        assert mc.row_for(dst) is not None
        price = resolve_price(dst)
        assert price is not None and not price.unpriced
        if src.startswith("claude-"):
            assert dst.startswith("claude-")
        else:
            assert dst.startswith("gpt-")


def test_claude_catalog_is_the_current_rows_in_order():
    assert [m["id"] for m in CLAUDE_MODELS] == CLAUDE_IDS
    for retired in RETIRED:
        assert retired not in CLAUDE_IDS


def test_stored_legacy_id_resolves_without_a_write(env):
    db = env["db"]
    db.set_setting("architect_model", "gpt-5")
    db.set_setting("theme", "light")
    assert db.get_setting("architect_model") == "gpt-6.2-sol"
    assert _raw(db, "architect_model") == "gpt-5"
    assert db.get_setting("theme") == "light"


def test_env_and_default_resolve_when_the_row_is_gone(env, monkeypatch):
    db = env["db"]
    with db.get_db_ctx() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'architect_model'")
        conn.commit()
    monkeypatch.setenv("ARCHITECT_MODEL", "claude-sonnet-4-5")
    assert db.get_setting("architect_model") == "claude-sonnet-5-5"
    monkeypatch.delenv("ARCHITECT_MODEL", raising=False)
    assert db.get_setting("architect_model", "gpt-4.1") == "gpt-6-luna"


def test_qa_and_other_keys_are_not_resolved(env):
    db = env["db"]
    db.set_setting("qa_model", "gpt-4.1")
    db.set_setting("chat_model", "gpt-5")
    assert db.get_setting("qa_model") == "gpt-4.1"
    assert db.get_setting("chat_model") == "gpt-5"
    assert db.get_setting("web_search_enabled") == "true"


def test_startup_preserves_rows_and_seeds_luna():
    with tempfile.TemporaryDirectory() as state:
        run_env = {**os.environ, "SURGICALAI_STATE_DIR": state}
        run_env.pop("DATABASE_URL", None)
        out = subprocess.run(
            [sys.executable, "-c", STARTUP],
            cwd=str(BACKEND),
            env=run_env,
            capture_output=True,
            text=True,
        )
        assert out.returncode == 0, out.stderr or out.stdout
        assert "ok" in out.stdout


def test_settings_get_resolves_and_post_stores_the_replacement(env):
    db = env["db"]
    client = env["client"]
    db.set_setting("architect_model", "claude-opus-4-1")
    before = client.get("/api/settings")
    assert before.status_code == 200, before.text
    body = before.json()
    assert body["architect_model"] == "claude-opus-4-8"
    assert body["openai_api_key_set"] is False
    assert body["anthropic_api_key_set"] is False
    keys = set(body)

    posted = client.post("/api/settings", json={"architect_model": "claude-sonnet-4-5"})
    assert posted.status_code == 200, posted.text
    assert _raw(db, "architect_model") == "claude-sonnet-5-5"

    ollama = client.post("/api/settings", json={"architect_model": "ollama:qwen2.5-coder:7b"})
    assert ollama.status_code == 200, ollama.text
    assert _raw(db, "architect_model") == "ollama:qwen2.5-coder:7b"

    after = client.get("/api/settings")
    assert set(after.json()) == keys
    assert after.json()["openai_api_key_set"] is False
    assert after.json()["anthropic_api_key_set"] is False


_DISPATCH_CHECK = r"""
import database
from services import task_planner
from services.pipeline import chat_stream, natural_pipeline, smart_pipeline

for mod in (chat_stream, natural_pipeline, smart_pipeline, task_planner):
    if mod.get_setting is not database.get_setting:
        raise SystemExit(f"{mod.__name__}.get_setting is not database.get_setting")
print("ok")
"""


def test_dispatch_modules_use_the_resolving_get_setting():
    # Fresh interpreter: in-process, other tests importlib.reload(database) or
    # import task_planner while database.get_setting is monkeypatched, which
    # leaves these modules bound to a different function object.
    with tempfile.TemporaryDirectory() as state:
        run_env = {**os.environ, "SURGICALAI_STATE_DIR": state}
        run_env.pop("DATABASE_URL", None)
        out = subprocess.run(
            [sys.executable, "-c", _DISPATCH_CHECK],
            cwd=str(BACKEND), env=run_env, capture_output=True, text=True,
        )
    assert out.returncode == 0, out.stderr or out.stdout
    assert "ok" in out.stdout


class _Ctx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        if False:
            yield None

    async def get_final_message(self):
        return types.SimpleNamespace(stop_reason="end_turn", content=[])


class _Messages:
    def __init__(self):
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        return _Ctx()


class _Client:
    def __init__(self):
        self.messages = _Messages()


@pytest.mark.asyncio
async def test_chat_turn_sends_the_resolved_model(env, monkeypatch):
    env["db"].set_setting("architect_model", "claude-sonnet-4-5")
    from services import pipeline

    client = _Client()
    monkeypatch.setattr(pipeline, "_is_claude_model", lambda m: True)
    monkeypatch.setattr(pipeline, "_is_gemini_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_is_grok_model", lambda m: False)
    monkeypatch.setattr(pipeline, "_should_use_ollama", lambda m: False)
    monkeypatch.setattr(pipeline, "_get_anthropic_key", lambda user_id="": "fake-key")
    monkeypatch.setattr(pipeline, "AsyncAnthropic", lambda api_key: client)
    monkeypatch.setattr(pipeline, "_max_output_tokens", lambda m: 4096)
    monkeypatch.setattr(pipeline, "_get_thinking_kwargs", lambda m, budget: {})
    monkeypatch.setattr(pipeline, "_get_effort_kwargs", lambda m: {})

    async for _chunk in pipeline.run_chat_stream(
        messages=[{"role": "user", "content": "hi"}],
        user_id="user-a",
        session_id="retire-dispatch",
    ):
        pass

    assert client.messages.calls
    assert {call["model"] for call in client.messages.calls} == {"claude-sonnet-5-5"}
