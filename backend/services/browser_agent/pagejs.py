"""Build the expression that runs one snapshot.js method inside the page."""
import json
from pathlib import Path

_SCRIPT = None


def page_call(method: str, arg: dict | None = None) -> str:
    global _SCRIPT
    if _SCRIPT is None:
        _SCRIPT = Path(__file__).with_name("snapshot.js").read_text(encoding="utf-8").rstrip()
    return f"({_SCRIPT})({json.dumps(method)}, {json.dumps(arg or {})})"
