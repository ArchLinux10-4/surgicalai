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


OFFLINE_NOTE = "BLOCKED: the offline browser only opens pages on this computer (localhost)."
_THIS_COMPUTER = frozenset({"localhost", "127.0.0.1", "::1"})


def blocked_local_ports() -> set:
    """Ports of the services that could reach the internet for a page: helper, backend, Ollama."""
    import os

    ports = {HELPER_PORT, 11434}
    for name in ("PORT", "SURGICALAI_PORT"):
        if os.environ.get(name, "").isdigit():
            ports.add(int(os.environ[name]))
    ports.add(47321)
    try:
        from services.offline.offline_client import get_offline_config
        ports.add(urlsplit(get_offline_config()["base_url"]).port or 11434)
    except Exception:
        pass
    return ports


def is_this_computer(url: str) -> bool:
    """An http(s) address on this computer that is not one of the blocked services."""
    host, port, scheme = split_host(url)
    if scheme not in ("http", "https") or host not in _THIS_COMPUTER:
        return False
    return (port or (443 if scheme == "https" else 80)) not in blocked_local_ports()


def classify(call: dict, *, mode: str, target_url: str, allowed_hosts=(),
             is_app_page: bool = False, is_password: bool = False, local_only: bool = False):
    """Return (decision, reason). decision is read, auto, ask or deny."""
    action = call["action"]
    if action in READ_ACTIONS:
        return "read", ""
    if (mode or "").strip().lower() in ("ask", "plan"):
        return "deny", ASK_PLAN_NOTE
    if action in EDIT_READ_ACTIONS:
        return "read", ""
    if local_only:
        if action.startswith("tab_"):
            return "deny", "BAD_CALL: the offline browser has one tab. Use navigate."
        if action == "navigate" and not is_this_computer(target_url):
            return "deny", OFFLINE_NOTE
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
