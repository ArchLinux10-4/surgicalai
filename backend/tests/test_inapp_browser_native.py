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


def test_active_picks_native_only_when_connected():
    from services import inapp_browser as mod
    native.bridge._ws = None
    assert mod.active() is mod.session
    native.bridge._ws = object()
    assert mod.active() is native
    native.bridge._ws = None