"""One function per use_browser action. Talks to a driver; knows nothing about approval."""
import asyncio
import time
from dataclasses import dataclass

from . import format as fmt
from .constants import (CONSOLE_MAX_ENTRIES, DOM_MAX_CHARS, NETWORK_MAX_ENTRIES,
                        SCREENSHOT_MAX_WIDTH, SETTLE_TIMEOUT_S, SNAPSHOT_MAX_CHARS)
from .driver import DriverError
from .pagejs import page_call

STALE = "STALE_REF: that element is gone. Take a new snapshot and use a ref from it."


@dataclass
class Result:
    ok: bool
    text: str
    image_b64: str = ""


async def preflight(driver, call) -> dict:
    """What policy needs before acting: display URL, app-page flag, password flag."""
    method, arg = ("resolve", {"ref": call["ref"]}) if call.get("ref") else ("info", {})
    try:
        page = await driver.eval(page_call(method, arg), timeout=5) or {}
    except DriverError:
        page = {}                       # about:blank or a page that blocks evaluation
    status = driver.status()
    return {
        "url": status.get("display_url") or status.get("url") or "",
        "app": bool(page.get("app")),
        "password": bool(page.get("password")),
        "name": str(page.get("name") or ""),
    }


async def settle(driver) -> None:
    """Wait for the page to finish loading. Native navigate returns while loading; Playwright
    waits only for domcontentloaded."""
    await asyncio.sleep(0.15)
    deadline = time.monotonic() + SETTLE_TIMEOUT_S
    while time.monotonic() < deadline:
        if not driver.status().get("loading"):
            try:
                info = await driver.eval(page_call("info"), timeout=3) or {}
                if info.get("ready") in ("interactive", "complete"):
                    return
            except DriverError:
                pass
        await asyncio.sleep(0.25)


async def _page(driver, method, arg):
    out = await driver.eval(page_call(method, arg)) or {}
    if not out.get("ok"):
        err = str(out.get("error") or "failed")
        if err == "STALE_REF":
            raise DriverError(STALE)
        detail = out.get("options")
        raise DriverError(f"{err}: {detail}" if detail else err)
    return out


async def page_text(driver, full=False) -> str:
    snap = await driver.eval(page_call("snapshot", {"full": bool(full), "maxChars": SNAPSHOT_MAX_CHARS})) or {}
    return fmt.render_page(snap, driver.status().get("display_url") or "")


async def run(driver, call) -> Result:
    a = call["action"]
    if a == "snapshot":
        return Result(True, await page_text(driver, call.get("full")))
    if a == "tabs":
        rows = driver.status().get("tabs") or []
        return Result(True, "Tabs:\n" + "\n".join(
            f"[{t['index']}]{'*' if t.get('active') else ''} {t.get('title') or 'Untitled'} - {t.get('display_url') or ''}"
            for t in rows))
    if a == "console":
        rows = driver.console()[-CONSOLE_MAX_ENTRIES:]
        body = "\n".join(f"[{e.get('kind')}] {e.get('text')}" for e in rows) or "(empty)"
        return Result(True, "Console (untrusted page data):\n" + body)
    if a == "network":
        out = await _page(driver, "network", {"max": NETWORK_MAX_ENTRIES})
        body = "\n".join(f"{r['status'] or '-'} {r['ms']}ms {r['kind']} {r['url']}" for r in out["rows"]) or "(none)"
        failed = [e for e in driver.console() if e.get("kind") in ("requestfailed", "response4xx5xx")][-10:]
        if failed:
            body += "\nFailed:\n" + "\n".join(str(e.get("text")) for e in failed)
        return Result(True, f"Page: {out.get('page')}\nRequests (untrusted page data):\n{body}")
    if a == "dom":
        out = await _page(driver, "dom", {"ref": call.get("ref"), "selector": call.get("selector"), "max": DOM_MAX_CHARS})
        return Result(True, "HTML (untrusted page data):\n" + out["html"] + ("\n(cut short)" if out.get("truncated") else ""))
    if a == "screenshot":
        info = await driver.eval(page_call("info")) or {}
        width = min(int(info.get("width") or SCREENSHOT_MAX_WIDTH), SCREENSHOT_MAX_WIDTH)
        image = await driver.screenshot(width)
        return Result(bool(image), "Screenshot attached." if image else "Screenshot failed.", image)
    if a == "wait":
        if call.get("text"):
            deadline = time.monotonic() + max(call["ms"], 5000) / 1000
            found = False
            while time.monotonic() < deadline and not found:
                found = bool((await driver.eval(page_call("hasText", {"text": call["text"]})) or {}).get("found"))
                if not found:
                    await asyncio.sleep(0.3)
            return Result(found, "Text appeared." if found else "TIMEOUT: the text did not appear.")
        await asyncio.sleep(call["ms"] / 1000)
        return Result(True, "Waited.")

    # page-changing actions
    if a == "navigate":
        await driver.navigate(call["url"])
    elif a in ("back", "forward", "reload"):
        await getattr(driver, a)()
    elif a == "tab_new":
        await driver.new_tab(call.get("url") or "")
    elif a in ("tab_switch", "tab_close"):
        tabs = driver.status().get("tabs") or []
        if call["index"] >= len(tabs):
            raise DriverError("BAD_CALL: no such tab. Use the tabs action to list them.")
        if a == "tab_close" and len(tabs) <= 1:
            raise DriverError("BAD_CALL: the last tab cannot be closed.")   # the desktop ignores it silently
        await (driver.switch_tab if a == "tab_switch" else driver.close_tab)(call["index"])
    elif a == "click":
        spot = await _page(driver, "resolve", {"ref": call["ref"]})
        if spot.get("disabled"):
            raise DriverError("That element is disabled.")
        await driver.click(spot["x"], spot["y"], 2 if call.get("double") else 1)
    elif a == "type":
        spot = await _page(driver, "resolve", {"ref": call["ref"]})
        await driver.click(spot["x"], spot["y"], 1)
        await _page(driver, "prepare", {"ref": call["ref"], "clear": call.get("clear", True)})
        if call.get("text"):
            await driver.insert_text(call["text"])
        elif call.get("clear", True):
            await driver.key("Backspace")
        if call.get("submit"):
            await driver.key("Enter")
    elif a == "press":
        await driver.key(call["key"])
    elif a == "select":
        await _page(driver, "resolve", {"ref": call["ref"]})
        await _page(driver, "choose", {"ref": call["ref"], "value": call["value"]})
    elif a == "scroll":
        await _page(driver, "scroll", {"ref": call.get("ref"), "direction": call["direction"], "amount": call["amount"]})
    await settle(driver)
    text = f"OK {a}."
    if call.get("snap", True):
        text += "\n" + await page_text(driver)
    return Result(True, text)
