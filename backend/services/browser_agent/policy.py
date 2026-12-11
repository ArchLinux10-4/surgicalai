"""Decide whether a browser call runs, asks the user, or is refused. No I/O."""
from urllib.parse import urlsplit

from .constants import EDIT_READ_ACTIONS, HELPER_PORT, LEAVE_ACTIONS, LOCAL_HOSTS, READ_ACTIONS

ASK_PLAN_NOTE = "Ask and Plan can only read the browser. Switch to Edit or Agent to control it."
BLOCKED_NOTE = "BLOCKED_PAGE: this page belongs to SurgicalAI and cannot be controlled. Navigate somewhere else."


def split_host(url: str):
    try:
        parts = urlsplit(url or "")
        return (parts.hostname or "").lower(), parts.port, (parts.scheme or "").lower()
    except ValueError:
        return "", None, ""


def is_local_dev(url: str) -> bool:
    host, port, _ = split_host(url)
    if port == HELPER_PORT:
        return False
    return host in LOCAL_HOSTS or host.endswith(".localhost")


def site_of(url: str) -> str:
    return split_host(url)[0]


def classify(call: dict, *, mode: str, target_url: str, allowed_hosts=(),
             is_app_page: bool = False, is_password: bool = False):
    """Return (decision, reason). decision is read, auto, ask or deny."""
    action = call["action"]
    if action in READ_ACTIONS:
        return "read", ""
    if (mode or "").strip().lower() in ("ask", "plan"):
        return "deny", ASK_PLAN_NOTE
    if action in EDIT_READ_ACTIONS:
        return "read", ""
    host, port, scheme = split_host(target_url)
    if scheme not in ("http", "https", "about", ""):
        return "deny", "BAD_CALL: only http and https pages can be opened."
    if port == HELPER_PORT and host in LOCAL_HOSTS:
        return "deny", BLOCKED_NOTE
    if is_app_page and action not in LEAVE_ACTIONS:
        return "deny", BLOCKED_NOTE
    if action == "tab_switch":
        return "auto", ""
    if is_password and action == "type":
        return "ask", "password"
    if not host or is_local_dev(target_url) or host in allowed_hosts:
        return "auto", ""
    return "ask", "site"
