"""Real-Chromium screencast pulse / sharpen behavior."""
import asyncio
import time

import pytest


@pytest.mark.browser
def test_pulse_still_page():
    pytest.importorskip("playwright")

    async def _run():
        from services.inapp_browser import BrowserSession

        browser = BrowserSession()
        await browser.start()
        try:
            from urllib.parse import quote
            html = '<html><body style="margin:0;background:#224">still</body></html>'
            await browser._page.goto("data:text/html," + quote(html))
            await browser.set_viewport(900, 600, 1.5)
            await browser.start_screencast()
            browser.note_client(1)
            await asyncio.sleep(1)
            s0 = browser._sharp_count
            live0 = browser._live_shown
            await asyncio.sleep(5)
            assert browser._sharp_count - s0 <= 1
            assert browser._live_shown - live0 <= 6
            await browser.mouse("mouseWheel", 100, 100, delta_y=120)
            await asyncio.sleep(2)
            assert browser._sharp_count - s0 >= 1
        finally:
            browser.note_client(-1)
            await browser.stop()

    asyncio.run(_run())


@pytest.mark.browser
def test_pulse_blinking_caret():
    pytest.importorskip("playwright")

    async def _run():
        from services.inapp_browser import BrowserSession

        browser = BrowserSession()
        await browser.start()
        try:
            from urllib.parse import quote
            html = '<html><body><input autofocus value=""></body></html>'
            await browser._page.goto("data:text/html," + quote(html))
            await browser.set_viewport(900, 600, 1.5)
            await browser.start_screencast()
            browser.note_client(1)
            await asyncio.sleep(1)
            sharp0 = browser._sharp_count
            live0 = browser._live_shown
            await asyncio.sleep(6)
            assert browser._sharp_count - sharp0 <= 1
            assert browser._live_shown - live0 <= 16
        finally:
            browser.note_client(-1)
            await browser.stop()

    asyncio.run(_run())