"""Which debug events are noise, and the SQL to hide them from exports.

Measured on real data (13,070 events, 96 sessions): these ten names were 59%
of the events that carried no session id. Attaching a session id to every
event (debug_events.emit) would put them into every session export, so both
export endpoints hide them unless ``include_debug`` is set. Nothing is
deleted: the rows stay in debug_events.
"""
from __future__ import annotations

NOISY_EXACT = (
    "db_open",
    "db_close",
    "db_close_after_exception",
    "repo_tool_read_lints",
    "max_output_lookup",
)
NOISY_PREFIXES = (
    "chat_create_",
    "gpt_billing_guard_",
    "gpt_hardening_",
)


def is_noisy(event: str) -> bool:
    name = event or ""
    return name in NOISY_EXACT or name.startswith(NOISY_PREFIXES)


def noise_clause() -> tuple[str, list]:
    """SQL fragment (portable: ``substr``, never ``LIKE``, since ``_`` is a LIKE wildcard)."""
    parts = [f"event NOT IN ({', '.join('?' for _ in NOISY_EXACT)})"]
    params: list = list(NOISY_EXACT)
    for prefix in NOISY_PREFIXES:
        parts.append(f"substr(event, 1, {len(prefix)}) <> ?")
        params.append(prefix)
    return " AND ".join(parts), params
