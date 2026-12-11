"""use_browser actions against a fake driver."""
import asyncio
import json

import pytest

from services.browser_agent import actions
from services.browser_agent.driver import DriverError


class FakeDriver:
    name = "fake"

    def __init__(self, page=None, tabs=None):
        self.calls = []
        self.page = page or {}
        self._tabs = tabs or [{"index": 0, "title": "A", "display_url": "http://a", "active": True}]
        self._console = []
        self.loading = False

    async def eval(self, expression, timeout=10.0):
        # expression ends with ("<method>", {...args})
        tail = expression.rsplit(")(", 1)[1].rstrip(")")
        method, _, rest = tail.partition(", ")
        method = json.loads(method)
        self.calls.append(("eval", method, json.loads(rest)))
        out = self.page.get(method, {"ok": True})
        if isinstance(out, Exception):
            raise out
        return out(json.loads(rest)) if callable(out) else out

    async def click(self, x, y, count=1):
        self.calls.append(("click", x, y, count))

    async def key(self, name):
        self.calls.append(("key", name))

    async def insert_text(self, text):
        self.calls.append(("text", text))

    async def screenshot(self, width):
        self.calls.append(("shot", width))
        return "QUJD"

    async def navigate(self, url):
        self.calls.append(("navigate", url))

    async def back(self):
        self.calls.append(("back",))

    async def forward(self):
        self.calls.append(("forward",))

    async def reload(self):
        self.calls.append(("reload",))

    async def new_tab(self, url):
        self.calls.append(("new_tab", url))

    async def switch_tab(self, i):
        self.calls.append(("switch_tab", i))

    async def close_tab(self, i):
        self.calls.append(("close_tab", i))

    def status(self):
        return {"display_url": "http://a", "loading": self.loading, "tabs": self._tabs}

    def console(self):
        return self._console


SNAP = {"ok": True, "url": "http://a", "title": "T", "lines": ['- button "Go" [ref=e1]'], "scrollY": 0, "scrollMax": 0,
        "ready": "complete"}


def _driver(**extra):
    page = {"snapshot": SNAP, "info": {"ok": True, "ready": "complete", "width": 900},
            "resolve": {"ok": True, "x": 5, "y": 6, "disabled": False}}
    page.update(extra)
    return FakeDriver(page)


def _run(driver, call):
    return asyncio.run(actions.run(driver, call))


def test_snapshot_has_markers():
    res = _run(_driver(), {"action": "snapshot"})
    assert res.ok and "<browser_snapshot>" in res.text and "ref=e1" in res.text


def test_click_resolves_then_clicks_and_returns_snapshot():
    d = _driver()
    res = _run(d, {"action": "click", "ref": "e1", "snap": True})
    assert res.ok and res.text.startswith("OK click.") and "<browser_snapshot>" in res.text
    assert ("click", 5, 6, 1) in d.calls
    assert d.calls.index(("eval", "resolve", {"ref": "e1"})) < d.calls.index(("click", 5, 6, 1))


def test_click_without_snapshot_skips_it():
    res = _run(_driver(), {"action": "click", "ref": "e1", "snap": False})
    assert res.text == "OK click."


def test_double_click():
    d = _driver()
    _run(d, {"action": "click", "ref": "e1", "double": True, "snap": False})
    assert ("click", 5, 6, 2) in d.calls


def test_stale_ref_gives_teaching_message():
    d = _driver(resolve={"ok": False, "error": "STALE_REF"})
    with pytest.raises(DriverError) as err:
        _run(d, {"action": "click", "ref": "e9"})
    assert "STALE_REF" in str(err.value) and "new snapshot" in str(err.value)


def test_disabled_element_is_refused():
    d = _driver(resolve={"ok": True, "x": 1, "y": 1, "disabled": True})
    with pytest.raises(DriverError):
        _run(d, {"action": "click", "ref": "e1"})


def test_type_clears_inserts_and_submits():
    d = _driver(prepare={"ok": True})
    _run(d, {"action": "type", "ref": "e2", "text": "hello", "clear": True, "submit": True, "snap": False})
    assert ("text", "hello") in d.calls and ("key", "Enter") in d.calls
    assert ("eval", "prepare", {"ref": "e2", "clear": True}) in d.calls


def test_type_empty_text_with_clear_presses_backspace():
    d = _driver(prepare={"ok": True})
    _run(d, {"action": "type", "ref": "e2", "text": "", "clear": True, "snap": False})
    assert ("key", "Backspace") in d.calls and not any(c[0] == "text" for c in d.calls)


def test_press_and_scroll_and_select():
    d = _driver(scroll={"ok": True}, choose={"ok": True})
    _run(d, {"action": "press", "key": "Tab", "snap": False})
    _run(d, {"action": "scroll", "direction": "down", "amount": 2, "snap": False})
    _run(d, {"action": "select", "ref": "e3", "value": "b", "snap": False})
    assert ("key", "Tab") in d.calls
    assert ("eval", "scroll", {"ref": None, "direction": "down", "amount": 2}) in d.calls
    assert ("eval", "choose", {"ref": "e3", "value": "b"}) in d.calls


def test_select_missing_option_lists_options():
    d = _driver(choose={"ok": False, "error": "NO_OPTION", "options": ["a", "b"]})
    with pytest.raises(DriverError) as err:
        _run(d, {"action": "select", "ref": "e3", "value": "z"})
    assert "NO_OPTION" in str(err.value) and "a" in str(err.value)


def test_closing_the_last_tab_and_bad_index_are_refused():
    d = _driver()
    with pytest.raises(DriverError):
        _run(d, {"action": "tab_close", "index": 0})
    with pytest.raises(DriverError):
        _run(d, {"action": "tab_switch", "index": 4})


def test_tab_switch_and_navigate():
    d = FakeDriver({"snapshot": SNAP, "info": {"ok": True, "ready": "complete"}},
                   tabs=[{"index": 0, "active": True}, {"index": 1}])
    _run(d, {"action": "tab_switch", "index": 1, "snap": False})
    _run(d, {"action": "navigate", "url": "http://b", "snap": False})
    assert ("switch_tab", 1) in d.calls and ("navigate", "http://b") in d.calls


def test_screenshot_is_capped_to_1280():
    d = FakeDriver({"info": {"ok": True, "width": 3000}})
    res = _run(d, {"action": "screenshot"})
    assert res.image_b64 == "QUJD" and ("shot", 1280) in d.calls


def test_tabs_console_network_dom():
    d = _driver(network={"ok": True, "page": {"status": 200, "ms": 5},
                         "rows": [{"status": 404, "ms": 3, "kind": "fetch", "url": "http://a/x"}]},
                dom={"ok": True, "html": "<b>x</b>", "truncated": False})
    d._console = [{"kind": "error", "text": "boom"}, {"kind": "response4xx5xx", "text": "404 http://a/x"}]
    assert "A - http://a" in _run(d, {"action": "tabs"}).text
    assert "[error] boom" in _run(d, {"action": "console"}).text
    net = _run(d, {"action": "network"}).text
    assert "404 3ms fetch http://a/x" in net and "404 http://a/x" in net
    assert "<b>x</b>" in _run(d, {"action": "dom", "ref": "e1"}).text


def test_wait_for_text():
    d = _driver(hasText={"ok": True, "found": True})
    assert _run(d, {"action": "wait", "text": "Done", "ms": 1000}).ok
    d2 = _driver(hasText={"ok": True, "found": False})
    res = asyncio.run(asyncio.wait_for(actions.run(d2, {"action": "wait", "text": "x", "ms": 0}), 20))
    assert not res.ok and "TIMEOUT" in res.text


def test_preflight_reports_app_page_and_password():
    d = _driver(resolve={"ok": True, "app": True, "password": True, "name": "Pass"})
    pre = asyncio.run(actions.preflight(d, {"action": "type", "ref": "e1"}))
    assert pre == {"url": "http://a", "app": True, "password": True, "name": "Pass"}
    d2 = _driver(info=DriverError("blocked"))
    pre2 = asyncio.run(actions.preflight(d2, {"action": "snapshot"}))
    assert pre2["app"] is False and pre2["url"] == "http://a"
