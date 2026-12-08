"""services.pipeline.common: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import json
import logging
from services.ast_parser import ASTParser

logger = logging.getLogger(__name__)


_DLOG_PATH = "/tmp/surgical_debug.jsonl"


_DLOG_MAX_BYTES = 5 * 1024 * 1024   # 5 MB cap — rotate by truncating oldest half


_DLOG_EXPIRE_DAYS = 7               # auto-expire DB entries older than this


def _sse_line(obj) -> str:
    """One SSE frame. Unknown types fail only when SURGICAL_DEBUG is set."""
    from services.stream_events import check as _check_stream_event
    _check_stream_event(obj)
    return f"data: {json.dumps(obj)}\n\n"


def _dlog(event: str, **kwargs):
    """Queue a debug record. The debug_events writer batches the insert.

    A per-event connection here used to run on the event loop, inside the
    token stream, and the chunks arrived in bursts.
    """
    try:
        from debug_events import emit
        emit(event, **kwargs)
    except Exception:
        pass  # logging must NEVER crash the pipeline


try:
    from anthropic import AsyncAnthropic
    HAS_ANTHROPIC = True
except ImportError:
    HAS_ANTHROPIC = False


try:
    from google import genai as _google_genai
    from google.genai import types as _google_types
    HAS_GOOGLE_GENAI = True
except ImportError:
    _google_genai = None
    _google_types = None
    HAS_GOOGLE_GENAI = False


parser = ASTParser()


# ── Prompt engineering constants ──────────────────────────────────────────────
HISTORY_WINDOW       = 20   # turns of conversation history passed to every prompt


TEXT_SEARCH_WINDOW   = 75   # ±lines around a text hit when no symbol contains the line


SYMBOL_FOCUS_WINDOW  = 100  # ±lines to slice when a symbol is huge but text is inside it


LARGE_FILE_WINDOW    = 500  # files above this get windowed context instead of full dump


# Default architect model — single source of truth for all get_setting fallbacks.
# Change here to update every call site at once.
_DEFAULT_ARCH_MODEL: str = "gpt-4.1"
