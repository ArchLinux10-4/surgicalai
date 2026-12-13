"""Per-user budgets use the durable settings DB; the vendor window stays fixed."""

import os
import subprocess
import sys

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import database
from auth_test_utils import fake_request
from models.schemas import SettingsUpdate
from routers import settings
from services import context_guard as cg
from services.context_usage import report


CLAUDE = "claude-sonnet-5"
OPENAI = "gpt-6.2-sol"
GROK = "grok-4.7"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("SURGICALAI_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(database, "USE_POSTGRES", False)
    monkeypatch.setattr(database, "DB_DIR", tmp_path)
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "surgicalai.db")
    monkeypatch.setenv("CONTEXT_GUARD", "1")
    monkeypatch.delenv("CONTEXT_TRIGGER_TOKENS", raising=False)
    database.init_db()
    return tmp_path


def save(user, budgets, **fields):
    return settings.update_settings(
        SettingsUpdate(context_budget_updates=budgets, **fields), fake_request(user)
    )


@pytest.mark.parametrize("model, maximum, floor", [
    (CLAUDE, 1_000_000, 138_000),
    (OPENAI, 1_050_000, 74_000),
    (GROK, 500_000, 74_000),
])
def test_picker_bounds_use_documented_ceiling_and_guard_floor(model, maximum, floor):
    row = next(row for row in settings.CLAUDE_MODELS + settings.OPENAI_MODELS + settings.GROK_MODELS if row["id"] == model)
    assert settings._with_effort([row])[0]["context_budget"] == {"model_maximum": maximum, "app_minimum": floor}
    assert cg.context_budget_bounds("ollama:example") is None
    assert cg.context_budget_bounds(f"{model}-snapshot") is None


def test_partial_update_reset_and_isolation_survive_restart(state):
    floor, maximum = cg.context_budget_bounds(CLAUDE)
    save("alice", {CLAUDE: floor, OPENAI: 300_000})
    save("bob", {CLAUDE: maximum})
    settings.update_settings(SettingsUpdate(font_size=16), fake_request("alice"))
    assert settings.get_settings(fake_request("alice")).context_budgets == {CLAUDE: floor, OPENAI: 300_000}
    assert settings.get_settings(fake_request("bob")).context_budgets == {CLAUDE: maximum}
    assert settings.get_settings(fake_request("carol")).context_budgets == {}

    script = """
from database import DB_PATH, init_db
from services.context_guard import saved_context_budget
import os
from pathlib import Path
assert DB_PATH == Path(os.environ['SURGICALAI_STATE_DIR']) / 'surgicalai.db'
init_db()
assert saved_context_budget('claude-sonnet-5', 'alice') == 138000
assert saved_context_budget('gpt-6.2-sol', 'alice') == 300000
assert saved_context_budget('claude-sonnet-5', 'bob') == 1000000
"""
    proc = subprocess.run([sys.executable, "-c", script], env=os.environ.copy(), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    save("alice", {CLAUDE: None})
    assert settings.get_settings(fake_request("alice")).context_budgets == {OPENAI: 300_000}
    assert settings.get_settings(fake_request("bob")).context_budgets == {CLAUDE: maximum}


@pytest.mark.parametrize("model, value", [("ollama:x", 200_000), ("gpt-4.1", 200_000),
                                          (CLAUDE, 137_999), (GROK, 500_001)])
def test_invalid_patch_writes_nothing(state, model, value):
    with pytest.raises(HTTPException) as exc:
        save("alice", {OPENAI: 150_000, model: value}, font_size=24)
    assert exc.value.status_code == 422
    cfg = settings.get_settings(fake_request("alice"))
    assert cfg.context_budgets == {}
    assert cfg.font_size != 24


@pytest.mark.parametrize("value", [True, 180000.0, "180000"])
def test_budget_schema_is_strict(value):
    with pytest.raises(ValidationError):
        SettingsUpdate(context_budget_updates={CLAUDE: value})


def test_missing_identity_cannot_set_a_budget(state):
    with pytest.raises(HTTPException) as exc:
        save("", {CLAUDE: 150_000})
    assert exc.value.status_code == 401


@pytest.mark.parametrize("model, reserve", [(CLAUDE, 128_000), (OPENAI, 64_000), (GROK, 64_000)])
def test_budget_only_trims_the_selecting_users_guarded_cloud_calls(state, model, reserve):
    floor, maximum = cg.context_budget_bounds(model)
    save("alice", {model: floor})
    messages = [{"role": "user", "content": "original"}]
    for _ in range(6):
        messages.extend([
            {"role": "assistant", "content": "Looking up files."},
            {"role": "user", "content": "x" * 18000 + "\nContinue."},
        ])
    active = cg.fit_messages(messages, model=model, base_len=1, user_id="alice", result_marker="Continue.")
    default = cg.fit_messages(messages, model=model, base_len=1, user_id="bob", result_marker="Continue.")
    assert active.trigger == 5_000 and active.acted and active.cleared > 0
    assert not default.acted and default.trigger == (maximum - reserve) // 2
    assert cg.context_window(model) == (maximum, True)
    database.set_setting("ollama_enabled", "true")
    assert cg.fit_messages(messages, model=model, base_len=1, user_id="alice") == default
    assert cg.saved_context_budget(model, "alice") == floor


def test_stale_limit_is_clamped_without_erasing_saved_value(state):
    key = cg.context_budget_setting_key("alice", GROK)
    database.set_setting(key, "900000")
    assert cg.saved_context_budget(GROK, "alice") == 500_000
    assert database.get_setting(key) == "900000"


@pytest.mark.asyncio
async def test_meter_uses_new_budget_even_with_populated_cache_and_hides_offline(state, monkeypatch):
    database.set_setting("architect_model", OPENAI)
    monkeypatch.setattr(report, "load_session_readonly", lambda *a, **k: {})
    monkeypatch.setattr(report, "last_usage_for_session", lambda *a, **k: {"input_tokens": 100_000})
    report.clear_report_cache()

    async def meter(user):
        return await report.build_context_usage_report(session_id="same-session", message="", mode="ask", user_id=user)

    first = await meter("alice")
    assert first["window"] == first["model_maximum"] == 1_050_000
    save("alice", {OPENAI: 200_000})
    changed = await meter("alice")
    assert (changed["window"], changed["model_maximum"], changed["percent_full"]) == (200_000, 1_050_000, 50)
    assert (await meter("bob"))["window"] == 1_050_000
    save("alice", {OPENAI: None})
    assert (await meter("alice"))["window"] == 1_050_000
    database.set_setting("ollama_enabled", "true")
    assert (await meter("alice"))["hidden"] is True
