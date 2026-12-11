"""Driver for Docker and ./start.sh installs: the headless Playwright BrowserSession."""
import asyncio
import base64

from services.inapp_browser import BrowserError

from .constants import KEYS
from .driver import DriverError


class PlaywrightDriver:
    name = "playwright"

    def __init__(self, session):
        self._s = session

    async def _wrap(self, coro):
        try:
            return await coro
        except BrowserError as exc:
            raise DriverError(str(exc)) from exc

    async def ensure(self):
        # In stream mode a local page may be shown to the user in an iframe while this
        # browser sits elsewhere; read_for_model loads the preview URL the same way.
        await self._wrap(self._s.ensure_preview_loaded())
        await self._wrap(self._s.ensure_started())

    async def eval(self, expression, timeout=10.0):
        page = self._s._page
        if page is None:
            raise DriverError("NOT_RUNNING")
        try:
            return await asyncio.wait_for(page.evaluate(expression), timeout)
        except asyncio.TimeoutError as exc:
            raise DriverError("TIMEOUT: the page did not respond.") from exc
        except Exception as exc:
            raise DriverError(str(exc)[:300]) from exc

    async def click(self, x, y, count=1):
        await self._wrap(self._s.mouse("mouseMoved", x, y))
        for n in range(1, int(count) + 1):
            await self._wrap(self._s.mouse("mousePressed", x, y, button="left", buttons=1, click_count=n))
            await self._wrap(self._s.mouse("mouseReleased", x, y, button="left", click_count=n))

    async def key(self, name):
        key, code, vk, text = KEYS[name]
        await self._wrap(self._s.key("keyDown", key, code, text, 0, vk))
        await self._wrap(self._s.key("keyUp", key, code, "", 0, vk))

    async def insert_text(self, text):
        await self._wrap(self._s.insert_text(text))

    async def screenshot(self, css_width):
        page = self._s._page
        if page is None:
            raise DriverError("NOT_RUNNING")
        try:
            jpeg = await page.screenshot(type="jpeg", quality=70, scale="css")
        except Exception as exc:
            raise DriverError(f"Screenshot failed: {str(exc)[:200]}") from exc
        return base64.b64encode(jpeg).decode("ascii")

    async def navigate(self, url):
        await self._wrap(self._s.navigate(url))

    async def back(self):
        await self._wrap(self._s.back())

    async def forward(self):
        await self._wrap(self._s.forward())

    async def reload(self):
        await self._wrap(self._s.reload())

    async def new_tab(self, url):
        await self._wrap(self._s.new_tab(url or None))

    async def switch_tab(self, index):
        await self._wrap(self._s.switch_tab(index))

    async def close_tab(self, index):
        await self._wrap(self._s.close_tab(index))

    def status(self):
        return self._s.status()

    def console(self):
        return self._s.console_entries(0)

    def keepalive(self, delta):
        self._s.note_client(delta)
