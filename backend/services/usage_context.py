"""Request-scoped attribution for LLM usage metering."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Iterator

_var: ContextVar["UsageCtx | None"] = ContextVar("sai_usage_ctx", default=None)


@dataclass(frozen=True)
class UsageCtx:
    session_id: str
    user_id: str
    turn_id: str
    purpose: str


def set_usage_context(
    session_id: str,
    user_id: str,
    purpose: str = "chat",
    turn_id: str | None = None,
) -> None:
    tid = turn_id or str(uuid.uuid4())
    _var.set(UsageCtx(
        session_id=str(session_id or ""),
        user_id=str(user_id or ""),
        turn_id=tid,
        purpose=str(purpose or "chat"),
    ))


def get_usage_context() -> UsageCtx | None:
    return _var.get()


def snapshot_usage_context() -> UsageCtx | None:
    return _var.get()


@contextmanager
def usage_purpose(purpose: str) -> Iterator[None]:
    old = _var.get()
    if old is None:
        yield
        return
    _var.set(replace(old, purpose=purpose))
    try:
        yield
    finally:
        _var.set(old)


@contextmanager
def usage_scope(
    session_id: str,
    user_id: str,
    purpose: str = "chat",
    turn_id: str | None = None,
) -> Iterator[None]:
    old = _var.get()
    set_usage_context(session_id, user_id, purpose=purpose, turn_id=turn_id)
    try:
        yield
    finally:
        _var.set(old)

PROBE_PURPOSE = "probe"


@contextmanager
def usage_probe() -> Iterator[None]:
    """Mark calls inside as connectivity/credit probes. The meter drops them
    (they are not user spend and have no chat to attribute to)."""
    old = _var.get()
    _var.set(UsageCtx(session_id="", user_id="", turn_id="", purpose=PROBE_PURPOSE))
    try:
        yield
    finally:
        _var.set(old)
