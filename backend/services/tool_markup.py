"""Tool-call markup a model leaves unclosed or half-converted.

Proven incident, session bd0feddf-ed7c-4d3f-b8f0-671c686adc6e, 2026-12-12 01:08:
Claude closed <repo_request>{...} with </parameter></invoke> instead of
</repo_request>. The Ask/Plan loop matched nothing, showed it as the final
answer, and the plan fence retry then stored a fence-only reply as the plan.

Three jobs:
  close_dangling_tags   repair a call that is complete except for its closer
  strip_dangling_markup remove what cannot be repaired from user-visible text
  has_malformed_tool_markup  tell the loop a round was a failed tool call
"""
import json
import re

# Same names, same order as _ask_plan_strip_tool_tags in
# services/pipeline/chat_stream.py. A test keeps the two lists from drifting.
TOOL_TAG_NAMES = (
    "search_request", "file_request", "github_request", "history_request",
    "aws_cli", "git_cli", "local_cli", "process_cli", "browser_cli",
    "screenshot_app",
    "web_search_request", "mcp_request", "repo_request", "sheet_request",
    "plans_request", "deploy_watch", "resolve_change",
    "changes_request",
)

# Tags whose body is one JSON object. Verified only for repo_request
# (agent_tool_spec.repo_text examples). Add a tag here only after reading its spec.
JSON_BODY_TAGS = ("repo_request",)

# Claude's own function-call XML that can trail a tag body.
_NATIVE_TAIL = re.compile(r"(?:\s*</?(?:parameter|invoke|function_calls)\b[^>]*>)+")
_NATIVE_FRAGMENT = re.compile(r"</?(?:invoke|function_calls)\b|</parameter>")
_DECODER = json.JSONDecoder()
_FENCED = re.compile(r"(```.*?```)", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")

# An open tag that starts a line and is never closed, up to the next blank
# line, the next code fence, or the end of the text.
_UNCLOSED = {
    t: re.compile(
        r"^[ \t]*<" + re.escape(t) + r">(?:(?!</" + re.escape(t) + r">).)*?"
        r"(?=\n[ \t]*\n|\n```|\Z)",
        re.DOTALL | re.MULTILINE,
    )
    for t in TOOL_TAG_NAMES
}


def _find_dangling(text, tag, pos=0):
    """(open_at, json_end, tail_end) for the next <tag>{json} that is not closed
    properly and is followed only by native closers or the end of the text."""
    open_t, close_t = f"<{tag}>", f"</{tag}>"
    while True:
        at = text.find(open_t, pos)
        if at < 0:
            return None
        body = at + len(open_t)
        start = body
        while start < len(text) and text[start] in " \t\r\n":
            start += 1
        try:
            obj, end = _DECODER.raw_decode(text, start)
        except ValueError:
            pos = body
            continue
        if not isinstance(obj, dict):
            pos = body
            continue
        rest = text[end:]
        if rest.lstrip().startswith(close_t):
            pos = end            # already closed correctly
            continue
        m = _NATIVE_TAIL.match(rest)
        if m or not rest.strip():
            return at, end, end + (m.end() if m else len(rest))
        pos = body


def close_dangling_tags(text):
    """Return (text, repaired_count). Insert the real closer after a complete
    JSON body and drop any native closers that followed it. Text that needs no
    repair is returned as the same object."""
    out = text or ""
    repaired = 0
    for tag in JSON_BODY_TAGS:
        close_t = f"</{tag}>"
        pos = 0
        while True:
            hit = _find_dangling(out, tag, pos)
            if hit is None:
                break
            _at, end, tail_end = hit
            out = out[:end] + close_t + out[tail_end:]
            pos = end + len(close_t)
            repaired += 1
    return (out if repaired else text), repaired


def _outside_fences(text, fn):
    parts = _FENCED.split(text)
    for i in range(0, len(parts), 2):   # even indexes are outside a fence
        parts[i] = fn(parts[i])
    return "".join(parts)


def strip_dangling_markup(text):
    """Remove tool markup that was never completed. Text inside code fences is
    never touched. Returns the same object when nothing was removed."""
    original = text or ""

    def _clean(chunk):
        for tag in JSON_BODY_TAGS:
            pos = 0
            while True:
                hit = _find_dangling(chunk, tag, pos)
                if hit is None:
                    break
                at, _end, tail_end = hit
                chunk = chunk[:at] + chunk[tail_end:]
                pos = at
        for pattern in _UNCLOSED.values():
            chunk = pattern.sub("", chunk)
        return chunk

    out = _outside_fences(original, _clean)
    if out == original:
        return text
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def has_malformed_tool_markup(text):
    """True when the text holds a failed tool call: an unclosed tool tag at the
    start of a line, or Claude's native closers. Code (fenced or inline) is ignored."""
    scan = _INLINE_CODE.sub("", _FENCED.sub("", text or ""))
    if _NATIVE_FRAGMENT.search(scan):
        return True
    return any(p.search(scan) for p in _UNCLOSED.values())
