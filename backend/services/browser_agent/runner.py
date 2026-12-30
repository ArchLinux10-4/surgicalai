"""Run one use_browser call: gate, policy, approval, action. Yields client events, then browser_done."""
import asyncio
import json
import time

from . import actions, policy
from .constants import (ACTION_TIMEOUT_S, APPROVAL_TIMEOUT_S, ASK_PLAN_MAX_CALLS, MAX_CALLS_PER_TURN,
                        MAX_SCREENSHOTS_PER_TURN, RESPONSE_TYPE, SETTLE_TIMEOUT_S)
from .driver import DriverError, get_driver, get_local_driver
from .gate import browser_agent_available, offline_browser_available
from services.cli_approval import inbox_closed, poll_client_message

REJECT_NOTE = "REJECTED: the user rejected this browser action. Do not retry it unless they ask."
TIMEOUT_NOTE = "REJECTED: the user did not answer the approval request."
NO_INBOX_NOTE = "This action needs the user's approval, which is not available on this connection. Ask the user to do it."
STOPPED_NOTE = "The user stopped browser control. Do not call the browser again this turn."
NOT_RUNNING_NOTE = "NOT_RUNNING: the browser is not available ({}). Ask the user to open the Browser tab."

_STOPPED: set[str] = set()
_SHOTS: dict[str, int] = {}


def request_stop(session_id: str) -> None:
    _STOPPED.add(session_id)


def _hosts_key(user_id: str) -> str:
    return f"browser_allowed_hosts:{(user_id or '').strip()}"      # same pattern as local_exec._allow_key


def load_allowed_hosts(user_id: str) -> list[str]:
    try:
        from database import get_setting
        data = json.loads(get_setting(_hosts_key(user_id), "[]") or "[]")
        return [h for h in data if isinstance(h, str)] if isinstance(data, list) else []
    except Exception:
        return []


def save_allowed_hosts(user_id: str, hosts: list[str]) -> None:
    from database import set_setting
    set_setting(_hosts_key(user_id), json.dumps(sorted({h.strip().lower() for h in hosts if h and h.strip()})))


async def wait_browser_decision(client_inbox, timeout: float | None = APPROVAL_TIMEOUT_S) -> dict:
    """Own waiter: wait_local_decision only accepts local_cli_response."""
    if client_inbox is None:
        return {"action": "no_inbox", "always": False}
    try:
        while True:
            client_inbox.get_nowait()                 # drop stale frames, as local_exec does
    except Exception:
        pass
    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return {"action": "no_inbox", "always": False}
        msg = await poll_client_message(client_inbox, deadline)
        if not isinstance(msg, dict) or msg.get("type") != RESPONSE_TYPE:
            continue
        action = str(msg.get("action") or "").lower()
        if action == "approve":
            return {"action": "approve", "always": bool(msg.get("always"))}
        if action == "reject":
            return {"action": "reject", "always": False}
    return {"action": "timeout", "always": False}


async def run_browser_call(data, mode, calls_so_far, client_inbox, *,
                           user_id="", dlog=None, session_id="", timeout=APPROVAL_TIMEOUT_S,
                           offline=False):
    """Yield client events, then exactly one browser_done dict. Never raises."""
    waited = 0.0
    mode_l = (mode or "").strip().lower()
    read_only = mode_l in ("ask", "plan")

    def done(note, run=False, **extra):
        return {"type": "browser_done", "run": run, "note": note, "waited_s": round(waited, 3), **extra}

    def shown(call, ok, url=""):
        return {"type": "browser_action", "session_id": session_id, "action": call.get("action", ""),
                "target": str(call.get("url") or call.get("ref") or call.get("key") or "")[:160],
                "ok": bool(ok), "url": url}

    if calls_so_far == 0:
        _STOPPED.discard(session_id)
        _SHOTS.pop(session_id, None)
    if not (offline_browser_available() if offline else browser_agent_available(user_id)):
        yield done("The browser tool is off.")
        return
    call = data if isinstance(data, dict) else {"_invalid": "BAD_CALL: send one JSON object."}
    if "_invalid" in call:
        yield done(str(call["_invalid"]))
        return
    if calls_so_far >= (ASK_PLAN_MAX_CALLS if read_only else MAX_CALLS_PER_TURN):
        yield done("LIMIT: browser call limit reached for this turn. Use what you already have.")
        return
    if session_id in _STOPPED:
        yield done(STOPPED_NOTE)
        return
    if call["action"] == "screenshot" and _SHOTS.get(session_id, 0) >= MAX_SCREENSHOTS_PER_TURN:
        yield done("LIMIT: screenshot limit reached for this turn. Use snapshot instead.")
        return

    try:
        driver = get_local_driver() if offline else get_driver()
    except Exception as exc:
        yield done(NOT_RUNNING_NOTE.format(str(exc)[:200]))
        return
    driver.keepalive(+1)          # Playwright shuts down 600s after the last client leaves
    try:
        try:
            await driver.ensure()
            pre = await actions.preflight(driver, call)
        except Exception as exc:
            yield done(NOT_RUNNING_NOTE.format(str(exc)[:200]))
            return
        target = pre["url"]
        if call["action"] in ("navigate", "tab_new") and call.get("url"):
            try:
                from services.inapp_browser import normalize_url
                call["url"] = target = normalize_url(call["url"])
            except Exception as exc:
                yield done(f"BAD_CALL: {exc}")
                return
        decision, reason = policy.classify(
            call, mode=mode_l, target_url=target, allowed_hosts=load_allowed_hosts(user_id),
            is_app_page=pre["app"], is_password=pre["password"], local_only=offline)
        if decision == "deny":
            yield shown(call, False, pre["url"])
            yield done(reason)
            return
        if decision == "ask":
            site = policy.site_of(target)
            yield {"type": "browser_approval_needed", "session_id": session_id, "host": site,
                   "action": call["action"], "password": reason == "password",
                   "summary": f"{call['action']} {pre['name'] or call.get('url') or ''}".strip()[:200]}
            started = time.perf_counter()
            choice = await wait_browser_decision(client_inbox, timeout)
            waited += time.perf_counter() - started
            if choice["action"] != "approve":
                yield shown(call, False, pre["url"])
                yield done({"no_inbox": NO_INBOX_NOTE, "timeout": TIMEOUT_NOTE}.get(choice["action"], REJECT_NOTE))
                return
            if choice["always"] and reason == "site" and site:
                save_allowed_hosts(user_id, load_allowed_hosts(user_id) + [site])
        yield {"type": "progress", "content": f"Browser: {call['action']}..."}
        try:
            result = await asyncio.wait_for(actions.run(driver, call), timeout=ACTION_TIMEOUT_S + SETTLE_TIMEOUT_S)
        except asyncio.TimeoutError:
            result = actions.Result(False, "TIMEOUT: the page did not respond in time. Take a snapshot to see its state.")
        except DriverError as exc:
            result = actions.Result(False, str(exc)[:500])
        except Exception as exc:                       # never let a browser fault end the chat turn
            result = actions.Result(False, f"Browser error: {str(exc)[:300]}")
        if result.image_b64:
            _SHOTS[session_id] = _SHOTS.get(session_id, 0) + 1
        url = driver.status().get("display_url") or ""
        if dlog is not None:
            try:
                dlog("browser_agent_call", session_id=session_id, action=call["action"], mode=mode_l,
                     decision=decision, ok=result.ok, result_chars=len(result.text))   # never log typed text
            except Exception:
                pass
        yield shown(call, result.ok, url)
        yield done(result.text, run=result.ok, image_jpeg_b64=result.image_b64, url=url)
    finally:
        driver.keepalive(-1)
