"""Per-model context windows for the meter (reads context_guard only)."""

from __future__ import annotations

from dataclasses import dataclass

from services.context_guard import context_window, limits as _limits


@dataclass(frozen=True)
class WindowInfo:
    window: int
    known: bool
    reserved_reply: int
    usable: int
    model_maximum: int


def window_info(model: str, *, budget: int | None = None) -> WindowInfo:
    lim = _limits(model, budget=budget)
    reserved = lim.window - lim.usable
    return WindowInfo(
        window=lim.window,
        known=lim.known,
        reserved_reply=max(0, reserved),
        usable=lim.usable,
        model_maximum=context_window(model)[0],
    )


def percent_full(input_tokens: int, window: int) -> float:
    if window <= 0:
        return 0.0
    return round(100.0 * max(0, int(input_tokens)) / float(window), 1)
