"""Native browser session must survive frontend WS flaps (regression from PR #319)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ROUTER = (ROOT / "backend/routers/inapp_browser.py").read_text(encoding="utf-8")


def test_browser_ws_does_not_clear_user_when_last_client_leaves():
    # The Google sign-in PR cleared setBrowserUser(None) on clients==0, which
    # destroyed tabs on every socket reconnect. Agent then reported NOT_RUNNING
    # while React still showed a stale Browser standIn.
    assert "setBrowserUser" in ROUTER
    assert 'await b.bridge.call("setBrowserUser", user_id=user_id)' in ROUTER
    teardown = 'await b.bridge.call("setBrowserUser", user_id=None)'
    assert teardown not in ROUTER, "do not destroy the browser session when the UI socket disconnects"


def test_use_browser_socket_does_not_reconnect_on_mode_alone():
    src = (ROOT / "frontend/src/browser/useBrowserSocket.ts").read_text(encoding="utf-8")
    assert "[ready, eventsOnly]" in src
    assert "[ready, eventsOnly, mode]" not in src
