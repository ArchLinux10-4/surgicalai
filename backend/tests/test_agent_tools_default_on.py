"""The command and git tools are on unless the user turns them off."""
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


def test_fresh_install_has_local_and_git_tools_on(db):
    from services.git_cli import git_agent_tools_enabled
    from services.local_exec import local_agent_enabled

    assert local_agent_enabled() is True
    assert git_agent_tools_enabled() is True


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
