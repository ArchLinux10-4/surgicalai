"""What a model is shown, and how it reads the rest.

Rules:
  * A model gets the whole input. The limit comes from its context window.
  * Anything left out is named in the prompt, with the way to read it.
  * A model that has to decide something can read more before it answers.

The read request is plain text, so it works the same on Claude, GPT and Grok.
"""
from __future__ import annotations

import json
import re
from typing import Awaitable, Callable, Optional

from services import context_guard
from services.context_resolver import resolve_context_requests

# Conservative: code averages more than 3 characters per token.
_CHARS_PER_TOKEN = 3
_FALLBACK_BUDGET = 200_000
MAX_READS = 8

READ_TYPES = ("lines", "symbol", "grep", "callers", "usages")

NEED_CONTEXT_RULES = (
    "- If you have not seen code that your answer depends on, do not guess. Reply with only this "
    "JSON and you will be shown it, then answer: "
    '{"need_context": [{"type": "lines", "file": "<filename>", "start": 1, "end": 200}]}. '
    'Other types: {"type": "symbol", "name": "..."}, {"type": "grep", "pattern": "...", '
    '"file": "<optional>"}, {"type": "callers", "name": "..."}, {"type": "usages", "name": "..."}.\n'
)

_OMITTED = "[INCOMPLETE VIEW of {label}: {what} not shown. {recover}]"


def budget_chars(model: str, share: float = 0.6) -> int:
    """Characters of one prompt section that fit this model."""
    try:
        return max(20_000, int(context_guard.limits(model).usable * _CHARS_PER_TOKEN * share))
    except Exception:
        return _FALLBACK_BUDGET


def fit(text: str, *, label: str, budget: int, recover: str = "Ask for the lines you need.") -> str:
    """``text`` unchanged when it fits; otherwise its head and tail, with the gap named."""
    text = text or ""
    if len(text) <= budget:
        return text
    half = max(1, budget // 2)
    head_end = text.rfind("\n", 0, half) + 1 or half
    tail_start = text.find("\n", len(text) - half) + 1 or len(text) - half
    total = text.count("\n") + 1
    first = text.count("\n", 0, head_end) + 1
    last = text.count("\n", 0, tail_start)
    what = (
        f"lines {first}-{last} of {total} are" if last >= first
        else f"characters {head_end}-{tail_start} of {len(text)} are"
    )
    return (
        f"{text[:head_end]}\n{_OMITTED.format(label=label, what=what, recover=recover)}\n"
        f"{text[tail_start:]}"
    )


def fit_items(items: list, *, label: str, budget: int) -> str:
    """JSON list of whole entries that fit, then how many were left out. Never cuts JSON."""
    shown, used = [], 2
    for item in items:
        row = json.dumps(item, ensure_ascii=False)
        if used + len(row) + 1 > budget:
            break
        shown.append(row)
        used += len(row) + 1
    body = "[" + ",".join(shown) + "]"
    left = len(items) - len(shown)
    if left:
        body += " " + _OMITTED.format(label=label, what=f"{left} of {len(items)} entries are", recover="")
    return body


def parse_need_context(reply) -> list:
    """The read requests in a reply that is only a ``need_context`` object, else ``[]``."""
    if not isinstance(reply, str):
        return []
    text = reply.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    if not text.startswith("{"):
        return []
    try:
        obj = json.loads(text)
    except ValueError:
        return []
    wanted = obj.get("need_context") if isinstance(obj, dict) else None
    if not isinstance(wanted, list):
        return []
    return [r for r in wanted if isinstance(r, dict) and r.get("type") in READ_TYPES]


def read_more(wanted: list, sources: dict, *, budget: int, reads_left: int) -> str:
    """The prompt text that answers one read request. Append it to the user message."""
    try:
        found = resolve_context_requests(wanted, sources, max_lines=max(400, budget // 100))
    except Exception:
        found = ""
    found = found or "Nothing matched that request."
    tail = (
        "That was your last read. Answer now. If you still cannot tell, say so; do not guess."
        if reads_left <= 0 else "Now answer, or ask for more."
    )
    asked = json.dumps(wanted, ensure_ascii=False)
    return (
        f"\n\nYOU ASKED TO READ {asked}:\n"
        f"{fit(found, label='the requested code', budget=budget)}\n\n{tail}"
    )


async def run_with_reads(
    ask: Callable[[str], Awaitable[Optional[str]]],
    user: str,
    *,
    sources: dict,
    budget: int,
    rounds: int = MAX_READS,
) -> Optional[str]:
    """Call ``ask(user)`` until it answers instead of asking to read.

    A reply that still asks after the last read is returned as is; the caller
    treats it as "not decided" (``parse_need_context`` is non-empty).
    """
    for left in range(rounds, -1, -1):
        reply = await ask(user)
        wanted = parse_need_context(reply)
        if not wanted or left == 0 or not sources:
            return reply
        user += read_more(wanted, sources, budget=budget, reads_left=left - 1)


def run_with_reads_sync(
    ask: Callable[[str], Optional[str]],
    user: str,
    *,
    sources: dict,
    budget: int,
    rounds: int = MAX_READS,
) -> Optional[str]:
    for left in range(rounds, -1, -1):
        reply = ask(user)
        wanted = parse_need_context(reply)
        if not wanted or left == 0 or not sources:
            return reply
        user += read_more(wanted, sources, budget=budget, reads_left=left - 1)
