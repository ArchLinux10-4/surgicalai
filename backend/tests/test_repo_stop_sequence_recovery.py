"""Stop-sequence recovery for repo and preview context tags (session 9d41e153)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.pipeline import (  # noqa: E402
    CONTEXT_TAG_KINDS,
    recover_stopped_context_tag,
    _recover_stopped_plan_tag,
)


def _capture(kind: str, block: str):
    from services.repo_tools import parse_repo_request
    if kind == "repo":
        _rd = parse_repo_request(block)
        return ("repo", _rd if _rd is not None else {"_invalid": (block or "")[:500]})
    if kind == "preview":
        return ("preview", (block or "").strip())
    return None


def test_recover_repo_find_files_truncated():
    body = '{"tool":"find_files","pattern":"**/*ocker*"}'
    full = "Searching your repo for Docker-related files.\n\n<repo_request>" + body
    tag_defs = {"repo": {"open": "<repo_request>", "close": "</repo_request>"}}
    state = "in_repo"
    result = recover_stopped_context_tag(state, full, body, tag_defs, _capture)
    assert result is not None
    kind, data = result
    assert kind == "repo"
    assert data.get("tool") == "find_files"
    assert data.get("pattern") == "**/*ocker*"


def test_recover_preview_truncated():
    body = '{"url":"http://localhost:8000"}'
    full = "Opening preview.\n\n<preview_request>" + body
    tag_defs = {"preview": {"open": "<preview_request>", "close": "</preview_request>"}}
    result = recover_stopped_context_tag("in_preview", full, body, tag_defs, _capture)
    assert result is not None
    assert result[0] == "preview"


def test_invalid_repo_json_returns_invalid_capture():
    tag_defs = {"repo": {"open": "<repo_request>", "close": "</repo_request>"}}
    result = recover_stopped_context_tag(
        "in_repo", "<repo_request>not json", "not json", tag_defs, _capture)
    assert result is not None
    assert result[0] == "repo"
    assert "_invalid" in result[1]


def test_unknown_kind_returns_none():
    tag_defs = {"search": {"open": "<search_request>", "close": "</search_request>"}}
    assert recover_stopped_context_tag("in_edit", "", "", tag_defs, _capture) is None


def test_pipeline_uses_shared_context_tag_kinds():
    root = os.path.join(os.path.dirname(__file__), "..", "services", "pipeline.py")
    with open(root, encoding="utf-8") as f:
        src = f.read()
    assert "CONTEXT_TAG_KINDS" in src
    assert "CLAUDE_CONTEXT_TAG_KINDS" in src
    assert '"filereq", "github", "history", "aws", "git", "websearch", "mcp", "local"' not in src
    assert '"filereq", "github", "history", "aws", "git", "mcp", "local"' not in src
    for kind in ("repo", "preview"):
        assert kind in CONTEXT_TAG_KINDS


def test_plan_recovery_unchanged():
    plan_json = '[{"file": "a.py", "action": "edit", "detail": "x"}]'
    full_response = "<edit_plan>" + plan_json
    result = _recover_stopped_plan_tag(full_response, plan_json)
    assert result == [{"file": "a.py", "action": "edit", "detail": "x"}]