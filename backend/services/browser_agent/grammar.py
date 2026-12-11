"""Parse and validate one use_browser call. An invalid call is {"_invalid": message}."""
import json
import re

from .constants import ALL_ACTIONS, KEYS, TYPE_MAX_CHARS, WAIT_MAX_MS

_REF = re.compile(r"^e\d{1,6}$")
_REQUIRED = {
    "navigate": ("url",), "click": ("ref",), "type": ("ref", "text"), "press": ("key",),
    "select": ("ref", "value"), "tab_switch": ("index",), "tab_close": ("index",),
}


def _bad(message: str) -> dict:
    return {"_invalid": f"BAD_CALL: {message}"}


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def from_args(args) -> dict:
    """Validate and normalise one call. Returns the call dict or {"_invalid": ...}."""
    if not isinstance(args, dict):
        return _bad('send one JSON object, for example {"action":"snapshot"}.')
    action = str(args.get("action") or "").strip().lower()
    if action not in ALL_ACTIONS:
        return _bad(f"unknown action {action!r}. Use one of: {', '.join(ALL_ACTIONS)}.")
    for field in _REQUIRED.get(action, ()):
        if args.get(field) in (None, ""):
            if not (action == "type" and field == "text" and args.get("text") == ""):
                return _bad(f"{action} needs {field}.")
    call = {"action": action}
    if args.get("ref") not in (None, ""):
        ref = str(args["ref"]).strip()
        if not _REF.match(ref):
            return _bad("ref must look like e12 and come from the latest snapshot.")
        call["ref"] = ref
    if action == "dom" and "ref" not in call and not str(args.get("selector") or "").strip():
        return _bad("dom needs ref or selector.")
    for field in ("url", "selector", "value"):
        if args.get(field) not in (None, ""):
            call[field] = str(args[field]).strip()[:2000]
    if "text" in args and args["text"] is not None:
        call["text"] = str(args["text"])[:TYPE_MAX_CHARS]
    if action == "press":
        key = str(args.get("key") or "").strip()
        if key not in KEYS:
            return _bad(f"key must be one of: {', '.join(KEYS)}.")
        call["key"] = key
    if action == "scroll":
        call["direction"] = "up" if str(args.get("direction") or "").lower() == "up" else "down"
        call["amount"] = min(max(_int(args.get("amount"), 1), 1), 10)
    if action in ("tab_switch", "tab_close"):
        call["index"] = _int(args.get("index"), -1)
        if call["index"] < 0:
            return _bad(f"{action} needs a tab index from the tabs action.")
    if action == "wait":
        call["ms"] = min(max(_int(args.get("ms"), 1000), 0), WAIT_MAX_MS)
    for flag, default in (("full", False), ("clear", True), ("submit", False), ("double", False), ("snap", True)):
        call[flag] = bool(args.get(flag, default))
    return call


def parse_body(text) -> dict:
    """Tag body or Grok arguments string -> call dict."""
    try:
        return from_args(json.loads((text or "").strip()))
    except (json.JSONDecodeError, TypeError):
        return _bad('the body must be JSON, for example {"action":"click","ref":"e12"}.')
