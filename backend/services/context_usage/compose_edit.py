"""Edit/Agent first-request composer (single-pass).

Builds the prompt pieces that run_natural_pipeline_stream sends on the first
model call. Uses persist=False / mark_shown=False so the meter never mutates
session_file_manifest. Claude Agent (multi-task) is handled by the report
layer — this composer is for Edit and non-Claude Agent only.
"""

from __future__ import annotations

from typing import Any


def _clean_edit_history(conversation_history: list) -> list:
    from services.pipeline.common import HISTORY_WINDOW
    from services.pipeline.file_requests import _clean_history_content

    clean_history = []
    for msg in conversation_history[-HISTORY_WINDOW:]:
        role = msg.get("role", "user")
        if role not in ("user", "assistant"):
            continue
        content = str(msg.get("content", "")).strip()
        if not content:
            continue
        if role == "assistant":
            content = _clean_history_content(content)
        if content:
            clean_history.append({"role": role, "content": content[:4000]})
    return clean_history


def _file_hint(session_files: list) -> str:
    if not session_files:
        return ""
    names = [sf.get("filename", "") for sf in session_files if sf.get("filename")]
    if not names:
        return ""
    return "\n\nFiles available in this session: " + ", ".join(names)


def build_edit_file_context(
    *,
    session_files: list,
    user_request: str,
    conversation_history: list,
    project_memory: str | None,
    session_summary: str,
    session_id: str,
    user_id: str,
    persist: bool = True,
    mark_shown: bool = True,
    symbol_maps_by_name: dict | None = None,
) -> dict[str, Any]:
    """Classify + build file context. Meter callers pass persist/mark_shown False."""
    from services.pipeline.common import parser
    from services.pipeline.file_manifest import _classify_session_files
    from services.pipeline.file_context import _build_natural_file_context

    if symbol_maps_by_name is None:
        symbol_maps_by_name = {}
        for sf in session_files or []:
            fname = sf["filename"]
            content = sf.get("content", "")
            file_type = sf.get("file_type", "code")
            if file_type in ("image", "pdf", "csv", "excel", "text"):
                symbol_maps_by_name[fname] = (None, sf)
                continue
            try:
                smap = parser.parse(content, fname)
                symbol_maps_by_name[fname] = (smap, sf)
            except Exception:
                symbol_maps_by_name[fname] = (None, sf)

    file_statuses = _classify_session_files(
        session_id or "",
        session_files or [],
        conversation_history or [],
        persist=persist,
    )
    file_context, tier1_names, tier1_excerpt_only = _build_natural_file_context(
        session_files or [],
        symbol_maps_by_name,
        user_request,
        project_memory=project_memory,
        session_summary=session_summary or "",
        session_id=session_id,
        user_id=user_id,
        file_statuses=file_statuses,
        mark_shown=mark_shown,
    )
    return {
        "file_context": file_context,
        "file_statuses": file_statuses,
        "symbol_maps_by_name": symbol_maps_by_name,
        "tier1_names": tier1_names,
        "tier1_excerpt_only": tier1_excerpt_only,
    }


def build_edit_messages(
    *,
    conversation_history: list,
    user_request: str,
    session_files: list,
    file_statuses: dict | None = None,
    for_claude: bool = True,
    plan_session_id: str = "",
    user_id: str = "",
) -> list:
    """Mirror natural_pipeline: clean_history + appended user message (doubled)."""
    from services.pipeline.file_manifest import _file_status_badge

    clean_history = _clean_edit_history(conversation_history)
    if plan_session_id:
        from services.plan_artifact import with_saved_plan_reference
        user_request = with_saved_plan_reference(user_request, plan_session_id, user_id, include_progress=True)
    image_files = [
        sf for sf in (session_files or [])
        if sf.get("file_type") == "image"
    ]
    CLAUDE_VISION_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
    statuses = file_statuses or {}

    if not image_files:
        return clean_history + [{"role": "user", "content": user_request}]

    user_content: list = [{"type": "text", "text": user_request}]
    for img_sf in image_files:
        img_data = img_sf.get("content", "")
        fname = img_sf.get("filename", "unknown")
        if not img_data:
            continue
        if img_data.startswith("data:"):
            header, b64 = img_data.split(",", 1)
            media_type = header.split(":")[1].split(";")[0]
        else:
            ext = img_sf["filename"].rsplit(".", 1)[-1].lower()
            mime_map = {
                "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "png": "image/png", "webp": "image/webp", "gif": "image/gif",
            }
            media_type = mime_map.get(ext, "image/png")
            b64 = img_data

        if media_type not in CLAUDE_VISION_TYPES:
            user_content[0]["text"] += (
                f"\n\n[Image '{fname}' was uploaded as {media_type} which Claude cannot process visually. "
                f"Please ask the user to re-upload as JPEG or PNG.]"
            )
            continue

        _img_fs = statuses.get(fname, {})
        _img_badge = (
            _file_status_badge(_img_fs.get("status", ""), _img_fs.get("elapsed", ""))
            if _img_fs else ""
        )
        if _img_badge:
            user_content.append({
                "type": "text",
                "text": f"[Image: {fname} — {_img_badge}]",
            })
        user_content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": b64},
        })

    messages = clean_history + [{"role": "user", "content": user_content}]
    if not for_claude and isinstance(messages[-1].get("content"), list):
        _gpt_vis = []
        for _vitem in messages[-1]["content"]:
            if _vitem.get("type") == "image":
                _src = _vitem["source"]
                _gpt_vis.append({
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{_src['media_type']};base64,{_src['data']}"
                    },
                })
            else:
                _gpt_vis.append(_vitem)
        messages[-1] = {"role": messages[-1]["role"], "content": _gpt_vis}
    return messages


def compose_edit_count_payload(
    *,
    draft: str,
    chat_model: str,
    conversation_history: list,
    session_files: list,
    project_memory: str | None,
    session_summary: str,
    web_search_enabled: bool,
    user_id: str,
    session_id: str,
    is_agent_task: bool = False,
) -> dict[str, Any]:
    """Build first-request count payload for Edit / non-Claude Agent."""
    from services.pipeline.llm_calls import _should_use_ollama
    from services.pipeline.model_caps import (
        _is_claude_model,
        _is_gpt_model,
        _get_thinking_kwargs,
        _get_effort_kwargs,
    )
    from services.grok_provider import _is_grok_model
    from services.pipeline.prompts import NATURAL_SYSTEM, _NATURAL_DATA_SECTION
    from services.prompt_cache import claude_cache_control

    if _should_use_ollama(chat_model, user_id):
        return {
            "available": False,
            "reason": "offline",
            "hidden": True,
            "provider": "ollama",
        }

    if _is_grok_model(chat_model):
        return {
            "available": False,
            "reason": "grok_no_full_request_counter",
            "provider": "grok",
        }

    # Mirror smart_stream Edit: draft already ends up in history after INSERT;
    # for the meter the draft is not in history yet, so append it once, then
    # build messages the Edit way (clean_history already includes it + append
    # user_request again with file hint).
    history = list(conversation_history or [])
    history.append({"role": "user", "content": draft})
    user_request = draft + _file_hint(session_files)

    ctx = build_edit_file_context(
        session_files=session_files,
        user_request=user_request,
        conversation_history=history,
        project_memory=project_memory,
        session_summary=session_summary or "",
        session_id=session_id,
        user_id=user_id,
        persist=False,
        mark_shown=False,
    )

    for_claude = _is_claude_model(chat_model)
    messages = build_edit_messages(
        conversation_history=history,
        user_request=user_request,
        session_files=session_files,
        file_statuses=ctx["file_statuses"],
        for_claude=for_claude,
        plan_session_id="" if is_agent_task else session_id,
        user_id=user_id,
    )
    # Count the same public-update guidance as the conversational Edit turn.
    # This is the preview only; never modify the draft or the live request.
    from services.work_notes import GUIDANCE
    if isinstance(messages[-1]['content'], list):
        messages[-1]['content'].append({'type': 'text', 'text': GUIDANCE})
    else:
        messages[-1]['content'] += '\n' + GUIDANCE

    system_blocks = [
        {
            "type": "text",
            "text": NATURAL_SYSTEM,
            "cache_control": {"type": "ephemeral"},
        }
    ]
    if (ctx["file_context"] or "").strip():
        system_blocks.append({
            "type": "text",
            "text": ctx["file_context"],
            "cache_control": {"type": "ephemeral"},
        })
    _nat_has_data_files = any(
        sf.get("file_type") in ("csv", "excel", "text")
        for sf in (session_files or [])
    )
    if _nat_has_data_files:
        system_blocks.append({"type": "text", "text": _NATURAL_DATA_SECTION})
    try:
        from services.domain_guides import domain_guides_block as _domain_guides_block
        _domain_block = _domain_guides_block(
            message=draft or user_request or "",
            paths=[
                (sf.get("filename") or "")
                for sf in (session_files or [])
                if isinstance(sf, dict)
            ],
        )
        if _domain_block:
            system_blocks.append({"type": "text", "text": _domain_block})
    except Exception:
        pass
    try:
        # Same block the live Edit turn adds, so the meter matches.
        from services.plan_questions import edit_questions_system_block
        _eq = edit_questions_system_block(
            session_id or "", plan_build=False, agent_task=bool(is_agent_task))
        if _eq:
            system_blocks.append({"type": "text", "text": _eq})
    except Exception:
        pass
    try:
        from services.change_ledger import ledger_system_block
        _cl = ledger_system_block(session_id or "", plan_build=False, agent_task=bool(is_agent_task))
        if _cl:
            system_blocks.append({"type": "text", "text": _cl})
    except Exception:
        pass

    result: dict[str, Any] = {
        "provider": "claude" if for_claude else ("openai" if _is_gpt_model(chat_model) else "unknown"),
        "available": True,
        "reason": "",
        "file_context": ctx["file_context"],
        "messages": messages,
        "system_blocks": system_blocks,
    }

    if for_claude:
        kwargs: dict[str, Any] = {
            "model": chat_model,
            "system": system_blocks,
            "messages": messages,
            "cache_control": claude_cache_control(),
        }
        kwargs.update(_get_thinking_kwargs(chat_model, 8000))
        kwargs.update(_get_effort_kwargs(chat_model))
        if web_search_enabled:
            from services.claude_web_search import build_web_search_tool
            kwargs["tools"] = [build_web_search_tool()]
        result["claude_kwargs"] = kwargs
        return result

    if _is_gpt_model(chat_model):
        # GPT path flattens system blocks into one system message.
        sys_text = "\n\n".join(
            b.get("text", "") for b in system_blocks if isinstance(b, dict)
        )
        result["openai_messages"] = (
            [{"role": "system", "content": sys_text}] + messages
        )
        result["openai_tools"] = None
        return result

    result["available"] = False
    result["reason"] = "unsupported_model"
    return result
