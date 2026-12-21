"""What a QA-heal model reply actually was (pure; no pipeline imports).

The log f6f979e0 showed 13 "rejected" heal replies and no way to tell a refusal from a truncation
from a prose answer. ``classify_heal_reply`` names the class; ``describe_reply`` turns a
message-shaped object into a log-safe record (head and tail of the text, never the whole reply).
"""
from __future__ import annotations

import re

from services.log_safe import safe_excerpt

_BLOCK = re.compile(r"<surgical_edit\b", re.I)
_CLOSED = re.compile(r"</surgical_edit>", re.I)
_REQUEST = re.compile(r"<(search_request|file_request)\b", re.I)
_DECLINE = re.compile(
    r"\b(no (further )?(change|edit)s? (is |are )?(needed|required|necessary)|already (correct|satisfied|handled)|"
    r"cannot|can't|unable to|i('| a)m not able)\b", re.I)
_TRUNCATED_STOPS = {"max_tokens", "length", "model_context_window_exceeded"}


def reply_text(msg) -> str:
    return "".join(
        getattr(b, "text", "") or ""
        for b in (getattr(msg, "content", None) or [])
        if getattr(b, "type", "text") == "text"
    )


def classify_heal_reply(text: str, stop_reason: str = "") -> str:
    """``empty | truncated | context_request | multiple_blocks | malformed_block | edit_block |
    decline | prose_only``."""
    body = text or ""
    if not body.strip():
        return "empty"
    opens, closes = len(_BLOCK.findall(body)), len(_CLOSED.findall(body))
    if (stop_reason or "").lower() in _TRUNCATED_STOPS and (opens == 0 or closes < opens):
        return "truncated"
    if _REQUEST.search(body) and opens == 0:
        return "context_request"
    if opens > 1:
        return "multiple_blocks"
    if opens == 1 and closes == 1:
        return "edit_block"
    if opens or closes:
        return "malformed_block"
    return "decline" if _DECLINE.search(body) else "prose_only"


def describe_reply(msg, *, provider: str = "", model: str = "") -> dict:
    text = reply_text(msg)
    stop = str(getattr(msg, "stop_reason", "") or "")
    usage = getattr(msg, "usage", None)
    return {
        "reply_class": classify_heal_reply(text, stop),
        "chars": len(text),
        "stop_reason": stop,
        "input_tokens": getattr(usage, "input_tokens", None),
        "output_tokens": getattr(usage, "output_tokens", None),
        "provider": provider,
        "model": model,
        "head": safe_excerpt(text, 240, 160),
    }
