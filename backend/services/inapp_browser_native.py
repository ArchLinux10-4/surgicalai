"""Native in-app browser driven by the Electron desktop shell over a WebSocket bridge."""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import time
from collections import deque
from pathlib import Path

from services.inapp_browser import (
    BrowserError,
    _ALLOWED_PREFIXES,
    _JS_APPLY_STYLE,
    _JS_CLEAR_STYLE,
    _JS_VISIBLE_TEXT,
    _clean_css,
    _clean_token,
    browser_enabled,
    enqueue_latest,
    js_call,
    load_pick_script,
    normalize_url,
    picked_node_from_payload,
)

_BRIDGE_TOKEN_NAME = "browser-bridge-token"


def _shown(url: str) -> str:
    u = str(url or "")
    return "" if u.startswith(("about:", "data:")) else u


def bridge_token() -> str:
    override = (os.environ.get("SURGICALAI_BRIDGE_TOKEN_FILE") or "").strip()
    if override:
        path = Path(override)
    else:
        browse = (os.environ.get("SURGICALAI_BROWSE_ROOT") or "").strip()
        base = Path(browse) if browse else Path.home()
        path = base / ".surgicalai" / _BRIDGE_TOKEN_NAME
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class Bridge:
    def __init__(self) -> None:
        self._ws = None
        self._seq = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._native: NativeBrowser | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def connected(self) -> bool:
        return self._ws is not None

    def bind(self, native: NativeBrowser) -> None:
        self._native = native

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def attach(self, ws) -> None:
        if self._ws is not None and self._ws is not ws:
            try:
                await self._ws.close(code=1012)
            except Exception:
                pass
            await self._fail_pending(BrowserError("Desktop browser replaced"))
        self._ws = ws
        from services.inapp_browser import broadcast_mode
        await broadcast_mode()
        self._spawn(self._configure())

    async def _configure(self) -> None:
        try:
            await self.call("configure", pick_script=load_pick_script())
        except BrowserError:
            pass

    async def detach(self, ws) -> None:
        if self._ws is not ws:
            return
        self._ws = None
        await self._fail_pending(BrowserError("Desktop browser disconnected"))
        from services.inapp_browser import broadcast_mode
        await broadcast_mode()

    async def _fail_pending(self, exc: Exception) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    async def call(self, cmd: str, timeout: float = 10.0, **args) -> dict:
        if self._ws is None:
            raise BrowserError("Desktop browser is not connected.")
        self._seq += 1
        req_id = self._seq
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._ws.send_text(json.dumps({"id": req_id, "cmd": cmd, "args": args}))
        except Exception as exc:
            self._pending.pop(req_id, None)
            raise BrowserError(f"Bridge send failed: {exc}") from exc
        try:
            msg = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise BrowserError(f"Bridge command {cmd} timed out") from exc
        if not msg.get("ok"):
            raise BrowserError(str(msg.get("error") or f"Bridge command {cmd} failed"))
        result = msg.get("result")
        return result if isinstance(result, dict) else {}

    async def on_message(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return
        if "id" in msg:
            req_id = int(msg["id"])
            fut = self._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
            return
        event = msg.get("event")
        if not event or self._native is None:
            return
        if event == "pick":
            self._spawn(self._native.on_bridge_event(msg))
        else:
            await self._native.on_bridge_event(msg)


class NativeBrowser:
    def __init__(self) -> None:
        self.bridge = Bridge()
        self.bridge.bind(self)
        self._subscribers: set[asyncio.Queue] = set()
        self._console: deque = deque(maxlen=500)
        self._pick_mode = False
        self._viewport = (1280, 800)
        self._last_error: str | None = None
        self._tabs: list[dict] = []
        self._active = 0
        self._url = ""
        self._display_url = ""
        self._title = ""
        self._favicon = ""
        self._loading = False
        self._can_go_back = False
        self._can_go_forward = False
        self._snapshot_count = 0
        self._sharp_count = 0
        self._echo_dropped = 0
        self._clients = 0

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    async def _broadcast(self, event: dict) -> None:
        for q in list(self._subscribers):
            enqueue_latest(q, event)

    @property
    def clients(self) -> int:
        return self._clients

    def note_client(self, delta: int) -> None:
        self._clients = max(0, self._clients + delta)

    def console_entries(self, since: float = 0) -> list[dict]:
        return [e for e in self._console if float(e.get("ts") or 0) > float(since or 0)]

    async def next_frame(self) -> dict:
        raise BrowserError("No frames in native mode")

    def _active_tab(self) -> dict | None:
        if not self._tabs:
            return None
        i = min(max(self._active, 0), len(self._tabs) - 1)
        return self._tabs[i]

    def _tabs_payload(self) -> list[dict]:
        return [
            {
                "index": i,
                "title": t.get("title") or "",
                "display_url": _shown(t.get("display_url") or t.get("url") or ""),
                "loading": bool(t.get("loading")),
                "favicon": t.get("favicon") or "",
                "active": i == self._active,
            }
            for i, t in enumerate(self._tabs)
        ]

    async def _set_tabs(self, tabs, active) -> None:
        self._tabs = [dict(t) for t in (tabs or [])]
        for t in self._tabs:
            raw = t.get("display_url") or t.get("url") or ""
            t["display_url"] = _shown(raw)
        try:
            self._active = int(active if active is not None else 0)
        except (TypeError, ValueError):
            self._active = 0
        if self._tabs:
            self._active = min(max(self._active, 0), len(self._tabs) - 1)
        else:
            self._active = 0
        await self._broadcast_nav()
        await self._broadcast({"type": "tabs", "tabs": self._tabs_payload()})

    def _sync_active_tab(self) -> None:
        """Copy the active tab's fields into the cached ones that status() and nav events report."""
        tab = self._active_tab()
        if tab:
            self._url = str(tab.get("url") or "")
            self._display_url = _shown(str(tab.get("display_url") or tab.get("url") or ""))
            self._title = str(tab.get("title") or "")
            self._favicon = str(tab.get("favicon") or "")
            self._loading = bool(tab.get("loading"))
            self._can_go_back = bool(tab.get("can_go_back"))
            self._can_go_forward = bool(tab.get("can_go_forward"))

    def status(self) -> dict:
        self._sync_active_tab()
        return {
            "enabled": browser_enabled(),
            "running": self.bridge.connected,
            "url": self._url,
            "display_url": self._display_url,
            "title": self._title,
            "favicon": self._favicon,
            "loading": self._loading,
            "can_go_back": self._can_go_back,
            "can_go_forward": self._can_go_forward,
            "viewport": [self._viewport[0], self._viewport[1]],
            "pick_mode": self._pick_mode,
            "clients": self._clients,
            "last_error": self._last_error,
            "tabs": self._tabs_payload(),
            "active_tab": self._active if self._tabs else 0,
            "mode": "native" if self.bridge.connected else "stream",
        }

    async def ensure_started(self) -> None:
        if not self.bridge.connected:
            raise BrowserError("Desktop browser is not connected.")

    async def start(self) -> dict:
        await self.ensure_started()
        return self.status()

    async def stop(self) -> dict:
        return self.status()

    async def on_bridge_event(self, msg: dict) -> None:
        event = msg.get("event")
        if event == "tabs":
            await self._set_tabs(msg.get("tabs"), msg.get("active"))
            return
        if event == "state":
            if msg.get("tabs") is not None:
                await self._set_tabs(msg.get("tabs"), msg.get("active"))
                return
            kind = str(msg.get("kind") or "")
            try:
                idx = int(msg.get("tab") if msg.get("tab") is not None else self._active)
            except (TypeError, ValueError):
                return
            if idx < 0 or idx >= len(self._tabs):
                return
            entry = self._tabs[idx]
            if kind == "url" and msg.get("url") is not None:
                u = str(msg["url"])
                if not u.startswith("data:"):
                    entry["url"] = u
                    entry["display_url"] = _shown(u)
            elif kind == "title" and msg.get("title") is not None:
                entry["title"] = str(msg["title"])
            elif kind == "favicon" and msg.get("favicon") is not None:
                entry["favicon"] = str(msg["favicon"])
            elif kind == "loading" and msg.get("loading") is not None:
                entry["loading"] = bool(msg["loading"])
            elif kind == "nav":
                if msg.get("canGoBack") is not None:
                    entry["can_go_back"] = bool(msg["canGoBack"])
                if msg.get("canGoForward") is not None:
                    entry["can_go_forward"] = bool(msg["canGoForward"])
            elif kind == "cursor" and msg.get("cursor"):
                if idx == self._active:
                    await self._broadcast({"type": "cursor", "value": str(msg["cursor"])})
                return
            else:
                return
            if idx == self._active:
                await self._broadcast_nav()
            if kind in ("url", "title", "favicon", "loading"):
                await self._broadcast({"type": "tabs", "tabs": self._tabs_payload()})
            return
        if event == "console":
            entry = dict(msg.get("entry") or {})
            entry["ts"] = entry.get("ts") or time.time()
            self._console.append(entry)
            await self._broadcast({"type": "console", "entry": entry})
            return
        if event == "pick":
            payload = msg.get("payload") or msg.get("p") or ""
            tab = self._active_tab()
            page_url = (tab.get("display_url") or tab.get("url") or "") if tab else ""
            node = picked_node_from_payload(payload, page_url=page_url)
            try:
                cap = await self.bridge.call(
                    "capture",
                    tab=self._active,
                    rect=node.get("rect") or {},
                    pad=40,
                    format="png",
                )
                node["screenshot_png_b64"] = cap.get("data")
            except BrowserError:
                node["screenshot_png_b64"] = None
            await self._broadcast({"type": "pick", "node": node})
            return
        if event == "pick_state":
            self._pick_mode = bool(msg.get("on"))
            await self._broadcast({"type": "pick_mode", "on": self._pick_mode})
            return
        if event == "nav_error":
            self._last_error = str(msg.get("message") or "")
            await self._broadcast({"type": "nav_error", "message": self._last_error})
            return

    async def _broadcast_nav(self) -> None:
        # Report the active tab as it is now. The cached fields only refreshed inside status(), so a
        # new blank tab was announced with the previous tab's URL and the address bar kept showing it.
        self._sync_active_tab()
        await self._broadcast({
            "type": "nav",
            "url": self._url,
            "display_url": self._display_url,
            "title": self._title,
            "favicon": self._favicon,
            "loading": self._loading,
            "can_go_back": self._can_go_back,
            "can_go_forward": self._can_go_forward,
        })

    async def navigate(self, url: str) -> dict:
        await self.ensure_started()
        display = normalize_url(url)
        if not display.lower().startswith(_ALLOWED_PREFIXES):
            raise BrowserError("Only http and https pages can be opened.")
        await self.bridge.call("navigate", url=display)
        self._loading = True
        self._display_url = display
        tab = self._active_tab()
        if tab is not None:
            tab["url"] = display
            tab["display_url"] = display
            tab["loading"] = True
        await self._broadcast_nav()
        await self._broadcast({"type": "tabs", "tabs": self._tabs_payload()})
        return self.status()

    async def back(self) -> dict:
        await self.ensure_started()
        await self.bridge.call("back")
        return self.status()

    async def forward(self) -> dict:
        await self.ensure_started()
        await self.bridge.call("forward")
        return self.status()

    async def reload(self) -> dict:
        await self.ensure_started()
        await self.bridge.call("reload")
        return self.status()

    async def hard_reload(self) -> dict:
        """Clear the HTTP cache and this site's cookies, then reload ignoring the cache."""
        await self.ensure_started()
        await self.bridge.call("hardReload", timeout=20.0)
        return self.status()

    async def stop_loading(self) -> dict:
        await self.ensure_started()
        await self.bridge.call("stop")
        return self.status()

    async def new_tab(self, url: str = "") -> dict:
        await self.ensure_started()
        target = normalize_url(url) if url else "about:blank"
        await self.bridge.call("newTab", url=target)
        return self.status()

    async def switch_tab(self, index: int) -> dict:
        await self.ensure_started()
        await self.bridge.call("switchTab", index=int(index))
        return self.status()

    async def close_tab(self, index: int) -> dict:
        await self.ensure_started()
        await self.bridge.call("closeTab", index=int(index))
        return self.status()

    async def pick_mode(self, on: bool) -> dict:
        await self.ensure_started()
        await self.bridge.call("setPick", on=bool(on))
        self._pick_mode = bool(on)
        await self._broadcast({"type": "pick_mode", "on": self._pick_mode})
        return self.status()

    async def eval_style(self, token: str, css: dict) -> dict:
        token = _clean_token(token)
        css = _clean_css(css)
        await self.ensure_started()
        await self.bridge.call(
            "evaluate",
            expression=js_call(_JS_APPLY_STYLE, [token, css]),
        )
        return {"ok": True, "token": token}

    async def clear_styles(self, token: str) -> dict:
        token = _clean_token(token)
        await self.ensure_started()
        await self.bridge.call("evaluate", expression=js_call(_JS_CLEAR_STYLE, token))
        return {"ok": True, "token": token}

    async def screenshot_page(self) -> bytes:
        await self.ensure_started()
        cap = await self.bridge.call("capture", tab=self._active, format="png")
        data = cap.get("data") or ""
        return base64.b64decode(data)

    async def set_preview_url(self, url: str) -> str:
        return normalize_url(url) if url else str(url or "")

    async def ensure_preview_loaded(self) -> None:
        return None

    async def set_viewport(self, w, h, dpr) -> dict:
        return self.status()

    async def start_screencast(self, force: bool = False) -> None:
        return None

    async def stop_screencast(self) -> None:
        return None

    async def push_snapshot(self, quality: int = 85, sharp: bool = False) -> bool:
        return False

    async def mouse(self, *args, **kwargs) -> None:
        return None

    async def key(self, *args, **kwargs) -> None:
        return None

    async def insert_text(self, text: str) -> None:
        return None

    async def read_selection(self) -> str:
        await self.ensure_started()
        res = await self.bridge.call(
            "evaluate",
            expression="(() => { const s = window.getSelection(); return s ? s.toString() : '' })()",
        )
        return str(res.get("value") or "")

    async def reply_dialog(self, dialog_id: int, accept: bool, text: str = "") -> None:
        return None

    def summary_line(self) -> str | None:
        if not browser_enabled() or not self.bridge.connected or not self._tabs:
            return None
        parts = []
        for index, tab in enumerate(self._tabs):
            mark = "*" if index == self._active else ""
            title = tab.get("title") or "Untitled"
            url = tab.get("display_url") or tab.get("url") or "about:blank"
            parts.append(f"[{index}]{mark} {title} — {url}")
        return "Browser is open: " + "; ".join(parts)

    async def read_for_model(self, tab: int | None = None, max_chars: int = 6000) -> dict:
        await self.ensure_started()
        if not self._tabs:
            raise BrowserError("Browser is not running.")
        try:
            index = self._active if tab is None else int(tab)
        except (TypeError, ValueError):
            index = self._active
        if index < 0 or index >= len(self._tabs):
            index = self._active
        lines = ["Tabs:"]
        for i, item in enumerate(self._tabs):
            mark = "*" if i == self._active else ""
            title = item.get("title") or "Untitled"
            url = item.get("display_url") or item.get("url") or "about:blank"
            lines.append(f"[{i}]{mark} {title} — {url}")
        visible = ""
        try:
            ev = await self.bridge.call(
                "evaluate",
                tab=index,
                expression=js_call(_JS_VISIBLE_TEXT, None),
            )
            visible = " ".join(str(ev.get("value") or "").split())
        except BrowserError as exc:
            visible = f"(could not read the page: {exc})"
        if len(visible) > max_chars:
            visible = visible[:max_chars] + "…"
        errors = [
            e for e in self._console
            if e.get("kind") in {"error", "pageerror", "requestfailed", "response4xx5xx"}
        ][-10:]
        err_lines = [f"[{e.get('kind')}] {e.get('text')}" for e in errors] or ["(none)"]
        text = (
            "\n".join(lines)
            + f"\n\nVisible text (tab {index}):\n{visible}\n\nConsole errors:\n"
            + "\n".join(err_lines)
        )
        image = None
        try:
            cap = await self.bridge.call(
                "capture",
                tab=index,
                format="jpeg",
                quality=70,
                css_scale=True,
            )
            image = cap.get("data")
        except BrowserError:
            image = None
        chosen = self._tabs[index]
        return {
            "text": text,
            "image_jpeg_b64": image,
            "tab": index,
            "url": chosen.get("display_url") or chosen.get("url") or "",
        }


native = NativeBrowser()