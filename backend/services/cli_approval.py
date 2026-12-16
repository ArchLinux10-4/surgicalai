"""Shared approval wait for CLI tools that use the WebSocket client inbox.

An approval request never expires. The agent run stays paused until the user
approves, edits, or rejects, or until the connection that could answer is gone.
``timeout`` is only for callers that deliberately want a bounded wait (tests).
"""
from __future__ import annotations

import asyncio
import time

# How often a waiting approval looks up from the inbox to check the connection.
POLL_S = 5.0


def inbox_closed(client_inbox) -> bool:
    """True once the WebSocket that feeds this inbox has ended.

    The chat router flags the inbox when its receiver stops (user pressed Stop,
    switched chats, closed the app, or lost the network). Nobody can answer a
    pending approval after that, so waiters stop instead of waiting forever.
    """
    if not getattr(client_inbox, "closed", False):
        return False
    try:
        # Never drop an answer that arrived just before the socket ended.
        return client_inbox.empty()
    except Exception:
        return True


def approval_wait_s(client_inbox) -> float:
    """Seconds this request has spent waiting on the user for approvals."""
    try:
        return float(getattr(client_inbox, "waited_s", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


async def poll_client_message(client_inbox, deadline: float | None = None):
    """Wait up to POLL_S for the next client frame. None when nothing arrived.

    The time spent here is added to ``client_inbox.waited_s`` so wall-clock
    budgets can exclude the time the agent was waiting on a person.
    """
    wait = POLL_S if deadline is None else max(min(POLL_S, deadline - time.time()), 0.01)
    started = time.monotonic()
    try:
        return await asyncio.wait_for(client_inbox.get(), timeout=wait)
    except asyncio.TimeoutError:
        return None
    finally:
        try:
            client_inbox.waited_s = approval_wait_s(client_inbox) + (time.monotonic() - started)
        except AttributeError:
            pass


async def wait_cli_decision(
    command: str,
    client_inbox,
    response_type: str,
    timeout: float | None = None,
) -> dict:
    """Approve returns the server command. The client string is ignored unless edit."""
    if client_inbox is None:
        return {"action": "no_inbox", "command": "", "always": False}
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass
    deadline = None if timeout is None else time.time() + timeout
    while deadline is None or time.time() < deadline:
        if inbox_closed(client_inbox):
            return {"action": "no_inbox", "command": "", "always": False}
        msg = await poll_client_message(client_inbox, deadline)
        if not isinstance(msg, dict) or msg.get("type") != response_type:
            continue
        action = str(msg.get("action") or "").lower()
        always = bool(msg.get("always"))
        if action == "reject":
            return {"action": "reject", "command": "", "always": False}
        if action == "approve":
            return {"action": "approve", "command": command, "always": always}
        if action == "edit":
            edited = str(msg.get("command") or "").strip()
            return {"action": "edit", "command": edited or command, "always": False}
    return {"action": "timeout", "command": "", "always": False}
