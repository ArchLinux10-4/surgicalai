"""Automatic chat titling.

Names a chat from its first meaningful user prompt.

Transaction contract
--------------------
The functions here that touch the database only *execute* statements on the
connection supplied by the caller. They never commit, roll back, or close it.
The title update therefore becomes visible atomically with whatever else the
caller writes (for example the user message that triggered it), and is
discarded if the caller rolls back.

Assumptions (adjust the constants below if the schema differs):
  * ``conn`` is a DB-API connection with an ``execute(sql, params)`` method
    using ``?`` placeholders (sqlite3 style) and returning a cursor that
    exposes ``rowcount``.
  * A ``chat_sessions`` table has an ``id`` column, a ``user_id`` column and a
    nullable ``title`` column.
"""

from __future__ import annotations

import re
from typing import Any, Optional

CHATS_TABLE = "chat_sessions"
CHAT_ID_COLUMN = "id"
CHAT_TITLE_COLUMN = "title"
CHAT_USER_COLUMN = "user_id"

MAX_TITLE_LENGTH = 60
MIN_TITLE_LENGTH = 3
# Only the start of a line can reach the title. Capping it keeps a huge pasted
# line from stalling the database write that titling runs inside.
_SCAN_LIMIT = 500

# Titles that mean "not named yet". Compared case-insensitively after trimming.
PLACEHOLDER_TITLES = ("new chat", "untitled", "untitled chat", "new conversation")

# Prompts made up only of these words carry no topic, so they are skipped and
# the next prompt gets a chance to name the chat.
_FILLER_WORDS = frozenset(
    {
        "hi", "hii", "hello", "hey", "heya", "yo", "sup", "howdy", "greetings",
        "good", "morning", "afternoon", "evening", "day",
        "thanks", "thank", "thx", "ty", "you", "please", "pls",
        "ok", "okay", "k", "yes", "yep", "yeah", "no", "nope", "sure",
        "test", "testing", "ping", "hmm", "hm", "um", "uh", "lol",
        "there", "again", "all", "everyone", "team", "how", "are", "is",
        "it", "going", "whats", "what's", "up", "a", "the", "i", "m", "im",
        "i'm", "fine", "help", "me", "can", "could",
    }
)

_FENCED_BLOCK_RE = re.compile(r"```[^\n]*\n?(.*?)```", re.DOTALL)
_UNCLOSED_FENCE_RE = re.compile(r"```[^\n]*\n?(.*)", re.DOTALL)
# The composer wraps pasted text in these; the text between them is kept.
_PASTE_MARKER_RE = re.compile(r"<!--/?PASTED_BLOCK[^<>]{0,100}-->")
# Heading, quote and list markers only. A leading number, dot or star that is
# part of the text ("404 error", ".env", "*.ts") stays.
_LEADING_MARKUP_RE = re.compile(r"^\s*(?:(?:>+\s*|(?:#{1,6}|[-*+•]|\d+[.)])(?:\s+|$)))*")
# Backticks, strikethrough and paired bold. Underscores and single stars are
# left alone so identifiers ("get_setting", "__init__.py") survive.
_CODE_MARKS_RE = re.compile(r"`+|~~")
_BOLD_RE = re.compile(r"(?<![\w/])\*\*(?=[^\s/])(.+?)(?<=[^\s/])\*\*(?![\w/])")
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[\w']+")


def _strip_inline(text: str) -> str:
    return _BOLD_RE.sub(r"\1", _CODE_MARKS_RE.sub("", text))


def _is_meaningful(text: str) -> bool:
    if len(text) < MIN_TITLE_LENGTH:
        return False
    if not any(ch.isalnum() for ch in text):
        return False
    words = _WORD_RE.findall(text.lower())
    if not words:
        return False
    return not all(word in _FILLER_WORDS for word in words)


def _truncate(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text
    cut = text[: max_length - 1]
    space = cut.rfind(" ")
    if space >= max_length // 2:
        cut = cut[:space]
    cut = cut.rstrip(" \t.,;:!?-–—")
    return f"{cut}…"


def title_from_prompt(prompt: Optional[str], max_length: int = MAX_TITLE_LENGTH) -> Optional[str]:
    """Return a short title for ``prompt``, or ``None`` if it isn't meaningful.

    Pure function with no I/O. Prose is preferred over fenced code; if the
    prompt is only code, the first non-empty code line is used.
    """
    prompt = _PASTE_MARKER_RE.sub("\n", prompt or "")
    if not prompt.strip():
        return None
    if max_length < MIN_TITLE_LENGTH + 1:
        max_length = MIN_TITLE_LENGTH + 1

    code_blocks = _FENCED_BLOCK_RE.findall(prompt)
    prose = _FENCED_BLOCK_RE.sub("\n", prompt)
    unclosed = _UNCLOSED_FENCE_RE.search(prose)
    if unclosed:
        code_blocks.append(unclosed.group(1))
        prose = prose[: unclosed.start()]

    candidates = [prose] + code_blocks
    for source in candidates:
        for line in source.splitlines():
            line = _LEADING_MARKUP_RE.sub("", line.strip()[:_SCAN_LIMIT])
            line = _strip_inline(line)
            line = _WHITESPACE_RE.sub(" ", line).strip()
            if _is_meaningful(line):
                return _truncate(line, max_length)
        # No single line qualified; try the whole chunk collapsed.
        collapsed = _WHITESPACE_RE.sub(" ", _strip_inline(source.strip()[:_SCAN_LIMIT])).strip()
        if _is_meaningful(collapsed):
            return _truncate(collapsed, max_length)
    return None


def name_session_from_prompt(
    conn: Any, session_id: Any, prompt: Optional[str], user_id: Any = None
) -> Optional[str]:
    """Name the chat session from ``prompt`` if it is still untitled.

    Runs inside the caller's transaction: no commit, rollback or close here,
    and database errors propagate so the caller's transaction handling decides
    what happens.

    The check and the write are a single conditional UPDATE, so two concurrent
    requests cannot overwrite each other's title and a user-chosen title is
    never replaced. When ``user_id`` is given, only a session owned by that user
    (or a legacy session with no owner) is updated.

    Returns the new title if this call set it, otherwise ``None`` (prompt not
    meaningful, chat already titled, or chat not found).
    """
    title = title_from_prompt(prompt)
    if title is None:
        return None

    placeholders = ", ".join("?" for _ in PLACEHOLDER_TITLES)
    sql = (
        f"UPDATE {CHATS_TABLE} SET {CHAT_TITLE_COLUMN} = ? "
        f"WHERE {CHAT_ID_COLUMN} = ? "
        f"AND ({CHAT_TITLE_COLUMN} IS NULL "
        f"OR TRIM({CHAT_TITLE_COLUMN}) = '' "
        f"OR LOWER(TRIM({CHAT_TITLE_COLUMN})) IN ({placeholders}))"
    )
    params = [title, session_id, *PLACEHOLDER_TITLES]
    if user_id is not None:
        sql += f" AND ({CHAT_USER_COLUMN} = ? OR {CHAT_USER_COLUMN} IS NULL)"
        params.append(user_id)
    cursor = conn.execute(sql, tuple(params))
    return title if getattr(cursor, "rowcount", 0) == 1 else None
