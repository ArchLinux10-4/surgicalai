"""Frontend UX / UI / GUI design guide — injected only on clear design asks."""
from __future__ import annotations

import re

from .registry import Guide

# Imperative / explicit design asks. Bare nouns like "button" or "frontend"
# alone are intentionally absent so bugfixes and API work stay clean.
_PATTERNS = (
    # Bare UI/UX/GUI, but not a path or identifier part (tests/ui/x.py, web-ui,
    # ui_kit) and not a test target ("ui tests", "ui spec").
    re.compile(
        r"(?<![\w/.\-])(?:ux|ui|gui)(?![\w/\-]|\.\w|\s+(?:tests?|specs?|suites?|snapshots?|e2e)\b)",
        re.I,
    ),
    re.compile(r"\buser\s+(?:interface|experience)\b", re.I),
    re.compile(r"\blook\s+and\s+feel\b", re.I),
    re.compile(r"\b(?:redesign|restyle|rebrand)\b", re.I),
    re.compile(
        r"\b(?:ui|ux|gui|frontend|visual|page|screen|component)\s+design\b",
        re.I,
    ),
    re.compile(
        r"\bdesign\s+(?:the\s+)?(?:ui|ux|gui|page|screen|layout|component|interface)\b",
        re.I,
    ),
    re.compile(r"\b(?:frontend|ui|ux)\s+(?:layout|polish)\b", re.I),
    # "layout" and "styling" alone are ambiguous (file layout, code styling),
    # so they are not triggers.
    re.compile(
        r"\b(?:make|improve|update|fix|change|polish)\b.{0,48}\b(?:appearance|visuals?)\b",
        re.I,
    ),
)

_BODY = (
    "The user is asking for frontend UX/UI work. Follow these rules for this turn only:\n"
    "- Scope: change only the surface or flow they named. Do not redesign unrelated screens.\n"
    "- Match the existing design system: reuse nearby components, tokens, typography, "
    "spacing, and interaction patterns from the open folder. Prefer editing what exists "
    "over adding a new visual language.\n"
    "- Do not invent a parallel look (new color theme, card grid, or icon system) unless "
    "they asked for a new look.\n"
    "- Options: when offering design choices, leave the current design as the default.\n"
    "- Wiring: pass every new prop or setting from a real caller.\n"
    "- Color: on a new background, check every text and icon color on it.\n"
    "- Clarity: labels and controls should make the feature's job obvious without a tutorial.\n"
    "- Accessibility: keep keyboard focus, aria labels on icon-only controls, and readable contrast.\n"
    "- If the request is ambiguous, ask one short clarifying question instead of guessing a redesign."
)

GUIDE = Guide(
    id="frontend_ux",
    title="Frontend UX / UI",
    body=_BODY,
    # Message-only: path match alone must not fire (a .tsx bugfix is not a redesign).
    match="message",
    message_patterns=_PATTERNS,
    # Documented for later guides / tooling; unused while match is "message".
    path_globs=(
        "frontend/**",
        "**/components/**",
        "**/*.{tsx,jsx,css,scss,sass,less,vue,svelte}",
    ),
)

assert len(GUIDE.body) < 1200
