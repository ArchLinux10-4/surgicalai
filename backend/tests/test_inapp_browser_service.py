"""Bookkeeping for the in-app browser. No Chromium."""
import asyncio

import pytest

from services.inapp_browser import (
    BrowserSession,
    _Tab,
    _launch_args,
    coalesce_continuous,
    cookies_for_host,
    display_from_live_url,
    normalize_url,
    picked_node_from_payload,
    rewrite_for_docker,
)


class _Page:
    def __init__(self):
        self.urls = []
        self.viewport = None
        self.closed = False
        self.front = False
        self.listeners = {}
        self.main_frame = self

    def on(self, event, callback):
        self.listeners.setdefault(event, []).append(callback)

    async def goto(self, url, **kwargs):
        self.urls.append(url)

    async def title(self):
        return "Title"

    async def evaluate(self, *args, **kwargs):
        if args and isinstance(args[0], str) and "selectionStart" in args[0]:
            return "selected-text"
        return ""

    async def screenshot(self, **kwargs):
        return b"\x89PNG\r\n"

    async def set_viewport_size(self, size):
        self.viewport = size

    async def bring_to_front(self):
        self.front = True

    async def close(self):
        self.closed = True


class _CDP:
    def __init__(self, browser):
        self.browser = browser
        self.calls = []
        self.listeners = {}
        self.history_entries = [{"id": 1, "url": "about:blank"}]
        self.history_idx = 0
        self._next_id = 2

    def on(self, event, callback):
        self.listeners.setdefault(event, []).append(callback)

    def push_url(self, url: str) -> None:
        self.history_entries.append({"id": self._next_id, "url": url})
        self._next_id += 1
        self.history_idx = len(self.history_entries) - 1

    async def send(self, method, params=None):
        params = params or {}
        qsize = self.browser._frame_queue.qsize() if self.browser is not None else 0
        self.calls.append((method, params, qsize))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "main-frame", "url": "about:blank"}}}
        if method == "Page.getNavigationHistory":
            return {
                "currentIndex": self.history_idx,
                "entries": [
                    {"id": entry["id"], "url": entry["url"], "title": ""}
                    for entry in self.history_entries
                ],
            }
        if method == "Page.navigateToHistoryEntry":
            entry_id = params.get("entryId")
            for index, entry in enumerate(self.history_entries):
                if entry["id"] == entry_id:
                    self.history_idx = index
                    tab = self.browser._active_tab()
                    if tab is not None:
                        url = entry["url"]
                        tab.url = url
                        shown = display_from_live_url(url)
                        tab.display_url = shown or url
            return {}
        if method == "Page.captureScreenshot":
            return {"data": "snap-jpeg"}
        return {}


class _NavPage(_Page):
    def __init__(self, cdp: _CDP):
        super().__init__()
        self._cdp = cdp

    async def goto(self, url, **kwargs):
        await super().goto(url)
        self._cdp.push_url(url)


def test_normalize_and_docker_rewrite(monkeypatch):
    assert normalize_url("example.com/a") == "https://example.com/a"
    assert normalize_url("localhost:5173/app") == "http://localhost:5173/app"
    monkeypatch.delenv("SURGICALAI_IN_DOCKER", raising=False)
    nav, display = rewrite_for_docker(normalize_url("localhost:5173/app"))
    assert nav == display == "http://localhost:5173/app"
    monkeypatch.setenv("SURGICALAI_IN_DOCKER", "1")
    nav, display = rewrite_for_docker(normalize_url("localhost:5173/app"))
    assert display == "http://localhost:5173/app"
    assert nav == "http://host.docker.internal:5173/app"
    nav, display = rewrite_for_docker(normalize_url("example.com"))
    assert nav == display == "https://example.com"


def test_navigate_rewrites_localhost_and_history(monkeypatch):
    monkeypatch.setenv("SURGICALAI_IN_DOCKER", "1")

    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        page = _NavPage(cdp)
        browser._browser = object()
        browser._tabs = [_Tab(page=page, cdp=cdp, main_frame_id="main-frame")]
        browser._active = 0
        await browser.navigate("localhost:5173/app")
        assert page.urls == ["http://host.docker.internal:5173/app"]
        assert browser._display_url == "http://localhost:5173/app"
        await browser.navigate("https://example.com/x")
        await browser.back()
        assert browser._display_url == "http://localhost:5173/app"
        assert browser.status()["can_go_forward"] is True
        assert any(call[0] == "Page.navigateToHistoryEntry" for call in cdp.calls)
        await browser.forward()
        assert browser._display_url == "https://example.com/x"
        tab = browser._active_tab()
        assert tab.history_idx == len(tab.history_entries) - 1

    asyncio.run(_run())


def test_screencast_acks_before_enqueue_and_drops_oldest():
    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._cdp = cdp
        await browser._on_screencast_frame({"sessionId": 1, "data": "one", "metadata": {"deviceWidth": 10}})
        assert cdp.calls[0][0] == "Page.screencastFrameAck"
        assert cdp.calls[0][2] == 0
        assert browser._frame_queue.qsize() == 1
        await browser._on_screencast_frame({"sessionId": 2, "data": "two", "metadata": {}})
        await browser._on_screencast_frame({"sessionId": 3, "data": "three", "metadata": {}})
        assert cdp.calls[2][2] == 2
        assert browser._frame_queue.qsize() == 2
        assert browser._frame_queue.get_nowait()["data"] == "two"
        assert browser._frame_queue.get_nowait()["data"] == "three"

    asyncio.run(_run())


def test_wheel_deltas_accumulate():
    pending = {}
    coalesce_continuous(pending, "mouseWheel", {"x": 1, "y": 2, "dx": 0, "dy": 4})
    coalesce_continuous(pending, "mouseWheel", {"x": 3, "y": 5, "dx": 1, "dy": 6})
    assert pending["mouseWheel"]["x"] == 3
    assert pending["mouseWheel"]["y"] == 5
    assert pending["mouseWheel"]["dx"] == 1
    assert pending["mouseWheel"]["dy"] == 10


def test_pick_payload_becomes_a_node_and_is_broadcast():
    node = picked_node_from_payload({
        "tag": "h1", "id": "target", "classes": ["title"], "text": "Hello",
        "cssPath": "#target", "rect": {"x": 1, "y": 2, "width": 10, "height": 8},
    }, screenshot_b64="abc", page_url="http://localhost:5000")
    assert node["tag"] == "h1"
    assert node["el_id"] == "target"
    assert node["css_path"] == "#target"
    assert node["screenshot_png_b64"] == "abc"
    assert node["page_url"] == "http://localhost:5000"

    async def _run():
        browser = BrowserSession()
        browser._page = _Page()
        browser._display_url = "http://localhost:5000"
        q = browser.subscribe()
        await browser._on_pick(None, {
            "tag": "h1", "id": "target", "classes": ["title"], "text": "Hello",
            "cssPath": "#target", "rect": {"x": 4, "y": 6, "width": 20, "height": 12},
        })
        event = q.get_nowait()
        assert event["type"] == "pick"
        assert event["node"]["tag"] == "h1"
        assert event["node"]["el_id"] == "target"
        assert event["node"]["screenshot_png_b64"]
        assert event["node"]["page_url"] == "http://localhost:5000"

    asyncio.run(_run())


def test_idle_shutdown_arms_only_when_no_viewers():
    async def _run():
        browser = BrowserSession()
        browser.idle_seconds = 3600
        browser.note_client(1)
        assert browser._idle_task is None
        browser.note_client(1)
        assert browser._idle_task is None
        browser.note_client(-1)
        assert browser._idle_task is None
        browser.note_client(-1)
        assert browser._idle_task is not None
        browser.note_client(1)
        assert browser._idle_task is None
        browser._cancel_idle()

    asyncio.run(_run())


def test_tabs_switch_screencast_and_refuse_the_last_close():
    async def _run():
        browser = BrowserSession()
        browser._browser = object()
        page_a, page_b = _Page(), _Page()
        cdp_a, cdp_b = _CDP(browser), _CDP(browser)
        browser._tabs = [
            _Tab(page=page_a, cdp=cdp_a, display_url="http://a", title="A"),
            _Tab(page=page_b, cdp=cdp_b, display_url="http://b", title="B"),
        ]
        browser._active = 0
        browser._screencast_on = True
        await browser.switch_tab(1)
        assert browser._active == 1
        assert page_b.front is True
        assert any(call[0] == "Page.stopScreencast" for call in cdp_a.calls)
        assert any(call[0] == "Page.startScreencast" for call in cdp_b.calls)
        assert any(call[0] == "Page.captureScreenshot" for call in cdp_b.calls)
        assert browser.status()["active_tab"] == 1
        assert browser.status()["tabs"][1]["active"] is True
        browser._drain_frames()
        await browser._on_screencast_frame({"sessionId": 9, "data": "stale"}, browser._tabs[0])
        assert browser._frame_queue.qsize() == 0
        assert any(call[0] == "Page.screencastFrameAck" for call in cdp_a.calls)
        await browser.close_tab(1)
        assert len(browser._tabs) == 1
        assert browser._active == 0
        assert page_b.closed is True
        try:
            await browser.close_tab(0)
            raise AssertionError("last tab closed")
        except Exception as exc:
            assert "last tab" in str(exc).lower()

    asyncio.run(_run())


def test_open_tab_applies_device_scale_after_viewport():
    async def _run():
        browser = BrowserSession()
        browser._browser = object()
        browser._dpr = 2.0
        browser._viewport = (800, 600)

        class _Ctx:
            def __init__(self):
                self.page = _Page()
                self.cdp = _CDP(browser)

            async def new_page(self):
                return self.page

            async def new_cdp_session(self, page):
                return self.cdp

        ctx = _Ctx()
        browser._context = ctx
        index = await browser._open_tab()
        assert index == 0
        methods = [call[0] for call in ctx.cdp.calls]
        assert "Page.enable" in methods
        assert methods.index("Emulation.setFocusEmulationEnabled") < methods.index("Emulation.setDeviceMetricsOverride")
        metrics = next(call[1] for call in ctx.cdp.calls if call[0] == "Emulation.setDeviceMetricsOverride")
        assert metrics["deviceScaleFactor"] == 2.0
        assert metrics["width"] == 800

    asyncio.run(_run())


def test_set_viewport_overrides_device_scale_and_ignores_tiny_changes():
    async def _run():
        browser = BrowserSession()
        page = _Page()
        cdp = _CDP(browser)
        browser._tabs = [_Tab(page=page, cdp=cdp)]
        browser._viewport = (100, 100)
        browser._dpr = 1.0
        await browser.set_viewport(400, 300, 2)
        assert page.viewport is None
        metrics = [call for call in cdp.calls if call[0] == "Emulation.setDeviceMetricsOverride"]
        assert metrics[-1][1]["deviceScaleFactor"] == 1.0
        assert metrics[-1][1]["width"] == 400
        cdp.calls.clear()
        await browser.set_viewport(408, 308, 2)
        assert cdp.calls == []

    asyncio.run(_run())


def test_start_screencast_clamps_dpr_and_quality():
    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._browser = object()
        browser._tabs = [_Tab(page=_Page(), cdp=cdp)]
        browser._active = 0
        browser._viewport = (1000, 800)
        browser._dpr = 2.5
        await browser.start_screencast()
        start = next(call for call in cdp.calls if call[0] == "Page.startScreencast")
        assert start[1]["quality"] == 70
        assert start[1]["maxWidth"] == 2500
        assert start[1]["maxHeight"] == 2000

    asyncio.run(_run())


def test_read_selection():
    async def _run():
        browser = BrowserSession()
        page = _Page()
        browser._browser = object()
        browser._tabs = [_Tab(page=page, cdp=_CDP(browser))]
        browser._active = 0
        text = await browser.read_selection()
        assert text == "selected-text"

    asyncio.run(_run())


def test_key_accepts_commands():
    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._browser = object()
        browser._tabs = [_Tab(page=_Page(), cdp=cdp)]
        browser._active = 0
        await browser.key("keyDown", "a", "KeyA", "a", 4, 65, commands=["selectAll"])
        payload = next(call[1] for call in cdp.calls if call[0] == "Input.dispatchKeyEvent")
        assert payload["commands"] == ["selectAll"]

    asyncio.run(_run())


def test_dialog_reply_accepts():
    async def _run():
        browser = BrowserSession()

        class _Dialog:
            def __init__(self):
                self.accepted = False

            async def accept(self, text=""):
                self.accepted = True

            async def dismiss(self):
                pass

        dialog = _Dialog()
        task = asyncio.create_task(browser._on_dialog(dialog))
        await asyncio.sleep(0)
        await browser.reply_dialog(1, True)
        await task
        assert dialog.accepted is True

    asyncio.run(_run())


def test_read_for_model_text_shape():
    async def _run():
        browser = BrowserSession()
        browser._browser = object()

        class _ReadPage(_Page):
            async def evaluate(self, *args, **kwargs):
                return "Hello   world"

            async def screenshot(self, **kwargs):
                assert kwargs.get("type") == "jpeg"
                assert kwargs.get("scale") == "css"
                return b"jpeg-bytes"

        page = _ReadPage()
        browser._tabs = [_Tab(page=page, cdp=_CDP(browser), display_url="http://localhost:5000", title="Matcher")]
        browser._console.append({"kind": "error", "text": "boom", "ts": 1})
        result = await browser.read_for_model()
        assert "Tabs:" in result["text"]
        assert "[0]* Matcher — http://localhost:5000" in result["text"]
        assert "Visible text (tab 0):\nHello world" in result["text"]
        assert "[error] boom" in result["text"]
        assert result["tab"] == 0
        assert result["image_jpeg_b64"]

    asyncio.run(_run())


def test_sharpen_due_waits_past_caret_blink(monkeypatch):
    monkeypatch.setenv("SURGICALAI_BROWSER_SHARPEN", "1")
    browser = BrowserSession()
    browser._screencast_on = True
    browser._frame_seq = 3
    browser._sharpened_seq = -1
    now = 1000.0
    browser._last_screencast_at = now - 0.5
    browser._last_input_at = now - 10
    assert browser._sharpen_due(now) is False
    browser._last_screencast_at = now - 0.8
    assert browser._sharpen_due(now) is True
    browser._sharpened_seq = browser._frame_seq
    assert browser._sharpen_due(now) is False


def test_sharpen_loop_fires_once_when_idle(monkeypatch):
    import time

    monkeypatch.setattr("services.inapp_browser._SHARPEN_TICK_S", 0.01)
    monkeypatch.setenv("SURGICALAI_BROWSER_SHARPEN", "1")

    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._browser = object()
        browser._tabs = [_Tab(page=_Page(), cdp=cdp)]
        browser._clients = 1
        browser._screencast_on = True
        browser._frame_seq = 4
        browser._sharpened_seq = -1
        browser._last_screencast_at = time.time() - 2
        browser._last_input_at = time.time() - 10

        class _CapCDP(_CDP):
            async def send(self, method, params=None):
                if method == "Page.captureScreenshot":
                    self.calls.append((method, params))
                    return {"data": "snap"}
                return await super().send(method, params)

        cap = _CapCDP(browser)
        browser._tabs[0].cdp = cap
        task = asyncio.create_task(browser._sharpen_loop())
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        caps = [c for c in cap.calls if c[0] == "Page.captureScreenshot"]
        assert len(caps) == 1
        assert browser._sharpened_seq == 4

    asyncio.run(_run())


def test_differing_echo_is_shown_and_retries_are_bounded():
    import time

    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._cdp = cdp
        browser._sharp_in_flight = False
        browser._sharp_done_at = time.time()
        browser._sharp_started_at = time.time() - 1
        browser._last_input_at = time.time() - 5
        browser._last_live_hash = hash("a")
        browser._frame_seq = 0
        tab = _Tab(page=_Page(), cdp=cdp)
        browser._tabs = [tab]
        await browser._on_screencast_frame({"sessionId": 1, "data": "b", "metadata": {}}, tab=tab)
        assert browser._frame_seq == 1
        await browser._on_screencast_frame({"sessionId": 1, "data": "c", "metadata": {}}, tab=tab)
        assert browser._frame_seq == 2
        await browser._on_screencast_frame({"sessionId": 1, "data": "d", "metadata": {}}, tab=tab)
        assert browser._frame_seq == 2
        assert browser._live_shown == 3

    asyncio.run(_run())


def test_identical_echo_is_dropped():
    import time

    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._cdp = cdp
        browser._sharp_done_at = time.time()
        browser._sharp_started_at = time.time() - 1
        browser._last_input_at = time.time() - 5
        browser._last_live_hash = hash("same")
        before = browser._live_shown
        await browser._on_screencast_frame({"sessionId": 1, "data": "same", "metadata": {}})
        assert browser._live_shown == before
        assert browser._echo_dropped == 1

    asyncio.run(_run())


def test_snapshot_dropped_when_live_frame_arrives_mid_capture():
    async def _run():
        browser = BrowserSession()

        class _LateCDP(_CDP):
            async def send(self, method, params=None):
                if method == "Page.captureScreenshot":
                    browser._live_shown += 1
                    return {"data": "snap"}
                return await super().send(method, params)

        browser._browser = object()
        browser._tabs = [_Tab(page=_Page(), cdp=_LateCDP(browser))]
        ok = await browser.push_snapshot(sharp=False)
        assert ok is False

    asyncio.run(_run())


def test_sharp_snapshot_is_png():
    async def _run():
        browser = BrowserSession()
        cdp = _CDP(browser)
        browser._browser = object()
        browser._tabs = [_Tab(page=_Page(), cdp=cdp)]
        await browser.push_snapshot(sharp=True)
        shot = next(call for call in cdp.calls if call[0] == "Page.captureScreenshot")
        assert shot[1]["format"] == "png"

    asyncio.run(_run())


def test_sharpen_env_flag_off(monkeypatch):
    import time
    monkeypatch.setenv("SURGICALAI_BROWSER_SHARPEN", "0")
    browser = BrowserSession()
    browser._screencast_on = True
    browser._frame_seq = 1
    assert browser._sharpen_due(time.time()) is False


def test_launch_args_force_device_scale(monkeypatch):
    monkeypatch.setenv("SURGICALAI_BROWSER_DSF", "1.5")
    args = _launch_args()
    assert "--force-device-scale-factor=1.5" in args


def test_probe_frameable_unreachable():
    from unittest.mock import patch
    from routers.inapp_browser import _probe_frameable

    async def _run():
        with patch("urllib.request.urlopen", side_effect=OSError("nope")):
            return await _probe_frameable("http://localhost:5173")

    res = asyncio.run(_run())
    assert res["frameable"] is False
    assert res["reason"] == "unreachable"

def test_cookies_for_host_matches_host_and_domain_cookies_only():
    jar = [
        {"name": "domain", "domain": ".example.com"},
        {"name": "host", "domain": "app.example.com"},
        {"name": "apex_only", "domain": "example.com"},
        {"name": "other_site", "domain": "other.example.org"},
        {"name": "lookalike", "domain": "notexample.com"},
        {"name": "sibling", "domain": "www.example.com"},
    ]
    assert [c["name"] for c in cookies_for_host(jar, "app.example.com")] == ["domain", "host"]
    assert [c["name"] for c in cookies_for_host(jar, "example.com")] == ["domain", "apex_only"]
    assert cookies_for_host(jar, "") == []


def test_hard_reload_clears_cache_and_only_this_sites_cookies_then_reloads():
    class _Jar(_CDP):
        async def send(self, method, params=None):
            if method == "Network.getAllCookies":
                self.calls.append((method, params or {}, 0))
                return {"cookies": [
                    {"name": "sid", "domain": ".example.com", "path": "/"},
                    {"name": "keep", "domain": "other.org", "path": "/"},
                ]}
            return await super().send(method, params)

    async def _run():
        browser = BrowserSession()
        cdp = _Jar(browser)
        page = _NavPage(cdp)
        browser._browser = object()
        browser._tabs = [_Tab(page=page, cdp=cdp, main_frame_id="main-frame")]
        browser._active = 0
        browser._url = "https://app.example.com/x"
        reloaded = []

        async def fake_reload():
            reloaded.append(True)
            return {"ok": True}

        browser.reload = fake_reload
        out = await browser.hard_reload()
        methods = [c[0] for c in cdp.calls]
        assert "Network.clearBrowserCache" in methods
        deleted = [c[1] for c in cdp.calls if c[0] == "Network.deleteCookies"]
        assert deleted == [{"name": "sid", "domain": ".example.com", "path": "/"}]
        assert reloaded == [True] and out == {"ok": True}

    asyncio.run(_run())
