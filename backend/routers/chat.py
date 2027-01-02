"""Chat router — standard AI chat with file context."""
import asyncio
import os
import uuid
import json
import time
from typing import Optional
from fastapi import APIRouter, Body, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from models.schemas import ChatRequest, NewSessionRequest, ChatSession
from database import get_db, get_db_ctx, get_setting, set_setting, get_user_api_key, GLOBAL_MEMORY_KEY
from crypto_utils import decrypt_api_key
from services.pipeline import (
    run_chat, run_chat_stream, _dlog, _clean_history_content, HISTORY_WINDOW,
)
from services.folder_refresh import folder_turn
from services.log_safe import exc_fields
from services.session_auth import (
    require_session_access_from_request,
    require_credit_pause_access,
    get_request_user_id,
)
from services.best_practices import (
    PLAN_BEST_PRACTICES,
    PLAN_FENCE_SYMBOL_RULES,
    PLAN_FENCE_SYMBOL_RULES_SHORT,
)


def _resolve_chat_key(user_id: str, key_type: str) -> str:
    """Decrypt per-user API key. Per-user only — no global/shared keys."""
    if user_id:
        encrypted = get_user_api_key(user_id, key_type)
        if encrypted:
            try:
                return decrypt_api_key(encrypted)
            except Exception:
                _dlog("api_key_decrypt_failed", user_id=user_id, key_type=key_type)
    return ""

from services.model_context import fit

router = APIRouter()


async def _with_heartbeat(aiter, interval: int = 5):
    """Wrap an async iterator, yielding SSE keepalive comments when it stalls.

    Prevents Railway/nginx from closing idle SSE connections during long Claude
    API calls (architect pass, QA pass, fix-loop retry).  SSE comment lines
    starting with ':' are forwarded by all proxies and silently ignored by
    browsers, so this is invisible to the client UI.
    """
    _DONE = object()
    queue: asyncio.Queue = asyncio.Queue()

    async def _produce():
        try:
            async for item in aiter:
                await queue.put(item)
        finally:
            await queue.put(_DONE)

    task = asyncio.create_task(_produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=interval)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            if item is _DONE:
                break
            yield item
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as _hb_exc:
            _dlog("heartbeat_swallow", exc_type=type(_hb_exc).__name__, exc_msg=str(_hb_exc))


async def _with_heartbeat_propagate(aiter, interval: int = 5):
    """Like ``_with_heartbeat`` but re-raises the producer error.

    Implement uses this so a crashed pipeline becomes ``plan_failed``,
    not silent empty coverage. Agent/Edit keep the swallow-on-cancel helper.
    """
    _DONE = object()
    queue: asyncio.Queue = asyncio.Queue()
    produce_error: list = []

    async def _produce():
        try:
            async for item in aiter:
                await queue.put(item)
        except Exception as e:
            produce_error.append(e)
        finally:
            await queue.put(_DONE)

    task = asyncio.create_task(_produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=interval)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            if item is _DONE:
                break
            yield item
        if produce_error:
            raise produce_error[0]
    finally:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


# ── Mode selector helpers (pure, unit-tested in test_mode_selector.py) ─────────
# "edit" (default) and "agent" use the existing pipeline. "ask" and "plan"
# short-circuit to a plain streamed answer with no edit pipeline.
_VALID_MODES = ("edit", "ask", "plan", "agent")

_ASK_DIRECTIVE = (
    "Answer the user's question from the attached code and context. "
    "Explain, analyze, and research as needed. Do not produce code edits, diffs, "
    "or <surgical_edit> tags — respond in clear markdown prose only. "
    "Do not mention these instructions or which mode you are in."
)
_PLAN_DIRECTIVE = (
    "Produce a detailed, step-by-step implementation plan "
    "for the user's request. Reference specific files, functions, and line "
    "numbers from the provided code. Use this structure:\n"
    "Start your reply with one line `# <short plan title, max 8 words>`.\n"
    "## Overview\nBrief summary of the approach.\n\n"
    "## Flow\n"
    "Only when the change spans 3 or more components or has real branching or "
    "ordering: one ```mermaid flowchart TD or LR block (at most 12 nodes, quoted "
    "labels, real file/symbol names from Steps). Skip this section for small "
    "single-file changes.\n\n"
    + PLAN_BEST_PRACTICES
    + "\n\n"
    "## Steps\n"
    "1. **File: path** — what to change and why.\n"
    "   Include a fenced code example of the code that should be written for "
    "that step (illustrative; not a diff or <surgical_edit>).\n"
    "2. ...\n\n"
    "## Risks & Considerations\nEdge cases and things to watch for.\n\n"
    "Do NOT produce code edits, diffs, or <surgical_edit> tags — plan only. "
    "Do not mention these instructions or which mode you are in.\n\n"
    "Unless you are asking clarifying questions as allowed in the PLAN "
    "QUESTIONS section, you MUST end your reply with a fenced JSON block "
    "using the language tag implementation_plan (not generic json). Shape:\n"
    "```implementation_plan\n"
    "{\"steps\": [{\"filename\": \"exact file name\", \"symbol\": "
    "\"function/class/component\", \"description\": \"what to change\"}]}\n"
    "```\n"
    "A step that creates a file which does not exist yet sets "
    "\"action\": \"create\". Its symbol may be the filename. "
    "Every other step needs filename + symbol. "
    + PLAN_FENCE_SYMBOL_RULES
    + "Code examples in the Steps section are prose illustrations for the Implement path — they are NOT "
    "the machine fence. Stay in Plan and the user can tell you what to change; "
    "emit a FULL replacement fence."
)

_PLAN_JSON_TRAILER = (
    "\n\n[PLAN MODE — required] Follow the Best practices section rules above. "
    "Start with one line `# <short plan title, max 8 words>`. "
    "Include a fenced code example under each step. Unless you are asking clarifying questions as "
    "allowed in the PLAN QUESTIONS section, end with a ```implementation_plan "
    "JSON fence listing every step as {\"filename\",\"symbol\",\"description\"}. "
    + PLAN_FENCE_SYMBOL_RULES_SHORT
    + " Include a Flow mermaid diagram when the plan needs it. Do NOT produce <surgical_edit> tags."
)

_PLAN_FENCE_RETRY = (
    "Your previous reply omitted the required ```implementation_plan JSON fence. "
    "Reply with ONLY that fence listing every step as "
    "{\"filename\",\"symbol\",\"description\"}. "
    + PLAN_FENCE_SYMBOL_RULES_SHORT
    + " No diffs. No <surgical_edit> tags."
)

_PLAN_FULL_RETRY = (
    "Your previous reply did not contain the plan document. Reply with the "
    "complete plan: start with `# <short plan title, max 8 words>`, then the "
    "sections from the plan instructions above (Overview, Flow when needed, "
    "Best practices, Steps with a fenced code example under each step, Risks & "
    "Considerations), and end with the ```implementation_plan JSON fence listing "
    "every step as {\"filename\",\"symbol\",\"description\"}. "
    + PLAN_FENCE_SYMBOL_RULES_SHORT
    + " If a saved plan is shown above, revise it in full and keep its sections. "
    "No diffs. No <surgical_edit> tags."
)


def _normalize_mode(raw) -> str:
    """Coerce any client-supplied mode value to a known mode; default 'edit'."""
    m = str(raw if raw is not None else "edit").lower().strip()
    return m if m in _VALID_MODES else "edit"


def _mode_directive(mode: str) -> str:
    """Return the system directive for Ask/Plan modes; '' for edit/agent."""
    if mode == "ask":
        return _ASK_DIRECTIVE
    if mode == "plan":
        return _PLAN_DIRECTIVE
    return ""


def _estimate_history_tokens(conversation_history: list) -> int:
    """
    Estimate tokens for the compaction trigger using the SAME cleaning +
    per-message cap the real Claude calls apply (pipeline.py's clean_history
    build, ~line 14963) — not the raw uncleaned DB content.

    Bug fixed: the raw DB `content` column can include full uncapped
    __SURGICAL_RESULT__ JSON blobs (original_code + new_code + find/replace
    duplicates). Estimating tokens from that inflates the count and can
    trigger false `needs_compaction` even on small (e.g. 8-message) sessions,
    while the model itself is never actually starved because the real Claude
    call path already cleans + caps before sending.
    """
    total_chars = 0
    for h in conversation_history:
        content = str(h.get("content") or "")
        if h.get("role") == "assistant":
            content = _clean_history_content(content)
        total_chars += len(content[:4000])
    return total_chars // 4


def _build_mode_history(conversation_history: list) -> list:
    """
    Build the windowed, cleaned message list sent to run_chat_stream() for
    Ask/Plan mode.

    Bug fixed: this branch previously sent the FULL raw, uncleaned
    conversation_history with no HISTORY_WINDOW slice, no
    _clean_history_content(), and no per-message cap -- the same defenses
    the Edit-mode path already applies (pipeline.py's clean_history build,
    ~line 14963). Proven root cause of a live failure (session
    d8f0ed39): 29 raw messages including uncleaned __SURGICAL_RESULT__ JSON
    blobs reached 1,353,079 tokens and Anthropic hard-rejected the request
    (400: "prompt is too long ... > 1000000 maximum"), surfaced to the user
    as the generic "file may be too large" error.

    Reuses the exact same helper + constant the Edit-mode path already uses
    -- single source of truth for both paths, nothing reinvented.
    """
    messages = []
    for h in conversation_history[-HISTORY_WINDOW:]:
        role = h.get("role", "user")
        if role not in ("user", "assistant"):
            continue
        content = str(h.get("content", "")).strip()
        if not content:
            continue
        if role == "assistant":
            content = _clean_history_content(content)
        if content:
            from services.diagram_spec import trim_keep_fences
            messages.append({"role": role, "content": trim_keep_fences(content, 4000)})
    return messages


def _load_effective_memory(conn, session_id):
    """Merge GLOBAL (team-wide) project memory with per-session memory.

    Global conventions are injected into every prompt for every session/user;
    any session-specific memory is appended after. Returns None when both are
    empty so downstream code behaves exactly as before for the no-memory case.
    """
    parts = []
    g = conn.execute(
        "SELECT content FROM project_memory WHERE workspace_path = ? LIMIT 1",
        (GLOBAL_MEMORY_KEY,)
    ).fetchone()
    if g and (g["content"] or "").strip():
        parts.append(g["content"].strip())
    if session_id and session_id != GLOBAL_MEMORY_KEY:
        s = conn.execute(
            "SELECT content FROM project_memory WHERE workspace_path = ? LIMIT 1",
            (session_id,)
        ).fetchone()
        if s and (s["content"] or "").strip():
            parts.append(s["content"].strip())
    try:
        from services.environment_context import environment_block
        env = environment_block(conn, session_id)
    except Exception:
        env = ""
    if env:
        parts.append(env)
    return "\n\n".join(parts) if parts else None


@router.post("/sessions")
def create_session(req: NewSessionRequest, request: Request):
    session_id = str(uuid.uuid4())
    user_id = getattr(request.state, "user_id", None)
    repo_id = (req.repository_id or "").strip() or None
    repo = None
    if repo_id:
        if not user_id:
            raise HTTPException(status_code=401, detail="Not authenticated")
        from services.repositories import get_owned
        repo = get_owned(user_id, repo_id)
        if not repo:
            raise HTTPException(status_code=404, detail="Repository not found")
    with get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, file_path, model, user_id, repository_id) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, req.title, req.file_path, req.model or get_setting("architect_model", "gpt-4.1"), user_id, repo_id)
        )
        conn.commit()
    if repo and repo.get("github_owner") and repo.get("github_repo") and repo.get("default_branch"):
        from services.github_natural_tag import set_session_target_if_empty
        set_session_target_if_empty(
            session_id, repo["github_owner"], repo["github_repo"], repo["default_branch"],
        )
    return {"id": session_id, "title": req.title, "repository_id": repo_id}

@router.get("/search")
def search_chats(request: Request, q: str):
    user_id = getattr(request.state, "user_id", None)
    if not user_id:
        return []
    q = (q or "").strip()
    if not q:
        return []
    like = f"%{q}%"
    with get_db_ctx() as conn:
        # Query A: sessions matching by title
        session_rows = conn.execute(
            "SELECT id, title FROM chat_sessions WHERE user_id = ? AND LOWER(title) LIKE LOWER(?)",
            (user_id, like)
        ).fetchall()
        # Query B: messages matching content
        message_rows = conn.execute(
            "SELECT m.id, m.session_id, m.role, m.content, m.created_at, s.title FROM chat_messages m JOIN chat_sessions s ON s.id = m.session_id WHERE s.user_id = ? AND LOWER(m.content) LIKE LOWER(?)",
            (user_id, like)
        ).fetchall()
        results_dict = {}
        # Seed with sessions from Query A
        for row in session_rows:
            results_dict[row["id"]] = {
                "session_id": row["id"],
                "session_name": row["title"],
                "matched_messages": []
            }
        # Add messages from Query B
        for m in message_rows:
            sid = m["session_id"]
            if sid not in results_dict:
                results_dict[sid] = {
                    "session_id": sid,
                    "session_name": m["title"],
                    "matched_messages": []
                }
            results_dict[sid]["matched_messages"].append({
                "message_id": m["id"],
                "role": m["role"],
                "content_snippet": (m["content"] or "")[:200],
                "created_at": m["created_at"]
            })
        # For sessions from Query A with no matched_messages, fetch matching messages in that session
        for sid, entry in results_dict.items():
            if not entry["matched_messages"]:
                extra_rows = conn.execute(
                    "SELECT id, role, content, created_at FROM chat_messages WHERE session_id = ? AND LOWER(content) LIKE LOWER(?)",
                    (sid, like)
                ).fetchall()
                for m in extra_rows:
                    entry["matched_messages"].append({
                        "message_id": m["id"],
                        "role": m["role"],
                        "content_snippet": (m["content"] or "")[:200],
                        "created_at": m["created_at"]
                    })
        return list(results_dict.values())



# ---------------------------------------------------------------------------
# Rolling compaction helper
# ---------------------------------------------------------------------------
import openai as _openai_mod

# Token-aware compaction settings
#
# Long-session structural fix (see _dlog "compact_*" events for live evidence):
# the previous constants (30K budget / keep-6 / 500-char truncate / 500-token
# summary / 400-word cap) caused compaction to fire many times over a 3+ hour
# session, and each round re-compressed the ALREADY-compressed prior summary
# together with new turns into another <=400-word blob — compounding loss on
# every round. Raised thresholds below reduce how often compaction fires and
# how much detail each round is allowed to discard. The compounding-loss
# mechanism itself is fixed further down: each round now summarizes ONLY the
# new turns and appends that to the existing summary (instead of asking the
# model to re-shrink old + new together every time). A separate, rare
# "meta-compaction" pass (SUMMARY_META_COMPACT_CHARS) is the only place old
# summary text is ever re-compressed, and that only happens after many rounds
# of appending, not on every round.
#
# Threshold re-tune (lowered again from 60_000 / 20):
# raising the budget to 60K / keep-20 was a defensive reaction to the
# compounding-loss bug, but that bug's real cause was the overwrite-style
# summarization described above, and it is already fixed by the append-only
# logic in _compact_session (summarize ONLY the new turns, append to the
# existing summary; old summary text is re-compressed only in the rare
# meta-compaction pass). With the real bug fixed elsewhere, the high threshold
# bought nothing and instead made compaction effectively unreachable:
# analysis of real user session logs shows ~289-323 tokens per message
# (avg ~308), so a 60_000-token budget required roughly 195 messages in one
# continuous session before compaction could fire — while real full-day
# sessions ran 47-89 messages and therefore never compacted once. A 20_000
# budget trips at roughly the 65-message mark, which matches observed real
# long-session lengths, so compaction actually runs when it should. Only these
# two values change; the per-message truncation, summary token/word budgets,
# meta-compaction gate and the append-not-overwrite logic are unchanged.
HISTORY_TOKEN_BUDGET = 20_000       # Max estimated tokens before compaction triggers (was 60_000)
MIN_RECENT_KEEP = 12                # Always keep at least this many recent messages raw (was 20)
PER_MESSAGE_TRUNCATE_CHARS = 3000   # Max chars kept per message before summarization (was 500)
SUMMARY_MAX_TOKENS = 1500           # Max output tokens for a per-round compaction summary (was 500)
SUMMARY_WORD_CAP = 1200             # Word ceiling stated in the per-round compaction prompt (was 400)
SUMMARY_META_COMPACT_CHARS = 12_000  # If the appended running summary grows past this many
                                     # characters, run one extra consolidation pass over the
                                     # summary alone (rare — only in very long sessions).
SUMMARY_META_MAX_TOKENS = 2200       # Output budget for that rare meta-consolidation pass.
SUMMARY_META_WORD_CAP = 1800

async def _compact_session(session_id: str, user_id: str) -> tuple[str, int]:
    """
    Token-aware compaction: compact oldest uncompacted messages, keeping
    MIN_RECENT_KEEP recent ones. Prefers Claude Sonnet 5; falls back to
    GPT-4.1-mini only when the user has no Anthropic key.
    Returns (new_summary, compacted_count). compacted_count is 0 when no
    compaction actually ran (e.g. below threshold, or an error occurred).
    """
    with get_db_ctx() as db:
        try:
            all_uncompacted = db.execute(
                "SELECT id, role, content FROM chat_messages "
                "WHERE session_id = ? AND is_compacted = 0 "
                "ORDER BY created_at ASC",
                (session_id,)
            ).fetchall()
            if not all_uncompacted or len(all_uncompacted) <= MIN_RECENT_KEEP:
                return "", 0

            # Keep MIN_RECENT_KEEP most recent, compact everything else
            to_compact = all_uncompacted[:-MIN_RECENT_KEEP]
            if not to_compact:
                return "", 0
            _dlog("compact_token_aware", session_id=session_id,
                  total_uncompacted=len(all_uncompacted),
                  compacting=len(to_compact), keeping=MIN_RECENT_KEEP)

            session_row = db.execute(
                "SELECT session_summary FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            existing = (session_row["session_summary"] if session_row and session_row["session_summary"] else "") or ""

            turns_text_parts = []
            for r in to_compact:
                row = dict(r)
                role = row.get("role", "user").upper()
                raw = str(row.get("content", ""))

                # Clean stored format — same logic as _clean_history_content()
                # so the summarizer sees readable text, not raw JSON blobs
                if raw.startswith("__NATURAL_AND_RESULT__:"):
                    try:
                        import json as _j
                        payload = _j.loads(raw[len("__NATURAL_AND_RESULT__:"):])
                        text = payload.get("text", "").strip()
                        result = payload.get("result", {})
                        changes = []
                        for _fname, _fdata in result.get("changes_by_file", {}).items():
                            for ch in (_fdata.get("changes", []) if isinstance(_fdata, dict) else []):
                                sym = ch.get("symbol", {})
                                name = (sym.get("name") or sym.get("full_path", "")) if isinstance(sym, dict) else ""
                                if name:
                                    changes.append(f"{_fname}::{name}")
                        qa_flags = []
                        for _fname, _fdata in result.get("changes_by_file", {}).items():
                            for ch in (_fdata.get("changes", []) if isinstance(_fdata, dict) else []):
                                qr = ch.get("qa_result") or {}
                                verdict = qr.get("verdict", "")
                                summary = (qr.get("summary") or "").strip()
                                sym = ch.get("symbol", {})
                                name = (sym.get("name") or "") if isinstance(sym, dict) else ""
                                if verdict in ("warning", "blocked") and summary:
                                    qa_flags.append(f"{name}: {summary}")
                        if changes:
                            text += f" [Changed: {', '.join(changes[:4])}]"
                        if qa_flags:
                            text += f" [QA flagged: {'; '.join(qa_flags[:2])}]"
                        cleaned = text or "Made code changes."
                    except Exception:
                        cleaned = "Made code changes."
                elif raw.startswith("__SURGICAL_RESULT__:"):
                    cleaned = "Made code changes (surgical edit)."
                elif raw.startswith("__COMPACTION_EVENT__:"):
                    # A prior compaction marker aged past the recent window and is
                    # itself being folded in. Never feed its raw JSON payload back
                    # into the summarizer — its content is already captured in
                    # `existing` (the running session_summary carried forward above).
                    cleaned = "[Earlier history was already condensed into the summary above.]"
                else:
                    cleaned = raw

                turns_text_parts.append(f"{role}: {cleaned[:PER_MESSAGE_TRUNCATE_CHARS]}")

            # Offline, history stays on this Mac: the local model summarizes it,
            # one batch per turn, and there is no cloud fallback.
            from services.pipeline import _should_use_ollama
            offline = _should_use_ollama(get_setting("architect_model", "gpt-4.1"))
            if offline:
                from services.offline.offline_compaction import (
                    local_batch, local_limit, summarize_locally,
                )
                from services.offline.offline_client import resolve_offline_model
                _fits = local_batch(turns_text_parts)
                to_compact = to_compact[:_fits]
                turns_text_parts = turns_text_parts[:_fits]

            turns_text = "\n".join(turns_text_parts)

            # Structured checklist prompt (not free-form prose). Modeled on how
            # Anthropic's own compaction API and Claude Code scope a compaction
            # summary: fixed categories so no category can be silently dropped,
            # rather than one open-ended "summarize this" instruction.
            #
            # NOTE: this prompt summarizes ONLY the new turns below — it is
            # deliberately NOT asked to also re-compress `existing`. The prior
            # summary is appended (not replaced) after this call returns, so
            # a normal compaction round never re-shrinks detail that a previous
            # round already captured. See SUMMARY_META_COMPACT_CHARS below for
            # the one place old summary text can be re-compressed.
            compact_prompt = (
                "You are compacting a coding-assistant conversation so it can be carried "
                "forward without the full transcript. Summarize ONLY the NEW conversation "
                "turns given below (do not restate or re-summarize any earlier summary — "
                "there is none in this prompt). Produce a summary using EXACTLY these six "
                "headers, in this order, each followed by concise bullet points (write "
                "\"- none\" under a header if it truly has nothing to report, but always "
                "include all six headers):\n\n"
                "**User intent** — what the user is overall trying to accomplish.\n"
                "**Key decisions** — technical or design decisions made, and why.\n"
                "**Files & changes** — which files/symbols were discussed or edited, and what changed.\n"
                "**Errors & fixes** — problems hit and how they were resolved.\n"
                "**Pending / open items** — anything started but not finished.\n"
                "**Next step** — the single most immediate next action.\n\n"
                f"Be concise but complete. Under {SUMMARY_WORD_CAP} words total."
            )

            openai_key = _resolve_chat_key(user_id, "openai")
            anthropic_key = _resolve_chat_key(user_id, "anthropic")

            # Claude Sonnet 5 is the preferred compaction model everywhere in this
            # codebase — GPT-4.1-mini is only a fallback when the user has no
            # Anthropic key configured (per-user keys only, never shared).
            new_chunk_summary = ""
            used_model = ""
            from services.usage_context import set_usage_context
            set_usage_context(session_id, user_id, purpose="compaction")
            if offline:
                new_chunk_summary = await summarize_locally(
                    compact_prompt, turns_text, SUMMARY_MAX_TOKENS, keep_truncated=True)
                used_model = resolve_offline_model()
            elif anthropic_key:
                from anthropic import AsyncAnthropic as _AsyncAnthropic
                from services.pipeline import _extract_claude_text

                aclient = _AsyncAnthropic(api_key=anthropic_key)
                from services.model_roles import model_for
                resp = await aclient.messages.create(
                    model=model_for("compaction"),
                    max_tokens=SUMMARY_MAX_TOKENS,
                    system=compact_prompt,
                    messages=[{"role": "user", "content": turns_text}],
                )
                new_chunk_summary = _extract_claude_text(resp)
                used_model = model_for("compaction")
            elif openai_key:
                from services.pipeline import rename_openai_max_tokens
                client = _openai_mod.AsyncOpenAI(api_key=openai_key)
                resp = await client.chat.completions.create(
                    model="gpt-4.1-mini",
                    messages=[
                        {"role": "system", "content": compact_prompt},
                        {"role": "user", "content": turns_text}
                    ],
                    **rename_openai_max_tokens(
                        {"max_tokens": SUMMARY_MAX_TOKENS}, "gpt-4.1-mini",
                    ),
                )
                new_chunk_summary = resp.choices[0].message.content or ""
                used_model = "gpt-4.1-mini"
            else:
                _dlog("compact_session_no_api_key", session_id=session_id, user_id=user_id)
                return existing, 0

            if not new_chunk_summary.strip():
                _dlog("compact_session_empty_summary_from_model", session_id=session_id,
                      used_model=used_model)
                return existing, 0

            # Append (do not replace): the running summary accumulates each
            # round's chunk as its own dated section, so information from
            # earlier rounds is never silently re-compressed on a normal round.
            _dlog("compact_chunk_summarized", session_id=session_id, used_model=used_model,
                  turns_summarized=len(to_compact), chunk_chars=len(new_chunk_summary))
            if existing.strip():
                new_summary = (
                    f"{existing.rstrip()}\n\n---\n\n"
                    f"### Additional session activity\n{new_chunk_summary.strip()}"
                )
            else:
                new_summary = new_chunk_summary.strip()

            # Rare meta-compaction: only when the accumulated (appended) summary
            # itself has grown past SUMMARY_META_COMPACT_CHARS across many rounds
            # in a very long session. This is the one deliberate place where
            # older summary text is re-compressed — it happens far less often
            # than a normal round, and only on the summary itself (never on raw
            # turn content, which is long gone by then).
            # A local request that is too big loses its instructions, and the reply
            # would replace the whole summary. Keep the appended one instead.
            if offline and len(new_summary) > local_limit():
                _dlog("compact_meta_skipped_over_local_limit", session_id=session_id,
                      summary_chars=len(new_summary))
            elif len(new_summary) > SUMMARY_META_COMPACT_CHARS:
                meta_prompt = (
                    "The text below is an accumulated running summary of a long coding-assistant "
                    "session, made of multiple appended sections. Consolidate it into ONE coherent "
                    "summary using the same six headers (User intent, Key decisions, Files & changes, "
                    "Errors & fixes, Pending / open items, Next step), preserving every distinct file, "
                    "decision, and open item mentioned anywhere in the sections — do not drop items "
                    "just to shorten; only merge duplicates and tighten wording. "
                    f"Under {SUMMARY_META_WORD_CAP} words total."
                )
                try:
                    if offline:
                        meta_summary = await summarize_locally(
                            meta_prompt, new_summary, SUMMARY_META_MAX_TOKENS)
                    elif anthropic_key:
                        from anthropic import AsyncAnthropic as _AsyncAnthropic2
                        from services.pipeline import _extract_claude_text

                        aclient2 = _AsyncAnthropic2(api_key=anthropic_key)
                        from services.model_roles import model_for
                        meta_resp = await aclient2.messages.create(
                            model=model_for("compaction"),
                            max_tokens=SUMMARY_META_MAX_TOKENS,
                            system=meta_prompt,
                            messages=[{"role": "user", "content": new_summary}],
                        )
                        meta_summary = _extract_claude_text(meta_resp)
                    else:
                        from services.pipeline import rename_openai_max_tokens
                        client2 = _openai_mod.AsyncOpenAI(api_key=openai_key)
                        meta_resp = await client2.chat.completions.create(
                            model="gpt-4.1-mini",
                            messages=[
                                {"role": "system", "content": meta_prompt},
                                {"role": "user", "content": new_summary}
                            ],
                            **rename_openai_max_tokens(
                                {"max_tokens": SUMMARY_META_MAX_TOKENS}, "gpt-4.1-mini",
                            ),
                        )
                        meta_summary = meta_resp.choices[0].message.content or ""
                    if meta_summary.strip():
                        _dlog("compact_meta_consolidation_applied", session_id=session_id,
                              before_chars=len(new_summary), after_chars=len(meta_summary))
                        new_summary = meta_summary.strip()
                    else:
                        _dlog("compact_meta_consolidation_empty_kept_appended", session_id=session_id,
                              summary_chars=len(new_summary))
                except Exception as meta_exc:
                    # Degrade safely: keep the (larger but complete) appended
                    # summary rather than lose it if the meta pass fails.
                    _dlog("compact_meta_consolidation_error", session_id=session_id, error=str(meta_exc))

            ids = [dict(r)["id"] for r in to_compact]
            placeholders = ",".join(["?" for _ in ids])
            db.execute(
                f"UPDATE chat_messages SET is_compacted = 1 WHERE id IN ({placeholders})",
                ids
            )
            db.execute(
                "UPDATE chat_sessions SET session_summary = ? WHERE id = ?",
                (new_summary, session_id)
            )

            # Persist a permanent, inspectable compaction-event record as a real
            # chat message — same established convention as __NATURAL_AND_RESULT__
            # / __SURGICAL_RESULT__ (a content-prefix marker on an ordinary
            # chat_messages row). This survives page reloads and session
            # switches because get_messages() loads every row unconditionally;
            # it is never filtered out like the old client-only-state marker was.
            # is_compacted stays 0 so it remains eligible for a *future* compaction
            # round to fold in (via the __COMPACTION_EVENT__ branch above, which
            # collapses it to one line rather than replaying its raw JSON). It is
            # NEVER sent to the model as raw content in the meantime: every
            # conversation_history query excludes `content LIKE '__COMPACTION_EVENT__:%'`
            # at the SQL source (routers/chat.py history queries, task_runner.py),
            # with _clean_history_content() as a second line of defense.
            event_id = str(uuid.uuid4())
            event_payload = {
                "summary": new_summary,
                "compacted_count": len(to_compact),
                "kept_count": len(all_uncompacted) - len(to_compact),
            }
            db.execute(
                "INSERT INTO chat_messages (id, session_id, role, content, is_compacted) "
                "VALUES (?, ?, ?, ?, ?)",
                (event_id, session_id, "system",
                 "__COMPACTION_EVENT__:" + json.dumps(event_payload), 0)
            )
            db.commit()
            _dlog("compact_event_persisted", session_id=session_id, event_id=event_id,
                  compacted_count=len(to_compact), kept_count=len(all_uncompacted) - len(to_compact),
                  summary_len=len(new_summary))
            return new_summary, len(to_compact)
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            _dlog("compact_session_error", session_id=session_id, error=str(exc))
            print(f"[compact] Error: {exc}")
            return "", 0


async def _run_compaction_stream(session_id, user_id, out: dict):
    """Yield the SSE lines the rolling-compaction block yields.

    Sets ``out['summary']`` when compaction produced a new summary. Failure
    still yields ``compacting_done`` with an empty summary and does not raise.
    """
    _compact_t0 = time.time()
    _compact_ka = 0
    _dlog("sse_compaction_start", session_id=session_id, user_id=user_id)
    yield "data: " + json.dumps({"type": "compacting", "content": "Compacting conversation history..."}) + "\n\n"
    try:
        _compact_task = asyncio.create_task(
            _compact_session(session_id, user_id)
        )
        while not _compact_task.done():
            done, _ = await asyncio.wait({_compact_task}, timeout=5)
            if not done:
                _compact_ka += 1
                yield ": keepalive\n\n"
        new_sum, _compacted_count = _compact_task.result()
        if new_sum:
            out["summary"] = new_sum
        _dlog("sse_compaction_done", session_id=session_id, user_id=user_id,
              duration_s=round(time.time() - _compact_t0, 1), keepalives=_compact_ka,
              compacted_count=_compacted_count)
    except Exception as _ce:
        new_sum, _compacted_count = "", 0
        _dlog("sse_compaction_error", session_id=session_id, user_id=user_id,
              duration_s=round(time.time() - _compact_t0, 1), error=str(_ce))
        print(f"[compact] failed: {_ce}")
    # Forward the actual summary + count so the client can render the
    # persisted compaction marker immediately, without waiting for a
    # full session reload to see what get_messages() would return.
    yield "data: " + json.dumps({
        "type": "compacting_done",
        "content": "History compacted",
        "summary": new_sum,
        "compacted_count": _compacted_count,
    }) + "\n\n"


# Subqueries (not JOINs) keep message_count / file_count independent —
# a JOIN on both tables would multiply counts. file_count lets the sidebar
# bulk-delete confirm skip an N+1 of GET /files per selected chat.
_SESSION_SELECT = """
                SELECT s.*,
                    (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS message_count,
                    (SELECT COUNT(*) FROM session_files f WHERE f.session_id = s.id) AS file_count
                FROM chat_sessions s
    """
# Fixed ownership predicates shared by the startup route. Only these constants
# are interpolated into SQL; user values are always bound via `?`.
_SESSION_SCOPE_USER = "(s.user_id = ? OR s.user_id IS NULL)"
_SESSION_SCOPE_ALL = "1 = 1"


@router.get("/sessions")
def list_sessions(request: Request):
    user_id = getattr(request.state, "user_id", None)
    with get_db_ctx() as conn:
        if user_id:
            rows = conn.execute(
                _SESSION_SELECT
                + """
                WHERE s.user_id = ? OR s.user_id IS NULL
                ORDER BY s.updated_at DESC
                LIMIT 50
            """,
                (user_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                _SESSION_SELECT
                + """
                ORDER BY s.updated_at DESC
                LIMIT 50
            """
            ).fetchall()
    return [dict(r) for r in rows]


@router.get("/sessions/startup")
def get_startup_session(request: Request, last_session_id: str = ""):
    """Session to restore on app start: last_session_id if the caller can access
    it, otherwise their most recently updated session, otherwise None."""
    user_id = getattr(request.state, "user_id", None)
    scope = _SESSION_SCOPE_USER if user_id else _SESSION_SCOPE_ALL
    scope_params = (user_id,) if user_id else ()
    with get_db_ctx() as conn:
        row = None
        if last_session_id:
            row = conn.execute(
                f"{_SESSION_SELECT} WHERE s.id = ? AND {scope} LIMIT 1",
                (last_session_id, *scope_params),
            ).fetchone()
        if row is None:
            row = conn.execute(
                f"{_SESSION_SELECT} WHERE {scope} ORDER BY s.updated_at DESC LIMIT 1",
                scope_params,
            ).fetchone()
    return {"session": dict(row) if row else None}


@router.post("/sessions/{session_id}/release-review")
def review_release(session_id: str, request: Request, body: dict):
    from services.release_review import review
    require_session_access_from_request(session_id, request)
    return review(session_id, get_request_user_id(request), body)


@router.post("/sessions/{session_id}/release-confirm")
def confirm_release(session_id: str, request: Request, body: dict):
    from services.release_review import confirm
    require_session_access_from_request(session_id, request)
    return confirm(session_id, get_request_user_id(request), body.get('token'))


@router.get("/sessions/{session_id}/release-status")
def get_release_status(session_id: str, request: Request, branch: str, commit: str):
    from services.git_cli import _repo_for
    from services.release_recovery import status
    require_session_access_from_request(session_id, request)
    user_id = get_request_user_id(request)
    repo, error = _repo_for(session_id, user_id)
    if error or not repo:
        return {"ok": False, "detail": "This chat has no accessible open folder."}
    return status(repo.get("root_path"), user_id, repo, branch, commit)


@router.get("/sessions/{session_id}/cost")
def get_session_cost(session_id: str, request: Request):
    require_session_access_from_request(session_id, request)
    from services.usage_meter import flush
    from services.pricing import nano_to_usd_str

    flush(2.0)
    with get_db_ctx() as conn:
        by_model = conn.execute(
            """
            SELECT provider, model,
                   COUNT(*) AS calls,
                   SUM(input_tokens) AS input_tokens,
                   SUM(cache_read_tokens) AS cache_read_tokens,
                   SUM(cache_write_tokens) AS cache_write_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(COALESCE(cost_nano_usd, 0)) AS cost_nano,
                   MAX(estimated) AS any_estimated,
                   SUM(unpriced) AS unpriced_calls
            FROM llm_usage_events
            WHERE session_id = ?
            GROUP BY provider, model
            ORDER BY cost_nano DESC
            """,
            (session_id,),
        ).fetchall()
        by_purpose = conn.execute(
            """
            SELECT purpose, SUM(COALESCE(cost_nano_usd, 0)) AS cost_nano,
                   SUM(input_tokens + cache_read_tokens + cache_write_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens, MAX(estimated) AS any_estimated
            FROM llm_usage_events WHERE session_id = ?
            GROUP BY purpose ORDER BY cost_nano DESC
            """,
            (session_id,),
        ).fetchall()
        totals = conn.execute(
            """
            SELECT COUNT(*) AS calls,
                   SUM(COALESCE(cost_nano_usd, 0)) AS cost_nano,
                   MAX(estimated) AS any_estimated,
                   SUM(CASE WHEN unpriced = 1 THEN 1 ELSE 0 END) AS unpriced_calls
            FROM llm_usage_events WHERE session_id = ?
            """,
            (session_id,),
        ).fetchone()
        ollama_only = conn.execute(
            """
            SELECT COUNT(*) AS c FROM llm_usage_events
            WHERE session_id = ? AND provider != 'ollama'
            """,
            (session_id,),
        ).fetchone()
    total_nano = int((totals["cost_nano"] if totals else 0) or 0)
    only_free = int(totals["calls"] or 0) > 0 and int(ollama_only["c"] or 0) == 0
    return {
        "total_usd": nano_to_usd_str(total_nano),
        "estimated": bool(totals and totals["any_estimated"]),
        "unpriced_calls": int((totals["unpriced_calls"] if totals else 0) or 0),
        "calls": int((totals["calls"] if totals else 0) or 0),
        "only_free": only_free,
        "tracking_started_at": get_setting("usage_tracking_started_at", ""),
        "by_model": [
            {
                "model": r["model"],
                "provider": r["provider"],
                "calls": int(r["calls"]),
                "input_tokens": int(r["input_tokens"] or 0),
                "cache_read_tokens": int(r["cache_read_tokens"] or 0),
                "cache_write_tokens": int(r["cache_write_tokens"] or 0),
                "output_tokens": int(r["output_tokens"] or 0),
                "cost_usd": nano_to_usd_str(int(r["cost_nano"] or 0)),
                "estimated": bool(r["any_estimated"]),
                "unpriced_calls": int(r["unpriced_calls"] or 0),
            }
            for r in by_model
        ],
        "by_purpose": [
            {
                "purpose": r["purpose"],
                **({
                    "input_tokens": int(r["input_tokens"] or 0),
                    "output_tokens": int(r["output_tokens"] or 0),
                    "estimated": bool(r["any_estimated"]),
                } if r["purpose"] == "prompt_engineer" else {}),
                "cost_usd": nano_to_usd_str(int(r["cost_nano"] or 0)),
            }
            for r in by_purpose
        ],
    }


@router.get("/sessions/{session_id}/messages")
def get_messages(session_id: str, request: Request):
    require_session_access_from_request(session_id, request)
    with get_db_ctx() as conn:
        rows = conn.execute(
            "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,)
        ).fetchall()
    msgs = []
    for r in rows:
        d = dict(r)
        # Surface the persisted model tag (written at save time into the
        # existing `metadata` column) so the badge survives a reload instead
        # of only ever living in transient React state. Fail-safe: malformed
        # or absent metadata never breaks the message list, just omits the tag.
        _meta_raw = d.pop("metadata", None)
        if _meta_raw:
            try:
                _meta = json.loads(_meta_raw)
                _mdl = _meta.get("model")
                if _mdl:
                    d["_model"] = _mdl
                if _meta.get("steered"):
                    d["_steered"] = True
                # Web research sources (Claude, GPT, or Grok). Absent when the
                # turn did not search; the frontend renders Sources only when set.
                _wss = _meta.get("web_search_sources")
                if _wss:
                    d["_sources"] = _wss
                # Plan-mode clarifying questions (see services/plan_questions.py).
                # Lets the question card survive a reload.
                _pq_meta = _meta.get("plan_questions")
                if isinstance(_pq_meta, list) and _pq_meta:
                    d["_plan_questions"] = _pq_meta
                _bp_meta = _meta.get("build_pause")
                if isinstance(_bp_meta, dict) and _bp_meta.get("decision_id"):
                    d["_build_pause"] = _bp_meta
                if isinstance(_pq_meta, list) and _pq_meta:
                    d["_question_origin"] = (
                        "build" if isinstance(_bp_meta, dict) and _bp_meta.get("decision_id")
                        else ("plan" if _meta.get("mode") == "plan" else "edit")
                    )
                # What a Plan turn did to the plan (created / updated / unchanged...).
                _pu_meta = _meta.get("plan_update")
                if isinstance(_pu_meta, dict) and _pu_meta.get("kind"):
                    d["_plan_update"] = _pu_meta
                _tt = _meta.get("tool_trail")
                if isinstance(_tt, list) and _tt:
                    d["_tools"] = _tt
                _th = _meta.get("thinking_text")
                if isinstance(_th, str) and _th.strip():
                    d["_thinking"] = _th
            except Exception:
                pass
        content = d.get("content", "")
        if content.startswith("__SURGICAL_RESULT__:"):
            d["message_type"] = "surgical_result"
            d["surgical_data"] = content[len("__SURGICAL_RESULT__:"):]
            d["content"] = ""
        elif content.startswith("__NATURAL_AND_RESULT__:"):
            try:
                import json as _j
                payload = _j.loads(content[len("__NATURAL_AND_RESULT__:"):])
                d["message_type"] = "natural_result"
                d["content"] = payload.get("text", "")
                # Pack the result back in surgical_data for the diff card renderer
                d["surgical_data"] = _j.dumps(payload.get("result", {}))
            except Exception:
                d["message_type"] = "surgical_result"
                d["surgical_data"] = content[len("__NATURAL_AND_RESULT__:"):]
                d["content"] = ""
        elif content.startswith("__COMPACTION_EVENT__:"):
            d["message_type"] = "compact_marker"
            d["content"] = ""
            try:
                payload = json.loads(content[len("__COMPACTION_EVENT__:"):])
                d["compact_summary"] = payload.get("summary", "")
                d["compact_count"] = payload.get("compacted_count", 0)
                d["compact_kept"] = payload.get("kept_count", 0)
            except Exception as exc:
                # Fail-safe: malformed payload still renders the chip, just
                # without an expandable summary — never breaks the message list.
                _dlog("get_messages_compaction_marker_parse_failed",
                      session_id=d.get("session_id", ""), message_id=d.get("id", ""),
                      error=str(exc))
                d["compact_summary"] = ""
                d["compact_count"] = 0
                d["compact_kept"] = 0
        msgs.append(d)
    return msgs


@router.post("/send")
def send_message(req: ChatRequest, request: Request):
    user_id = getattr(request.state, "user_id", "") or ""
    has_openai = bool(_resolve_chat_key(user_id, "openai"))
    has_anthropic = bool(_resolve_chat_key(user_id, "anthropic"))
    if not has_openai and not has_anthropic and get_setting("ollama_enabled") != "true":
        raise HTTPException(status_code=401, detail="No AI backend configured. Go to Settings.")

    with get_db_ctx() as conn:

        # Save user message
        msg_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
            (msg_id, req.session_id, "user", req.message)
        )

        # Get conversation history
        history = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC",
            (req.session_id,)
        ).fetchall()

        messages = [{"role": r["role"], "content": r["content"]} for r in history]

        # Get pinned context and project memory
        workspace = req.session_id  # Use session_id as workspace for per-session memory
        pinned_rows = conn.execute(
            "SELECT * FROM pinned_context WHERE workspace_path = ?", (workspace,)
        ).fetchall() if workspace else []

        pinned_context = []
        for pin in pinned_rows:
            try:
                with open(pin["file_path"], 'r', encoding='utf-8', errors='ignore') as f:
                    content = fit(f.read(), label=pin["file_path"], budget=60_000, recover="")
                pinned_context.append({"label": pin["label"], "file_path": pin["file_path"], "content": content})
            except Exception:
                pass

        # Global (team-wide) memory + per-session memory, both injected every prompt
        project_memory = _load_effective_memory(conn, workspace)
        from services.user_memory import attach_user_memory
        project_memory = attach_user_memory(project_memory, user_id, workspace, req.message)

        conn.commit()

    # Run AI
    try:
        response = run_chat(
            messages=messages,
            file_content=req.file_content,
            symbol_context=req.symbol_context,
            model=req.model,
            pinned_context=pinned_context,
            project_memory=project_memory
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"AI error: {str(e)}")

    # Save assistant message. Model tag persisted into the existing `metadata`
    # column so the frontend badge survives a page reload / session reload
    # instead of only ever living in transient React state.
    with get_db_ctx() as conn:
        resp_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
            (resp_id, req.session_id, "assistant", response,
             json.dumps({"model": req.model or get_setting("architect_model", "gpt-4.1")}))
        )
        conn.execute(
            "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (req.session_id,)
        )
        conn.commit()

    return {"id": resp_id, "role": "assistant", "content": response}


@router.post("/stream")
async def stream_message(req: ChatRequest, request: Request):
    """Streaming version of chat send. Returns SSE stream."""
    user_id = getattr(request.state, "user_id", "") or ""
    has_openai = bool(_resolve_chat_key(user_id, "openai"))
    has_anthropic = bool(_resolve_chat_key(user_id, "anthropic"))
    if not has_openai and not has_anthropic and get_setting("ollama_enabled") != "true":
        raise HTTPException(status_code=401, detail="No AI backend configured.")

    with get_db_ctx() as conn:

        # Save user message
        msg_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
            (msg_id, req.session_id, "user", req.message)
        )

        # Get history
        history = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? ORDER BY created_at ASC",
            (req.session_id,)
        ).fetchall()
        messages = [{"role": r["role"], "content": r["content"]} for r in history]

        # Get pinned context and memory
        workspace = req.session_id  # Use session_id as workspace for per-session memory
        pinned_rows = conn.execute(
            "SELECT * FROM pinned_context WHERE workspace_path = ?", (workspace,)
        ).fetchall() if workspace else []

        pinned_context = []
        for pin in pinned_rows:
            try:
                with open(pin["file_path"], 'r', encoding='utf-8', errors='ignore') as f:
                    content = fit(f.read(), label=pin["file_path"], budget=60_000, recover="")
                pinned_context.append({"label": pin["label"], "file_path": pin["file_path"], "content": content})
            except Exception:
                pass

        # Global (team-wide) memory + per-session memory, both injected every prompt
        project_memory = _load_effective_memory(conn, workspace)
        from services.user_memory import attach_user_memory
        project_memory = attach_user_memory(project_memory, user_id, workspace, req.message)

        conn.commit()

    session_id = req.session_id

    async def stream_and_collect():
        from services.usage_context import set_usage_context
        set_usage_context(session_id or "", user_id, purpose="chat", turn_id=str(uuid.uuid4()))
        collected = []
        _stream_model = req.model or ""
        async for chunk in run_chat_stream(
            messages, req.file_content, req.symbol_context, req.model, pinned_context, project_memory, user_id=user_id
        ):
            if chunk.startswith("data: "):
                try:
                    data = json.loads(chunk[6:])
                    if data.get("type") == "token":
                        collected.append(data.get("content", ""))
                    elif data.get("type") == "done":
                        # run_chat_stream resolves the actual model used (may
                        # differ from req.model if that was blank); capture it
                        # here so the persisted tag is never a guess.
                        if data.get("model"):
                            _stream_model = data.get("model")
                        # Save full response to DB
                        full_text = "".join(collected)
                        resp_id = str(uuid.uuid4())
                        with get_db_ctx() as db:
                            db.execute(
                                "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                                (resp_id, session_id, "assistant", full_text, json.dumps({"model": _stream_model}))
                            )
                            db.execute(
                                "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                (session_id,)
                            )
                            db.commit()
                except Exception:
                    pass
            yield chunk

    return StreamingResponse(stream_and_collect(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


_SESSION_AUX_TABLES = (
    "change_history",
    "applied_changes",
    "change_resolutions",
    "proposal_overrides",
    "change_receipts",
    "qa_log",
    "compliance_log",
    "credit_pauses",
    "session_path_grants",
)


def _preserve_plans_and_stop_build(conn, session_id: str) -> None:
    """Run BEFORE the chat row is deleted.

    Plans, their revisions, and source=plan tasks outlive the chat. The
    owner and chat title are copied onto the plan row first, because a
    legacy NULL user_id is only recoverable from chat_sessions.
    """
    try:
        from services.plan_artifact import latest_plan_run
        from services.build_supervisor import is_active, request_stop
        latest = latest_plan_run(session_id)
        if latest and is_active(latest["run_id"]):
            request_stop(latest["run_id"])
        if latest:
            from services.offline.offline_plan_build import request_local_stop
            request_local_stop(latest["run_id"])
    except Exception:
        pass
    row = conn.execute(
        "SELECT user_id, title, repository_id FROM chat_sessions WHERE id = ?", (session_id,),
    ).fetchone()
    if not row:
        return
    owner = (row["user_id"] or "") or None
    # The folder is copied too, so a plan whose chat is gone can still be
    # continued in the folder it was written for. A chat with no folder keeps
    # whatever the plan already had.
    conn.execute(
        "UPDATE session_plans SET "
        "user_id = CASE WHEN COALESCE(user_id, '') = '' THEN ? ELSE user_id END, "
        "chat_title = ?, "
        "repository_id = COALESCE(?, repository_id) WHERE session_id = ?",
        (owner, row["title"] or "", (row["repository_id"] or "") or None, session_id),
    )


def _purge_session(conn, session_id: str) -> None:
    """Delete a session and all session-scoped rows in one connection.

    Core tables commit first. Auxiliary tables are best-effort (a missing
    table rolls back that step only) so schema drift never breaks delete.
    Plans, plan revisions, and source=plan agent_tasks are kept.
    """
    try:
        from services.process_manager import stop_session
        from services.preview_proposal import discard
        discard(session_id)
        stop_session(session_id)
    except Exception:
        pass
    _preserve_plans_and_stop_build(conn, session_id)
    _dlog("session_purged", session_id=session_id)
    conn.execute("DELETE FROM session_files WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM chat_sessions WHERE id = ?", (session_id,))
    conn.commit()
    for _tbl in _SESSION_AUX_TABLES:
        try:
            conn.execute(f"DELETE FROM {_tbl} WHERE session_id = ?", (session_id,))
            conn.commit()
        except Exception:
            conn.rollback()
    try:
        conn.execute(
            "DELETE FROM agent_tasks WHERE session_id = ? AND COALESCE(source, 'agent') <> 'plan'",
            (session_id,),
        )
        conn.commit()
    except Exception:
        conn.rollback()


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str, request: Request):
    require_session_access_from_request(session_id, request)
    with get_db_ctx() as conn:
        _purge_session(conn, session_id)
    return {"ok": True}


@router.post("/sessions/bulk-delete")
def bulk_delete_sessions(body: dict, request: Request):
    """Delete many chats in one request (sidebar multi-select).

    Sequential per-id DELETE from the browser was both slow (N round trips)
    and fragile (hover-sidebar unmount mid-flight). One POST keeps the UI
    responsive; ownership is still checked per id.
    """
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="ids required")
    # Cap matches list_sessions LIMIT so a runaway client cannot wipe unbounded.
    if len(ids) > 50:
        raise HTTPException(status_code=400, detail="Too many ids (max 50)")

    deleted: list[str] = []
    errors: list[dict] = []
    # Dedupe while preserving order — UI may re-send after a partial failure.
    seen: set[str] = set()
    unique_ids: list[str] = []
    for raw in ids:
        sid = str(raw or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        unique_ids.append(sid)

    with get_db_ctx() as conn:
        for sid in unique_ids:
            try:
                require_session_access_from_request(sid, request)
                _purge_session(conn, sid)
                deleted.append(sid)
            except HTTPException as e:
                errors.append({"id": sid, "status": e.status_code, "detail": e.detail})
            except Exception as e:
                errors.append({"id": sid, "status": 500, "detail": str(e)})

    return {"ok": len(errors) == 0, "deleted": deleted, "errors": errors}


@router.patch("/sessions/{session_id}")
def rename_session(session_id: str, body: dict, request: Request):
    require_session_access_from_request(session_id, request)
    title = body.get("title", "")
    if not title:
        raise HTTPException(status_code=400, detail="Title required")
    with get_db_ctx() as conn:
        conn.execute("UPDATE chat_sessions SET title = ? WHERE id = ?", (title, session_id))
        conn.commit()
    return {"ok": True}


def _github_connection_flags(user_id: str) -> dict:
    """Database-only. A failure on any check is false, never a 500."""
    flags = {"pat": False, "app": False, "app_configured": False}
    if not user_id:
        return flags
    try:
        flags["pat"] = bool(get_user_api_key(user_id, "github"))
    except Exception:
        flags["pat"] = False
    try:
        from database import list_github_app_installations
        flags["app"] = bool(list_github_app_installations(user_id))
    except Exception:
        flags["app"] = False
    try:
        from services.github_app_auth import is_github_app_configured
        flags["app_configured"] = bool(is_github_app_configured())
    except Exception:
        flags["app_configured"] = False
    return flags


@router.get("/sessions/{session_id}/github-target")
def get_github_target(session_id: str, request: Request):
    """Chat working branch plus whether this user has GitHub connected.

    No call to GitHub. ``target`` is null when the chat has no repo yet.
    """
    require_session_access_from_request(session_id, request)
    from services.github_natural_tag import get_session_target
    target = get_session_target(session_id)
    return {
        "target": target,
        "connections": _github_connection_flags(get_request_user_id(request)),
    }


@router.patch("/sessions/{session_id}/github-target")
def patch_github_target(session_id: str, body: dict, request: Request):
    """Set or clear the chat's owner/repo/branch. All three, or all empty."""
    require_session_access_from_request(session_id, request)
    body = body or {}
    owner = str(body.get("owner") or "").strip()
    repo = str(body.get("repo") or "").strip()
    branch = str(body.get("branch") or "").strip()
    if not owner and not repo and not branch:
        with get_db_ctx() as conn:
            conn.execute(
                """UPDATE chat_sessions
                   SET github_owner = NULL, github_repo = NULL, github_branch = NULL
                   WHERE id = ?""",
                (session_id,),
            )
            conn.commit()
        return {"ok": True, "target": None}
    if not owner or not repo or not branch:
        raise HTTPException(status_code=400, detail="owner, repo, and branch are all required")
    from services.github_natural_tag import validate_github_target
    err = validate_github_target(owner, repo, branch)
    if err:
        raise HTTPException(status_code=400, detail=err)
    with get_db_ctx() as conn:
        conn.execute(
            """UPDATE chat_sessions
               SET github_owner = ?, github_repo = ?, github_branch = ?
               WHERE id = ?""",
            (owner, repo, branch, session_id),
        )
        conn.commit()
    return {
        "ok": True,
        "target": {"owner": owner, "repo": repo, "branch": branch, "explicit": True},
    }


@router.get("/plans/active")
def get_active_plan(session_id: str, request: Request):
    """Latest source=plan run for the Plan tracker (reload / session switch)."""
    require_session_access_from_request(session_id, request)
    from services.plan_artifact import (
        latest_plan_run,
        serialize_plan_task,
        plan_run_phase,
        load_session_plan,
        display_title,
    )
    latest = latest_plan_run(session_id)
    doc = load_session_plan(session_id)
    base = {
        "plan_id": (doc.get("id") if doc else None),
        "run_id": None,
        "phase": "idle",
        "tasks": [],
        "markdown": (doc.get("markdown") if doc else "") or "",
        "title": display_title(doc) if doc else "Plan",
        "version": (doc.get("version") if doc else None),
    }
    if not latest:
        return base
    return {
        "plan_id": (doc.get("id") if doc else None),
        "run_id": latest["run_id"],
        "phase": latest["phase"] or plan_run_phase(latest["tasks"]),
        "tasks": [serialize_plan_task(t) for t in latest["tasks"]],
        "markdown": (doc.get("markdown") if doc else "") or "",
        "title": display_title(doc) if doc else "Plan",
        "version": (doc.get("version") if doc else None),
    }


def _plan_download(doc: dict):
    from fastapi.responses import Response
    title = (doc.get("title") or "plan").strip() or "plan"
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in title)[:80]
    filename = f"{safe or 'plan'}.md"
    return Response(
        content=doc["markdown"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/plans/export")
def export_plan(request: Request, session_id: str = "", plan_id: str = ""):
    """Download a plan. plan_id is owner-checked; session_id is the chat path."""
    from services.plan_artifact import load_session_plan
    from services.plan_search import get_owned_plan
    if plan_id:
        user_id = get_request_user_id(request)
        if not user_id:
            raise HTTPException(status_code=401, detail="Not authenticated")
        doc = get_owned_plan(user_id, plan_id)
        if not doc or not (doc.get("markdown") or "").strip():
            raise HTTPException(status_code=404, detail="No plan document")
        return _plan_download(doc)
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id or plan_id required")
    require_session_access_from_request(session_id, request)
    doc = load_session_plan(session_id)
    if not doc or not (doc.get("markdown") or "").strip():
        raise HTTPException(status_code=404, detail="No plan document")
    return _plan_download(doc)


@router.get("/plans")
def list_plans(request: Request, q: str = "", limit: int = 20, offset: int = 0):
    """This user's plans, including plans whose chat was deleted."""
    user_id = get_request_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    from services.plan_search import list_user_plans
    return list_user_plans(user_id, q, limit, offset)


@router.get("/plans/{plan_id}")
def get_plan(plan_id: str, request: Request):
    """One owned plan. 404 for missing and for another user's plan."""
    user_id = get_request_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    from services.plan_search import plan_detail
    doc = plan_detail(user_id, plan_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Plan not found")
    return doc


@router.post("/plans/{plan_id}/continue")
def continue_plan_in_new_chat(
    plan_id: str, request: Request, body: Optional[dict] = Body(default=None),
):
    """Move an orphaned plan into a fresh chat so it can be built again.

    The new chat opens in the plan's own folder when it is still available.
    A plan with no saved folder (its chat was deleted before folders were
    saved) uses the optional body.repository_id, which the caller takes from
    the chat the user is in. A saved folder that is gone is refused rather
    than swapped for another one.
    """
    user_id = get_request_user_id(request)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    from services.plan_search import get_owned_plan, plan_folder
    from services.plan_artifact import latest_plan_run, CARRY_OVER_SQL
    plan = get_owned_plan(user_id, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")
    if not plan["orphaned"]:
        raise HTTPException(
            status_code=409,
            detail={"code": "chat_exists", "session_id": plan["session_id"]},
        )
    old = plan["session_id"]
    latest = latest_plan_run(old)
    if latest and latest["phase"] == "implementing":
        raise HTTPException(status_code=409, detail="Plan is still building")
    folder = plan_folder(user_id, plan.get("repository_id"))
    repo_id: Optional[str] = None
    if folder["repository_id"]:
        if not folder["repository_available"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "repo_unavailable",
                    "message": (
                        f'This plan was written for "{folder["repository_name"] or "its folder"}", '
                        "which is not open. Open that folder, then continue."
                    ),
                    "repository_id": folder["repository_id"],
                    "repository_name": folder["repository_name"],
                },
            )
        repo_id = folder["repository_id"]
    else:
        asked = str((body or {}).get("repository_id") or "").strip()
        if asked:
            from services.repositories import get_owned
            chosen = get_owned(user_id, asked)
            root = (chosen or {}).get("root_path") or ""
            if not chosen or not root or not os.path.isdir(root):
                raise HTTPException(status_code=404, detail="Repository not found")
            repo_id = asked
    new_id = str(uuid.uuid4())
    title = ("Plan: " + (plan.get("title") or "Plan"))[:80]
    with get_db_ctx() as conn:
        conn.execute(
            "INSERT INTO chat_sessions (id, title, model, user_id, repository_id) VALUES (?, ?, ?, ?, ?)",
            (new_id, title, get_setting("architect_model", "gpt-4.1"), user_id, repo_id),
        )
        conn.execute(
            "UPDATE session_plans SET session_id = ?, chat_title = '', "
            "repository_id = COALESCE(?, repository_id) WHERE id = ?",
            (new_id, repo_id, plan_id),
        )
        conn.execute(
            "UPDATE session_plan_revisions SET session_id = ? WHERE plan_id = ?",
            (new_id, plan_id),
        )
        _moved = conn.execute(
            CARRY_OVER_SQL,
            (new_id, old),
        )
        conn.commit()
    _dlog("plan_transferred", session_id=new_id, old_session_id=old, plan_id=plan_id,
          tasks_moved=getattr(_moved, "rowcount", None), repository_id=repo_id or "")
    if repo_id:
        # Same GitHub target a normal new chat in this folder gets. Best effort:
        # the plan is already moved, so a failure here must not undo it.
        try:
            from services.repositories import get_owned
            from services.github_natural_tag import set_session_target_if_empty
            repo = get_owned(user_id, repo_id)
            if repo and repo.get("github_owner") and repo.get("github_repo") and repo.get("default_branch"):
                set_session_target_if_empty(
                    new_id, repo["github_owner"], repo["github_repo"], repo["default_branch"],
                )
        except Exception:
            pass
    return {"session_id": new_id, "plan_id": plan_id, "repository_id": repo_id}


@router.post("/plans/implement")
@folder_turn
async def implement_plan(body: dict, request: Request):
    """Execute a Ready Chat Plan via existing forced_edit_plan. Not Claude-only.

    Plan stream itself never reaches this. Coverage runs after the pipeline
    result — QA / credit-pause resume are unchanged.
    """
    from fastapi.responses import StreamingResponse
    from services.pipeline import run_natural_pipeline_stream
    from services.plan_step_events import plan_step_result_events
    from services.plan_artifact import (
        latest_plan_run,
        forced_edit_plan_from_run,
        compute_plan_coverage,
        coverage_after_crash,
        apply_coverage_to_run,
        release_unshipped_plan_steps,
        serialize_plan_task,
        plan_run_phase,
        plan_build_user_request,
        activate_first_plan_step,
    )

    session_id = (body or {}).get("session_id") or ""
    run_id = (body or {}).get("run_id") or ""
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id required")
    current_user_id = get_request_user_id(request)
    with get_db_ctx() as conn:
        live = conn.execute(
            "SELECT id FROM chat_sessions WHERE id = ?", (session_id,),
        ).fetchone()
        owned_orphan = None
        if not live and current_user_id:
            owned_orphan = conn.execute(
                "SELECT id FROM session_plans WHERE session_id = ? AND user_id = ?",
                (session_id, current_user_id),
            ).fetchone()
    if not live and owned_orphan:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "chat_deleted",
                "message": "This plan's chat was deleted. Use Continue in new chat.",
            },
        )
    require_session_access_from_request(session_id, request)

    latest = latest_plan_run(session_id)
    if not latest:
        raise HTTPException(status_code=404, detail="No plan to implement")
    if run_id and latest["run_id"] != run_id:
        raise HTTPException(status_code=409, detail="Stale plan run")
    run_id = latest["run_id"]
    _after = int((body or {}).get("after") or 0)
    from services.build_supervisor import build_continuation_enabled, is_active, start_build, tail
    # A local run is not in the supervisor; without this it looks orphaned below.
    from services.offline.offline_plan_build import is_local_run_active
    if is_local_run_active(run_id):
        raise HTTPException(status_code=409, detail="Plan build already running")
    if latest["phase"] == "implementing":
        if build_continuation_enabled() and is_active(run_id):
            async def stream_build_reattach():
                from services.usage_context import set_usage_context
                set_usage_context(session_id or "", current_user_id, purpose="plan", turn_id=str(uuid.uuid4()))
                async for chunk in tail(run_id, _after):
                    yield chunk
            return StreamingResponse(
                stream_build_reattach(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )
        if build_continuation_enabled() and not is_active(run_id):
            # True orphan: phase stuck implementing after process restart.
            release_unshipped_plan_steps(session_id, run_id, "Recovered after restart")
            latest = latest_plan_run(session_id) or latest
            run_id = latest["run_id"]
        else:
            raise HTTPException(status_code=409, detail="Plan is already implementing")
    if latest["phase"] not in ("ready", "blocked"):
        raise HTTPException(status_code=400, detail="Plan is not ready to implement")

    plan_steps = forced_edit_plan_from_run(session_id, run_id)
    if not plan_steps:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "no_executable_steps",
                "message": "Plan has no executable steps (each step needs a file path).",
            },
        )

    def _load_impl_context():
        with get_db_ctx() as conn:
            sess_row = conn.execute(
                "SELECT session_summary FROM chat_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            session_summary = (
                (sess_row["session_summary"] if sess_row and sess_row["session_summary"] else "")
                or ""
            )
            history = conn.execute(
                "SELECT role, content FROM chat_messages WHERE session_id = ? AND is_compacted = 0 "
                "AND content NOT LIKE ? ORDER BY created_at ASC",
                (session_id, "__COMPACTION_EVENT__:%"),
            ).fetchall()
            conversation_history = [
                {"role": r["role"], "content": r["content"]} for r in history
            ]
            file_rows = conn.execute(
                "SELECT id, filename, content, language, lines, symbol_count, "
                "file_type, created_at, updated_at FROM session_files "
                "WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
            session_files = [dict(r) for r in file_rows]
            project_memory = _load_effective_memory(conn, session_id)
            from services.user_memory import attach_user_memory
            project_memory = attach_user_memory(project_memory, current_user_id, session_id, "")
            conn.commit()
        return {
            "session_summary": session_summary,
            "conversation_history": conversation_history,
            "session_files": session_files,
            "project_memory": project_memory,
        }

    _loaded_impl = await asyncio.to_thread(_load_impl_context)
    session_summary = _loaded_impl["session_summary"]
    conversation_history = _loaded_impl["conversation_history"]
    session_files = _loaded_impl["session_files"]
    project_memory = _loaded_impl["project_memory"]

    # A large local model builds here. The cloud Build below is not involved.
    from services.pipeline import _should_use_ollama
    if _should_use_ollama(get_setting("architect_model", ""), current_user_id):
        from services.offline.offline_client import resolve_offline_model
        from services.offline.ollama_models import tools_supported
        if tools_supported(resolve_offline_model()):
            from services.offline.offline_plan_build import start_local_build
            local_stream = start_local_build(
                session_id=session_id, run_id=run_id, user_id=current_user_id,
                plan_steps=plan_steps, session_files=session_files,
                conversation_history=conversation_history,
                session_summary=session_summary, project_memory=project_memory, dlog=_dlog,
            )
            if local_stream is None:
                raise HTTPException(status_code=409, detail="Plan build already running")
            return StreamingResponse(
                local_stream,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    user_request = plan_build_user_request(session_id, plan_steps)

    _dlog("plan_implement_start", session_id=session_id, user_id=current_user_id,
          run_id=run_id, steps=len(plan_steps))

    if build_continuation_enabled():
        # Supervisor activates the first step itself — do not pre-activate here
        # (that would look like an orphan and stamp "Recovered after restart").
        user_request_impl = plan_build_user_request(session_id, plan_steps)
        started = await start_build(
            session_id, run_id, current_user_id, user_request=user_request_impl,
        )
        if not started.get("ok") and started.get("mode") == "already_running":
            raise HTTPException(status_code=409, detail="Plan build already running")
        if not started.get("ok"):
            raise HTTPException(status_code=400, detail=started.get("mode") or "Cannot start build")

        async def stream_supervisor_build():
            from services.usage_context import set_usage_context
            set_usage_context(session_id or "", current_user_id, purpose="plan", turn_id=str(uuid.uuid4()))
            async for chunk in tail(run_id, _after):
                yield chunk

        return StreamingResponse(
            stream_supervisor_build(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    _activated = activate_first_plan_step(session_id, run_id)

    async def stream_implement():
        from services.usage_context import set_usage_context
        set_usage_context(session_id or "", current_user_id, purpose="plan", turn_id=str(uuid.uuid4()))
        import json as _json
        collected_tokens = []
        result_content = None
        checkpoint_content = None
        error_message = None
        recovered_from_checkpoint = False
        from services.tool_activity import ToolTrail as _ToolTrail
        _impl_trail = _ToolTrail()
        _impl_thinking: list = []

        def _finish_log(tasks, *, failed: bool):
            statuses = [(t.get("status") or "") for t in (tasks or [])]
            _dlog(
                "plan_implement_error" if failed else "plan_implement_finish",
                session_id=session_id, user_id=current_user_id, run_id=run_id,
                done=statuses.count("done"), blocked=statuses.count("blocked"),
                pending=statuses.count("pending"),
                smart_result=bool(result_content),
                error=(error_message or "")[:300],
            )

        try:
            yield "data: " + _json.dumps({
                "type": "plan_updated",
                "run_id": run_id,
                "phase": "implementing",
                "tasks": [serialize_plan_task(t) for t in _activated],
            }) + "\n\n"
            async for chunk in _with_heartbeat_propagate(run_natural_pipeline_stream(
                session_files=session_files,
                user_request=user_request,
                conversation_history=conversation_history,
                session_id=session_id,
                project_memory=project_memory,
                session_summary=session_summary,
                user_id=current_user_id,
                client_inbox=getattr(request.state, "client_inbox", None),
                steer_inbox=getattr(request.state, "steer_inbox", None),
                forced_edit_plan=plan_steps,
                plan_run_id=run_id,
            )):
                if chunk.startswith("data: "):
                    try:
                        data = _json.loads(chunk[6:])
                        chunk_type = data.get("type", "")
                        if chunk_type in ("token", "chat"):
                            collected_tokens.append(data.get("content", ""))
                        elif chunk_type == "smart_result":
                            result_content = data.get("content", "")
                        elif chunk_type == "checkpoint":
                            _ckpt = data.get("content") or ""
                            if _ckpt:
                                checkpoint_content = _ckpt
                        elif chunk_type == "error":
                            error_message = data.get("content") or error_message
                        elif chunk_type == "tool_activity":
                            _impl_trail.observe(data)
                        elif chunk_type == "thinking":
                            _piece = data.get("content") or ""
                            if _piece and sum(len(p) for p in _impl_thinking) < 20000:
                                _impl_thinking.append(_piece)
                    except Exception:
                        pass
                yield chunk

            if not result_content and checkpoint_content:
                _recovered = recovered_result_from_checkpoint(
                    checkpoint_content,
                    summary="Recovered the edits finished before the build crashed.",
                    reasoning=error_message or "Build crashed after a checkpoint.",
                )
                if _recovered:
                    result_content = _json.dumps(_recovered)
                    recovered_from_checkpoint = True
                    yield "data: " + _json.dumps({
                        "type": "smart_result",
                        "content": result_content,
                    }) + "\n\n"

            parsed = {}
            if result_content:
                try:
                    parsed = _json.loads(result_content)
                except Exception:
                    parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}

            if error_message and not result_content:
                updated = release_unshipped_plan_steps(
                    session_id, run_id, error_message[:300],
                )
                phase = plan_run_phase(updated)
                _finish_log(updated, failed=True)
                yield "data: " + _json.dumps({
                    "type": "plan_failed",
                    "run_id": run_id,
                    "phase": phase if phase in ("ready", "blocked") else "ready",
                    "error": error_message[:300],
                    "tasks": [serialize_plan_task(t) for t in updated],
                }) + "\n\n"
            else:
                for _step_ev in plan_step_result_events(parsed, run_id):
                    yield "data: " + _json.dumps(_step_ev) + "\n\n"
                if error_message and recovered_from_checkpoint:
                    coverage = coverage_after_crash(
                        plan_steps, parsed, f"Build crashed: {error_message[:220]}",
                    )
                else:
                    coverage = compute_plan_coverage(plan_steps, parsed)
                updated = apply_coverage_to_run(session_id, run_id, coverage)
                phase = plan_run_phase(updated)
                _finish_log(updated, failed=False)
                yield "data: " + _json.dumps({
                    "type": "plan_coverage",
                    "run_id": run_id,
                    "phase": phase,
                    "coverage": coverage,
                    "tasks": [serialize_plan_task(t) for t in updated],
                }) + "\n\n"

            natural_text = "".join(collected_tokens).strip()
            with get_db_ctx() as db:
                resp_id = str(uuid.uuid4())
                if result_content:
                    try:
                        _res_obj = _json.loads(result_content)
                    except Exception:
                        _res_obj = {"raw": result_content}
                    content = (
                        f"__NATURAL_AND_RESULT__:"
                        f"{_json.dumps({'text': natural_text, 'result': _res_obj})}"
                    )
                else:
                    content = natural_text or (error_message or "(plan implement finished)")
                db.execute(
                    "INSERT INTO chat_messages (id, session_id, role, content, metadata) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (resp_id, session_id, "assistant", content,
                     json.dumps({
                         "mode": "plan_implement",
                         "plan_run_id": run_id,
                         **({"tool_trail": _impl_trail.rows()} if _impl_trail.rows() else {}),
                         **({"thinking_text": "".join(_impl_thinking)[:20000]}
                            if "".join(_impl_thinking).strip() else {}),
                     })),
                )
                db.commit()
        except Exception as e:
            error_message = str(e)[:300]
            _dlog("plan_implement_error", session_id=session_id,
                  user_id=current_user_id, run_id=run_id, error=error_message)
            try:
                updated = release_unshipped_plan_steps(session_id, run_id, error_message)
                yield "data: " + _json.dumps({
                    "type": "plan_failed",
                    "run_id": run_id,
                    "phase": "ready",
                    "error": error_message,
                    "tasks": [serialize_plan_task(t) for t in updated],
                }) + "\n\n"
            except Exception:
                pass
            yield f"data: {_json.dumps({'type': 'error', 'content': error_message})}\n\n"
        yield "data: " + _json.dumps({"type": "done", "content": ""}) + "\n\n"

    return StreamingResponse(
        stream_implement(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/builds/{run_id}/events")
async def build_events(run_id: str, request: Request, after: int = 0):
    from services.build_supervisor import get_run, tail

    run = get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="No active or recent build run")

    require_session_access_from_request(run.session_id, request)

    async def stream_events():
        async for chunk in tail(run_id, after):
            yield chunk

    return StreamingResponse(
        stream_events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/builds/{run_id}/stop")
async def build_stop(run_id: str, request: Request):
    from services.build_supervisor import get_run, request_stop
    from services.offline.offline_plan_build import local_run_session, request_local_stop

    local_session = local_run_session(run_id)
    if local_session:
        require_session_access_from_request(local_session, request)
        request_local_stop(run_id)
        return {"ok": True, "run_id": run_id}

    run = get_run(run_id)
    if not run or run.done:
        raise HTTPException(status_code=404, detail="Build run not active")
    require_session_access_from_request(run.session_id, request)
    request_stop(run_id)
    return {"ok": True, "run_id": run_id}


@router.post("/smart-stream")
@folder_turn
async def smart_stream(req: dict, request: Request):
    """
    v1.3 Smart unified endpoint.
    Loads session files from DB, auto-routes to surgical edit or chat response.
    """
    from fastapi.responses import StreamingResponse
    from services.pipeline import run_natural_pipeline_stream

    session_id = req.get("session_id")
    message = req.get("message", "")
    # v1.5: explicit Agent Mode toggle from the UI. ORed with the phrase cue
    # below — never replaces it, so "create tasks" prompts keep working.
    force_tasks = bool(req.get("force_tasks", False))
    # v1.6: explicit Mode selector from the UI — "edit" (default) | "ask" |
    # "plan" | "agent". Ask/Plan short-circuit to a plain streamed answer and
    # never touch the edit pipeline. "agent" is additive with force_tasks so the
    # legacy toggle + "create tasks" phrase cue keep working unchanged.
    mode = _normalize_mode(req.get("mode"))
    current_user_id = getattr(request.state, "user_id", "") or ""
    if session_id and mode in ("edit", "agent"):
        try:
            from services.plan_artifact import latest_plan_run, message_requests_plan_build
            from services.build_supervisor import is_active
            _latest = latest_plan_run(session_id)
            from services.offline.offline_plan_build import is_local_run_active
            _local = bool(_latest and is_local_run_active(_latest["run_id"]))
            _busy = _local or bool(_latest and is_active(_latest["run_id"]))
            # A cloud Build message reattaches; a local run cannot be joined.
            _is_build_msg = not _local and message_requests_plan_build(message)
        except Exception:
            _busy, _is_build_msg = False, True
        if _busy and not _is_build_msg:
            async def _blocked():
                yield "data: " + __import__("json").dumps({
                    "type": "error",
                    "content": (
                        "A plan build is still running in this chat. "
                        "Wait for it to finish or stop it, then send this again."
                    ),
                }) + "\n\n"
                yield "data: " + __import__("json").dumps({"type": "done", "content": ""}) + "\n\n"
            return StreamingResponse(
                _blocked(), media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

    # v1.7: "research before editing" checkbox. Claude, GPT, and Grok, all modes.
    # Distinct from the global Ask/Plan `web_search_enabled` Settings toggle:
    # this is a one-shot, per-message opt-in the frontend sends only when the
    # user has checked the box for this request. Persisted per-session (not
    # global) so tasks spawned from this message (execute_task / task_runner)
    # keep the capability for the life of the task run, without ever
    # affecting other sessions or Ask/Plan's separate toggle. Claude uses
    # services/claude_web_search.py. GPT and Grok use services/openai_web_search.py.
    _enable_web_research = bool(req.get("enable_web_research", False))
    _qa_retry = bool(req.get("qa_retry", False)) or str(message or "").lstrip().lower().startswith("qa failed for")
    if _qa_retry:
        _enable_web_research = False
    if session_id:
        set_setting(f"web_search_research_session_{session_id}",
                    "true" if _enable_web_research else "false")
    _dlog("smart_stream_web_research_flag", session_id=session_id,
          user_id=current_user_id, mode=mode, enable_web_research=_enable_web_research)

    # Per-user keys only — no global/shared keys
    has_openai = bool(_resolve_chat_key(current_user_id, "openai"))
    has_anthropic = bool(_resolve_chat_key(current_user_id, "anthropic"))
    if (not has_openai and not has_anthropic and get_setting("ollama_enabled") != "true"
            and not _resolve_chat_key(current_user_id, "grok")):
        raise HTTPException(status_code=401, detail="No AI backend configured. Go to Settings.")

    _accept_t0 = time.time()
    _client_sent = req.get("client_sent_at")
    _client_gap = None
    try:
        if _client_sent:
            _client_gap = round(time.time() * 1000 - float(_client_sent), 1)
    except (TypeError, ValueError):
        _client_gap = None
    _dlog("smart_stream_accepted", session_id=session_id, user_id=current_user_id,
          mode=mode, msg_len=len(message or ""), client_gap_ms=_client_gap)

    typed_message = message  # before the model-only hints added below

    # Read once: switching offline off during a long local reply must not send
    # that reply to a cloud model afterwards.
    from services.pipeline import _should_use_ollama as _offline_check
    _turn_offline = _offline_check(get_setting("architect_model", "gpt-4.1"))

    def _load_turn_context():
        """Load this turn off the event loop so a large history cannot stall the next Send."""
        nonlocal message
        _marks = {"thread_enter_s": round(time.time() - _accept_t0, 3)}

        def _mark(name):
            _marks[name] = round(time.time() - _accept_t0, 3)

        with get_db_ctx() as conn:

            # Save user message
            msg_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
                (msg_id, session_id, "user", message)
            )
            if _turn_offline:
                # Never set back to 0: the chat now holds offline content.
                conn.execute(
                    "UPDATE chat_sessions SET local_only = 1 WHERE id = ?", (session_id,))
            _mark("after_insert")

            # Load session_summary
            sess_row = conn.execute(
                "SELECT session_summary FROM chat_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            session_summary = (sess_row["session_summary"] if sess_row and sess_row["session_summary"] else "") or ""

            # Get conversation history — only uncompacted messages.
            # Compaction-event marker rows (__COMPACTION_EVENT__:{json}) are a UI-only
            # audit record and must never reach the model as raw JSON — excluded here
            # at the SQL source so it can't leak regardless of downstream pipeline path.
            history = conn.execute(
                "SELECT role, content FROM chat_messages WHERE session_id = ? AND is_compacted = 0 "
                "AND content NOT LIKE ? ORDER BY created_at ASC",
                (session_id, "__COMPACTION_EVENT__:%")
            ).fetchall()
            conversation_history = [{"role": r["role"], "content": r["content"]} for r in history]
            _history_count = len(conversation_history)
            _mark("after_history")

            # Token-aware compaction trigger: estimate tokens from loaded history.
            # See _estimate_history_tokens() for why this must use cleaned content.
            _history_tokens = _estimate_history_tokens(conversation_history)
            needs_compaction = _history_tokens > HISTORY_TOKEN_BUDGET

            # Load session files
            file_rows = conn.execute(
                "SELECT id, filename, content, language, lines, symbol_count, file_type, created_at, updated_at FROM session_files WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,)
            ).fetchall()
            session_files = [dict(r) for r in file_rows]
            _mark("after_files")

            # File-awareness hint: prepend attached file list to user message so
            # all models (including smaller ones) notice files immediately.
            if session_files:
                _fnames = [f['filename'] for f in session_files]
                _file_hint = (f"[{len(_fnames)} file(s) attached: {', '.join(_fnames)}. "
                              "Use them only if relevant to the question.]")
                message = f"{_file_hint}\n\n{message}"

            # Project memory — GLOBAL team conventions (every prompt) + any per-session memory
            project_memory = _load_effective_memory(conn, session_id)
            from services.user_memory import attach_user_memory
            _mark("after_memory")
            project_memory = attach_user_memory(
                project_memory, current_user_id, session_id, message, local=_turn_offline)
            _mark("after_user_memory")

            conn.commit()
            _mark("after_commit")

        # Log after the write lock is released. A debug insert while this
        # transaction is open waits on SQLite and stalls the turn.
        _dlog("turn_context_stages", session_id=session_id, user_id=current_user_id,
              **_marks)
        _dlog("history_loaded_excludes_compaction_marker", session_id=session_id,
              msg_count=_history_count)
        _dlog("compaction_check", session_id=session_id,
              history_tokens=_history_tokens, budget=HISTORY_TOKEN_BUDGET,
              msg_count=_history_count, needs_compaction=needs_compaction)

        # Name a still-untitled chat once the message is committed. A separate
        # transaction, because a failed statement on Postgres rolls back all of
        # the open one, which would drop the message just saved. It runs before
        # the response starts, so stopping the stream cannot skip it. DB only:
        # no network or model call.
        try:
            from services.chat_titles import name_session_from_prompt
            with get_db_ctx() as conn:
                name_session_from_prompt(conn, session_id, typed_message, current_user_id)
                conn.commit()
        except Exception as e:
            _dlog("chat_title_failed", session_id=session_id, user_id=current_user_id,
                  error=str(e)[:200], **exc_fields(e))

        return {
            "message": message,
            "session_summary": session_summary,
            "conversation_history": conversation_history,
            "session_files": session_files,
            "project_memory": project_memory,
            "needs_compaction": needs_compaction,
        }

    _loaded = await asyncio.to_thread(_load_turn_context)
    message = _loaded["message"]
    session_summary = _loaded["session_summary"]
    conversation_history = _loaded["conversation_history"]
    session_files = _loaded["session_files"]
    project_memory = _loaded["project_memory"]
    needs_compaction = _loaded["needs_compaction"]
    _dlog("smart_stream_context_ready", session_id=session_id, user_id=current_user_id,
          duration_s=round(time.time() - _accept_t0, 3),
          history_msgs=len(conversation_history), files=len(session_files))

    _turn_id = __import__("uuid").uuid4().hex
    _usage_purpose = mode if mode in ("ask", "plan", "agent") else ("agent" if force_tasks else "chat")

    async def stream_and_save():
        from services.usage_context import set_usage_context
        set_usage_context(session_id or "", current_user_id, purpose=_usage_purpose, turn_id=_turn_id)
        import json as _json

        def _phase_done_line() -> str:
            return "data: " + _json.dumps({"type": "phase", "phase": "done"}) + "\n\n"

        collected_tokens = []
        _thinking_parts: list = []
        result_content = None
        _qa_notes: list = []
        _qa_risks = None
        # Latest resolution checkpoint from the pipeline (session e4e9d098):
        # resolved edits emitted BEFORE risky long waits, so a disconnect
        # doesn't vaporize completed work.
        checkpoint_content = None
        current_summary = session_summary
        _stream_t0 = time.time()
        _phase = "init"
        _dlog("sse_stream_start", session_id=session_id, user_id=current_user_id,
              mode=mode, needs_compaction=needs_compaction, msg_len=len(message))

        # ── Ask / Plan mode: plain streamed answer, NO edit pipeline ──────────
        # Structural isolation: this branch returns from the generator before the
        # pipeline is ever imported or dispatched. The model cannot emit an edit
        # here because nothing downstream parses <surgical_edit> tags. This is the
        # #1 lesson from Cursor/Copilot plan-mode failures — enforce by structure,
        # not by prompt. Reuses run_chat_stream() (same helper plain chat uses),
        # so memory + pinned context + all model backends come for free.
        if mode in ("ask", "plan"):
            # Effective mode for this branch. NOTE: never rebind `mode` itself —
            # it is a closure variable read earlier (sse_stream_start); assigning
            # to it here would make Python treat it as a generator-local and throw
            # UnboundLocalError at that earlier read.
            _eff_mode = mode
            # Offline degrade: only the large local models (with tools) draft
            # plans. A small one writes weak multi-step plans, so a stale client
            # sending mode="plan" gets Ask. Both are text-only. Cloud path untouched.
            if _eff_mode == "plan":
                from database import get_setting as _gs_mode
                from services.pipeline import _should_use_ollama as _use_offline_check
                from services.offline.offline_client import resolve_offline_model
                from services.offline.ollama_models import tools_supported
                if _use_offline_check(_gs_mode("architect_model", "gpt-4.1"),
                                      current_user_id) and not tools_supported(resolve_offline_model()):
                    _dlog("sse_mode_offline_plan_to_ask", session_id=session_id,
                          user_id=current_user_id)
                    _eff_mode = "ask"

            _dlog("sse_mode_dispatch", session_id=session_id, user_id=current_user_id,
                  mode=_eff_mode)

            if needs_compaction:
                _phase = "compaction"
                _cmp_out_m: dict = {}
                async for _cmp_line in _run_compaction_stream(session_id, current_user_id, _cmp_out_m):
                    yield _cmp_line
                if _cmp_out_m.get("summary"):
                    current_summary = _cmp_out_m["summary"]

            _directive = _mode_directive(_eff_mode)
            # Clarifying questions: one round per prompt, decided server-side
            # from the DB (never the client). See services/plan_questions.py.
            _q_allowed = False
            # Plan-mode adherence: same model (Claude/Grok/OpenAI) revises
            # the current Ready checklist. Recency trailer is model-agnostic
            # so GPT/Gemini also emit the fence (Grok has its own extra copy).
            if _eff_mode == "plan":
                from services.plan_artifact import (
                    current_plan_json_for_prompt,
                    current_plan_markdown_for_prompt,
                )
                from services.plan_questions import (
                    plan_questions_block,
                    questions_allowed,
                )
                _q_allowed = questions_allowed(session_id)
                _directive = (
                    _directive
                    + current_plan_markdown_for_prompt(session_id)
                    + current_plan_json_for_prompt(session_id)
                    + _PLAN_JSON_TRAILER
                    + plan_questions_block(_q_allowed)
                )

            # Build the file context string from session files (same shape the
            # single-pass path loads). run_chat_stream previews the first 300
            # lines. Kept as a fallback for non-Claude backends (GPT/Gemini/
            # Ollama), which don't get the tag-based tool loop below — their
            # Ask/Plan behavior stays exactly as it was (no regression).
            _mode_file_ctx = None
            if session_files:
                _mode_file_ctx = "\n\n".join(
                    f"### {f['filename']}\n{f.get('content', '')}"
                    for f in session_files
                )

            # Window + clean history before sending to any backend.
            # See _build_mode_history() for the proven bug this fixes.
            _mode_messages = _build_mode_history(conversation_history)
            _dlog("sse_mode_history_windowed", session_id=session_id,
                  user_id=current_user_id, mode=_eff_mode,
                  raw_msg_count=len(conversation_history),
                  cleaned_msg_count=len(_mode_messages))

            # Prepend the mode directive to the current (last) user turn so every
            # backend — Anthropic, OpenAI, Gemini, Ollama — sees it identically.
            if _mode_messages and _mode_messages[-1].get("role") == "user":
                _mode_messages[-1]["content"] = (
                    f"{_directive}\n\n{_mode_messages[-1]['content']}"
                )
            else:
                _mode_messages.append({"role": "user", "content": _directive})

            _mode_collected = []
            _mode_thinking: list = []
            _mode_error = False
            _mode_model = None  # captured from run_chat_stream's `done` event
            _mode_web_search_sources: list = []  # Ask/Plan sources — Claude, GPT, or Grok
            from services.tool_activity import ToolTrail as _ToolTrail
            _mode_trail = _ToolTrail()
            _plan_event = None  # plan_ready / plan_updated — set once after persist
            _plan_missing_sent = False  # a plan_missing event went out this turn
            _plan_needs_retry = False
            _plan_retry_full = False
            from services.tool_markup import strip_dangling_markup
            from services.plan_artifact import plan_body_present
            _plan_questions = None  # validated clarifying questions, if this turn asked
            # Research-checkbox parity fix: the SAME per-session flag the
            # Edit/Agent "Research" checkbox writes above (top of this
            # function, unconditional on mode) now also drives Ask/Plan's web
            # search for this turn — read fresh per-turn (not cached) so
            # toggling the checkbox off mid-session takes effect on the very
            # next message, exactly like the Edit/Agent path already does.
            # run_chat_stream OR's this with the legacy global Settings
            # toggle, so nobody relying on that loses it.
            _ask_plan_web_search_enabled = (
                get_setting(f"web_search_research_session_{session_id}", "false") == "true"
            )
            _dlog("ask_plan_web_research_flag", session_id=session_id,
                  user_id=current_user_id, mode=_eff_mode,
                  web_search_enabled=_ask_plan_web_search_enabled)

            _research = {}  # One message, including any plan-format recovery.
            _lookup_end = None

            def _review_note(note):
                if note and _lookup_end:
                    note['lookup_end'] = _lookup_end
                    if note.get('kind') == 'missing':
                        note['text'] = 'Review incomplete. No plan changes were saved.'
                return note

            def _missing_frame():
                event = {'type': 'plan_missing'}
                if _lookup_end:
                    event['note'] = _review_note({'kind': 'missing'})
                return 'data: ' + _json.dumps(event) + '\n\n'

            def _persist_plan_event(text: str):
                try:
                    from services.plan_artifact import persist_plan_from_assistant_text
                    event = persist_plan_from_assistant_text(
                        session_id, text, user_id=current_user_id,
                        keep_existing_body=True,
                    )
                    if event and event.get("reason") == "no_plan_body":
                        _dlog("plan_kept_no_body", session_id=session_id,
                              user_id=current_user_id)
                    if event:
                        # One user-facing record of what this turn did. The same
                        # dict is saved on the message, so a reload matches.
                        from services.plan_artifact import plan_update_note
                        event["note"] = _review_note(plan_update_note(event))
                    return event
                except Exception as _pe:
                    _dlog("sse_plan_persist_error", session_id=session_id,
                          user_id=current_user_id, error=str(_pe))
                    return None

            def _plan_stage(stage: str, text: str, **extra) -> str:
                """One progress line plus a plan_status frame so the chat and
                the plan card both show the review -> update -> save flow."""
                return (
                    "data: " + _json.dumps({"type": "progress", "content": text}) + "\n\n"
                    + "data: " + _json.dumps({"type": "plan_status", "stage": stage, **extra}) + "\n\n"
                )

            _plan_stage_updating_sent = False
            _plan_revising = False
            if _eff_mode == "plan":
                try:
                    from services.plan_artifact import load_session_plan, latest_plan_run
                    _prev_doc = load_session_plan(session_id)
                    if _prev_doc and (_prev_doc.get("markdown") or "").strip():
                        _plan_revising = True
                        _prev_run = latest_plan_run(session_id) or {}
                        _n = len(_prev_run.get("tasks") or [])
                        _v = _prev_doc.get("version")
                        yield _plan_stage(
                            "reviewing",
                            "Reviewing the current plan"
                            + (f" (v{_v}" + (f", {_n} step{'s' if _n != 1 else ''}" if _n else "") + ")" if _v else "")
                            + "...",
                            version=_v,
                        )
                except Exception:
                    pass

            try:
                # model omitted → run_chat_stream resolves architect_model itself.
                async for _mchunk in run_chat_stream(
                    _mode_messages,
                    file_content=_mode_file_ctx,
                    project_memory=project_memory,
                    user_id=current_user_id,
                    session_id=session_id,
                    session_files=session_files,
                    mode=_eff_mode,
                    research_budget=_research,
                    web_search_enabled=_ask_plan_web_search_enabled,
                    client_inbox=getattr(request.state, "client_inbox", None),
                    steer_inbox=getattr(request.state, "steer_inbox", None),
                    session_summary=current_summary,
                ):
                    # run_chat_stream emits token / thinking_* / done / error —
                    # all already handled by the smart-stream frontend consumer.
                    _forward_done = False
                    if _mchunk.startswith("data: "):
                        try:
                            _md = _json.loads(_mchunk[6:])
                            _mt = _md.get("type")
                            if _mt == "token":
                                _mode_collected.append(_md.get("content", ""))
                                if _eff_mode == "plan" and not _plan_stage_updating_sent:
                                    _plan_stage_updating_sent = True
                                    yield _plan_stage(
                                        "updating",
                                        "Updating the plan..." if _plan_revising else "Drafting the plan...",
                                    )
                            elif _mt == "thinking":
                                _piece = _md.get("content") or ""
                                if _piece and sum(len(p) for p in _mode_thinking) < 20000:
                                    _mode_thinking.append(_piece)
                            elif _mt == "progress":
                                from services.stream_events import phase_for_progress as _phase_for
                                _ph = _phase_for(_md.get("content") or "")
                                if _ph:
                                    yield "data: " + _json.dumps({"type": "phase", "phase": _ph}) + "\n\n"
                            elif _mt == "tool_activity":
                                _mode_trail.observe(_md)
                            elif _mt == "error":
                                _mode_error = True
                            elif _mt == "done":
                                _forward_done = True
                                if _md.get("model"):
                                    # run_chat_stream doesn't log which backend it
                                    # resolved; capture it here so an empty/short
                                    # Ask/Plan answer isn't an untraceable ghost.
                                    _mode_model = _md.get("model")
                                if _md.get("web_search_sources"):
                                    _mode_web_search_sources = _md.get("web_search_sources")
                                # Emit plan_ready/updated BEFORE forwarding done
                                # so the client tracker is populated when onDone runs.
                                # Missing fence: swallow this done and retry once.
                                if _eff_mode == "plan" and not _mode_error:
                                    from services.plan_artifact import (
                                        parse_implementation_plan,
                                        latest_plan_run,
                                    )
                                    _early = "".join(_mode_collected)
                                    _latest = latest_plan_run(session_id)
                                    _lookup_end = _md.get('lookup_end')
                                    if _lookup_end == 'incomplete':
                                        _plan_missing_sent = True
                                        yield _missing_frame()
                                    elif _latest and _latest.get("phase") == "implementing":
                                        _plan_event = _persist_plan_event(_early)
                                        if _plan_event:
                                            yield "data: " + _json.dumps(_plan_event) + "\n\n"
                                    elif parse_implementation_plan(_early) is None:
                                        from services.plan_search import is_plan_lookup_reply
                                        from services.plan_hits import plans_lookup_done
                                        # A reply that names a plan without a link is still an
                                        # answer: the app shows the Open plan cards from the row.
                                        _lookup_via = (
                                            "link" if is_plan_lookup_reply(_early)
                                            else "tool_row" if (
                                                plans_lookup_done(_mode_trail.rows())
                                                and "```plan_questions" not in _early
                                            )
                                            else ""
                                        )
                                        if _lookup_via:
                                            _dlog("plan_lookup_reply_skip_fence",
                                                  session_id=session_id, user_id=current_user_id,
                                                  via=_lookup_via)
                                        else:
                                            from services.plan_questions import parse_plan_questions
                                            _pq = parse_plan_questions(_early)
                                            if _pq and _q_allowed:
                                                _plan_questions = _pq
                                                _dlog("plan_questions_emitted",
                                                      session_id=session_id,
                                                      user_id=current_user_id,
                                                      count=len(_pq))
                                                yield "data: " + _json.dumps({
                                                    "type": "plan_questions",
                                                    "questions": _pq,
                                                }) + "\n\n"
                                            else:
                                                if _pq or "```plan_questions" in _early:
                                                    _dlog("plan_questions_ignored",
                                                          session_id=session_id,
                                                          user_id=current_user_id,
                                                          reason=("not_allowed" if _pq else "invalid"))
                                                from services.ask_plan_empty import is_empty_answer
                                                if _lookup_end or is_empty_answer(_early):
                                                    # Nothing to reformat: a second full stream
                                                    # would only repeat the empty answer.
                                                    _dlog("plan_fence_retry_skipped_lookup" if _lookup_end else "plan_fence_retry_skipped_empty",
                                                          session_id=session_id,
                                                          user_id=current_user_id)
                                                    _plan_missing_sent = True
                                                    yield _missing_frame()
                                                else:
                                                    _plan_retry_full = not plan_body_present(
                                                        strip_dangling_markup(_early))
                                                    _plan_needs_retry = True
                                                    _forward_done = False
                                                    continue
                                    else:
                                        yield _plan_stage("saving", "Saving the plan...")
                                        _plan_event = _persist_plan_event(_early)
                                        if _plan_event:
                                            yield "data: " + _json.dumps(_plan_event) + "\n\n"
                        except Exception:
                            pass
                    if _forward_done:
                        yield _phase_done_line()
                    yield _mchunk

                if _plan_needs_retry and not _mode_error and _eff_mode == "plan":
                    yield "data: " + _json.dumps({
                        "type": "progress",
                        "content": "Asking the model for the implementation_plan fence…",
                    }) + "\n\n"
                    _first = strip_dangling_markup("".join(_mode_collected))
                    _repair_messages = list(_mode_messages) + [
                        {"role": "assistant", "content": _first or "(no plan document yet)"},
                        {"role": "user", "content": _PLAN_FULL_RETRY if _plan_retry_full else _PLAN_FENCE_RETRY},
                    ]
                    _retry_collected = []
                    try:
                        async for _rchunk in run_chat_stream(
                            _repair_messages,
                            file_content=_mode_file_ctx,
                            project_memory=project_memory,
                            user_id=current_user_id,
                            session_id=session_id,
                            session_files=session_files,
                            mode=_eff_mode,
                            research_budget=_research,
                            web_search_enabled=_ask_plan_web_search_enabled,
                            client_inbox=getattr(request.state, "client_inbox", None),
                            steer_inbox=getattr(request.state, "steer_inbox", None),
                            session_summary=current_summary,
                        ):
                            _repair_done = False
                            if _rchunk.startswith("data: "):
                                try:
                                    _rd = _json.loads(_rchunk[6:])
                                    _rt = _rd.get("type")
                                    if _rt == "token":
                                        _piece = _rd.get("content", "")
                                        _mode_collected.append(_piece)
                                        _retry_collected.append(_piece)
                                    elif _rt == "tool_activity":
                                        _mode_trail.observe(_rd)
                                    elif _rt == "error":
                                        _mode_error = True
                                    elif _rt == "done":
                                        _repair_done = True
                                        _lookup_end = _rd.get('lookup_end')
                                        if _rd.get("model"):
                                            _mode_model = _rd.get("model")
                                        if _rd.get("web_search_sources"):
                                            _mode_web_search_sources = _rd.get("web_search_sources")
                                        _plan_text = (
                                            "".join(_retry_collected) if _plan_retry_full
                                            else "".join(_mode_collected)
                                        )
                                        yield _plan_stage("saving", "Saving the plan...")
                                        _plan_event = None
                                        if not _mode_error and _rd.get('lookup_end') != 'incomplete':
                                            _plan_event = _persist_plan_event(_plan_text)
                                        if _plan_event:
                                            yield "data: " + _json.dumps(_plan_event) + "\n\n"
                                        else:
                                            _plan_missing_sent = True
                                            yield _missing_frame()
                                except Exception:
                                    pass
                            if _repair_done:
                                yield _phase_done_line()
                            yield _rchunk
                    except Exception as _re:
                        _dlog("sse_plan_fence_retry_error", session_id=session_id,
                              user_id=current_user_id, error=str(_re))
                        _plan_missing_sent = True
                        yield "data: " + _json.dumps({"type": "plan_missing"}) + "\n\n"
                        yield _phase_done_line()
                        yield "data: " + _json.dumps({"type": "done", "content": ""}) + "\n\n"
            except Exception as _me:
                _mode_error = True
                _dlog("sse_mode_error", session_id=session_id,
                      user_id=current_user_id, mode=mode, error=str(_me))
                yield "data: " + _json.dumps({"type": "error", "content":
                    "Sorry — that request could not be completed. Please try again."}) + "\n\n"
                yield _phase_done_line()
                yield "data: " + _json.dumps({"type": "done", "content": ""}) + "\n\n"

            # Persist the assistant answer (tagged with the mode for later replay).
            # Plan rows were already written (once) when the `done` event arrived.
            _mode_text = strip_dangling_markup("".join(_mode_collected))
            if _mode_text and not _mode_error:
                try:
                    from services.diagram_spec import log_diagram_lint as _log_diagram_lint
                    _log_diagram_lint(
                        _mode_text, _dlog, session_id=session_id,
                        user_id=current_user_id, mode=_eff_mode,
                    )
                except Exception:
                    pass
                try:
                    with get_db_ctx() as _mdb:
                        _mode_metadata: dict = {"model": _mode_model or ""}
                        if _mode_web_search_sources:
                            _mode_metadata["web_search_sources"] = _mode_web_search_sources
                        if _mode_trail.rows():
                            _mode_metadata["tool_trail"] = _mode_trail.rows()
                        _mode_think = "".join(_mode_thinking)[:20000]
                        if _mode_think.strip():
                            _mode_metadata["thinking_text"] = _mode_think
                        if _eff_mode == "plan":
                            _mode_metadata["mode"] = "plan"
                            if _plan_event and _plan_event.get("run_id"):
                                _mode_metadata["plan_run_id"] = _plan_event["run_id"]
                            if _plan_questions:
                                _mode_metadata["plan_questions"] = _plan_questions
                            try:
                                from services.plan_artifact import plan_update_note as _pun
                                _note = _review_note(_pun(_plan_event, missing=_plan_missing_sent))
                                if _note:
                                    _mode_metadata["plan_update"] = _note
                            except Exception:
                                pass
                        _mdb.execute(
                            "INSERT INTO chat_messages (id, session_id, role, content, metadata) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (str(uuid.uuid4()), session_id, "assistant", _mode_text,
                             json.dumps(_mode_metadata))
                        )
                        _mdb.execute(
                            "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (session_id,)
                        )
                        _mdb.commit()
                        from services.user_memory import schedule_memory_update
                        schedule_memory_update(
                            current_user_id, session_id, message, _mode_text,
                            local=_turn_offline)
                except Exception as _se:
                    _dlog("sse_mode_save_error", session_id=session_id,
                          user_id=current_user_id, mode=mode, error=str(_se))
            _dlog("sse_mode_done", session_id=session_id, user_id=current_user_id,
                  mode=mode, model=_mode_model, chars=len(_mode_text),
                  error=_mode_error)
            return
        # ── End Ask/Plan mode ─────────────────────────────────────────────────

        # --- Rolling compaction (with keepalive) ---
        if needs_compaction:
            _phase = "compaction"
            _cmp_out: dict = {}
            async for _cmp_line in _run_compaction_stream(session_id, current_user_id, _cmp_out):
                yield _cmp_line
            if _cmp_out.get("summary"):
                current_summary = _cmp_out["summary"]

        # Use natural pipeline (Claude talks naturally, embeds <surgical_edit> tags)
        # Fall back to legacy pipeline for non-Claude models
        from database import get_setting as _gs
        _arch_model = _gs("architect_model", "gpt-4.1")
        _is_claude = _arch_model.startswith("claude-")
        # ── Agentic task branch ───────────────────────────────────────────
        # Only when (a) using the Claude natural pipeline and (b) the user
        # explicitly asked to break the work into tasks. Otherwise the normal
        # single-pass path below runs exactly as before (zero behaviour change).
        from services.task_planner import (
            wants_task_breakdown, plan_tasks, create_tasks, update_task,
            cancel_requested_for_run, mark_pending_cancelled,
        )

        def _sse(obj):
            return "data: " + _json.dumps(obj) + "\n\n"

        _cue_match = wants_task_breakdown(message)
        _dlog("sse_task_gate", session_id=session_id, user_id=current_user_id,
              force_tasks=force_tasks, cue_match=_cue_match, mode=mode)

        # "agent" mode from the selector is additive with the legacy toggle and
        # the "create tasks" phrase cue — any of the three triggers the branch.
        _want_tasks = force_tasks or _cue_match or (mode == "agent")

        # Applying, saving or undoing existing proposals is one tool call, not a task plan.
        if _want_tasks:
            try:
                from services.change_ledger import session_has_cards
                from services.edit_intent import is_change_command
                if is_change_command(message) and session_has_cards(session_id):
                    _dlog("sse_task_gate_change_command", session_id=session_id, user_id=current_user_id)
                    _want_tasks = False
            except Exception as _cc_err:
                _dlog("sse_task_gate_change_command_error", session_id=session_id, error=str(_cc_err)[:200])

        # ── Offline (Ollama/Qwen) hard guard ──────────────────────────────
        # Offline routing (_should_use_ollama) is INDEPENDENT of _is_claude:
        # a user with ollama_enabled + no cloud key but a stale "claude-*"
        # architect_model would be _is_claude=True yet actually run on Qwen.
        # The multi-agent task pipeline is unsupported on 7B local models, so
        # we structurally force Agent -> single-pass (whole-file Edit) here,
        # before the task gate can fire. Also neutralises stray "create tasks"
        # phrase cues while offline. Isolated to the offline path — the
        # Claude/OpenAI cloud branches are untouched.
        from services.pipeline import _should_use_ollama as _use_offline_check
        _is_offline = _use_offline_check(_arch_model, current_user_id)
        if _is_offline and _want_tasks:
            _dlog("sse_mode_offline_no_agent", session_id=session_id,
                  user_id=current_user_id, architect_model=_arch_model,
                  mode=mode, force_tasks=force_tasks, cue_match=_cue_match)
            _want_tasks = False

        if _want_tasks and not _is_claude:
            # Tasks were explicitly requested (toggle or phrase) but the active
            # model is not Claude, so the agentic pipeline cannot run. Tell the
            # user instead of silently ignoring the request (fix #4).
            _dlog("sse_task_gate_model_notice", session_id=session_id,
                  user_id=current_user_id, architect_model=_arch_model)
            yield _sse({"type": "chat", "content": (
                "*Note: Agent Mode (multi-agent tasks) requires a Claude model. "
                "Running this as a normal single-pass request instead.*\n\n"
            )})

        if _is_claude and _want_tasks:
            _phase = "planning"
            _plan_t0 = time.time()
            _plan_ka = 0
            _dlog("sse_planning_start", session_id=session_id, user_id=current_user_id)
            yield _sse({"type": "planning_started"})
            yield _sse({"type": "progress", "content": "Planning tasks..."})
            # "Build the plan we just made": hand the planner the saved Plan-mode
            # plan. Without it the planner only sees this one message and has
            # nothing to decompose.
            _plan_context = ""
            _saved_plan = None
            try:
                from services.plan_artifact import (
                    message_requests_plan_build as _mrpb,
                    build_saved_plan as _bsp,
                )
                if _mrpb(message):
                    _saved_plan = _bsp(session_id)
                    if _saved_plan:
                        _plan_context = _saved_plan["user_request"]
                _dlog("sse_planning_plan_context", session_id=session_id,
                      user_id=current_user_id, plan_build=_mrpb(message),
                      has_saved_plan=bool(_saved_plan),
                      plan_context_len=len(_plan_context),
                      plan_steps=len(_saved_plan["steps"]) if _saved_plan else 0)
            except Exception as _pcx:
                _dlog("sse_planning_plan_context_error", session_id=session_id,
                      error=str(_pcx)[:200])
            try:
                _plan_task = asyncio.create_task(
                    plan_tasks(message, session_files, current_user_id, plan_context=_plan_context)
                )
                while not _plan_task.done():
                    done, _ = await asyncio.wait({_plan_task}, timeout=5)
                    if not done:
                        _plan_ka += 1
                        yield ": keepalive\n\n"
                _plan = _plan_task.result()
                _dlog("sse_planning_done", session_id=session_id, user_id=current_user_id,
                      duration_s=round(time.time() - _plan_t0, 1), keepalives=_plan_ka,
                      task_count=len((_plan.get("tasks") or [])))
            except Exception as _pe:
                _dlog("sse_planning_error", session_id=session_id, user_id=current_user_id,
                      duration_s=round(time.time() - _plan_t0, 1), error=str(_pe))
                print(f"[tasks] planning failed: {_pe}")
                _plan = {"tasks": []}

            _planned = _plan.get("tasks", []) or []

            # NOTE: a post-plan merge step used to collapse any tasks that
            # named the same file into one task (plan_validator.validate_and_merge).
            # Removed: real-key testing proved it was why Agent Mode almost
            # never produced more than 1 task (see plan_validator.py module
            # docstring for the evidence). services/task_runner.py's wave
            # builder already guarantees same-file tasks never run in
            # parallel — it puts them in separate sequential waves — so no
            # pre-merge is needed for correctness, only for the (wrong)
            # assumption that same-file == must-be-one-task.

            # User explicitly said "create tasks" — always honour that.
            # The >= 2 guard only matters for auto-detection (currently unused).
            # When only 1 task, pass the original user message as the detail
            # so the agent gets the full request, not a lossy planner summary.
            if len(_planned) == 1:
                _planned[0]["detail"] = _plan_context or message
            if len(_planned) >= 1:
                run_id = str(uuid.uuid4())
                tasks = create_tasks(session_id, run_id, _planned)
                # Server-side runner flag (v2.0): when ON, the client hands
                # execution to POST /api/runs/start instead of driving the
                # per-task SSE queue itself. Flag OFF -> exact v1.4 behaviour.
                try:
                    from services.task_runner import server_runner_enabled as _sre
                    _server_run = bool(_sre())
                except Exception as _srx:
                    _dlog("sse_server_run_flag_error", session_id=session_id,
                          error=str(_srx)[:200])
                    _server_run = False
                _dlog("sse_tasks_created", session_id=session_id, user_id=current_user_id,
                      run_id=run_id, task_count=len(tasks), server_run=_server_run)
                yield _sse({
                    "type": "task_plan",
                    "run_id": run_id,
                    "server_run": _server_run,
                    "preamble": _plan.get("preamble", ""),
                    "tasks": [
                        {"id": t["id"], "seq": t["seq"], "title": t["title"],
                         "detail": t["detail"], "kind": t.get("kind", "code"),
                         "status": "pending"}
                        for t in tasks
                    ],
                })

                # Tasks are persisted. Execution is delegated to per-task SSE
                # streams (POST /chat/execute-task), driven by the client one
                # task at a time. Each task runs in its own short-lived
                # connection, so no single stream can approach the proxy /
                # process timeout that previously killed long multi-task runs.
                _phase = "tasks_planned"
                _dlog("sse_stream_done", session_id=session_id, user_id=current_user_id,
                      path="task_plan", total_duration_s=round(time.time() - _stream_t0, 1),
                      task_count=len(tasks))
                yield _sse({"type": "done"})
                return
            else:
                # Planning failed or the model returned zero usable tasks.
                # Previously this fell straight through to single-pass with
                # no signal at all — the non-Claude branch above already
                # tells the user when Agent Mode can't run; this mirrors it
                # for the "Claude, but planning produced nothing" case so the
                # user isn't left wondering why "create tasks" silently did
                # a normal single-pass edit instead.
                _dlog("sse_planning_empty_fallback", session_id=session_id,
                      user_id=current_user_id, architect_model=_arch_model)
                yield _sse({"type": "chat", "content": (
                    "*Note: Agent Mode couldn't generate a task plan for this "
                    "request. Running it as a normal single-pass request instead.*\n\n"
                )})
        # ── End agentic task branch ───────────────────────────────────────

        _phase = "single_pass"
        _dlog("sse_single_pass_start", session_id=session_id, user_id=current_user_id,
              elapsed_s=round(time.time() - _stream_t0, 1))

        # ── Offline mode dispatch (isolated codebase — see services/offline/) ──
        # Fully separate pipeline for local Qwen2.5-Coder:7b via Ollama. Chosen
        # only when offline mode is enabled AND no cloud key is configured for
        # the active model, so Claude/GPT users are never routed here.
        from services.pipeline import _should_use_ollama as _use_offline_check
        if _use_offline_check(_arch_model, current_user_id):
            from services.offline.offline_pipeline import run_offline_stream
            _pipeline = run_offline_stream
        else:
            _pipeline = run_natural_pipeline_stream
        _saved = False
        # Model resolved by the pipeline's own done/error chunk (source of
        # truth — never guessed here). Falls back to configured architect
        # model if the pipeline never emits one (e.g. crash before first done).
        _resolved_model = ""
        _single_pass_ws_sources: list = []  # v1.7 research checkbox — see below
        from services.tool_activity import ToolTrail as _ToolTrail
        _single_pass_trail = _ToolTrail()

        try:
            _pipe_kwargs = dict(
                session_files=session_files,
                user_request=message,
                conversation_history=conversation_history,
                session_id=session_id,
                project_memory=project_memory,
                session_summary=current_summary,
                user_id=current_user_id,
            )
            # Offline needs UI mode (Ask vs Edit). Natural pipeline kwargs stay
            # natural-only so offline's signature is not polluted with HITL fields.
            if _pipeline is not run_natural_pipeline_stream:
                _pipe_kwargs["mode"] = mode
                # Offline changes_request shows an approval card and waits on this.
                _pipe_kwargs["client_inbox"] = getattr(
                    request.state, "client_inbox", None)
            if _pipeline is run_natural_pipeline_stream:
                _pipe_kwargs["client_inbox"] = getattr(
                    request.state, "client_inbox", None)
                _pipe_kwargs["steer_inbox"] = getattr(
                    request.state, "steer_inbox", None)
                # Large Edit plans hand off to the segmented build supervisor.
                _pipe_kwargs["allow_build_handoff"] = (mode == "edit")
                # v1.7 research checkbox — see smart_stream's top-of-function
                # comment. Read fresh per-turn (not cached) so toggling it off
                # mid-session takes effect on the very next message.
                _pipe_kwargs["web_search_enabled"] = (
                    get_setting(f"web_search_research_session_{session_id}", "false") == "true"
                )
                _dlog("single_pass_web_research_flag", session_id=session_id,
                      user_id=current_user_id,
                      web_search_enabled=_pipe_kwargs["web_search_enabled"])
                from services.plan_artifact import (
                    message_requests_plan_build,
                    build_saved_plan,
                    activate_first_plan_step,
                    serialize_plan_task,
                )
                _answer = None
                if mode == "edit" and req.get("answer_to"):
                    # An answer to a paused Build step: valid once, then it is just a message.
                    try:
                        from services.build_decisions import claim_answer
                        _answer = claim_answer(session_id, req.get("answer_to"), message)
                    except Exception as _ans_err:
                        from services.log_safe import log_swallowed
                        log_swallowed("chat.claim_build_answer", _ans_err, session_id=session_id)
                    _dlog("build_answer_routed", session_id=session_id, user_id=current_user_id,
                          accepted=bool(_answer))
                if mode == "edit" and (_answer or message_requests_plan_build(message)):
                    _built = build_saved_plan(session_id)
                    if _built and _answer and _built["run_id"] != _answer["run_id"]:
                        _built = None  # the paused run was replaced; this is a normal message
                    if _built:
                        from services.build_supervisor import (
                            build_continuation_enabled,
                            start_build,
                            tail,
                        )
                        if build_continuation_enabled():
                            # Supervisor activates steps; do not pre-activate.
                            _b_start = await start_build(
                                session_id,
                                _built["run_id"],
                                current_user_id,
                                user_request=_built["user_request"],
                                decisions=[_answer] if _answer else None,
                            )
                            if _b_start.get("ok"):
                                _saved = True
                                async for _b_chunk in tail(_built["run_id"], 0):
                                    yield _b_chunk
                                return
                            # A racing start or stale checklist must not start a
                            # second, unsupervised implementation of the plan.
                            reason = ("A Build is already running in this session."
                                      if _b_start.get("mode") == "already_running"
                                      else "Cannot start this Build. Refresh the saved plan.")
                            yield "data: " + _json.dumps({"type": "error", "content": reason}) + "\n\n"
                            yield 'data: {"type":"done"}\n\n'
                            return
                        _pipe_kwargs["user_request"] = _built["user_request"]
                        _pipe_kwargs["forced_edit_plan"] = _built["steps"]
                        _pipe_kwargs["plan_run_id"] = _built["run_id"]
                        _activated = activate_first_plan_step(session_id, _built["run_id"])
                        yield "data: " + _json.dumps({
                            "type": "plan_updated",
                            "run_id": _built["run_id"],
                            "phase": "implementing",
                            "tasks": [serialize_plan_task(t) for t in _activated],
                        }) + "\n\n"
            # A typed Build offline is answered here; the offline stream knows
            # nothing about saved plans.
            if _pipeline is not run_natural_pipeline_stream and mode in ("edit", "agent"):
                from services.plan_artifact import message_requests_plan_build, build_saved_plan
                _typed = (build_saved_plan(session_id)
                          if message_requests_plan_build(message) else None)
                if _typed:
                    from services.offline.offline_client import resolve_offline_model
                    from services.offline.ollama_models import tools_supported
                    from services.offline import offline_plan_build
                    if tools_supported(resolve_offline_model()):
                        _local = offline_plan_build.start_local_build(
                            session_id=session_id, run_id=_typed["run_id"],
                            user_id=current_user_id, plan_steps=_typed["steps"],
                            session_files=_pipe_kwargs["session_files"],
                            conversation_history=_pipe_kwargs["conversation_history"],
                            session_summary=_pipe_kwargs["session_summary"],
                            project_memory=_pipe_kwargs["project_memory"], dlog=_dlog,
                        )
                        if _local is None:
                            yield "data: " + _json.dumps({
                                "type": "error",
                                "content": "A Build is already running in this session.",
                            }) + "\n\n"
                            yield 'data: {"type":"done"}\n\n'
                            return
                        # The run saves its own reply.
                        async for chunk in _local:
                            yield chunk
                        return
                    _pipeline, _pipe_kwargs = offline_plan_build.local_build_unavailable, {}
            _handoff = None
            _edit_pq = None  # questions the Edit turn asked instead of editing
            async for chunk in _with_heartbeat(_pipeline(**_pipe_kwargs)):
                _emit_phase_done = False
                chunk_type = ""
                if chunk.startswith("data: "):
                    try:
                        data = _json.loads(chunk[6:])
                        chunk_type = data.get("type", "")
                        if chunk_type in ("token", "chat"):
                            collected_tokens.append(data.get("content", ""))
                        elif chunk_type == "smart_result":
                            result_content = data.get("content", "")
                        elif chunk_type == "plan_handoff":
                            _handoff = data
                        elif chunk_type == "plan_questions":
                            _edit_pq = data.get("questions") or None
                        elif chunk_type == "qa_note":
                            _qa_notes.append(data)
                        elif chunk_type == "qa_done":
                            _qa_risks = data.get("risks") or []
                        elif chunk_type == "checkpoint":
                            checkpoint_content = data.get("content", "")
                        elif chunk_type == "tool_activity":
                            _single_pass_trail.observe(data)
                        elif chunk_type == "thinking":
                            _piece = data.get("content") or ""
                            if _piece and sum(len(p) for p in _thinking_parts) < 20000:
                                _thinking_parts.append(_piece)
                        elif chunk_type == "progress":
                            from services.stream_events import phase_for_progress as _phase_for
                            _ph = _phase_for(data.get("content") or "")
                            if _ph:
                                yield "data: " + _json.dumps({"type": "phase", "phase": _ph}) + "\n\n"
                        elif chunk_type in ("done", "error"):
                            if chunk_type == "done":
                                _emit_phase_done = True
                            # Pipeline's own done/error chunk is the source of
                            # truth for which model actually ran; only fall
                            # back to the configured architect model if the
                            # chunk (e.g. an early error) never carried one.
                            _resolved_model = data.get("model") or _arch_model
                            # v1.7 research checkbox — Claude's web-search
                            # sources for this turn, if any (see
                            # services/claude_web_search.py). Persisted so a
                            # reload shows the same citations, exactly like
                            # the Ask/Plan branch already does.
                            if data.get("web_search_sources"):
                                _single_pass_ws_sources = data.get("web_search_sources")
                            # Save assistant message — store both natural text AND result
                            with get_db_ctx() as db:
                                resp_id = str(uuid.uuid4())
                                natural_text = "".join(collected_tokens).strip()
                                if _edit_pq:
                                    from services.plan_questions import strip_plan_questions_fence as _strip_pq
                                    natural_text = _strip_pq(natural_text).strip()
                                try:
                                    from services.diagram_spec import log_diagram_lint as _log_diagram_lint
                                    _log_diagram_lint(
                                        natural_text, _dlog, session_id=session_id,
                                        user_id=current_user_id, mode=mode,
                                    )
                                except Exception:
                                    pass

                                if result_content:
                                    parsed_result = _json.loads(result_content)
                                    if _qa_notes or _qa_risks is not None:
                                        from services.qa_notes import merge_qa_notes as _merge_qa
                                        parsed_result = _merge_qa(parsed_result, _qa_notes, _qa_risks)

                                    # Change 1: Surface QA warnings in the chat bubble text so
                                    # users see them in conversation flow, not only behind "Review".
                                    # Collect unique warning/blocked summaries from all changes.
                                    qa_warnings = []
                                    for _fdata in parsed_result.get("changes_by_file", {}).values():
                                        for ch in (_fdata.get("changes", []) if isinstance(_fdata, dict) else []):
                                            qr = ch.get("qa_result") or {}
                                            verdict = qr.get("verdict", "")
                                            summary = (qr.get("summary") or "").strip()
                                            score   = qr.get("qa_score")
                                            if verdict in ("warning", "blocked") and summary:
                                                icon = "⚠️" if verdict == "warning" else "🚫"
                                                sym  = (ch.get("symbol") or {})
                                                sym_name = sym.get("name") or sym.get("full_path", "change")
                                                qa_warnings.append(f"{icon} **{sym_name}** (QA {score}/10): {summary}")

                                    if qa_warnings:
                                        natural_text = (
                                            natural_text
                                            + ("\n\n" if natural_text else "")
                                            + "**QA Notes:**\n"
                                            + "\n".join(f"- {w}" for w in qa_warnings)
                                        )

                                    saved_content = "__NATURAL_AND_RESULT__:" + _json.dumps({
                                        "text": natural_text,
                                        "result": parsed_result,
                                    })
                                else:
                                    saved_content = natural_text

                                _single_pass_metadata = {"model": _resolved_model}
                                if _edit_pq:
                                    _single_pass_metadata["plan_questions"] = _edit_pq
                                if _single_pass_ws_sources:
                                    _single_pass_metadata["web_search_sources"] = _single_pass_ws_sources
                                    _dlog("single_pass_web_search_persisted", session_id=session_id,
                                          user_id=current_user_id,
                                          source_count=len(_single_pass_ws_sources))
                                if _single_pass_trail.rows():
                                    _single_pass_metadata["tool_trail"] = _single_pass_trail.rows()
                                _thinking_text = "".join(_thinking_parts)[:20000]
                                if _thinking_text.strip():
                                    _single_pass_metadata["thinking_text"] = _thinking_text
                                db.execute(
                                    "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                                    (resp_id, session_id, "assistant", saved_content,
                                     _json.dumps(_single_pass_metadata))
                                )
                                db.execute(
                                    "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                    (session_id,)
                                )
                                db.commit()
                                _saved = True
                                if chunk_type == "done" and (natural_text or "").strip():
                                    from services.user_memory import schedule_memory_update
                                    schedule_memory_update(
                                        current_user_id, session_id, message, natural_text,
                                        local=_turn_offline)
                    except Exception as _save_err:
                        print(f"[STREAM] DB save failed: {_save_err}")
                # Hand-off: swallow pipeline done + plan_handoff; supervisor emits the real done.
                if _handoff and chunk_type in ("done", "plan_handoff"):
                    continue
                if _emit_phase_done:
                    yield _phase_done_line()
                yield chunk
            if _handoff:
                from services.plan_artifact import (
                    forced_edit_plan_from_run, handoff_user_request, supersede_plan_run,
                )
                from services.build_supervisor import start_build, tail
                _rid = _handoff["run_id"]
                _steps = forced_edit_plan_from_run(session_id, _rid)
                _started = await start_build(
                    session_id, _rid, current_user_id,
                    user_request=handoff_user_request(_pipe_kwargs["user_request"], _steps),
                )
                if _started.get("ok"):
                    async for _c in tail(_rid, 0):
                        yield _c
                else:
                    supersede_plan_run(_rid, session_id)
                    yield "data: " + _json.dumps({
                        "type": "error",
                        "content": "Could not start the build.",
                    }) + "\n\n"
                    yield "data: " + _json.dumps({"type": "done", "content": ""}) + "\n\n"
        finally:
            if not _saved:
                _dlog("sse_stream_disconnect", session_id=session_id, user_id=current_user_id,
                      phase=_phase, total_duration_s=round(time.time() - _stream_t0, 1),
                      tokens_collected=len(collected_tokens))
            else:
                _dlog("sse_stream_done", session_id=session_id, user_id=current_user_id,
                      path="single_pass", total_duration_s=round(time.time() - _stream_t0, 1))
            # Safety net: if stream ended without done/error (crash, timeout,
            # client disconnect), persist whatever tokens were collected.
            if not _saved and result_content:
                try:
                    from services.qa_notes import merge_qa_notes as _merge_qa
                    _pending = _json.loads(result_content)
                    if isinstance(_pending, dict):
                        _pending = _merge_qa(_pending, _qa_notes, _qa_risks)
                        if _pending.get("qa_status") == "pending":
                            _pending["qa_status"] = "unfinished"
                        with get_db_ctx() as db:
                            _rec_text = ("".join(collected_tokens).strip() or _pending.get("natural_text") or "")
                            _rec_saved = "__NATURAL_AND_RESULT__:" + _json.dumps({
                                "text": _rec_text,
                                "result": _pending,
                            })
                            db.execute(
                                "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                                (str(uuid.uuid4()), session_id, "assistant", _rec_saved,
                                 _json.dumps({
                                     "model": _resolved_model or _arch_model,
                                     "qa_status": _pending.get("qa_status") or "unfinished",
                                 })),
                            )
                            db.commit()
                            _saved = True
                except Exception as _qa_save_err:
                    print(f"[STREAM] Pending QA save failed: {_qa_save_err}")
            if not _saved and (collected_tokens or checkpoint_content):
                try:
                    with get_db_ctx() as db:
                        resp_id = str(uuid.uuid4())
                        fallback_text = "".join(collected_tokens).strip()
                        # ── Checkpoint recovery (session e4e9d098) ──────────
                        # A disconnect during the correction round used to
                        # save only visible chat tokens; a fully-resolved
                        # 10.2KB edit was lost.  If the pipeline emitted a
                        # resolution checkpoint, reconstruct the resolved
                        # edits as a readable message so the work survives.
                        _did_structured = False
                        if checkpoint_content:
                            try:
                                _ckpt = _json.loads(checkpoint_content)
                                # ── Structured disconnect recovery (session 430d9711) ──
                                # A v2 checkpoint (format_version>=2) carries a
                                # render/apply-ready `changes_by_file`. Save it through
                                # the SAME "__NATURAL_AND_RESULT__:" envelope the healthy
                                # done path uses (see ~line 1426) so the frontend renders
                                # real, APPLYABLE diff cards. The old path below saved a
                                # markdown bubble -> inert text, never cards, which is why
                                # session 430d9711 loaded 201 files yet applied zero edits.
                                _ckpt_cbf = _ckpt.get("changes_by_file")
                                if _ckpt_cbf:
                                    _rec_n = sum(
                                        len(_v.get("changes", []))
                                        for _v in _ckpt_cbf.values()
                                    )
                                    _rec_text = (
                                        (fallback_text + ("\n\n" if fallback_text else ""))
                                        + "⚡ **Connection was interrupted** before I could "
                                          "finish, but I recovered "
                                        + f"{_rec_n} completed edit(s) below — review and "
                                          "apply them, or re-send the prompt to finish the rest."
                                    ).strip()
                                    _rec_result = {
                                        "intent": "edit",
                                        "summary": f"Recovered {_rec_n} edit(s) from an interrupted run",
                                        "reasoning": "Recovered from a connection interruption before the run finished.",
                                        "risks": [],
                                        "skipped_changes": [],
                                        "changes_by_file": _ckpt_cbf,
                                        "new_files": [],
                                        "natural_text": _rec_text,
                                        "recovered": True,
                                    }
                                    _rec_saved_content = "__NATURAL_AND_RESULT__:" + _json.dumps({
                                        "text": _rec_text,
                                        "result": _rec_result,
                                    })
                                    db.execute(
                                        "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                                        (resp_id, session_id, "assistant", _rec_saved_content,
                                         _json.dumps({
                                             "model": _resolved_model or _arch_model,
                                             "recovered": True,
                                             **({"tool_trail": _single_pass_trail.rows()} if _single_pass_trail.rows() else {}),
                                         }))
                                    )
                                    db.execute(
                                        "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                        (session_id,)
                                    )
                                    db.commit()
                                    _saved = True
                                    _did_structured = True
                                    _dlog("safety_net_structured_recovery",
                                          session_id=session_id,
                                          user_id=current_user_id,
                                          recovered_files=len(_ckpt_cbf),
                                          recovered_changes=_rec_n,
                                          format_version=_ckpt.get("format_version"))
                                    print(f"[STREAM] Safety-net STRUCTURED save: {_rec_n} edit(s) for session {session_id}")
                                # Legacy thin checkpoint (no changes_by_file) keeps the
                                # original markdown fallback so older in-flight streams and
                                # older saved sessions still degrade gracefully.
                                _rec = [] if _did_structured else _ckpt.get("resolved", [])
                                if _rec:
                                    _parts = [
                                        "\n\n---\n⚡ **Connection was interrupted**, "
                                        f"but I recovered {len(_rec)} completed "
                                        "edit(s) from before the drop:"
                                    ]
                                    for _r in _rec:
                                        _desc = _r.get("description") or "edit"
                                        _parts.append(
                                            f"\n**{_r.get('filename', '?')}** — "
                                            f"`{_r.get('symbol', '?')}`: {_desc}\n"
                                            f"```\n{_r.get('new_code', '')}\n```"
                                        )
                                    _parts.append(
                                        "\nRe-send the prompt to finish the "
                                        "remaining work, or apply these manually."
                                    )
                                    fallback_text = (
                                        fallback_text + "".join(_parts)
                                    ).strip()
                                    _dlog("safety_net_checkpoint_recovered",
                                          session_id=session_id,
                                          user_id=current_user_id,
                                          recovered_edits=len(_rec),
                                          recovered_chars=sum(
                                              len(_r.get("new_code", ""))
                                              for _r in _rec
                                          ))
                            except Exception as _ckpt_parse_err:
                                print(f"[STREAM] Checkpoint recovery failed: {_ckpt_parse_err}")
                        if fallback_text and not _did_structured:
                            db.execute(
                                "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                                (resp_id, session_id, "assistant", fallback_text,
                                 _json.dumps({
                                     "model": _resolved_model or _arch_model,
                                     **({"tool_trail": _single_pass_trail.rows()} if _single_pass_trail.rows() else {}),
                                 }))
                            )
                            db.execute(
                                "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                (session_id,)
                            )
                            db.commit()
                            print(f"[STREAM] Safety-net save: {len(fallback_text)} chars for session {session_id}")
                except Exception as _fallback_err:
                    print(f"[STREAM] Safety-net save failed: {_fallback_err}")

    return StreamingResponse(stream_and_save(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


# ──────────────────────────────────────────────────────────────────────────
# Per-task execution (v1.4)
#
# Task planning/creation happens in /smart-stream, which now ends right after
# persisting the plan. The client then calls /execute-task once per task, in
# sequence. Each task runs in its own short-lived SSE stream, so no single
# connection approaches the proxy/process time limit that previously killed
# long multi-task runs (a task dying now costs one task, not the whole run).
# ──────────────────────────────────────────────────────────────────────────

_VERDICT_ORDER = {"safe": 0, "skipped": 0, "verified_safe": 0, "warning": 1, "blocked": 2}


def _parsed_has_edits(parsed) -> bool:
    """True when a task result carries applyable work: edits or new files.

    Shared by the client-driven path (execute_task) and the server runner so a
    task that only creates files is not recorded as ``no_edits``.
    """
    if not isinstance(parsed, dict):
        return False
    for fd in (parsed.get("changes_by_file") or {}).values():
        if isinstance(fd, dict) and fd.get("changes"):
            return True
    return bool(parsed.get("new_files"))


def _eval_task_result(parsed):
    """Return (min_qa_score, worst_verdict) across all changes in a result."""
    scores, worst = [], "safe"
    for _fd in (parsed or {}).get("changes_by_file", {}).values():
        for _ch in (_fd.get("changes", []) if isinstance(_fd, dict) else []):
            _qr = _ch.get("qa_result") or {}
            _s = _qr.get("qa_score")
            if isinstance(_s, (int, float)):
                scores.append(int(_s))
            _v = _qr.get("verdict", "")
            if _VERDICT_ORDER.get(_v, 0) > _VERDICT_ORDER.get(worst, 0):
                worst = _v
    # New files carry their own QA result; a task that only creates files must
    # still get a score and verdict instead of reading as "no edits".
    for _nf in (parsed or {}).get("new_files", []) or []:
        _qr = (_nf.get("qa_result") or {}) if isinstance(_nf, dict) else {}
        _s = _qr.get("qa_score")
        if isinstance(_s, (int, float)):
            scores.append(int(_s))
        _v = _qr.get("verdict", "")
        if _VERDICT_ORDER.get(_v, 0) > _VERDICT_ORDER.get(worst, 0):
            worst = _v
    return (min(scores) if scores else None, worst)



def _extract_edit_summary(parsed):
    """Extract a compact 'files -> symbols' summary from a parsed smart_result."""
    if not parsed:
        return ""
    parts = []
    for fname, fdata in (parsed.get("changes_by_file") or {}).items():
        symbols = []
        if isinstance(fdata, dict):
            for ch in fdata.get("changes", []):
                sym = ch.get("symbol") or {}
                name = sym.get("name") or sym.get("full_path", "")
                if name:
                    symbols.append(name)
        if symbols:
            parts.append(f"  {fname}: {', '.join(symbols)}")
        else:
            parts.append(f"  {fname}")
    for nf in parsed.get("new_files") or []:
        if isinstance(nf, dict) and nf.get("filename"):
            parts.append(f"  {nf['filename']} (new file)")
    return "\n".join(parts) if parts else ""


def _build_prior_work_context(session_id, run_id, current_seq):
    """Build a context block summarising what earlier tasks in this run already produced."""
    from services.task_planner import list_tasks as _lt
    tasks = _lt(session_id, run_id)
    done = [t for t in tasks if t.get("status") == "done" and t.get("seq", 999) < current_seq]
    if not done:
        _dlog("prior_work_empty", session_id=session_id, run_id=run_id, current_seq=current_seq)
        return ""
    lines = [
        "[PRIOR COMPLETED TASKS IN THIS RUN — do NOT redo work that is already done]",
        "",
    ]
    for t in sorted(done, key=lambda x: x.get("seq", 0)):
        summary = (t.get("result_summary") or "").strip()
        lines.append(f"Task {t['seq']+1}: {t['title']}")
        if summary:
            lines.append(f"  Result: {summary}")
        lines.append("")
    lines.append(
        "If a file or symbol listed above was already modified, "
        "build on that work — do NOT rewrite it from scratch."
    )
    ctx = "\n".join(lines)
    _dlog("prior_work_built", session_id=session_id, run_id=run_id,
          current_seq=current_seq, prior_task_count=len(done),
          context_len=len(ctx))
    return ctx


def _save_task_message(session_id, natural_text, parsed, model="", web_search_sources=None, tool_trail=None, thinking_text=""):
    """Persist a task's assistant message (natural text + optional diff result).

    web_search_sources : v1.7 research checkbox — this task's Claude
        web-search citations, if any (see services/claude_web_search.py).
        Optional and additive; every existing call site that omits it keeps
        saving byte-identical metadata to before this param existed.
    """
    with get_db_ctx() as db:
        rid = str(uuid.uuid4())
        if parsed:
            qa_warnings = []
            for _fd in parsed.get("changes_by_file", {}).values():
                for _ch in (_fd.get("changes", []) if isinstance(_fd, dict) else []):
                    _qr = _ch.get("qa_result") or {}
                    _vd = _qr.get("verdict", "")
                    _sm = (_qr.get("summary") or "").strip()
                    _sc = _qr.get("qa_score")
                    if _vd in ("warning", "blocked") and _sm:
                        _ic = "⚠️" if _vd == "warning" else "🚫"
                        _sy = (_ch.get("symbol") or {})
                        _nm = _sy.get("name") or _sy.get("full_path", "change")
                        qa_warnings.append(f"{_ic} **{_nm}** (QA {_sc}/10): {_sm}")
            _txt = natural_text
            if qa_warnings:
                _txt = (_txt + ("\n\n" if _txt else "") + "**QA Notes:**\n"
                        + "\n".join(f"- {w}" for w in qa_warnings))
            saved = "__NATURAL_AND_RESULT__:" + json.dumps({"text": _txt, "result": parsed})
        else:
            saved = natural_text
        _task_msg_metadata = {"model": model}
        if web_search_sources:
            _task_msg_metadata["web_search_sources"] = web_search_sources
            _dlog("save_task_message_web_search_persisted", session_id=session_id,
                  source_count=len(web_search_sources))
        if tool_trail:
            _task_msg_metadata["tool_trail"] = tool_trail
        if thinking_text and str(thinking_text).strip():
            _task_msg_metadata["thinking_text"] = str(thinking_text)[:20000]
        db.execute(
            "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
            (rid, session_id, "assistant", saved, json.dumps(_task_msg_metadata)),
        )
        db.execute("UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (session_id,))
        db.commit()


def recovered_result_from_checkpoint(
    checkpoint_content: str,
    *,
    fallback_text: str = "",
    summary: str = "",
    reasoning: str = "",
) -> dict | None:
    """smart_result body from a checkpoint that carries changes_by_file.

    None when the checkpoint is missing, unparseable, or has no edits.
    Does not write to the database.
    """
    if not checkpoint_content:
        return None
    try:
        ckpt = json.loads(checkpoint_content)
    except Exception:
        return None
    cbf = ckpt.get("changes_by_file") if isinstance(ckpt, dict) else None
    if not isinstance(cbf, dict) or not cbf:
        return None
    rec_n = sum(len(v.get("changes", [])) for v in cbf.values() if isinstance(v, dict))
    if rec_n <= 0:
        return None
    rec_text = (
        ((fallback_text or "").strip() + ("\n\n" if (fallback_text or "").strip() else ""))
        + "⚡ **Connection was interrupted** before I could finish, but I recovered "
        + f"{rec_n} completed edit(s) below — review and apply them, or Resume "
          "remaining agent tasks after applying."
    ).strip()
    return {
        "intent": "edit",
        "summary": summary or f"Recovered {rec_n} edit(s) from an interrupted agent task",
        "reasoning": reasoning or "Recovered from a connection interruption mid agent task.",
        "risks": [],
        "skipped_changes": [],
        "changes_by_file": cbf,
        "new_files": [],
        "natural_text": rec_text,
        "recovered": True,
        "format_version": ckpt.get("format_version"),
    }


def _persist_structured_checkpoint_recovery(
    session_id: str,
    checkpoint_content: str,
    *,
    fallback_text: str = "",
    model: str = "",
    user_id: str = "",
    dlog_event: str = "execute_task_safety_net_structured_recovery",
) -> dict:
    """Save a v2 checkpoint as applyable NATURAL_AND_RESULT (Agent disconnect).

    Mirrors smart_stream's safety_net_structured_recovery (~1485–1543). Used by
    execute-task when the client drops mid-task after the pipeline emitted
    changes_by_file. Returns a status dict — never raises.
    """
    out = {"saved": False, "recovered_changes": 0, "format_version": None}
    if not checkpoint_content:
        return out
    try:
        ckpt = json.loads(checkpoint_content)
    except Exception as e:
        _dlog(dlog_event + "_parse_error", session_id=session_id, user_id=user_id,
              error=str(e)[:200])
        return out
    try:
        rec_result = recovered_result_from_checkpoint(
            checkpoint_content, fallback_text=fallback_text,
        )
        if not rec_result:
            return out
        cbf = rec_result["changes_by_file"]
        rec_n = sum(len(v.get("changes", [])) for v in cbf.values() if isinstance(v, dict))
        rec_text = rec_result.get("natural_text") or ""
        _save_task_message(session_id, rec_text, rec_result, model=model or "")
        out["saved"] = True
        out["recovered_changes"] = rec_n
        out["format_version"] = rec_result.get("format_version")
        out["result"] = rec_result
        _dlog(
            dlog_event,
            session_id=session_id,
            user_id=user_id,
            recovered_files=len(cbf),
            recovered_changes=rec_n,
            format_version=out["format_version"],
        )
    except Exception as e:
        _dlog(dlog_event + "_error", session_id=session_id, user_id=user_id,
              error=str(e)[:200])
    return out


def _result_is_credit_paused(parsed) -> bool:
    """True when pipeline soft-failed with Anthropic credit pause (cb380321)."""
    return bool(isinstance(parsed, dict) and parsed.get("credit_paused"))


def _save_run_note(session_id, text):
    """Persist a plain assistant note (run summary lines)."""
    with get_db_ctx() as db:
        rid = str(uuid.uuid4())
        db.execute(
            "INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)",
            (rid, session_id, "assistant", text),
        )
        db.execute("UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (session_id,))
        db.commit()


def _run_counts(session_id, run_id):
    from services.task_planner import list_tasks
    tasks = list_tasks(session_id, run_id)
    return {
        "completed": sum(1 for t in tasks if t.get("status") == "done"),
        "total": len(tasks),
    }


def _run_summary_note(session_id, run_id, status, blocked_title=None, reason="qa"):
    c = _run_counts(session_id, run_id)
    completed, total = c["completed"], c["total"]
    if status == "cancelled":
        return (f"⛔ Task run cancelled. Completed {completed} of {total} task(s); "
                f"the remaining were cancelled.")
    if status == "blocked":
        # Honest wording — a task pauses the run either because QA returned a
        # "blocked" verdict (hard issues found) or because execution errored.
        # There is no numeric 8/10 gate at the task level.
        _dlog("run_summary_note_blocked", session_id=session_id, run_id=run_id,
              blocked_title=blocked_title, reason=reason,
              completed=completed, total=total)
        if reason == "error":
            return (f"🚫 Task run paused. Completed {completed} of {total}. "
                    f"Task “{blocked_title}” hit an error, "
                    f"so the remaining tasks were halted for your review.")
        if reason == "build":
            return (f"🚫 Task run paused. Completed {completed} of {total}. "
                    f"The plan build for task “{blocked_title}” did not finish. "
                    f"Press Build on the plan tracker to continue the remaining steps.")
        return (f"🚫 Task run paused. Completed {completed} of {total}. "
                f"QA flagged blocking issues in task “{blocked_title}”, "
                f"so the remaining tasks were halted for your review.")
    return f"✅ Completed all {total} task(s)."


@router.post("/execute-task")
@folder_turn
async def execute_task(req: dict, request: Request):
    """
    Execute a single planned task in its own short-lived SSE stream.

    Body: { session_id, run_id, task_id }
    Emits the same task lifecycle events the old in-stream loop did
    (task_start / task_progress / smart_result / task_done | task_blocked |
    task_cancelled), plus tasks_complete when the run reaches a terminal state.
    """
    from fastapi.responses import StreamingResponse
    from services.pipeline import run_natural_pipeline_stream
    from services.task_planner import (
        update_task, list_tasks, cancel_requested_for_run, mark_pending_cancelled,
    )

    session_id = req.get("session_id")
    run_id = req.get("run_id")
    task_id = req.get("task_id")
    current_user_id = getattr(request.state, "user_id", "") or ""

    # Load fresh session state. Reloading per task means each task sees edits
    # and the compacted summary persisted by prior tasks in the run.
    with get_db_ctx() as conn:
        sess_row = conn.execute(
            "SELECT session_summary FROM chat_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        session_summary = (sess_row["session_summary"] if sess_row and sess_row["session_summary"] else "") or ""
        history = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? AND is_compacted = 0 "
            "AND content NOT LIKE ? ORDER BY created_at ASC",
            (session_id, "__COMPACTION_EVENT__:%")
        ).fetchall()
        conversation_history = [{"role": r["role"], "content": r["content"]} for r in history]
        _dlog("execute_task_history_excludes_compaction_marker", session_id=session_id,
              msg_count=len(conversation_history))
        file_rows = conn.execute(
            "SELECT id, filename, content, language, lines, symbol_count, file_type, created_at, updated_at FROM session_files WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,)
        ).fetchall()
        session_files = [dict(r) for r in file_rows]
        project_memory_base = _load_effective_memory(conn, session_id)

    async def stream_one_task():
        from services.usage_context import set_usage_context
        set_usage_context(session_id or "", current_user_id, purpose="task", turn_id=str(uuid.uuid4()))
        _t0 = time.time()

        def _sse(obj):
            return "data: " + json.dumps(obj) + "\n\n"

        all_tasks = list_tasks(session_id, run_id)
        task = next((t for t in all_tasks if t["id"] == task_id), None)
        total = len(all_tasks)

        if task is None:
            _dlog("sse_exec_task_missing", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, run_id=run_id)
            yield _sse({"type": "error", "content": "Task not found."})
            yield _sse({"type": "done"})
            return

        seq = task.get("seq", 0)
        _phase = f"exec_task:{seq+1}/{total}:{str(task_id)[:8]}"

        # Cancellation requested before this task ran → stop the whole run.
        if cancel_requested_for_run(session_id, run_id) or task.get("status") == "cancelled":
            update_task(task_id, status="cancelled")
            mark_pending_cancelled(session_id, run_id)
            _dlog("sse_exec_task_done", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, task_seq=seq+1, status="cancelled",
                  duration_s=round(time.time() - _t0, 1))
            yield _sse({"type": "task_cancelled", "id": task_id})
            note = _run_summary_note(session_id, run_id, status="cancelled")
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "cancelled",
                        **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        # ── Idempotency guard: only pending tasks may execute ───────────────
        # A task already running/done/blocked must never re-run — re-executing
        # would re-apply its edits (two open tabs, a retried stream after a
        # connection drop, etc.). The client reconciles the real status via
        # GET /tasks whenever a stream ends without a terminal task event.
        _cur_status = task.get("status")
        if _cur_status != "pending":
            _dlog("sse_exec_task_not_pending", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, task_seq=seq+1, run_id=run_id, status=_cur_status)
            yield _sse({"type": "task_skipped", "id": task_id, "status": _cur_status})
            yield _sse({"type": "done"})
            return

        _dlog("sse_exec_task_start", session_id=session_id, user_id=current_user_id,
              task_id=task_id, task_seq=seq+1, task_total=total, title=task["title"][:80])
        update_task(task_id, status="running")
        # Disconnect guard: mark that THIS stream owns the running status, so
        # the wrapper below knows it may safely reset it if the client drops.
        _guard_state["owns_running"] = True
        yield _sse({"type": "task_start", "id": task_id})

        # --- Prior-work context injection (Issue 2 fix) ---
        try:
            _prior_ctx = _build_prior_work_context(session_id, run_id, seq)
        except Exception as _pex:
            _dlog("prior_work_error", session_id=session_id, task_id=task_id,
                  error=str(_pex)[:200])
            _prior_ctx = ""
        _task_request = (_prior_ctx + "\n\n" + task["detail"]) if _prior_ctx else task["detail"]

        # ── No-files guardrail ────────────────────────────────────────
        # If task is code-type but no files exist in this session, tell
        # the model explicitly so it can ask the user to upload files
        # instead of silently producing zero edits.
        _task_kind = task.get("kind", "code")
        if not session_files and _task_kind == "code":
            _task_request = (
                "IMPORTANT: There are NO files uploaded in this session. "
                "You cannot make code edits without files. Tell the user "
                "to upload the relevant file(s) first, then retry.\n\n"
                + _task_request
            )
            _dlog("exec_task_no_files", session_id=session_id, task_id=task_id,
                  task_seq=seq+1, task_kind=_task_kind)

        # File-awareness hint for task execution (mirrors smart-stream hint)
        if session_files:
            _fnames = [f['filename'] for f in session_files]
            _file_hint = (f"[{len(_fnames)} file(s) attached: {', '.join(_fnames)}. "
                          "Examine their contents before responding.]")
            _task_request = f"{_file_hint}\n\n{_task_request}"

        _dlog("sse_exec_task_context", session_id=session_id, task_id=task_id,
              task_seq=seq+1, has_prior_ctx=bool(_prior_ctx),
              has_files=bool(session_files), num_files=len(session_files),
              request_len=len(_task_request))

        collected, result_content, poll, aborted = [], None, 0, False
        _handoff = None
        _qa_notes: list = []
        _qa_risks = None
        _think_parts: list = []  # accumulated extended-thinking text for this task
        _task_model = ""  # captured from this task's own done chunk
        _task_ws_sources: list = []  # v1.7 research checkbox — this task's web-search sources, if any
        from services.tool_activity import ToolTrail as _ToolTrail
        _task_trail = _ToolTrail()
        _credit_paused_view = None  # Anthropic credit pause payload (cb380321)
        try:
            # v1.7 research checkbox — a task spawned from a "research-enabled"
            # message (see smart_stream) keeps the capability for the whole
            # task run, read fresh per task so a mid-run toggle-off takes
            # effect on the next task rather than being baked in at plan time.
            _task_web_search_enabled = (
                get_setting(f"web_search_research_session_{session_id}", "false") == "true"
            )
            _dlog("execute_task_web_research_flag", session_id=session_id,
                  task_id=task_id, web_search_enabled=_task_web_search_enabled)
            from services.user_memory import attach_user_memory, schedule_memory_update
            _task_text = "\n".join(
                p for p in (task.get("title"), task.get("detail")) if p
            )
            _task_memory = attach_user_memory(
                project_memory_base, current_user_id, session_id, _task_text,
            )

            def _remember_task(reply: str) -> None:
                if (reply or "").strip():
                    schedule_memory_update(
                        current_user_id, session_id, _task_text, reply,
                    )

            async for chunk in _with_heartbeat(run_natural_pipeline_stream(
                session_files=session_files,
                user_request=_task_request,
                conversation_history=conversation_history,
                session_id=session_id,
                project_memory=_task_memory,
                session_summary=session_summary,
                user_id=current_user_id,
                client_inbox=getattr(request.state, "client_inbox", None),
                steer_inbox=getattr(request.state, "steer_inbox", None),
                is_agent_task=True,
                answer_only=(_task_kind == "answer"),
                web_search_enabled=_task_web_search_enabled,
                allow_build_handoff=(_task_kind != "answer"),
            )):
                poll += 1
                if poll % 20 == 0 and cancel_requested_for_run(session_id, run_id):
                    aborted = True
                    break
                if chunk.startswith(": "):
                    yield chunk  # forward keepalive comment to client
                    continue
                if chunk.startswith("data: "):
                    try:
                        _d = json.loads(chunk[6:])
                        _ct = _d.get("type", "")
                        if _ct in ("token", "chat"):
                            collected.append(_d.get("content", ""))
                            _guard_state["collected_tokens"] = collected
                        elif _ct == "smart_result":
                            result_content = _d.get("content", "")
                        elif _ct == "qa_note":
                            _qa_notes.append(_d)
                        elif _ct == "qa_done":
                            _qa_risks = _d.get("risks") or []
                        elif _ct == "checkpoint":
                            # Capture for disconnect safety net (parity with
                            # smart_stream ~1389). Not forwarded as UI noise.
                            _guard_state["checkpoint_content"] = _d.get("content", "")
                        elif _ct == "credit_paused":
                            # Forward so desktop/mobile can show Resume banner.
                            # Previously dropped → empty smart_result looked like
                            # success (done/no_edits) and the queue kept going.
                            _credit_paused_view = _d.get("content")
                            _guard_state["credit_paused"] = True
                            yield _sse({"type": "credit_paused", "content": _credit_paused_view})
                        elif _ct == "progress":
                            yield _sse({"type": "task_progress", "id": task_id, "content": _d.get("content", "")})
                        elif _ct == "tool_activity":
                            _d = {**_d, "task_id": task_id}
                            _task_trail.observe(_d)
                            yield _sse(_d)
                        elif _ct in ("edit_live", "build_edit"):
                            yield _sse({**_d, "task_id": task_id})
                        elif _ct == "thinking":
                            # Forward the model's extended thinking so the UI can
                            # show a per-task expandable reasoning trail (parity
                            # with chat mode). Previously these events were
                            # silently dropped by this filter.
                            _tc = _d.get("content", "")
                            if _tc:
                                if sum(len(p) for p in _think_parts) < 20000:
                                    _think_parts.append(_tc)
                                yield _sse({"type": "task_thinking", "id": task_id, "content": _tc})
                        elif _ct == "error":
                            yield _sse({"type": "task_progress", "id": task_id, "content": "⚠️ " + _d.get("content", "")})
                        elif _ct == "plan_handoff":
                            _handoff = _d
                        elif _ct == "done":
                            if _d.get("model"):
                                _task_model = _d.get("model")
                            if _d.get("web_search_sources"):
                                _task_ws_sources = _d.get("web_search_sources")
                                _dlog("execute_task_web_search_captured", session_id=session_id,
                                      task_id=task_id, task_seq=seq+1,
                                      source_count=len(_task_ws_sources))
                    except Exception:
                        pass
        except Exception as _ee:
            _dlog("sse_exec_task_error", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, task_seq=seq+1, phase=_phase,
                  duration_s=round(time.time() - _t0, 1), error=str(_ee))
            update_task(task_id, status="blocked", verdict="error",
                        result_summary=("".join(collected))[:500],
                        thinking=("".join(_think_parts))[:24000])
            _guard_state["owns_running"] = False
            mark_pending_cancelled(session_id, run_id)
            yield _sse({"type": "task_blocked", "id": task_id, "qa_score": None, "verdict": "error"})
            note = _run_summary_note(session_id, run_id, status="blocked", blocked_title=task["title"], reason="error")
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "blocked",
                        **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        if aborted:
            update_task(task_id, status="cancelled")
            _guard_state["owns_running"] = False
            mark_pending_cancelled(session_id, run_id)
            _dlog("sse_exec_task_done", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, task_seq=seq+1, status="cancelled",
                  duration_s=round(time.time() - _t0, 1))
            yield _sse({"type": "task_cancelled", "id": task_id})
            note = _run_summary_note(session_id, run_id, status="cancelled")
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "cancelled",
                        **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        natural_text = "".join(collected).strip()
        from services.work_notes import task_result
        summary_text = task_result(natural_text, _task_trail.rows())

        # ── Large-plan hand-off to the segmented build supervisor ──────────
        if _handoff:
            from services.agent_handoff import start_agent_handoff, handoff_progress
            if natural_text:
                _save_task_message(session_id, natural_text, None, model=_task_model,
                                   tool_trail=_task_trail.rows() or None,
                                   thinking_text="".join(_think_parts))
                _remember_task(summary_text)
            _fin = await start_agent_handoff(
                session_id=session_id, agent_run_id=run_id, task_id=task_id,
                build_run_id=_handoff["run_id"], user_id=current_user_id,
                task_request=_task_request)
            if _fin is None:
                update_task(task_id, status="blocked", verdict="error",
                            result_summary="Could not start the build.")
                _guard_state["owns_running"] = False
                mark_pending_cancelled(session_id, run_id)
                yield _sse({"type": "task_blocked", "id": task_id, "qa_score": None, "verdict": "error"})
                note = _run_summary_note(session_id, run_id, status="blocked",
                                         blocked_title=task["title"], reason="error")
                _save_run_note(session_id, note)
                yield _sse({"type": "tasks_complete", "status": "blocked",
                            **_run_counts(session_id, run_id), "summary": note})
                yield _sse({"type": "done"})
                return
            _guard_state["handoff"] = True
            while not _fin.done():
                await asyncio.wait({_fin}, timeout=5)
                _bdone, _btotal = handoff_progress(session_id, _handoff["run_id"])
                yield _sse({"type": "task_progress", "id": task_id,
                            "content": f"Building planned steps: {_bdone} of {_btotal} done"})
            _final = _fin.result()
            yield _sse({"type": "build_message", "session_id": session_id})
            if _final == "done":
                yield _sse({"type": "task_done", "id": task_id, "qa_score": None,
                            "verdict": "build_complete"})
                _guard_state["owns_running"] = False
                if not [t for t in list_tasks(session_id, run_id) if t.get("status") == "pending"]:
                    note = _run_summary_note(session_id, run_id, status="done")
                    _save_run_note(session_id, note)
                    yield _sse({"type": "tasks_complete", "status": "done",
                                **_run_counts(session_id, run_id), "summary": note})
            elif _final == "cancelled":
                _guard_state["owns_running"] = False
                yield _sse({"type": "task_cancelled", "id": task_id})
                note = _run_summary_note(session_id, run_id, status="cancelled")
                _save_run_note(session_id, note)
                yield _sse({"type": "tasks_complete", "status": "cancelled",
                            **_run_counts(session_id, run_id), "summary": note})
            else:
                _guard_state["owns_running"] = False
                yield _sse({"type": "task_blocked", "id": task_id, "qa_score": None,
                            "verdict": "build_incomplete"})
                note = _run_summary_note(session_id, run_id, status="blocked",
                                         blocked_title=task["title"], reason="build")
                _save_run_note(session_id, note)
                yield _sse({"type": "tasks_complete", "status": "blocked",
                            **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        parsed = None
        if result_content:
            try:
                parsed = json.loads(result_content)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and (_qa_notes or _qa_risks is not None):
                from services.qa_notes import merge_qa_notes as _merge_qa
                parsed = _merge_qa(parsed, _qa_notes, _qa_risks)
                result_content = json.dumps(parsed)

        # ── Credit-pause halt (cb380321 / Agent gap C1) ────────────────────
        # Do NOT mark done/no_edits and continue the queue. Leave siblings
        # pending; mark THIS task blocked so Resume-interrupted can pick up
        # remaining tasks after credits are restored + credit Resume applied.
        if _guard_state.get("credit_paused") or _result_is_credit_paused(parsed):
            if _credit_paused_view is None and isinstance(parsed, dict):
                # Pipeline always emits credit_paused before smart_result, but
                # be defensive if only the flag on smart_result survived.
                _credit_paused_view = {
                    "pause_id": parsed.get("pause_id"),
                    "session_id": session_id,
                    "message": parsed.get("summary") or "Anthropic credits exhausted — progress saved.",
                }
                yield _sse({"type": "credit_paused", "content": _credit_paused_view})
            # Persist Apply cards when plan_execute already resolved some edits
            # before the pause (same envelope as the healthy done path). Only
            # fall back to prose-only when there is nothing applyable.
            _cp_has_edits = False
            if isinstance(parsed, dict):
                for _fd in (parsed.get("changes_by_file") or {}).values():
                    if isinstance(_fd, dict) and _fd.get("changes"):
                        _cp_has_edits = True
                        break
                if not _cp_has_edits and parsed.get("new_files"):
                    _cp_has_edits = True
            try:
                if _cp_has_edits and isinstance(parsed, dict):
                    _rp = dict(parsed)
                    _rp["natural_text"] = natural_text
                    _rp["credit_paused"] = True
                    _save_task_message(session_id, natural_text, _rp, model=_task_model,
                                        web_search_sources=_task_ws_sources,
                                        tool_trail=_task_trail.rows() or None,
                                        thinking_text="".join(_think_parts))
                    _remember_task(summary_text)
                    yield _sse({"type": "smart_result", "content": json.dumps(_rp)})
                elif natural_text:
                    _save_task_message(session_id, natural_text, None, model=_task_model,
                                        web_search_sources=_task_ws_sources,
                                        tool_trail=_task_trail.rows() or None,
                                        thinking_text="".join(_think_parts))
                    _remember_task(summary_text)
            except Exception:
                pass
            update_task(
                task_id,
                status="blocked",
                qa_score=None,
                verdict="credit_paused",
                result_summary=(summary_text or "Anthropic credits exhausted mid-task")[:500],
                thinking=("".join(_think_parts))[:24000],
            )
            _guard_state["owns_running"] = False
            _dlog("sse_exec_task_credit_paused", session_id=session_id,
                  user_id=current_user_id, task_id=task_id, task_seq=seq+1,
                  duration_s=round(time.time() - _t0, 1))
            yield _sse({"type": "task_blocked", "id": task_id, "qa_score": None,
                        "verdict": "credit_paused"})
            note = (
                f"💳 Anthropic credits exhausted on task {seq+1}/{total}"
                f"{(' — ' + task['title']) if task.get('title') else ''}. "
                f"Progress for this task is saved — add credits, Resume, then "
                f"resume remaining agent tasks if any are still pending."
            )
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "credit_paused",
                        **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        score, worst = _eval_task_result(parsed) if parsed else (None, "safe")
        _save_task_message(session_id, natural_text, parsed, model=_task_model,
                            web_search_sources=_task_ws_sources,
                            tool_trail=_task_trail.rows() or None,
                            thinking_text="".join(_think_parts))
        _remember_task(summary_text)

        # Non-code ("answer") tasks edit nothing → skip the QA verdict gate.
        _is_answer = task.get("kind") == "answer"
        if parsed and worst == "blocked" and not _is_answer:
            update_task(task_id, status="blocked", qa_score=score,
                        verdict=worst, result_summary=summary_text[:500],
                        thinking=("".join(_think_parts))[:24000])
            _guard_state["owns_running"] = False
            mark_pending_cancelled(session_id, run_id)
            _dlog("sse_exec_task_done", session_id=session_id, user_id=current_user_id,
                  task_id=task_id, task_seq=seq+1, status="blocked",
                  qa_score=score, duration_s=round(time.time() - _t0, 1))
            yield _sse({"type": "task_blocked", "id": task_id, "qa_score": score, "verdict": worst})
            note = _run_summary_note(session_id, run_id, status="blocked", blocked_title=task["title"], reason="qa")
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "blocked",
                        **_run_counts(session_id, run_id), "summary": note})
            yield _sse({"type": "done"})
            return

        # Honest QA status: a code-kind task that produced zero edits never
        # went through the QA gate, so it must not surface as a "safe" pass.
        _has_edits = _parsed_has_edits(parsed)
        if _is_answer:
            _verdict = "skipped"
        elif not _has_edits:
            _verdict = "no_edits"
            _dlog("sse_exec_task_no_edits", session_id=session_id,
                  task_id=task_id, task_seq=seq+1, had_parsed=bool(parsed))
        else:
            _verdict = worst or "safe"
        _score = None if _is_answer else score
        _edit_summary = _extract_edit_summary(parsed) if parsed else ""
        _rsummary = summary_text[:500]
        if _edit_summary:
            _rsummary += "\nEdited:\n" + _edit_summary
            _dlog("sse_exec_task_edit_summary", session_id=session_id,
                  task_id=task_id, edit_summary=_edit_summary[:300])
        update_task(task_id, status="done", qa_score=_score,
                    verdict=_verdict, result_summary=_rsummary[:800],
                    thinking=("".join(_think_parts))[:24000])
        _dlog("sse_exec_task_done", session_id=session_id, user_id=current_user_id,
              task_id=task_id, task_seq=seq+1, status="done",
              qa_score=_score, verdict=_verdict, duration_s=round(time.time() - _t0, 1))
        if parsed and not _is_answer:
            _rp = dict(parsed)
            _rp["natural_text"] = natural_text
            yield _sse({"type": "smart_result", "content": json.dumps(_rp)})
        yield _sse({"type": "task_done", "id": task_id, "qa_score": _score, "verdict": _verdict})
        _guard_state["owns_running"] = False

        # Run is complete once no pending tasks remain.
        remaining = [t for t in list_tasks(session_id, run_id) if t.get("status") == "pending"]
        if not remaining:
            note = _run_summary_note(session_id, run_id, status="done")
            _save_run_note(session_id, note)
            yield _sse({"type": "tasks_complete", "status": "done",
                        **_run_counts(session_id, run_id), "summary": note})

        _dlog("sse_exec_stream_done", session_id=session_id, user_id=current_user_id,
              task_id=task_id, task_seq=seq+1, duration_s=round(time.time() - _t0, 1))
        yield _sse({"type": "done"})

    # Shared stream state for disconnect guard + credit/checkpoint capture.
    # owns_running: this stream flipped pending→running (safe to reset/recover).
    # handoff: background finalizer owns the task status; do not reset to pending.
    _guard_state = {
        "owns_running": False,
        "checkpoint_content": None,
        "collected_tokens": [],
        "credit_paused": False,
        "handoff": False,
    }

    async def stream_with_disconnect_guard():
        # If the client vanishes mid-task (tab close, refresh, network drop),
        # this generator is closed at the current yield via GeneratorExit /
        # CancelledError — BaseExceptions the pipeline's `except Exception`
        # can never catch. Without this guard the task would be orphaned in
        # status="running" forever and the run could never be resumed.
        try:
            async for _chunk in stream_one_task():
                yield _chunk
        finally:
            try:
                if _guard_state["owns_running"] and not _guard_state.get("handoff"):
                    _rows = list_tasks(session_id, run_id)
                    _row = next((t for t in _rows if t["id"] == task_id), None)
                    if _row and _row.get("status") == "running":
                        # Prefer structured checkpoint recovery (Apply cards)
                        # over a bare pending reset — same envelope as
                        # smart_stream safety_net_structured_recovery.
                        _ckpt = _guard_state.get("checkpoint_content")
                        _toks = _guard_state.get("collected_tokens") or []
                        _fallback = "".join(_toks).strip() if isinstance(_toks, list) else ""
                        _rec = _persist_structured_checkpoint_recovery(
                            session_id,
                            _ckpt or "",
                            fallback_text=_fallback,
                            model="",
                            user_id=current_user_id,
                            dlog_event="execute_task_safety_net_structured_recovery",
                        )
                        if _rec.get("saved"):
                            update_task(
                                task_id,
                                status="done",
                                verdict="interrupted_recovered",
                                result_summary=(
                                    f"Recovered {_rec.get('recovered_changes', 0)} "
                                    "edit(s) after connection drop"
                                )[:500],
                            )
                            _dlog("sse_exec_task_orphan_recovered",
                                  session_id=session_id, user_id=current_user_id,
                                  task_id=task_id,
                                  recovered_changes=_rec.get("recovered_changes"),
                                  from_status="running", to_status="done")
                        else:
                            update_task(task_id, status="pending")
                            _dlog("sse_exec_task_orphan_reset", session_id=session_id,
                                  user_id=current_user_id, task_id=task_id,
                                  from_status="running", to_status="pending")
            except Exception as _ox:
                _dlog("sse_exec_task_orphan_reset_error", session_id=session_id,
                      task_id=task_id, error=str(_ox)[:200])

    return StreamingResponse(stream_with_disconnect_guard(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


# ═══════════════════════════════════════════════════════════════════════════
# WebSocket transport  (additive · fully isolated)
#
# WHY: Railway caps HTTP/SSE requests at 15 min (900s) and closes idle ones.
# Long agent runs (architect + QA + fix loops) can legitimately approach that
# wall even though the app-level PIPELINE_DEADLINE_S governor keeps real work
# bounded.  Per Railway's official docs, *WebSocket* connections are exempt
# from both the duration and the inactivity limits — so WS removes only the
# transport ceiling, nothing else.
#
# ISOLATION CONTRACT (do not violate):
#   • These handlers REUSE the existing smart_stream / execute_task coroutines
#     verbatim.  They do NOT touch the SSE path, the pipeline, or any budget
#     governor.  PIPELINE_DEADLINE_S, per-symbol timeouts and the deadline
#     gates all remain in force.
#   • The HTTP auth middleware in main.py does NOT run for WebSocket scopes
#     (Starlette limitation), so auth is re-implemented here, mirroring that
#     middleware exactly: token → decode_token(token) → state.{user_id,
#     username, is_admin}.
#   • Each handler returns a StreamingResponse whose .body_iterator yields the
#     exact same `data: {...}\n\n` SSE strings the browser already parses.  We
#     forward those frames over the socket unchanged, so the frontend line
#     parser is reused as-is.
# ═══════════════════════════════════════════════════════════════════════════


class _WSRequestShim:
    """Minimal stand-in for fastapi.Request for the two stream handlers.

    Audited (grep `request.` in this file): the smart_stream / execute_task
    coroutines read ONLY `request.state.user_id`.  We additionally mirror
    username / is_admin for forward-safety.  Nothing else is accessed, so a
    SimpleNamespace-backed `.state` is a complete, faithful substitute.
    """

    def __init__(self, user_id: str, username: str = "", is_admin: bool = False,
                 client_inbox=None, steer_inbox=None):
        from types import SimpleNamespace
        # client_inbox: bidirectional back-channel (asyncio.Queue) unique to the
        # WebSocket transport. The natural pipeline reads it to pause and ask the
        # user for a missing file (human-in-the-loop). HTTP/SSE has no shim and
        # thus no inbox → pipeline degrades gracefully.
        # steer_inbox is a second queue. Approval waiters drain client_inbox
        # before they block, so a follow-up sent mid-run must not live there.
        self.state = SimpleNamespace(
            user_id=user_id, username=username, is_admin=is_admin,
            client_inbox=client_inbox,
            steer_inbox=steer_inbox,
        )


async def _ws_pump(websocket: WebSocket, handler, endpoint_name: str):
    """Authenticate, receive the request body, run `handler`, pump SSE → WS.

    `handler` is the existing smart_stream or execute_task coroutine
    (signature: `async def(req: dict, request: Request) -> StreamingResponse`).
    """
    from auth_utils import decode_token

    # ── Auth BEFORE accept() ──────────────────────────────────────────────
    # Rejecting the handshake (close without accept) makes the browser's
    # WebSocket fail to open, which is exactly the signal the frontend uses to
    # fall back to the HTTP/SSE path (where a bad token yields a clean 401 →
    # logout).  Mirrors main.py auth_middleware: ?token= → decode_token → sub.
    token = websocket.query_params.get("token", "") or ""
    try:
        payload = decode_token(token)
        user_id = payload["sub"]
        username = payload.get("username", "") or ""
        is_admin = bool(payload.get("is_admin", False))
    except Exception:
        _dlog("ws_auth_reject", endpoint=endpoint_name)
        try:
            await websocket.close(code=1008)  # 1008 = policy violation
        except Exception:
            pass
        return

    await websocket.accept()

    # Presence parity with the HTTP middleware (never fatal).
    try:
        from services.presence import touch as _presence_touch
        _presence_touch(user_id, username, f"/api/chat/{endpoint_name}")
    except Exception:
        pass

    # ── Receive the single request body (same JSON the POST body carries) ──
    try:
        raw = await websocket.receive_text()
        req = json.loads(raw)
        if not isinstance(req, dict):
            raise ValueError("request body must be a JSON object")
    except WebSocketDisconnect:
        return
    except Exception as _e:
        _dlog("ws_bad_request", endpoint=endpoint_name, user_id=user_id,
              error=str(_e)[:200])
        try:
            await websocket.send_text(
                "data: " + json.dumps({"type": "error",
                                       "content": "Malformed request"}) + "\n\n")
        except Exception:
            pass
        try:
            await websocket.close(code=1003)  # 1003 = unsupported data
        except Exception:
            pass
        return

    # ── Back-channel for human-in-the-loop (e.g. "I need this file") ──────
    # The WebSocket is bidirectional, but the SSE pump below only sends. We run
    # a concurrent receiver that funnels client→server messages into an inbox
    # queue the pipeline can await on. HTTP/SSE clients have no shim/inbox, so
    # the pipeline transparently falls back to non-interactive behaviour.
    inbox: asyncio.Queue = asyncio.Queue()
    steer_inbox: asyncio.Queue = asyncio.Queue()
    shim = _WSRequestShim(
        user_id, username, is_admin,
        client_inbox=inbox, steer_inbox=steer_inbox,
    )

    async def _client_receiver():
        """Forward client→server messages for the duration of the stream.

        Approvals (`file_response`, `aws_cli_response`, `git_cli_response`, `preview_check_response`,
        `mcp_call_response`) go to `client_inbox`. A `steer` follow-up goes to
        `steer_inbox` so an approval drain cannot drop it. Unknown shapes are
        ignored. Any receive error (disconnect / closed socket) ends the
        receiver cleanly."""
        from services.steering import route_ws_message
        while True:
            try:
                raw_in = await websocket.receive_text()
            except BaseException as _recv_e:
                # BaseException catches CancelledError (Python 3.8+) in addition
                # to regular exceptions — ensures clean exit on task cancellation.
                # Logged (not silent) so a disconnect that happens while the
                # pipeline is mid-`_await_user_file` pause is diagnosable —
                # this task's exit is otherwise invisible to the main pump's
                # own except blocks below, since it runs as a separate task.
                _dlog("ws_receiver_ended", endpoint=endpoint_name, user_id=user_id,
                      reason=type(_recv_e).__name__)
                # Nobody can answer an approval card now. Approval waits do not
                # expire, so they watch this flag to stop instead of hanging.
                inbox.closed = True
                break
            try:
                msg_in = json.loads(raw_in)
            except Exception:
                continue
            route = route_ws_message(msg_in)
            if route == "steer":
                await steer_inbox.put(msg_in)
            elif route == "client":
                await inbox.put(msg_in)

    recv_task = asyncio.create_task(_client_receiver())

    # ── Run the EXISTING handler and pump its SSE body over the socket ─────
    body_iter = None
    try:
        resp = await handler(req, shim)          # StreamingResponse
        body_iter = resp.body_iterator
        async for chunk in body_iter:
            if isinstance(chunk, (bytes, bytearray)):
                chunk = bytes(chunk).decode("utf-8", "replace")
            await websocket.send_text(chunk)
    except WebSocketDisconnect:
        # Client navigated away / switched sessions.  Closing the generator
        # runs its `finally` (safety-net save + orphan-task reset) exactly like
        # an SSE client disconnect would.  We do NOT restart work.
        _dlog("ws_client_disconnect", endpoint=endpoint_name, user_id=user_id)
        if body_iter is not None:
            try:
                await body_iter.aclose()
            except Exception:
                pass
        return
    except Exception as _e:
        _dlog("ws_pump_error", endpoint=endpoint_name, user_id=user_id,
              error=str(_e)[:300])
        if body_iter is not None:
            try:
                await body_iter.aclose()
            except Exception:
                pass
        try:
            await websocket.send_text(
                "data: " + json.dumps({"type": "error",
                                       "content": "Stream error"}) + "\n\n")
        except Exception:
            pass
    finally:
        recv_task.cancel()
        try:
            await recv_task
        except BaseException:
            # CancelledError (BaseException subclass) propagated here when
            # recv_task was cancelled above — swallow it cleanly so uvicorn
            # never sees it as an unhandled ASGI exception.
            pass
        try:
            await websocket.close()
        except Exception:
            pass


@router.websocket("/ws/smart-stream")
async def ws_smart_stream(websocket: WebSocket):
    """WebSocket transport for smart_stream (see isolation contract above)."""
    await _ws_pump(websocket, smart_stream, "ws/smart-stream")


@router.websocket("/ws/execute-task")
async def ws_execute_task(websocket: WebSocket):
    """WebSocket transport for execute_task (see isolation contract above)."""
    await _ws_pump(websocket, execute_task, "ws/execute-task")


# ── Anthropic credit pause / probe / resume (session cb380321) ─────────────
# Plan→Execute can die with HTTP 400 "credit balance is too low". The pipeline
# persists remaining plan + completed blocks + held Grok writes into
# credit_pauses; these endpoints let the UI poll until credits work and then
# resume WITHOUT re-running the agent loop from scratch.


@router.get("/credit-pause/{session_id}")
async def get_session_credit_pause(session_id: str, request: Request):
    """Return the active credit pause for a session (if any) + live probe."""
    from services.anthropic_billing import (
        get_active_credit_pause,
        credit_pause_public_view,
        probe_anthropic_credits,
        anthropic_credit_user_message,
    )
    require_session_access_from_request(session_id, request)
    current_user_id = get_request_user_id(request)
    pause = get_active_credit_pause(session_id)
    if pause:
        require_credit_pause_access(pause, current_user_id)
    view = credit_pause_public_view(pause)
    if not view:
        return {"active": False, "pause": None, "credits_ok": None}

    # Offline: opening a chat must not call Anthropic on its own.
    from services.pipeline import _should_use_ollama
    if _should_use_ollama(get_setting("architect_model", "gpt-4.1")):
        return {
            "active": True,
            "pause": view,
            "credits_ok": False,
            "probe_error": None,
            "message": anthropic_credit_user_message(),
        }

    anthropic_key = _resolve_chat_key(current_user_id, "anthropic")
    probe = await probe_anthropic_credits(
        anthropic_key, dlog=_dlog,
        session_id=session_id, user_id=current_user_id,
    )
    return {
        "active": True,
        "pause": view,
        "credits_ok": bool(probe.get("ok")),
        "probe_error": probe.get("error"),
        "message": anthropic_credit_user_message(),
    }


@router.post("/credit-pause/{pause_id}/probe")
async def probe_credit_pause(pause_id: str, request: Request):
    """Probe Anthropic to see whether credits are available again."""
    from services.anthropic_billing import (
        get_credit_pause,
        credit_pause_public_view,
        probe_anthropic_credits,
    )
    current_user_id = get_request_user_id(request)
    pause = get_credit_pause(pause_id)
    if not pause or pause.get("status") != "paused":
        raise HTTPException(status_code=404, detail="No active credit pause found")
    require_credit_pause_access(pause, current_user_id)

    # Offline: the 15-second poll must not call Anthropic.
    from services.pipeline import _should_use_ollama
    if _should_use_ollama(get_setting("architect_model", "gpt-4.1")):
        return {
            "pause": credit_pause_public_view(pause),
            "credits_ok": False,
            "probe_error": None,
        }

    anthropic_key = _resolve_chat_key(current_user_id, "anthropic")
    probe = await probe_anthropic_credits(
        anthropic_key, dlog=_dlog,
        session_id=pause.get("session_id") or "",
        user_id=current_user_id,
    )
    return {
        "pause": credit_pause_public_view(pause),
        "credits_ok": bool(probe.get("ok")),
        "probe_error": probe.get("error"),
    }


@router.post("/credit-pause/{pause_id}/dismiss")
async def dismiss_credit_pause(pause_id: str, request: Request):
    """User dismissed the credit-pause banner without resuming."""
    from services.anthropic_billing import (
        get_credit_pause,
        update_credit_pause_status,
    )
    current_user_id = get_request_user_id(request)
    pause = get_credit_pause(pause_id)
    if not pause:
        raise HTTPException(status_code=404, detail="Credit pause not found")
    require_credit_pause_access(pause, current_user_id)
    update_credit_pause_status(pause_id, "dismissed", dlog=_dlog)
    return {"ok": True}


@router.post("/credit-pause/{pause_id}/resume")
async def resume_credit_pause(pause_id: str, request: Request):
    """Resume a saved plan after Anthropic credits are restored.

    Streams the same SSE event types as /smart-stream. Skips the agent loop
    and continues Plan→Execute (+ QA) from the persisted remaining plan,
    seeding any completed edit blocks / held Grok writes so work is not lost.
    """
    from fastapi.responses import StreamingResponse
    from services.pipeline import run_natural_pipeline_stream
    from services.anthropic_billing import (
        get_credit_pause,
        update_credit_pause_status,
        probe_anthropic_credits,
        anthropic_credit_user_message,
    )

    current_user_id = get_request_user_id(request)
    pause = get_credit_pause(pause_id)
    if not pause or pause.get("status") != "paused":
        raise HTTPException(status_code=404, detail="No active credit pause found")
    require_credit_pause_access(pause, current_user_id)

    session_id = pause.get("session_id") or ""
    if not session_id:
        raise HTTPException(status_code=400, detail="Credit pause has no session_id")

    anthropic_key = _resolve_chat_key(current_user_id, "anthropic")
    probe = await probe_anthropic_credits(
        anthropic_key, dlog=_dlog,
        session_id=session_id, user_id=current_user_id,
    )
    if not probe.get("ok"):
        raise HTTPException(
            status_code=402,
            detail=probe.get("error") or anthropic_credit_user_message(),
        )

    remaining = pause.get("remaining_plan") or []
    held = pause.get("held_grok_writes") or []
    completed = pause.get("completed_edit_blocks") or []
    if not remaining and not held and not completed:
        raise HTTPException(status_code=400, detail="Credit pause has nothing to resume")

    with get_db_ctx() as conn:
        sess_row = conn.execute(
            "SELECT session_summary FROM chat_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        session_summary = (
            (sess_row["session_summary"] if sess_row and sess_row["session_summary"] else "")
            or ""
        )
        history = conn.execute(
            "SELECT role, content FROM chat_messages WHERE session_id = ? AND is_compacted = 0 "
            "AND content NOT LIKE ? ORDER BY created_at ASC",
            (session_id, "__COMPACTION_EVENT__:%"),
        ).fetchall()
        conversation_history = [
            {"role": r["role"], "content": r["content"]} for r in history
        ]
        file_rows = conn.execute(
            "SELECT id, filename, content, language, lines, symbol_count, "
            "file_type, created_at, updated_at FROM session_files "
            "WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
        session_files = [dict(r) for r in file_rows]
        project_memory = _load_effective_memory(conn, session_id)
        from services.user_memory import attach_user_memory
        project_memory = attach_user_memory(project_memory, current_user_id, session_id, "")
        conn.commit()

    if not session_files:
        raise HTTPException(status_code=400, detail="Session has no files to resume against")

    user_request = pause.get("user_request") or "Resume saved planned edits."
    update_credit_pause_status(pause_id, "resuming", dlog=_dlog)
    _dlog("credit_pause_resume_started", session_id=session_id,
          user_id=current_user_id, pause_id=pause_id,
          remaining=len(remaining), held=len(held), completed=len(completed))

    async def stream_resume():
        from services.usage_context import set_usage_context
        set_usage_context(session_id or "", current_user_id, purpose="agent", turn_id=str(uuid.uuid4()))
        import json as _json
        collected_tokens = []
        result_content = None
        _qa_notes: list = []
        _qa_risks = None
        _resolved_model = ""
        _ok = False
        _resume_thinking: list = []
        from services.tool_activity import ToolTrail as _ToolTrail
        _resume_trail = _ToolTrail()
        try:
            async for chunk in _with_heartbeat(run_natural_pipeline_stream(
                session_files=session_files,
                user_request=user_request,
                conversation_history=conversation_history,
                session_id=session_id,
                project_memory=project_memory,
                session_summary=session_summary,
                user_id=current_user_id,
                client_inbox=getattr(request.state, "client_inbox", None),
                steer_inbox=getattr(request.state, "steer_inbox", None),
                forced_edit_plan=remaining or [],
                resume_completed_edit_blocks=completed,
                resume_completed_new_file_blocks=pause.get("completed_new_file_blocks") or [],
                resume_held_grok_writes=held,
                resume_file_content_snapshot=pause.get("file_content_snapshot") or {},
                resume_pause_id=pause_id,
            )):
                if chunk.startswith("data: "):
                    try:
                        data = _json.loads(chunk[6:])
                        chunk_type = data.get("type", "")
                        if chunk_type in ("token", "chat"):
                            collected_tokens.append(data.get("content", ""))
                        elif chunk_type == "smart_result":
                            result_content = data.get("content", "")
                            if _qa_notes or _qa_risks is not None:
                                try:
                                    from services.qa_notes import merge_qa_notes as _merge_qa
                                    _parsed_live = _json.loads(result_content)
                                    if isinstance(_parsed_live, dict):
                                        result_content = _json.dumps(_merge_qa(_parsed_live, _qa_notes, _qa_risks))
                                except Exception:
                                    pass
                            # Only count as success if we actually produced edits
                            # (credit_paused smart_result is a soft failure).
                            try:
                                _parsed_sr = _json.loads(result_content)
                                if _parsed_sr.get("credit_paused"):
                                    _ok = False
                                elif _parsed_sr.get("changes_by_file") or _parsed_sr.get("new_files"):
                                    _ok = True
                                else:
                                    _ok = not bool(_parsed_sr.get("skipped_changes"))
                            except Exception:
                                _ok = True
                        elif chunk_type == "credit_paused":
                            _ok = False
                        elif chunk_type == "tool_activity":
                            _resume_trail.observe(data)
                        elif chunk_type == "qa_note":
                            _qa_notes.append(data)
                        elif chunk_type == "qa_done":
                            _qa_risks = data.get("risks") or []
                        elif chunk_type == "thinking":
                            _piece = data.get("content") or ""
                            if _piece and sum(len(p) for p in _resume_thinking) < 20000:
                                _resume_thinking.append(_piece)
                        elif chunk_type in ("done", "error"):
                            _resolved_model = data.get("model") or _resolved_model
                            if chunk_type == "done" and result_content:
                                pass  # _ok already decided from smart_result
                            elif chunk_type == "done" and not result_content:
                                _ok = True
                    except Exception:
                        pass
                yield chunk

            # Persist assistant turn (mirrors smart-stream's natural+result save)
            natural_text = "".join(collected_tokens).strip()
            if result_content and (_qa_notes or _qa_risks is not None):
                try:
                    from services.qa_notes import merge_qa_notes as _merge_qa
                    _parsed_live = _json.loads(result_content)
                    if isinstance(_parsed_live, dict):
                        result_content = _json.dumps(_merge_qa(_parsed_live, _qa_notes, _qa_risks))
                except Exception:
                    pass
            with get_db_ctx() as db:
                resp_id = str(uuid.uuid4())
                if result_content:
                    try:
                        _res_obj = _json.loads(result_content)
                    except Exception:
                        _res_obj = {"raw": result_content}
                    content = (
                        f"__NATURAL_AND_RESULT__:"
                        f"{_json.dumps({'text': natural_text, 'result': _res_obj})}"
                    )
                else:
                    content = natural_text or "(credit-pause resume finished)"
                db.execute(
                    "INSERT INTO chat_messages (id, session_id, role, content, metadata) VALUES (?, ?, ?, ?, ?)",
                    (resp_id, session_id, "assistant", content,
                     json.dumps({
                         **({"tool_trail": _resume_trail.rows()} if _resume_trail.rows() else {}),
                         **({"thinking_text": "".join(_resume_thinking)[:20000]}
                            if "".join(_resume_thinking).strip() else {}),
                     })),
                )
                db.commit()
        except Exception as e:
            _dlog("credit_pause_resume_error", session_id=session_id,
                  user_id=current_user_id, pause_id=pause_id, error=str(e)[:300])
            _ok = False
            yield f"data: {_json.dumps({'type': 'error', 'content': str(e)[:300]})}\n\n"
        finally:
            update_credit_pause_status(
                pause_id, "completed" if _ok else "paused", dlog=_dlog)
            _dlog("credit_pause_resume_finished", session_id=session_id,
                  user_id=current_user_id, pause_id=pause_id, ok=_ok,
                  model=_resolved_model)

    return StreamingResponse(
        stream_resume(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )