"""Forward model text to the chat as it arrives, with the same edges as ``.strip()``.

The native Ask/Plan loop used to collect a whole round and send
``round_text.strip()`` once. This releases text delta by delta instead, holding
only whitespace: leading whitespace is dropped and trailing whitespace is held
until more text follows. Joined output equals ``full_text.strip()`` for any way
the text is split into deltas, so the saved reply is unchanged.
"""
from __future__ import annotations


class LiveProse:
    def __init__(self) -> None:
        self._pending_ws = ""
        self._started = False
        self.emitted = 0

    def feed(self, delta: str) -> str:
        """Return the part of ``delta`` that is safe to show now ('' if none)."""
        if not delta:
            return ""
        text = self._pending_ws + delta
        self._pending_ws = ""
        if not self._started:
            text = text.lstrip()
            if not text:
                return ""
            self._started = True
        body = text.rstrip()
        self._pending_ws = text[len(body):]
        self.emitted += len(body)
        return body
