"""Feature toggles are on for new installs unless the user turns them off. Offline stays off."""
from __future__ import annotations

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    import database as d

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(d, "USE_POSTGRES", False)
    monkeypatch.setattr(d, "DB_DIR", tmp_path)
    monkeypatch.setattr(d, "DB_PATH", tmp_path / "t.db")
    d.init_db()
    return d


def _on(raw: str) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def test_fresh_install_has_local_and_git_tools_on(db):
    from services.git_cli import git_agent_tools_enabled
    from services.local_exec import local_agent_enabled

    assert local_agent_enabled() is True
    assert git_agent_tools_enabled() is True


def test_fresh_seed_feature_toggles_on_offline_off(db):
    assert _on(db.get_setting("git_agent_tools", ""))
    assert _on(db.get_setting("local_agent_tools", ""))
    assert _on(db.get_setting("process_agent_tools", ""))
    assert _on(db.get_setting("web_search_enabled", ""))
    assert _on(db.get_setting("qa_enabled", ""))
    assert _on(db.get_setting("qa_diff_first", ""))
    assert db.get_setting("qa_auto_fix_rounds", "") == "1"
    assert not _on(db.get_setting("ollama_enabled", "true"))


def test_second_init_db_preserves_explicit_false(db, tmp_path, monkeypatch):
    db.set_setting("git_agent_tools", "false")
    db.set_setting("web_search_enabled", "false")
    import database as d

    monkeypatch.setattr(d, "DB_DIR", tmp_path)
    monkeypatch.setattr(d, "DB_PATH", tmp_path / "t.db")
    d.init_db()
    assert db.get_setting("git_agent_tools", "true") == "false"
    assert db.get_setting("web_search_enabled", "true") == "false"


def test_user_can_turn_them_off(db):
    from services.git_cli import git_agent_tools_enabled
    from services.local_exec import local_agent_enabled

    db.set_setting("local_agent_tools", "false")
    db.set_setting("git_agent_tools", "false")
    assert local_agent_enabled() is False
    assert git_agent_tools_enabled() is False


def test_settings_api_defaults_are_on():
    from models.schemas import SettingsResponse

    fields = SettingsResponse.model_fields
    assert fields["local_agent_tools"].default is True
    assert fields["git_agent_tools"].default is True
    assert fields["web_search_enabled"].default is True
    assert fields["ollama_enabled"].default is False
