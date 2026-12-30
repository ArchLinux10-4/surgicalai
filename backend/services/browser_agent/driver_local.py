"""Driver for the offline agent browser: a separate Mac app window that only reaches this computer."""
from services.inapp_browser import BrowserError

from .driver import DriverError
from .driver_native import NativeDriver
from .policy import blocked_local_ports


class LocalNativeDriver(NativeDriver):
    name = "local"

    def __init__(self, native):
        super().__init__(native)
        self._last: dict = {}

    async def _call(self, cmd, timeout=10.0, **args):
        # The shared driver's eval, input and capture calls become ops on the agent browser.
        op = {"agentEval": "eval", "agentInput": "input", "capture": "capture"}.get(cmd, cmd)
        try:
            res = await self._n.bridge.call(
                "agentLocal", timeout=timeout, op=op,
                blocked_ports=sorted(blocked_local_ports()), **args)
        except BrowserError as exc:
            raise DriverError(str(exc)) from exc
        self._last = res.get("status") or self._last
        return res

    async def navigate(self, url):
        await self._call("navigate", timeout=30, url=url)

    async def back(self):
        await self._call("back")

    async def forward(self):
        await self._call("forward")

    async def reload(self):
        await self._call("reload")

    async def new_tab(self, url):
        raise DriverError("The offline browser has one tab. Use navigate.")

    async def switch_tab(self, index):
        raise DriverError("The offline browser has one tab.")

    close_tab = switch_tab

    def status(self):
        url = str(self._last.get("url") or "")
        # Status only changes on a call, so settling relies on the page's readyState.
        return {"url": url, "display_url": url, "title": self._last.get("title") or "",
                "loading": False, "tabs": [{"index": 0, "active": True, "display_url": url}]}

    def console(self):
        return list(self._last.get("console") or [])

    def keepalive(self, delta):
        pass
