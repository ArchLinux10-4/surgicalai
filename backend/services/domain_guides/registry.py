"""Guide type and ordered registry. Add new guides only in ``_load_guides``."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MatchMode = Literal["message", "paths", "message_and_paths", "message_or_paths"]


@dataclass(frozen=True)
class Guide:
    """One conditional prompt guide.

    ``match`` controls when the body is injected:
    - message: user prose matches ``message_patterns`` (paths ignored for gating)
    - paths: at least one path matches ``path_globs``
    - message_and_paths: both
    - message_or_paths: either
    """

    id: str
    title: str
    body: str
    match: MatchMode
    message_patterns: tuple  # compiled regexes
    path_globs: tuple[str, ...]


def _load_guides() -> tuple[Guide, ...]:
    # Import leaf modules here so they can ``from .registry import Guide``
    # without a cycle. Append new areas in this tuple only.
    from . import api_reliability, database_integrity, frontend_ux, release_engineering, security_access_control
    return (frontend_ux.GUIDE, release_engineering.GUIDE, database_integrity.GUIDE,
            security_access_control.GUIDE, api_reliability.GUIDE)


GUIDES: tuple[Guide, ...] = _load_guides()
