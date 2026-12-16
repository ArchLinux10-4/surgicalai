"""Names and limits for the use_browser tool. Imported by every module here."""
from services.limits import ASK_PLAN_MAX_CALLS  # noqa: F401  (re-exported for callers)

KIND = "browser_agent"
TAG_OPEN, TAG_CLOSE = "<browser_cli>", "</browser_cli>"
TOOL_NAME = "use_browser"
RESPONSE_TYPE = "browser_cli_response"
SETTING = "browser_agent_tools"

READ_ACTIONS = ("snapshot", "console", "network", "dom", "tabs")      # every mode
EDIT_READ_ACTIONS = ("screenshot", "wait")                             # Edit/Agent, never asks
INTERACT_ACTIONS = (
    "navigate", "back", "forward", "reload", "click", "type", "press",
    "select", "scroll", "tab_new", "tab_switch", "tab_close",
)
ALL_ACTIONS = READ_ACTIONS + EDIT_READ_ACTIONS + INTERACT_ACTIONS
LEAVE_ACTIONS = ("navigate", "back", "forward", "tab_new", "tab_switch")  # allowed on a blocked page

# key -> (key, code, virtual key code, text)
KEYS = {
    "Enter": ("Enter", "Enter", 13, "\r"), "Tab": ("Tab", "Tab", 9, ""),
    "Escape": ("Escape", "Escape", 27, ""), "Backspace": ("Backspace", "Backspace", 8, ""),
    "Delete": ("Delete", "Delete", 46, ""), "Space": (" ", "Space", 32, " "),
    "ArrowUp": ("ArrowUp", "ArrowUp", 38, ""), "ArrowDown": ("ArrowDown", "ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", "ArrowLeft", 37, ""), "ArrowRight": ("ArrowRight", "ArrowRight", 39, ""),
    "Home": ("Home", "Home", 36, ""), "End": ("End", "End", 35, ""),
    "PageUp": ("PageUp", "PageUp", 33, ""), "PageDown": ("PageDown", "PageDown", 34, ""),
}

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})  # superset of inapp_browser._LOCAL_HOSTS
HELPER_PORT = 18765                                                     # desktop/src/helper.mjs:12

MAX_CALLS_PER_TURN = 30
MAX_SCREENSHOTS_PER_TURN = 6
SNAPSHOT_MAX_CHARS = 24_000
DOM_MAX_CHARS = 8_000
CONSOLE_MAX_ENTRIES = 30
NETWORK_MAX_ENTRIES = 40
SCREENSHOT_MAX_WIDTH = 1280
TYPE_MAX_CHARS = 4000            # Input.insertText is capped at 4000 in inapp_browser.py
WAIT_MAX_MS = 10_000
ACTION_TIMEOUT_S = 15.0
SETTLE_TIMEOUT_S = 8.0
# Approval requests do not expire. Kept so a caller can still bound a wait.
APPROVAL_TIMEOUT_S = None
