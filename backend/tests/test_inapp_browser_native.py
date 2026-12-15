"""Native browser bridge (no Electron)."""
import asyncio
import json
import time

import pytest

from services.inapp_browser import BrowserError
from services.inapp_browser_native import Bridge, NativeBrowser, native


class _FakeWS:
    def __init__(self):
        self.sent = []
        self.open = True

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def close(self, code=1000):
        self.open = False


def test_call_resolves_on_reply():
    async def _run():
        bridge = Bridge()
        nb = NativeBrowser()
        bridge.bind(nb)
        ws = _FakeWS()
        await bridge.attach(ws)
        fut = asyncio.create_task(bridge.call("navigate", url="https://example.com"))
        await asyncio.sleep(0)
        assert ws.sent[0]["cmd"] == "configure"
        req = ws.sent[-1]
        reply = asyncio.create_task(bridge.on_message({"id": req["id"], "ok": True, "result": {}}))
        result = await fut
        await reply
        assert result == {}
        await bridge.detach(ws)

    asyncio.run(_run())


def test_detach_fails_pending_calls():
    async def _run():
        bridge = Bridge()
        bridge.bind(NativeBrowser())
        ws = _FakeWS()
        await bridge.attach(ws)
        fut = asyncio.create_task(bridge.call("navigate", url="https://example.com"))
        await asyncio.sleep(0)
        await bridge.detach(ws)
        with pytest.raises(BrowserError):
            await fut

    asyncio.run(_run())


def test_state_event_updates_status():
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        await nb.on_bridge_event({
            "event": "state",
            "tabs": [{"url": "https://a", "display_url": "https://a", "title": "A", "loading": False}],
            "active": 0,
        })
        nb.bridge._ws = _FakeWS()
        st = nb.status()
        assert st["mode"] == "native"
        assert st["display_url"] == "https://a"

    asyncio.run(_run())


def test_attach_returns_without_waiting_for_configure():
    async def _run():
        bridge = Bridge()
        bridge.bind(NativeBrowser())
        ws = _FakeWS()
        await asyncio.wait_for(bridge.attach(ws), 0.5)
        await bridge.detach(ws)

    asyncio.run(_run())


def test_pick_event_does_not_block_replies():
    async def _run():
        nb = NativeBrowser()
        nb._tabs = [{"url": "https://x", "display_url": "https://x", "title": ""}]
        ws = _FakeWS()
        q = nb.subscribe()
        await nb.bridge.attach(ws)
        await nb.bridge.on_message({"event": "pick", "p": "{}"})
        deadline = time.time() + 1
        req = None
        while time.time() < deadline:
            await asyncio.sleep(0)
            for msg in ws.sent:
                if msg.get("cmd") == "capture":
                    req = msg
                    break
            if req:
                break
        assert req is not None
        await nb.bridge.on_message({"id": req["id"], "ok": True, "result": {"data": "abc"}})
        event = await asyncio.wait_for(q.get(), timeout=1)
        assert event.get("type") == "pick"
        assert event["node"]["screenshot_png_b64"] == "abc"
        await nb.bridge.detach(ws)

    asyncio.run(_run())


def test_status_mode_follows_connection():
    async def _run():
        nb = NativeBrowser()
        assert nb.status()["mode"] == "stream"
        ws = _FakeWS()
        await nb.bridge.attach(ws)
        assert nb.status()["mode"] == "native"
        await nb.bridge.detach(ws)
        assert nb.status()["mode"] == "stream"

    asyncio.run(_run())


def test_console_and_pick_state_events():
    async def _run():
        nb = NativeBrowser()
        q = nb.subscribe()
        await nb.on_bridge_event({"event": "console", "entry": {"kind": "error", "text": "boom"}})
        await nb.on_bridge_event({"event": "pick_state", "on": True})
        e1 = await q.get()
        e2 = await q.get()
        assert e1["type"] == "console"
        assert e1["entry"]["text"] == "boom"
        assert e2["type"] == "pick_mode"
        assert e2["on"] is True

    asyncio.run(_run())


def test_tabs_event_fills_status():
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{
                "url": "https://example.com",
                "display_url": "https://example.com",
                "title": "Ex",
                "loading": False,
                "can_go_back": False,
                "can_go_forward": False,
            }],
        })
        st = nb.status()
        assert len(st["tabs"]) == 1
        assert st["display_url"] == "https://example.com"
        assert st["title"] == "Ex"

    asyncio.run(_run())


def test_state_url_title_loading_updates_tabs_broadcast():
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "https://a", "display_url": "https://a", "title": "", "loading": True}],
        })
        q = nb.subscribe()
        await nb.on_bridge_event({
            "event": "state",
            "kind": "title",
            "title": "Done",
            "tab": 0,
        })
        ev = await asyncio.wait_for(q.get(), timeout=1)
        while ev.get("type") != "tabs":
            ev = await asyncio.wait_for(q.get(), timeout=1)
        assert ev["tabs"][0]["title"] == "Done"
        assert nb.status()["title"] == "Done"

    asyncio.run(_run())


def test_data_url_state_ignored():
    async def _run():
        nb = NativeBrowser()
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "https://a", "display_url": "https://a", "title": "A"}],
        })
        await nb.on_bridge_event({
            "event": "state",
            "kind": "url",
            "url": "data:text/html,err",
            "tab": 0,
        })
        assert nb.status()["display_url"] == "https://a"

    asyncio.run(_run())


def test_about_blank_empty_display():
    async def _run():
        nb = NativeBrowser()
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "about:blank", "display_url": "about:blank", "title": ""}],
        })
        assert nb.status()["display_url"] == ""

    asyncio.run(_run())


def test_navigate_updates_active_tab():
    async def _run():
        nb = NativeBrowser()
        nb.bridge._ws = _FakeWS()
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "about:blank", "display_url": "", "title": ""}],
        })

        async def _fake_call(cmd, timeout=10.0, **args):
            return {}

        nb.bridge.call = _fake_call
        await nb.navigate("https://example.com")
        tab = nb._tabs[0]
        assert tab["url"] == "https://example.com"
        assert tab["display_url"] == "https://example.com"
        assert tab["loading"] is True

    asyncio.run(_run())


def test_read_for_model_after_tabs():
    async def _run():
        nb = NativeBrowser()
        nb.bridge._ws = _FakeWS()

        async def _fake_call(cmd, timeout=10.0, **args):
            if cmd == "evaluate":
                return {"value": "hello"}
            if cmd == "capture":
                return {"data": "img"}
            return {}

        nb.bridge.call = _fake_call
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "https://x", "display_url": "https://x", "title": "X"}],
        })
        out = await nb.read_for_model()
        assert "https://x" in out["text"]

    asyncio.run(_run())


def test_read_for_model_sends_an_invoked_expression_and_reads_the_text():
    async def _run():
        nb = NativeBrowser()
        nb.bridge._ws = _FakeWS()
        seen = {}

        async def _fake_call(cmd, timeout=10.0, **args):
            if cmd == "evaluate":
                seen["expression"] = args["expression"]
                return {"value": "hello   world"}
            return {}

        nb.bridge.call = _fake_call
        await nb.on_bridge_event({
            "event": "tabs",
            "active": 0,
            "tabs": [{"url": "https://x", "display_url": "https://x", "title": "X"}],
        })
        out = await nb.read_for_model()
        assert seen["expression"].rstrip().endswith(")(null)")
        assert "hello world" in out["text"]

    asyncio.run(_run())


def test_read_selection_reads_the_value_key():
    async def _run():
        nb = NativeBrowser()
        nb.bridge._ws = _FakeWS()

        async def _fake_call(cmd, timeout=10.0, **args):
            return {"value": "picked text"} if cmd == "evaluate" else {}

        nb.bridge.call = _fake_call
        assert await nb.read_selection() == "picked text"

    asyncio.run(_run())


def test_active_picks_native_only_when_connected():
    # active() imports inapp_browser_native at call time. Other tests drop that
    # module from sys.modules, so use the module active() will see, not the
    # `native` imported at the top of this file.
    from services import inapp_browser as mod
    from services import inapp_browser_native as _n
    live = _n.native
    prior = live.bridge._ws
    try:
        live.bridge._ws = None
        assert mod.active() is mod.session
        live.bridge._ws = object()
        assert mod.active() is live
    finally:
        live.bridge._ws = prior

def test_new_blank_tab_is_announced_blank_not_with_the_previous_tabs_url():
    """The address bar must stay empty in a new tab. nav events used to carry the old tab's URL."""
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        await nb._set_tabs([{"url": "https://a.com/", "display_url": "https://a.com/", "title": "A"}], 0)
        nb.status()
        q = nb.subscribe()
        await nb._set_tabs([
            {"url": "https://a.com/", "title": "A"},
            {"url": "about:blank", "title": ""},
        ], 1)
        navs = []
        while not q.empty():
            ev = q.get_nowait()
            if ev["type"] == "nav":
                navs.append(ev)
        assert navs and all(ev["display_url"] == "" for ev in navs)
        assert nb.status()["display_url"] == ""

    asyncio.run(_run())


def test_switching_back_to_a_tab_announces_that_tabs_url():
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        tabs = [
            {"url": "https://a.com/", "title": "A", "loading": False},
            {"url": "about:blank", "title": ""},
        ]
        await nb._set_tabs(tabs, 1)
        q = nb.subscribe()
        await nb._set_tabs(tabs, 0)
        navs = []
        while not q.empty():
            ev = q.get_nowait()
            if ev["type"] == "nav":
                navs.append(ev)
        assert navs and navs[-1]["display_url"] == "https://a.com/"

    asyncio.run(_run())


def test_hard_reload_asks_the_desktop_shell_and_returns_status():
    async def _run():
        nb = NativeBrowser()
        nb.bridge.bind(nb)
        ws = _FakeWS()
        await nb.bridge.attach(ws)
        await nb._set_tabs([{"url": "https://a.com/", "display_url": "https://a.com/", "title": "A"}], 0)
        task = asyncio.create_task(nb.hard_reload())
        deadline = time.time() + 1
        req = None
        while time.time() < deadline and req is None:
            await asyncio.sleep(0)
            req = next((m for m in ws.sent if m.get("cmd") == "hardReload"), None)
        assert req is not None
        await nb.bridge.on_message({"id": req["id"], "ok": True, "result": {"host": "a.com", "cookies": 2}})
        st = await asyncio.wait_for(task, timeout=1)
        assert st["display_url"] == "https://a.com/"
        await nb.bridge.detach(ws)

    asyncio.run(_run())


def test_hard_reload_without_the_desktop_shell_is_a_browser_error():
    async def _run():
        with pytest.raises(BrowserError):
            await NativeBrowser().hard_reload()

    asyncio.run(_run())
