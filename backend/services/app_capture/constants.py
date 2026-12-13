"""Names and limits for the screenshot_app tool."""

KIND = "app_capture"
TAG_OPEN, TAG_CLOSE = "<screenshot_app>", "</screenshot_app>"
TOOL_NAME = "screenshot_app"
RESPONSE_TYPE = "app_capture_cli_response"

MAX_CALLS_PER_TURN = 4
APPROVAL_TIMEOUT_S = 180.0

SHORT_SUMMARY = (
    "take a picture of the SurgicalAI UI the user is looking at right now. "
    "Asks the user for permission every time."
)
