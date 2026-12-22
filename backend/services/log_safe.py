"""Safe, bounded fields for debug events.

* ``safe_excerpt`` / ``strip_code`` / ``clip``: model and user text goes into the
  log only through these, so a reply that contains source code never lands in
  the export in full.
* ``exc_fields``: exception type and the last frame inside this repo. 130 of 151
  error events in the plan's modules carried only ``str(exc)``.
* ``log_swallowed``: the replacement for ``except Exception: pass``. Rate
  limited per site so a loop cannot flood the log.

Pure and import-light: it must be usable from every module, including debug_events.
"""
from __future__ import annotations

import os
import re
import threading
import time
import traceback

_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FENCE = re.compile(r"```.*?```", re.S)
_LONG_LINE = 160


def clip(text, n: int = 200) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= n else s[: max(0, n - 1)] + "\u2026"


def strip_code(text) -> str:
    """Replace fenced blocks and very long lines with ``[code N chars]``."""
    s = "" if text is None else str(text)
    s = _FENCE.sub(lambda m: f"[code {len(m.group(0))} chars]", s)
    out = []
    for line in s.splitlines():
        out.append(f"[code {len(line)} chars]" if len(line) > _LONG_LINE else line)
    return "\n".join(out)


def safe_excerpt(text, head: int = 200, tail: int = 120) -> str:
    s = strip_code(text)
    if len(s) <= head + tail:
        return s
    return s[:head] + " \u2026 " + s[-tail:]


def exc_fields(exc: BaseException | None) -> dict:
    """``{exc_type, where, cause}``; ``where`` is the last frame inside this repo."""
    if exc is None:
        return {}
    where = ""
    try:
        frames = traceback.extract_tb(exc.__traceback__)
        mine = [f for f in frames if os.path.abspath(f.filename).startswith(_BACKEND_ROOT)]
        f = (mine or frames or [None])[-1]
        if f is not None:
            rel = os.path.relpath(os.path.abspath(f.filename), _BACKEND_ROOT) if mine else os.path.basename(f.filename)
            where = f"{rel}:{f.name}:{f.lineno}"
    except Exception:
        pass
    out = {"exc_type": type(exc).__name__, "where": where}
    cause = exc.__cause__ or exc.__context__
    if cause is not None:
        out["cause"] = type(cause).__name__
    return out


_RATE_LOCK = threading.Lock()
_RATE: dict = {}
_RATE_MAX = 5
_RATE_WINDOW_S = 60.0


def _allowed(site: str) -> bool:
    now = time.monotonic()
    with _RATE_LOCK:
        start, count = _RATE.get(site, (now, 0))
        if now - start > _RATE_WINDOW_S:
            start, count = now, 0
        if count >= _RATE_MAX:
            _RATE[site] = (start, count)
            return False
        _RATE[site] = (start, count + 1)
        return True


def log_swallowed(site: str, exc: BaseException | None = None, **ctx) -> None:
    """Record an exception that the caller chose to ignore. Never raises."""
    try:
        if not _allowed(site):
            return
        import debug_events
        fields = exc_fields(exc)
        if exc is not None:
            fields["error"] = clip(exc, 160)
        debug_events.emit("swallowed_exception", site=site, **fields, **ctx)
    except Exception:
        pass
