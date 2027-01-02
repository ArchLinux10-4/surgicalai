"""Chat-history summaries on the local model, for offline turns. No cloud fallback."""
from __future__ import annotations

import asyncio

from .offline_client import (
    _strip_template_leaks,
    effective_num_ctx,
    ollama_chat_stream,
    require_local,
    resolve_offline_model,
)


async def summarize_locally(
    system: str, text: str, max_tokens: int, *, keep_truncated: bool = False,
) -> str:
    """Return the model's full reply, or "" when it did not finish cleanly.

    ``keep_truncated`` also returns a reply that finished at the length limit.
    """
    # Must start empty: only Ollama's final chunk writes "truncated", so a
    # broken stream leaves it missing.
    status: dict = {}
    parts = []
    await asyncio.to_thread(require_local, resolve_offline_model(), ask_server=True)
    async for delta in ollama_chat_stream(
        [{"role": "system", "content": system}, {"role": "user", "content": text}],
        num_predict=max_tokens,
        status=status,
    ):
        parts.append(delta)
    finished = status.get("truncated") is False
    if not finished and not (keep_truncated and status.get("truncated")):
        return ""
    return _strip_template_leaks("".join(parts))


def local_limit() -> int:
    """Characters one request may carry without pushing out the instructions."""
    return effective_num_ctx(resolve_offline_model()) * 2


def local_batch(turns: list[str]) -> int:
    """How many of the oldest turns fit in one request. At least one."""
    limit = local_limit()
    used = count = 0
    for turn in turns:
        if count and used + len(turn) > limit:
            break
        used += len(turn) + 1
        count += 1
    return count
