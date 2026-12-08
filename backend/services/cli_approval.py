"""Shared approval wait for CLI tools that use the WebSocket client inbox."""
from __future__ import annotations

import asyncio
import time


async def wait_cli_decision(
    command: str,
    client_inbox,
    response_type: str,
    timeout: float = 180,
) -> dict:
    """Approve returns the server command. The client string is ignored unless edit."""
    if client_inbox is None:
        return {"action": "no_inbox", "command": "", "always": False}
    try:
        while True:
            client_inbox.get_nowait()
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        try:
            msg = await asyncio.wait_for(client_inbox.get(), timeout=min(5.0, remaining))
        except asyncio.TimeoutError:
            continue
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