"""Model-facing text for watch_deploy. Tag form and function form.

The function form must not contain "<".
"""
TAG = "deploy_watch"
TOOL_NAME = "watch_deploy"
OPEN = "<deploy_watch>"
CLOSE = "</deploy_watch>"


def deploy_watch_text(form: str) -> str:
    if form == "tag":
        how = (
            'Write one tag and stop: <deploy_watch>{"action":"watch","provider":"both"}</deploy_watch>'
        )
        name = "deploy_watch"
    else:
        how = "Call watch_deploy. One call, then wait for the result."
        name = "watch_deploy"
    return "\n".join([
        f"{name}: watch the user's Vercel or Railway deploy, the same status as the side-menu Watch button.",
        how,
        "The body is one JSON object. action is status or watch. provider is vercel, railway, or both. "
        "project_id is optional.",
        "status returns the latest deploy once. watch polls until it is live, failed, or stuck, "
        "and streams each change.",
        "This tool is always available. If the user has not connected Vercel or Railway, the result "
        "says so and tells them to connect a token in Settings. Do not claim a deploy succeeded or "
        "failed without calling it. On failure, quote the error lines.",
    ])


def function_schema() -> dict:
    return {"type": "function", "function": {
        "name": TOOL_NAME,
        "description": deploy_watch_text("function"),
        "parameters": {"type": "object", "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "watch"],
                "description": "status checks once. watch polls until the deploy finishes.",
            },
            "provider": {
                "type": "string",
                "enum": ["vercel", "railway", "both"],
                "description": "Which platform. Defaults to both.",
            },
            "project_id": {
                "type": "string",
                "description": "Optional platform project id. Omit to use the latest deploy.",
            },
        }},
    }}
