"""use_browser runner: gate, policy, approval, caps, keepalive."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _BACKEND)

import pytest  # noqa: E402

from database import init_db, set_setting  # noqa: E402
from services import steering  # noqa: E402
from services.browser_agent import actions, runner  # noqa: E402
from services.browser_agent.driver import DriverError  # noqa: E402


@pytest.fixture
def db(monkeypatch):
    import database as _db
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setattr(_db, "USE_POSTGRES", False)
        monkeypatch.setattr(_db, "DB_DIR", Path(tmp))
        monkeypatch.setattr(_db, "DB_PATH", Path(tmp) / "surgicalai.db")
        init_db()
        yield tmp


class FakeDriver:
    def __init__(self, url="http://localhost:3000", app=False, password=False, ok=True, boom=None):
        self.url, self.app, self.password, self.ok, self.boom = url, app, password, ok, boom
        self.keep = []
        self.ran = []

    async def ensure(self):
        pass

    def keepalive(self, delta):
        self.keep.append(delta)

    def status(self):
        return {"display_url": self.url, "tabs": []}


@pytest.fixture
def setup(db, monkeypatch):
    holder = {}

    def install(driver, enabled=True):
        holder["driver"] = driver
        monkeypatch.setattr(runner, "get_driver", lambda: driver)
        monkeypatch.setattr(runner, "browser_agent_available", lambda *a, **k: enabled)

        async def fake_pre(drv, call):
            return {"url": drv.url, "app": drv.app, "password": drv.password, "name": "Buy"}

        async def fake_run(drv, call):
            drv.ran.append(call["action"])
            if drv.boom:
                raise drv.boom
            return actions.Result(drv.ok, "OK " + call["action"], "IMG" if call["action"] == "screenshot" else "")

        monkeypatch.setattr(actions, "preflight", fake_pre)
        monkeypatch.setattr(actions, "run", fake_run)
        return driver

    return install


async def _collect(gen):
    return [e async for e in gen]


def _call(action="click", **kw):
    return {"action": action, "ref": "e1", **kw}


def _go(call, mode="edit", calls=0, inbox=None, timeout=2, user="u1", session="s1"):
    return asyncio.run(_collect(runner.run_browser_call(
        call, mode, calls, inbox, user_id=user, session_id=session, timeout=timeout)))


def _done(events):
    assert events[-1]["type"] == "browser_done"
    assert sum(1 for e in events if e["type"] == "browser_done") == 1
    return events[-1]


def test_setting_off_creates_no_driver(db, monkeypatch):
    monkeypatch.setattr(runner, "get_driver", lambda: pytest.fail("driver created"))
    done = _done(_go({"action": "snapshot"}))
    assert not done["run"] and "off" in done["note"]


def test_gate_defaults_off_and_follows_setting(db):
    from services.browser_agent.gate import browser_agent_available
    assert browser_agent_available("u", "gpt-5") is False
    set_setting("browser_agent_tools", "true")
    assert browser_agent_available("u", "gpt-5") is True
    assert browser_agent_available("u", "ollama:llama") is False


def test_invalid_call_returns_the_message(setup):
    setup(FakeDriver())
    done = _done(_go({"_invalid": "BAD_CALL: nope"}))
    assert done["note"] == "BAD_CALL: nope" and not done["run"]


def test_read_action_runs_without_asking(setup):
    drv = setup(FakeDriver(url="https://example.com"))
    events = _go({"action": "snapshot"})
    assert not any(e["type"] == "browser_approval_needed" for e in events)
    assert _done(events)["run"] and drv.ran == ["snapshot"]
    assert any(e["type"] == "browser_action" and e["ok"] for e in events)


def test_localhost_click_runs_without_asking(setup):
    drv = setup(FakeDriver())
    events = _go(_call())
    assert _done(events)["run"] and drv.ran == ["click"]


def _ask_flow(response, call=None, **kw):
    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(_collect(runner.run_browser_call(
            call or _call(), "edit", 0, inbox, user_id="u1", session_id="s1", timeout=kw.get("timeout", 2))))
        await asyncio.sleep(0.05)
        if response is not None:
            await inbox.put(response)
        return await task
    return asyncio.run(go())


def test_other_site_asks_then_approve_runs(setup):
    drv = setup(FakeDriver(url="https://shop.example.com/cart"))
    events = _ask_flow({"type": "browser_cli_response", "action": "approve"})
    ask = next(e for e in events if e["type"] == "browser_approval_needed")
    assert ask["host"] == "shop.example.com" and ask["password"] is False
    assert _done(events)["run"] and drv.ran == ["click"]
    assert runner.load_allowed_hosts("u1") == []


def test_reject_and_timeout(setup):
    drv = setup(FakeDriver(url="https://shop.example.com/"))
    done = _done(_ask_flow({"type": "browser_cli_response", "action": "reject"}))
    assert done["note"] == runner.REJECT_NOTE and not drv.ran
    done = _done(_ask_flow(None, timeout=0.3))
    assert done["note"] == runner.TIMEOUT_NOTE


def test_no_inbox(setup):
    setup(FakeDriver(url="https://shop.example.com/"))
    assert _done(_go(_call(), inbox=None))["note"] == runner.NO_INBOX_NOTE


def test_always_saves_host_and_next_call_does_not_ask(setup):
    drv = setup(FakeDriver(url="https://shop.example.com/"))
    _ask_flow({"type": "browser_cli_response", "action": "approve", "always": True})
    assert runner.load_allowed_hosts("u1") == ["shop.example.com"]
    events = _go(_call())
    assert not any(e["type"] == "browser_approval_needed" for e in events)
    assert drv.ran == ["click", "click"]


def test_other_message_types_in_the_inbox_are_ignored(setup):
    setup(FakeDriver(url="https://shop.example.com/"))

    async def go():
        inbox = asyncio.Queue()
        task = asyncio.create_task(_collect(runner.run_browser_call(
            _call(), "edit", 0, inbox, user_id="u1", session_id="s1", timeout=2)))
        await asyncio.sleep(0.05)
        await inbox.put({"type": "local_cli_response", "action": "approve"})
        await inbox.put({"type": "browser_cli_response", "action": "approve"})
        return await task

    assert _done(asyncio.run(go()))["run"]


def test_password_asks_even_on_localhost_and_always_does_not_save(setup):
    drv = setup(FakeDriver(password=True))
    events = _ask_flow({"type": "browser_cli_response", "action": "approve", "always": True},
                       call=_call("type", text="x"))
    assert next(e for e in events if e["type"] == "browser_approval_needed")["password"] is True
    assert _done(events)["run"] and drv.ran == ["type"]
    assert runner.load_allowed_hosts("u1") == []


def test_ask_mode_click_is_denied_and_read_works(setup):
    drv = setup(FakeDriver())
    done = _done(_go(_call(), mode="ask"))
    assert "Ask and Plan can only read" in done["note"] and not drv.ran
    assert _done(_go({"action": "snapshot"}, mode="ask"))["run"]


def test_app_page_is_blocked(setup):
    drv = setup(FakeDriver(app=True))
    done = _done(_go(_call()))
    assert done["note"].startswith("BLOCKED_PAGE") and not drv.ran


def test_caps_and_stop_flag(setup):
    drv = setup(FakeDriver())
    assert "LIMIT" in _done(_go(_call(), calls=30))["note"]
    assert "LIMIT" in _done(_go({"action": "snapshot"}, mode="ask", calls=8))["note"]
    runner.request_stop("s1")
    assert runner.STOPPED_NOTE == _done(_go(_call(), calls=1))["note"]
    assert _done(_go(_call(), calls=0))["run"]           # first call of a new turn clears the flag
    assert drv.ran == ["click"]


def test_screenshot_cap(setup):
    setup(FakeDriver())
    runner._SHOTS.pop("s9", None)
    for i in range(6):
        done = _done(_go({"action": "screenshot"}, calls=i, session="s9"))
        assert done["image_jpeg_b64"] == "IMG"
    assert "screenshot limit" in _done(_go({"action": "screenshot"}, calls=6, session="s9"))["note"]


def test_keepalive_balanced_on_error_and_on_early_close(setup):
    drv = setup(FakeDriver(boom=RuntimeError("kaput")))
    done = _done(_go(_call()))
    assert "Browser error" in done["note"] and not done["run"]
    assert drv.keep == [1, -1]

    drv2 = setup(FakeDriver(boom=DriverError("STALE_REF: gone")))
    assert "STALE_REF" in _done(_go(_call()))["note"]

    drv3 = setup(FakeDriver(url="https://shop.example.com/"))

    async def close_early():
        gen = runner.run_browser_call(_call(), "edit", 0, asyncio.Queue(), user_id="u1", session_id="s1", timeout=5)
        first = await gen.__anext__()
        assert first["type"] == "browser_approval_needed"
        await gen.aclose()

    asyncio.run(close_early())
    assert drv3.keep == [1, -1]


def test_browser_action_precedes_done_and_waited_is_reported(setup):
    setup(FakeDriver(url="https://shop.example.com/"))
    events = _ask_flow({"type": "browser_cli_response", "action": "approve"})
    types = [e["type"] for e in events]
    assert types.index("browser_action") < types.index("browser_done")
    assert _done(events)["waited_s"] >= 0.04


def test_typed_text_is_not_logged(setup):
    setup(FakeDriver())
    logged = []
    asyncio.run(_collect(runner.run_browser_call(
        _call("type", text="hunter2"), "edit", 0, None, user_id="u1", session_id="s1",
        dlog=lambda event, **kw: logged.append((event, kw)))))
    assert logged and "hunter2" not in repr(logged)


def test_steering_routes_the_reply_to_the_client_inbox():
    assert steering.route_ws_message({"type": "browser_cli_response", "action": "approve"}) == "client"
