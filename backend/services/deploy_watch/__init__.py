"""Watch Vercel and Railway deploys. Shared by the side menu and the agent tool."""

from .gate import deploy_watch_available
from .notes import NOT_CONNECTED_NOTE, PARTIAL_NOTE, TIMEOUT_NOTE
from .runner import parse_body, resolve_deploy_watch_call
from .setup import connected_providers
from .snapshot import snapshot_railway, snapshot_vercel
from .spec import TAG, TOOL_NAME, deploy_watch_text, function_schema

__all__ = [
    "TAG",
    "TOOL_NAME",
    "NOT_CONNECTED_NOTE",
    "PARTIAL_NOTE",
    "TIMEOUT_NOTE",
    "connected_providers",
    "deploy_watch_available",
    "deploy_watch_text",
    "function_schema",
    "parse_body",
    "resolve_deploy_watch_call",
    "snapshot_railway",
    "snapshot_vercel",
]
