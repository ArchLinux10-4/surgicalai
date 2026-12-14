"""Conditional domain guides for agent system prompts.

Each guide is a short block that is injected only when its match rule fires.
Unmatched turns get an empty string, so ordinary prompts stay unchanged.

Add a new area (backend, infosec, …) by:
1. Creating ``services/domain_guides/<id>.py`` that exports a ``Guide``.
2. Appending that ``Guide`` to ``GUIDES`` in ``registry.py``.
3. Adding tests in ``tests/test_domain_guides.py``.

Do not put domain text into NATURAL_SYSTEM, PLAN_BEST_PRACTICES, or other
always-on prompt constants.
"""
from __future__ import annotations

from .match import select_guides
from .registry import GUIDES, Guide

__all__ = ["GUIDES", "Guide", "domain_guides_block", "select_guides"]


def domain_guides_block(
    *,
    message: str = "",
    paths: list[str] | tuple[str, ...] | None = None,
) -> str:
    """Prompt block for matching guides, or "" when none match / guides are off.

    Safe to call from every compose path. Failures return "" so a bad guide
    never breaks a turn.
    """
    try:
        from database import get_setting
        flag = str(get_setting("domain_guides", "on") or "on").strip().lower()
        if flag == "off":
            return ""
    except Exception:
        pass
    try:
        picked = select_guides(message=message, paths=paths)
    except Exception:
        return ""
    if not picked:
        return ""
    parts = [f"## {g.title}\n{g.body.strip()}" for g in picked]
    return "\n\n".join(parts)
