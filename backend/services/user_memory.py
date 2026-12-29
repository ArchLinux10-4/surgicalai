"""Per-user memory and earlier-session recall.

Facts stay in user_memory. Recall reads session_summary rows for that user
only. Transcripts are not copied. This module does not import routers.chat
at load time.
"""
from __future__ import annotations

import asyncio
import re

from database import _dlog, get_db_ctx, get_setting

MAX_BULLETS = 25
MAX_MEMORY_CHARS = 4000
MAX_SUMMARY_CHARS = 400
RECALL_LIMIT = 5
RECENT_FALLBACK = 3
CANDIDATE_CAP = 30
_TURN_CAP = 2000
# 800 cut every rewrite mid-list (11 of 11 calls in the stress test). A full rewrite was seen at ~1,900 tokens.
_MEMORY_MAX_TOKENS = 3000

_SECRET_MARKERS = ("sk-", "ghp_", "xox")
_WORD_RE = re.compile(r"[^a-z]+")

_EXTRACT_SYSTEM = (
    "Update the user's durable memory. Return only bullet lines starting with \"- \".\n"
    "Keep a fact only if it would still matter in a different chat next week: stack, conventions, decisions, names, preferences.\n"
    "Drop one-off code, debugging steps, and anything that looks like a key or password.\n"
    "If a new fact contradicts an old bullet, replace the old bullet. 25 bullets maximum."
)


def _tokens(text: str) -> set[str]:
    words = _WORD_RE.split((text or "").lower())
    return {w for w in words if len(w) > 2}


def clip_memory_text(text: str) -> str:
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if any(marker in low for marker in _SECRET_MARKERS):
            continue
        lines.append(line)
        if len(lines) >= MAX_BULLETS:
            break
    return "\n".join(lines)[:MAX_MEMORY_CHARS]


def recall_lines(rows: list[dict], current_message: str) -> list[str]:
    want = _tokens(current_message)
    scored = []
    for row in rows:
        title = row.get("title") or ""
        summary = row.get("session_summary") or ""
        score = len(want & _tokens(f"{title} {summary}"))
        scored.append((score, row))
    best = max((s for s, _ in scored), default=0)
    if best > 0:
        chosen = [row for score, row in sorted(scored, key=lambda item: item[0], reverse=True) if score > 0][:RECALL_LIMIT]
    else:
        chosen = [row for _, row in scored][:RECENT_FALLBACK]
    lines = []
    for row in chosen:
        title = row.get("title") or "Chat"
        summary = (row.get("session_summary") or "")[:MAX_SUMMARY_CHARS]
        lines.append(f"{title}: {summary}")
    return lines


def load_user_memory_block(
    user_id: str, session_id: str, current_message: str, *, local: bool = False
) -> str:
    """Memory for one prompt. ``local`` means a local model will read it, so it
    may include what local models remembered and chats that had offline turns."""
    if not user_id:
        return ""
    with get_db_ctx() as conn:
        row = conn.execute(
            "SELECT content, offline_content, enabled FROM user_memory WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        memory = ""
        if row and int(row["enabled"] or 0) == 1:
            memory = clip_memory_text(row["content"] or "")
            if local:
                # Clipped on its own so a full cloud list cannot push it out.
                offline = clip_memory_text(row["offline_content"] or "")
                memory = "\n".join(part for part in (memory, offline) if part)
        cloud_filter = "" if local else "AND COALESCE(local_only, 0) = 0 "
        session_rows = conn.execute(
            "SELECT id, title, session_summary FROM chat_sessions "
            "WHERE user_id = ? AND id != ? "
            "AND session_summary IS NOT NULL AND TRIM(session_summary) != '' "
            f"{cloud_filter}"
            "ORDER BY updated_at DESC LIMIT ?",
            (user_id, session_id or "", CANDIDATE_CAP),
        ).fetchall()
    rows = [dict(r) for r in session_rows]
    lines = recall_lines(rows, current_message or "")
    parts = []
    if memory:
        parts.append(
            "USER MEMORY (this account, every chat including a folder or repository; "
            "earlier chats, not the current transcript). "
            "Use a fact when it bears on the request. Do not recite unrelated facts:\n"
            + memory
        )
    if lines:
        parts.append(
            "EARLIER SESSIONS (summaries only, this user only):\n"
            + "\n".join(f"- {line}" for line in lines)
        )
    return "\n\n".join(parts)


def attach_user_memory(
    project_memory, user_id: str, session_id: str, current_message: str, *, local: bool = False
):
    try:
        block = load_user_memory_block(user_id, session_id, current_message, local=local)
    except Exception as exc:
        _dlog("user_memory_load_failed", user_id=user_id, error=str(exc)[:300])
        return project_memory
    if not block:
        return project_memory
    base = (project_memory or "").rstrip()
    if not base:
        return block
    return base + "\n\n" + block


def schedule_memory_update(
    user_id: str, session_id: str, user_text: str, assistant_text: str, *, local: bool = False
) -> None:
    """``local`` is true when the turn started offline."""
    if not user_id or not (user_text or "").strip() or not (assistant_text or "").strip():
        return
    try:
        with get_db_ctx() as conn:
            row = conn.execute(
                "SELECT enabled FROM user_memory WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is not None and int(row["enabled"] or 0) == 0:
            return
    except Exception as exc:
        _dlog("user_memory_extract_failed", user_id=user_id, error=str(exc)[:300])
        return
    # Local if the turn was offline, or offline was switched on while it ran.
    from services.pipeline import _should_use_ollama
    local = local or _should_use_ollama(get_setting("architect_model", "gpt-4.1"))
    asyncio.create_task(
        _extract_and_save(user_id, session_id, user_text, assistant_text, local=local))


async def _extract_locally(turn: str) -> str:
    """Bullet lines from the local model, or "" when it did not finish cleanly."""
    from services.offline.offline_compaction import summarize_locally

    text = await summarize_locally(_EXTRACT_SYSTEM, turn, _MEMORY_MAX_TOKENS)
    return "\n".join(line for line in text.splitlines() if line.strip().startswith("- "))


async def _extract_and_save(
    user_id: str, session_id: str, user_text: str, assistant_text: str, *, local: bool = False
) -> None:
    # Two fixed names only; this is interpolated into SQL.
    column = "offline_content" if local else "content"
    try:
        from services.usage_context import set_usage_context
        set_usage_context(session_id, user_id, purpose="memory")
        from routers.chat import _resolve_chat_key

        with get_db_ctx() as conn:
            existing = conn.execute(
                f"SELECT {column} FROM user_memory WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        prior = (existing[column] if existing else "") or ""
        turn = (
            f"Previous memory:\n{prior}\n\n"
            f"User: {(user_text or '')[:_TURN_CAP]}\n\n"
            f"Assistant: {(assistant_text or '')[:_TURN_CAP]}"
        )
        anthropic_key = "" if local else _resolve_chat_key(user_id, "anthropic")
        openai_key = "" if local else _resolve_chat_key(user_id, "openai")
        from services.model_roles import model_for
        new_text = ""
        if local:
            new_text = await _extract_locally(turn)
        elif anthropic_key:
            from anthropic import AsyncAnthropic
            from services.pipeline import _extract_claude_text

            client = AsyncAnthropic(api_key=anthropic_key)
            resp = await client.messages.create(
                model=model_for("memory"),
                max_tokens=_MEMORY_MAX_TOKENS,
                system=_EXTRACT_SYSTEM,
                messages=[{"role": "user", "content": turn}],
            )
            if getattr(resp, "stop_reason", None) == "max_tokens":
                # A truncated rewrite would replace the stored list and silently drop
                # every bullet after the cut. Keep the previous memory instead.
                _dlog("user_memory_extract_truncated", user_id=user_id, session_id=session_id)
                return
            new_text = _extract_claude_text(resp)
        elif openai_key:
            import openai
            from services.pipeline import rename_openai_max_tokens
            client = openai.AsyncOpenAI(api_key=openai_key)
            resp = await client.chat.completions.create(
                model=model_for("memory_openai"),
                messages=[
                    {"role": "system", "content": _EXTRACT_SYSTEM},
                    {"role": "user", "content": turn},
                ],
                **rename_openai_max_tokens({"max_tokens": _MEMORY_MAX_TOKENS}, model_for("memory_openai")),
            )
            if resp.choices[0].finish_reason == "length":
                _dlog("user_memory_extract_truncated", user_id=user_id, session_id=session_id)
                return
            new_text = resp.choices[0].message.content or ""
        else:
            return
        clipped = clip_memory_text(new_text)
        if not clipped:
            return
        with get_db_ctx() as conn:
            conn.execute(
                f"INSERT INTO user_memory (user_id, {column}, enabled, updated_at) "
                "VALUES (?, ?, 1, CURRENT_TIMESTAMP) "
                f"ON CONFLICT(user_id) DO UPDATE SET {column} = excluded.{column}, "
                "updated_at = CURRENT_TIMESTAMP WHERE user_memory.enabled = 1",
                (user_id, clipped),
            )
            conn.commit()
    except Exception as exc:
        _dlog("user_memory_extract_failed", user_id=user_id, session_id=session_id, error=str(exc)[:300])
