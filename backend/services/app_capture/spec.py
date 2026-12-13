"""Model-facing text and schema for screenshot_app.

The function form must contain no "<" (test_agent_tool_spec.py applies that rule).
"""
from .constants import MAX_CALLS_PER_TURN, SHORT_SUMMARY, TAG_CLOSE, TAG_OPEN, TOOL_NAME


def screenshot_app_text(form: str = "function") -> str:
    how = (
        f"Write one tag and stop: {TAG_OPEN}{TAG_CLOSE}"
        if form == "tag"
        else f"Call {TOOL_NAME} with no arguments."
    )
    return "\n".join([
        f"{TOOL_NAME}: {SHORT_SUMMARY}",
        how,
        "WHAT IT IS: a JPEG of SurgicalAI itself (sidebar, chat, editor, preview — "
        "whatever is on screen in the app).",
        "APPROVAL: the user must approve every call. There is no always-allow. "
        "If they reject, do not retry unless they ask.",
        "USE WHEN: you need to see layout, UI bugs, or what the user is looking at.",
        "YOU CANNOT: see other apps, the whole desktop, or the Browser tab "
        "(use use_browser for the Browser tab).",
        f"LIMITS: {MAX_CALLS_PER_TURN} calls per turn.",
    ])


def function_schema(mode: str = "edit") -> dict:
    del mode
    return {"type": "function", "function": {
        "name": TOOL_NAME,
        "description": screenshot_app_text("function"),
        "parameters": {"type": "object", "properties": {}},
    }}
