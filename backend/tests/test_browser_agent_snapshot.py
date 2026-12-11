"""snapshot.js against a real page. Skipped when Playwright is not installed."""
import asyncio

import pytest

pytest.importorskip("playwright.async_api")

from services.browser_agent.pagejs import page_call  # noqa: E402

_HTML = """<!doctype html><title>Fixture</title><body>
<h1>Shop</h1>
<button id="b" onclick="window.hit=1">Buy now</button>
<label for="n">Name</label><input id="n">
<input id="p" type="password" value="secret">
<select id="s"><option value="a">Alpha</option><option value="b">Beta</option></select>
<a href="/next">Next page</a>
<div id="host"></div>
<script>
const r = document.getElementById('host').attachShadow({mode: 'open'});
r.innerHTML = '<button id="sb">Shadow</button>';
</script></body>"""


def _run(coro):
    return asyncio.run(coro)


def test_snapshot_refs_and_actions():
    from playwright.async_api import async_playwright

    async def go():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.set_content(_HTML)

            async def call(method, arg=None):
                return await page.evaluate(page_call(method, arg))

            snap = await call("snapshot", {})
            text = "\n".join(snap["lines"])
            assert 'button "Buy now"' in text and 'link "Next page"' in text
            assert 'textbox "Name"' in text and "Shadow" in text
            assert "secret" not in text and 'value="(hidden)"' in text
            again = await call("snapshot", {})
            assert again["lines"] == snap["lines"]          # refs are stable
            ref = next(line for line in snap["lines"] if "Buy now" in line).split("ref=")[1].split("]")[0]
            spot = await call("resolve", {"ref": ref})
            assert spot["ok"] and spot["x"] > 0 and spot["password"] is False
            sel_ref = next(line for line in snap["lines"] if "combobox" in line).split("ref=")[1].split("]")[0]
            assert (await call("choose", {"ref": sel_ref, "value": "Beta"}))["ok"]
            assert await page.eval_on_selector("#s", "e => e.value") == "b"
            assert (await call("choose", {"ref": sel_ref, "value": "zzz"}))["error"] == "NO_OPTION"
            assert (await call("resolve", {"ref": "e999"}))["error"] == "STALE_REF"
            assert (await call("bogus", {}))["error"] == "BAD_METHOD"
            await browser.close()

    _run(go())


def test_long_page_list_follows_the_scroll_position():
    from playwright.async_api import async_playwright

    long_html = "<!doctype html><title>Long</title><body>" + "".join(
        f'<p><a href="/i{i}">Item {i}</a></p>' for i in range(1000)) + "</body>"

    async def go():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.set_content(long_html)

            async def call(method, arg=None):
                return await page.evaluate(page_call(method, arg))

            top = await call("snapshot", {})
            assert len(top["lines"]) == 400 and '"Item 0"' in top["lines"][0]
            assert (top["above"], top["below"], top["truncated"]) == (0, 600, True)
            await call("scroll", {"direction": "down", "amount": 10})
            mid = await call("snapshot", {})
            assert mid["above"] > 0 and f'"Item {mid["above"]}"' in mid["lines"][0]
            assert mid["above"] + len(mid["lines"]) + mid["below"] == 1000
            await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            end = await call("snapshot", {})
            assert end["below"] == 0 and '"Item 999"' in end["lines"][-1]
            await page.evaluate("window.scrollTo(0, 0)")
            assert (await call("snapshot", {}))["lines"] == top["lines"]
            small = await call("snapshot", {"maxChars": 500})
            assert len("\n".join(small["lines"])) <= 500 and small["below"] > 0
            await browser.close()

    _run(go())
