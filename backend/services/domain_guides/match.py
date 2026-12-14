"""Select which domain guides apply to this turn."""
from __future__ import annotations

import fnmatch
import re
from typing import Iterable

from .registry import GUIDES, Guide

# Same idea as research_intent: code and logs must not fire a guide.
_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE = re.compile(r"`[^`\n]{1,200}`")


def _prose(text: str) -> str:
    sample = _FENCE.sub(" ", (text or "")[:2000])
    return _INLINE.sub(" ", sample)


def _paths_hit(paths: Iterable[str], globs: tuple[str, ...]) -> bool:
    if not globs:
        return False
    for raw in paths or ():
        path = (raw or "").replace("\\", "/").lstrip("./")
        if not path:
            continue
        name = path.rsplit("/", 1)[-1]
        for pattern in globs:
            if fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(name, pattern):
                return True
    return False


def _message_hit(text: str, patterns: tuple) -> bool:
    if not patterns:
        return False
    prose = _prose(text)
    if not prose.strip():
        return False
    return any(p.search(prose) for p in patterns)


def select_guides(
    *,
    message: str = "",
    paths: list[str] | tuple[str, ...] | None = None,
) -> list[Guide]:
    """Return matching guides in registry order. Empty when nothing matches."""
    path_list = tuple(paths or ())
    out: list[Guide] = []
    for guide in GUIDES:
        msg_ok = _message_hit(message, guide.message_patterns)
        path_ok = _paths_hit(path_list, guide.path_globs)
        mode = guide.match
        if mode == "message":
            hit = msg_ok
        elif mode == "paths":
            hit = path_ok
        elif mode == "message_and_paths":
            hit = msg_ok and path_ok
        else:  # message_or_paths
            hit = msg_ok or path_ok
        if hit:
            out.append(guide)
    return out
