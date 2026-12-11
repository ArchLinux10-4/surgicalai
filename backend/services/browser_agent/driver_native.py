"""Driver for the Mac app: commands go over the Electron bridge."""
from services.inapp_browser import BrowserError

from .constants import KEYS
from .driver import DriverError


class NativeDriver:
    name = "native"

    def __init__(self, native):
        self._n = native

    async def _call(self, cmd, timeout=10.0, **args):
        try:
            return await self._n.bridge.call(cmd, timeout=timeout, **args)
        except BrowserError as exc:
            raise DriverError(str(exc)) from exc

    async def _wrap(self, coro):
        try:
            return await coro
        except BrowserError as exc:
            raise DriverError(str(exc)) from exc

    async def ensure(self):
        if not self._n.bridge.connected:
            raise DriverError("NOT_RUNNING")

    async def eval(self, expression, timeout=10.0):
        res = await self._call("agentEval", timeout=timeout + 2,
                               expression=expression, timeout_ms=int(timeout * 1000))
        if res.get("error"):
            raise DriverError(str(res["error"])[:300])
        return res.get("value")

    async def click(self, x, y, count=1):
        await self._call("agentInput", kind="click", x=float(x), y=float(y), count=int(count))

    async def key(self, name):
        key, code, vk, text = KEYS[name]
        await self._call("agentInput", kind="key", key=key, code=code, vk=vk, text=text)

    async def insert_text(self, text):
        await self._call("agentInput", kind="text", text=text)

    async def screenshot(self, css_width):
        # css_width is the argument Electron reads (tabs.mjs capture). The css_scale flag
        # that read_for_model passes is ignored there.
        cap = await self._call("capture", format="jpeg", quality=70, css_width=int(css_width))
        return cap.get("data") or ""

    async def navigate(self, url):
        await self._wrap(self._n.navigate(url))

    async def back(self):
        await self._wrap(self._n.back())

    async def forward(self):
        await self._wrap(self._n.forward())

    async def reload(self):
        await self._wrap(self._n.reload())

    async def new_tab(self, url):
        await self._wrap(self._n.new_tab(url or ""))

    async def switch_tab(self, index):
        await self._wrap(self._n.switch_tab(index))

    async def close_tab(self, index):
        await self._wrap(self._n.close_tab(index))

    def status(self):
        return self._n.status()

    def console(self):
        return self._n.console_entries(0)

    def keepalive(self, delta):
        self._n.note_client(delta)
