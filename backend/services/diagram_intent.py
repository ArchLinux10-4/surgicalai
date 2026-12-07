"""Detect diagram-only user requests (not code edits)."""
from __future__ import annotations

import re

from services.edit_intent import _instruction_verb, strip_attachment_hint

_NOUN = (
    r"(?:flow ?chart|diagram|sequence diagram|class diagram|er diagram|"
    r"architecture diagram|call graph|data flow)"
)
_REQUEST = re.compile(
    rf"\b(?:draw|create|make|generate|build|show|give me|produce|"
    rf"visuali[sz]e|map out|sketch)\b"
    rf"[^.?!\n]{{0,40}}?\b{_NOUN}\b"
    rf"(?=\s+(?:of|for|showing|that shows|explaining|illustrating|how|from)\b|\s*[.?!]?\s*$)",
    re.IGNORECASE,
)


def diagram_request_clause(text: str) -> str | None:
    body = strip_attachment_hint(text if isinstance(text, str) else "")
    if not body:
        return None
    m = _REQUEST.search(body)
    return m.group(0) if m else None


def is_diagram_only(text: str) -> bool:
    """True when the message asks for a diagram and nothing else that changes code."""
    body = strip_attachment_hint(text if isinstance(text, str) else "")
    if not body:
        return False
    m = _REQUEST.search(body)
    if not m:
        return False
    before = body[: m.start()].strip()
    if before and _instruction_verb(before):
        return False
    remainder = (body[: m.start()] + body[m.end() :]).strip()
    remainder = re.sub(r"^[,.\s]+|[,.\s]+$", "", remainder)
    if not remainder:
        return True
    return not _instruction_verb(remainder)