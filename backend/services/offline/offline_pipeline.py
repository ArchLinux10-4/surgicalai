"""
Offline pipeline orchestrator — plain chat + single-file whole-rewrite only.

Explicitly OUT OF SCOPE for v1 (per evidence-based decision, see OFFLINE_MODE.md):
  - Agent mode / multi-step task planning
  - Tool-calling / function-calling of any kind
  - SEARCH/REPLACE surgical diffs (unreliable at 7B — whole-file rewrite instead)
  - Multi-file edits in one pass (v1 edits the single most relevant attached file)
  - Auto-apply saves the rewrite to the DB (with previous_content for undo).
    The file panel refreshes automatically. User can Undo if the local model
    produced bad output.

This module never imports from services.pipeline's Claude/OpenAI logic, and
services.pipeline is never modified to support this. The only integration
point is a single dispatch check added in backend/routers/chat.py.
"""
from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator, Optional

from .offline_client import (
    ollama_chat_stream,
    OfflineModelError,
    get_offline_config,
    require_local,
    require_recent_ollama,
    unload_other_large_models,
    _strip_think,
)
from .offline_prompts import (
    FILE_REWRITE_START,
    FILE_REWRITE_END,
    build_edit_user_prompt,
    offline_system,
)
from .bundled_ollama import bundled_app_path, ensure_started
from .ollama_models import read_tools_only, tools_supported
from .offline_tools import run_local_tool_loop

try:
    from services.pipeline import _dlog
except Exception:  # pragma: no cover - _dlog is best-effort logging only
    def _dlog(event: str, **kwargs):
        print(f"[offline_dlog] {event} {kwargs}")

try:
    from services.pipeline.file_requests import _clean_history_content
except Exception:  # pragma: no cover
    def _clean_history_content(content: str) -> str:
        return (content or "").strip()


_HISTORY_WINDOW = 20
_PLAIN_CHAT_FILE_MAX_CHARS = 24_000


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj) + "\n\n"


def _normalize_offline_mode(mode: str | None) -> str:
    """UI mode for offline. Plan is treated as Ask (degraded upstream)."""
    m = (mode or "edit").strip().lower()
    if m == "plan":
        return "ask"
    if m not in ("ask", "edit", "agent"):
        return "edit"
    return m


def _system_kind_for_chat(mode: str) -> str:
    """System prompt kind for chat/tool turns (not whole-file rewrite)."""
    if mode == "ask":
        return "ask"
    return "chat"


def _pick_target_file(session_files: list, user_request: str) -> Optional[dict]:
    """
    v1: pick a single file to edit. If exactly one file is attached, use it.
    If multiple are attached, prefer one whose filename is mentioned in the
    request; otherwise fall back to the most recently added file and tell
    the user which one was chosen (no silent guessing across many files).
    """
    if not session_files:
        return None
    if len(session_files) == 1:
        return session_files[0]
    lowered_req = user_request.lower()
    for f in session_files:
        if f.get("filename", "").lower() in lowered_req:
            return f
    return session_files[-1]


def _looks_like_edit_request(user_request: str) -> bool:
    edit_cues = (
        "fix", "change", "update", "refactor", "add ", "remove", "rewrite",
        "edit", "modify", "implement", "rename", "delete", "replace",
    )
    lowered = user_request.lower()
    return any(cue in lowered for cue in edit_cues)


def _has_something_to_read(session_files: list, session_id: str, user_id: str) -> bool:
    if session_files:
        return True
    try:
        from services.repo_tools import session_repo
        if session_repo(session_id) is not None:
            return True
        from services.plan_search import user_has_plans
        return bool(user_has_plans(user_id))
    except Exception:
        return False


def _add_change_ledger(messages: list, session_id: str) -> None:
    """Give Edit the proposal ids that changes_request and resolve_change take."""
    from services.change_ledger import ledger_system_block
    ledger = ledger_system_block(session_id, plan_build=False, agent_task=False)
    if ledger:
        messages.insert(1, {"role": "system", "content": ledger.strip()})


def _history_turn_content(role: str, content: str) -> str:
    text = _clean_history_content(content or "")
    if role == "assistant":
        text = _strip_think(text).strip()
    return text


def _append_history_window(
    messages: list,
    conversation_history: list,
    user_request: str,
) -> None:
    """
    Append recent user/assistant turns. chat.py already inserts the current
    user message before loading history, so do not double-append the same text.
    """
    window = list(conversation_history or [])[-_HISTORY_WINDOW:]
    for turn in window:
        role = (turn.get("role") or "user").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = _history_turn_content(role, turn.get("content") or "")
        if not content:
            continue
        messages.append({"role": role, "content": content})

    req = (user_request or "").strip()
    if not req:
        return
    last = messages[-1] if messages else None
    if last and last.get("role") == "user" and (last.get("content") or "").strip() == req:
        return
    messages.append({"role": "user", "content": req})


def _files_full_block(session_files: list) -> str:
    from services.ask_file_images import image_payload
    file_parts = []
    total_chars = 0
    for f in session_files:
        fname = f.get("filename", "file")
        content = f.get("content", "")
        if image_payload(content, f):
            file_parts.append(f'--- {fname} --- (image unavailable in this text-only preview)')
            continue
        if total_chars + len(content) > _PLAIN_CHAT_FILE_MAX_CHARS:
            remaining = max(0, _PLAIN_CHAT_FILE_MAX_CHARS - total_chars)
            if remaining > 200:
                content = content[:remaining] + (
                    f"\n... [truncated — {len(f.get('content', '')) - remaining} more chars]"
                )
            else:
                file_parts.append(f"--- {fname} --- (skipped, context budget exhausted)")
                continue
        file_parts.append(f"--- {fname} ---\n{content}\n--- end {fname} ---")
        total_chars += len(content)
    return "\n\n".join(file_parts)


def ask_file_block(session_files: list | None, file_content: str | None) -> str:
    """File text for Ask on a model that cannot call read_file. Capped at the chat budget."""
    if session_files:
        block = _files_full_block(session_files)
        return f"Attached files:\n\n{block}" if block else ""
    text = file_content or ""
    from services.ask_file_images import image_payload
    if image_payload(text):
        return 'Image unavailable in this text-only preview.'
    if not text.strip():
        return ""
    if len(text) > _PLAIN_CHAT_FILE_MAX_CHARS:
        text = text[:_PLAIN_CHAT_FILE_MAX_CHARS] + "\n... [truncated]"
    return f"Attached files:\n\n{text}"


def _hold_marker_suffix(text: str, marker: str) -> str:
    """Hide a trailing fragment that might still grow into `marker`."""
    limit = min(len(marker) - 1, len(text))
    for n in range(limit, 0, -1):
        if marker.startswith(text[-n:]):
            return text[:-n]
    return text


def _files_index_block(session_files: list) -> str:
    index_lines = [
        f"- {f.get('filename', 'file')} ({len((f.get('content') or '').splitlines())} lines)"
        for f in session_files
    ]
    return "Attached files (index only):\n" + "\n".join(index_lines)


def build_offline_messages(
    *,
    mode: str,
    user_request: str,
    conversation_history: list,
    session_summary: str = "",
    project_memory: str = "",
    session_files: list | None = None,
    cfg_model: str,
    files_as_index: bool = False,
) -> list:
    """
    Shared Ollama /api/chat messages builder: system → memory/summary/files →
    cleaned history window → current user turn once.
    """
    kind = _system_kind_for_chat(_normalize_offline_mode(mode))
    messages = [{"role": "system", "content": offline_system(kind, cfg_model)}]
    if project_memory:
        messages.append({"role": "system", "content": f"Team conventions/memory:\n{project_memory}"})
    if session_summary:
        messages.append({"role": "system", "content": f"Earlier conversation summary:\n{session_summary}"})
    if session_files:
        if files_as_index:
            messages.append({"role": "system", "content": _files_index_block(session_files)})
        else:
            files_block = _files_full_block(session_files)
            if files_block:
                messages.append({"role": "system", "content": f"Attached files:\n\n{files_block}"})
    _append_history_window(messages, conversation_history, user_request)
    return messages


async def run_offline_stream(
    *,
    session_files: list,
    user_request: str,
    conversation_history: list,
    session_id: str = "",
    project_memory: str = "",
    session_summary: str = "",
    user_id: str = "",
    mode: str = "edit",
    client_inbox=None,
) -> AsyncIterator[str]:
    """
    Drop-in-shaped generator matching the SSE vocabulary the frontend already
    understands: {"type": "chat"|"token", ...}, {"type": "done"}, {"type": "error"}.
    """
    cfg = get_offline_config()
    if bundled_app_path():  # restart our server if it stopped
        await asyncio.to_thread(ensure_started, cfg["base_url"])
    tool_model = tools_supported(cfg["model"])
    offline_mode = _normalize_offline_mode(mode)
    try:
        await asyncio.to_thread(require_local, cfg["model"], ask_server=True)
        await asyncio.to_thread(require_recent_ollama, cfg["model"])
        await asyncio.to_thread(unload_other_large_models, cfg["model"])
    except OfflineModelError as e:
        _dlog("offline_pipeline_refused", session_id=session_id, user_id=user_id, error=str(e))
        yield _sse({"type": "error", "content": str(e)})
        yield _sse({"type": "done"})
        return
    target_file = None
    # Ask never takes the whole-file rewrite path (even with edit-sounding wording).
    # Models with write tools always use the tool loop, so changes arrive as
    # proposals to review. The rewrite path below saves without review.
    if (offline_mode != "ask" and not tool_model and session_files
            and _looks_like_edit_request(user_request)):
        target_file = _pick_target_file(session_files, user_request)

    try:
        if target_file:
            async for evt in _run_offline_edit(target_file, user_request, session_id, user_id):
                yield evt
        elif tool_model or (read_tools_only(cfg["model"])
                            and _has_something_to_read(session_files, session_id, user_id)):
            # Tool loop: ask → read tools; edit/agent → edit allowlist + write_new_file.
            # A model that may only read keeps the attached files in its prompt,
            # so a reply that calls no tool is as informed as a plain chat.
            loop_mode = "ask" if offline_mode == "ask" or not tool_model else "edit"
            msgs = build_offline_messages(
                mode=offline_mode,
                user_request=user_request,
                conversation_history=conversation_history,
                session_summary=session_summary,
                project_memory=project_memory,
                session_files=session_files,
                cfg_model=cfg["model"],
                files_as_index=tool_model,
            )
            if loop_mode == "edit":
                _add_change_ledger(msgs, session_id)
            async for evt in run_local_tool_loop(
                mode=loop_mode,
                messages=msgs,
                session_files=session_files or [],
                session_id=session_id,
                user_id=user_id,
                dlog=_dlog,
                client_inbox=client_inbox,
            ):
                yield evt
        else:
            async for evt in _run_offline_chat(
                user_request, conversation_history, session_summary, project_memory, session_id, user_id,
                session_files=session_files,
                mode=offline_mode,
            ):
                yield evt
    except OfflineModelError as e:
        _dlog("offline_pipeline_error", session_id=session_id, user_id=user_id, error=str(e))
        yield _sse({"type": "error", "content": str(e)})
        yield _sse({"type": "done"})
        return

    yield _sse({"type": "done"})


async def _run_offline_chat(
    user_request: str,
    conversation_history: list,
    session_summary: str,
    project_memory: str,
    session_id: str,
    user_id: str,
    session_files: list | None = None,
    mode: str = "edit",
) -> AsyncIterator[str]:
    cfg_model = get_offline_config()["model"]
    messages = build_offline_messages(
        mode=mode,
        user_request=user_request,
        conversation_history=conversation_history,
        session_summary=session_summary,
        project_memory=project_memory,
        session_files=session_files,
        cfg_model=cfg_model,
        files_as_index=False,
    )

    _dlog("offline_chat_start", session_id=session_id, user_id=user_id, msg_len=len(user_request))

    input_chars = sum(len(m.get("content", "")) for m in messages)
    collected = []
    try:
        async for delta in ollama_chat_stream(messages, input_chars_for_sizing=input_chars):
            collected.append(delta)
            yield _sse({"type": "chat", "content": delta})
    except OfflineModelError as e:
        _dlog("offline_chat_error", session_id=session_id, user_id=user_id, error=str(e))
        raise

    _dlog("offline_chat_done", session_id=session_id, user_id=user_id, out_len=len("".join(collected)))


async def _run_offline_edit(
    target_file: dict,
    user_request: str,
    session_id: str,
    user_id: str,
) -> AsyncIterator[str]:
    filename = target_file.get("filename", "file")
    content = target_file.get("content", "")
    from services.ask_file_images import image_payload
    if image_payload(content, target_file):
        yield _sse({'type': 'chat', 'content': (
            f'`{filename}` is an image. Offline text editing cannot rewrite it. '
            'No changes were made. Name the text file you want to edit.')})
        return

    yield _sse({
        "type": "progress",
        "content": f"Rewriting {filename} locally…",
    })

    cfg_model = get_offline_config()["model"]
    messages = [
        {"role": "system", "content": offline_system("edit", cfg_model)},
        {"role": "user", "content": build_edit_user_prompt(filename, content, user_request)},
    ]

    _dlog("offline_edit_start", session_id=session_id, user_id=user_id, filename=filename, file_len=len(content))

    parts: list[str] = []
    emitted = 0
    writing = False
    status = {"truncated": False}
    try:
        async for delta in ollama_chat_stream(
            messages, input_chars_for_sizing=len(content), status=status,
        ):
            if not delta:
                continue
            parts.append(delta)
            text = "".join(parts)
            start = text.find(FILE_REWRITE_START)
            if start == -1:
                visible = _hold_marker_suffix(text, FILE_REWRITE_START)
            else:
                visible = text[:start]
            if len(visible) > emitted:
                yield _sse({"type": "chat", "content": visible[emitted:]})
                emitted = len(visible)
            if start != -1 and not writing:
                writing = True
                yield _sse({
                    "type": "progress",
                    "content": f"Writing the updated {filename}…",
                })
    except OfflineModelError as e:
        _dlog("offline_edit_error", session_id=session_id, user_id=user_id, filename=filename, error=str(e))
        raise

    raw = "".join(parts)
    truncated = bool(status.get("truncated"))
    # Text already streamed to the user. Anything below must not repeat it and
    # starts after a blank line.
    streamed = raw[:emitted]
    gap = "\n" * max(0, 2 - (len(streamed) - len(streamed.rstrip("\n")))) if emitted else ""

    if FILE_REWRITE_START not in raw or FILE_REWRITE_END not in raw:
        _dlog("offline_edit_parse_fail", session_id=session_id, user_id=user_id, filename=filename,
              truncated=truncated, out_len=len(raw))
        unseen = raw[emitted:]
        note = (
            gap
            + "The local model didn't return the expected rewrite format "
            "(this can happen with smaller local models on complex requests). "
        )
        if unseen.strip():
            note += "Here's the rest of its raw response so you can see what it produced:\n\n" + unseen
        elif emitted:
            note += "Its full response is shown above."
        yield _sse({"type": "chat", "content": note})
        return

    explanation = raw.split(FILE_REWRITE_START)[0].strip()
    rewritten = raw.split(FILE_REWRITE_START, 1)[1].split(FILE_REWRITE_END, 1)[0]
    # Model sometimes wraps content in a stray code fence despite instructions.
    rewritten = rewritten.strip()
    if rewritten.startswith("```"):
        lines = rewritten.split("\n")
        rewritten = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else "\n".join(lines[1:])

    # ── Save rewritten file via the versioned save helper (with history snapshot) ──
    file_id = target_file.get("id")
    saved = False
    if file_id:
        try:
            from routers.session_files import _update_session_file_impl
            save_result = await asyncio.to_thread(
                _update_session_file_impl, session_id, file_id, rewritten,
                "Offline rewrite",
            )
            saved = bool(save_result.get("ok"))
            if saved:
                from services.change_set import record_receipt
                record_receipt(session_id, "offline", [{
                    "file_id": file_id, "file": filename, "created": False,
                    "before": target_file.get("content") or "", "after": rewritten, "change_ids": []}])
                _dlog("offline_edit_saved", session_id=session_id, user_id=user_id,
                      filename=filename, file_id=file_id, new_lines=len(rewritten.splitlines()))
        except Exception as exc:
            _dlog("offline_edit_save_error", session_id=session_id, user_id=user_id,
                  filename=filename, error=str(exc))

    if truncated:
        _dlog("offline_edit_truncated", session_id=session_id, user_id=user_id, filename=filename,
              out_len=len(raw))
        state = "was saved" if saved else "could NOT be saved"
        yield _sse({
            "type": "chat",
            "content": (
                f"{gap}\u26a0\ufe0f *The local model's response was cut off before finishing "
                f"(file may be too large for a single pass). The partial rewrite of `{filename}` "
                f"{state} \u2014 please review carefully and use Undo if needed.*\n\n"
            ),
        })

    # The explanation was already streamed when `emitted` is non-zero.
    lead = "" if emitted else (f"{explanation}\n\n" if explanation else "")
    if truncated:
        gap = ""  # the cut-off notice above already ended with a blank line
    if saved:
        body = (
            f"{gap}{lead}"
            f"\u2705 **`{filename}` has been updated.** "
            f"The file panel will refresh automatically. "
            f"Use the **Undo** button if you want to revert.\n"
        )
    else:
        # Fallback: couldn't save — show the code so the user can copy it
        ext = filename.split(".")[-1] if "." in filename else ""
        body = (
            f"{gap}{lead}"
            f"Could not auto-save `{filename}` — here is the rewritten file:\n\n"
            f"```{ext}\n{rewritten}\n```\n"
        )
    yield _sse({"type": "chat", "content": body})

    _dlog("offline_edit_done", session_id=session_id, user_id=user_id, filename=filename,
          out_len=len(rewritten), truncated=truncated, saved=saved)
