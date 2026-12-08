"""Keyless GitHub App sign-in (device flow) for local installs. No live GitHub."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

from services import github_app_auth as auth  # noqa: E402
from routers import github_app as router  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("GITHUB_APP_CLIENT_ID", raising=False)
    auth._INSTALL_CACHE.clear()
    router._DEVICE_PENDING.clear()
    yield
    auth._INSTALL_CACHE.clear()
    router._DEVICE_PENDING.clear()


def _request(user_id="u1"):
    return SimpleNamespace(state=SimpleNamespace(user_id=user_id))


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data if data is not None else {}
        self.content = b"x" if data is not None else b""

    def json(self):
        return self._data


def test_device_mode_only_without_key_and_local(monkeypatch):
    assert auth.is_device_mode() is True
    assert auth.is_github_app_configured() is True
    monkeypatch.setenv("GITHUB_APP_ID", "1")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "pem")
    assert auth.is_device_mode() is False
    assert auth.is_github_app_configured() is True
    monkeypatch.delenv("GITHUB_APP_ID")
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY")
    monkeypatch.setattr("database.USE_POSTGRES", True)
    assert auth.is_device_mode() is False
    assert auth.is_github_app_configured() is False


def test_client_id_default_and_override(monkeypatch):
    assert auth.get_client_id() == auth.DEFAULT_GITHUB_APP_CLIENT_ID
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "Iv1.custom")
    assert auth.get_client_id() == "Iv1.custom"


def test_config_reports_mode(monkeypatch):
    assert router.github_app_config()["mode"] == "device"
    assert router.github_app_config()["enabled"] is True
    monkeypatch.setenv("GITHUB_APP_ID", "1")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "pem")
    assert router.github_app_config()["mode"] == "app"
    monkeypatch.delenv("GITHUB_APP_ID")
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY")
    monkeypatch.setattr("database.USE_POSTGRES", True)
    cfg = router.github_app_config()
    assert cfg["mode"] == "off" and cfg["enabled"] is False


@pytest.mark.parametrize("payload,expected", [
    ({"access_token": "ghu_abc"}, "ok"),
    ({"error": "authorization_pending"}, "pending"),
    ({"error": "slow_down", "interval": 10}, "slow_down"),
    ({"error": "expired_token"}, "expired"),
    ({"error": "access_denied"}, "denied"),
    ({"error": "device_flow_disabled"}, "error"),
    ({"error": "something_else", "error_description": "boom"}, "error"),
])
def test_device_poll_statuses(monkeypatch, payload, expected):
    import requests
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(200, payload))
    result = auth.device_poll("dc")
    assert result["status"] == expected
    if expected == "ok":
        assert result["token"] == "ghu_abc"


def test_device_poll_sends_client_id_and_grant(monkeypatch):
    import requests
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None):
        seen.update(url=url, data=data)
        return _Resp(200, {"error": "authorization_pending"})

    monkeypatch.setattr(requests, "post", fake_post)
    auth.device_poll("dev-123")
    assert seen["url"].endswith("/login/oauth/access_token")
    assert seen["data"]["client_id"] == auth.DEFAULT_GITHUB_APP_CLIENT_ID
    assert seen["data"]["device_code"] == "dev-123"
    assert seen["data"]["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"
    assert "client_secret" not in seen["data"]


def test_device_start_success_and_failure(monkeypatch):
    import requests
    ok = {"device_code": "dc", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device", "expires_in": 900, "interval": 5}
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(200, ok))
    assert auth.device_start()["user_code"] == "ABCD-1234"
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp(404, {"error": "Not Found"}))
    with pytest.raises(RuntimeError):
        auth.device_start()


def test_installation_client_uses_the_user_token(monkeypatch):
    monkeypatch.setattr(auth, "user_token_for_installation", lambda iid: "ghu_tok" if iid == "7" else "")
    client = auth.get_installation_client("7")
    requester = getattr(client, "_Github__requester")
    assert requester.auth.token == "ghu_tok"
    with pytest.raises(RuntimeError):
        auth.get_installation_client("8")


def test_device_integration_permissions_and_repos(monkeypatch):
    raw = {
        "id": 7, "account": {"login": "acme"}, "repository_selection": "selected",
        "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
    }
    monkeypatch.setattr(auth, "user_token_for_installation", lambda iid: "ghu_tok")
    monkeypatch.setattr(auth, "list_user_installations", lambda token, fresh=False: [raw])
    assert auth.installation_permissions("7")["contents"] == "write"

    def fake_get(token, path, params=None):
        assert path == "/user/installations/7/repositories"
        return {"repositories": [{"full_name": "acme/app"}, {"full_name": "acme/web"}]}

    class _Repo:
        def __init__(self, full):
            self.full_name = full

    monkeypatch.setattr(auth, "_gh_get", fake_get)
    monkeypatch.setattr(
        "github.Github.create_from_raw_data",
        lambda self, klass, data, headers=None: _Repo(data["full_name"]),
    )
    assert auth.installation_repositories("7") == ["acme/app", "acme/web"]
    raw["repository_selection"] = "all"
    assert auth.installation_repositories("7") is None


def test_device_integration_rejects_unknown_installation(monkeypatch):
    monkeypatch.setattr(auth, "user_token_for_installation", lambda iid: "ghu_tok")
    monkeypatch.setattr(auth, "list_user_installations", lambda token, fresh=False: [{"id": 1}])
    with pytest.raises(RuntimeError):
        auth.get_integration().get_app_installation(2)


def test_sync_installations_adds_keeps_tier_and_removes(monkeypatch):
    rows = {"9": {"installation_id": "9", "account_login": "gone", "permission_tier": "read_write"},
            "7": {"installation_id": "7", "account_login": "acme", "permission_tier": "read_write"}}

    def save(user_id, installation_id, account_login):
        rows.setdefault(installation_id, {
            "installation_id": installation_id, "account_login": account_login, "permission_tier": "read_only",
        })

    def delete(user_id, installation_id):
        rows.pop(installation_id, None)

    monkeypatch.setattr("database.save_github_app_installation", save)
    monkeypatch.setattr("database.delete_github_app_installation", delete)
    monkeypatch.setattr("database.list_github_app_installations", lambda uid: list(rows.values()))
    monkeypatch.setattr(
        auth, "list_user_installations",
        lambda token, fresh=False: [{"id": 7, "account": {"login": "acme"}}, {"id": 11, "account": {"login": "org"}}],
    )
    out = auth.sync_device_installations("u1", "ghu_tok")
    by_id = {r["installation_id"]: r for r in out}
    assert set(by_id) == {"7", "11"}
    assert by_id["7"]["permission_tier"] == "read_write"
    assert by_id["11"]["permission_tier"] == "read_only"


def test_router_start_poll_connected(monkeypatch):
    monkeypatch.setattr(router, "device_start", lambda: {
        "device_code": "dc", "user_code": "ABCD-1234",
        "verification_uri": "https://github.com/login/device", "expires_in": 900, "interval": 5,
    })
    started = router.github_device_start(_request())
    assert started["user_code"] == "ABCD-1234"
    assert "device_code" not in started

    polls = iter([{"status": "pending"}, {"status": "ok", "token": "ghu_tok"}])
    monkeypatch.setattr(router, "device_poll", lambda code: next(polls))
    saved = {}
    monkeypatch.setattr(router, "save_device_token", lambda uid, tok: saved.update({uid: tok}))
    monkeypatch.setattr(router, "sync_device_installations", lambda uid, tok: [{"installation_id": "7"}])

    assert router.github_device_poll(_request())["status"] == "pending"
    done = router.github_device_poll(_request())
    assert done["status"] == "connected"
    assert done["installations"] == [{"installation_id": "7"}]
    assert saved == {"u1": "ghu_tok"}
    assert router.github_device_poll(_request())["status"] == "expired"


def test_router_poll_without_start_and_terminal_states(monkeypatch):
    assert router.github_device_poll(_request())["status"] == "expired"
    monkeypatch.setattr(router, "device_start", lambda: {
        "device_code": "dc", "user_code": "X", "verification_uri": "u", "expires_in": 900, "interval": 5,
    })
    router.github_device_start(_request())
    monkeypatch.setattr(router, "device_poll", lambda code: {"status": "denied"})
    assert router.github_device_poll(_request())["status"] == "denied"
    assert "u1" not in router._DEVICE_PENDING


def test_router_device_endpoints_require_device_mode(monkeypatch):
    monkeypatch.setattr("database.USE_POSTGRES", True)
    with pytest.raises(HTTPException) as err:
        router.github_device_start(_request())
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as unauth:
        router.github_device_start(_request(""))
    assert unauth.value.status_code in (401, 404)


def test_router_sign_out_clears_token_and_rows(monkeypatch):
    deleted, cleared = [], []
    monkeypatch.setattr(router, "list_github_app_installations", lambda uid: [{"installation_id": "7"}])
    monkeypatch.setattr(router, "delete_github_app_installation", lambda uid, iid: deleted.append(iid))
    monkeypatch.setattr(router, "clear_device_token", lambda uid: cleared.append(uid))
    out = router.github_device_disconnect(_request())
    assert out["ok"] is True
    assert deleted == ["7"] and cleared == ["u1"]


def test_install_url_has_no_state_in_device_mode(monkeypatch):
    out = router.github_app_install_url(_request())
    assert out["url"].startswith("https://github.com/apps/")
    assert out["url"].endswith("/installations/new")
    assert "state=" not in out["url"]


def test_status_syncs_in_device_mode(monkeypatch):
    monkeypatch.setattr(router, "device_token_for_user", lambda uid: "ghu_tok")
    monkeypatch.setattr(router, "sync_device_installations", lambda uid, tok: [{"installation_id": "7"}])
    status = router.github_app_status(_request())
    assert status["mode"] == "device" and status["signed_in"] is True
    assert status["installations"] == [{"installation_id": "7"}]
    monkeypatch.setattr(router, "device_token_for_user", lambda uid: "")
    monkeypatch.setattr(router, "list_github_app_installations", lambda uid: [])
    assert router.github_app_status(_request())["signed_in"] is False
