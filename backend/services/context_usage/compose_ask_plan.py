"""Ask/Plan first-request composer.

Builds the same system text + message list that run_chat_stream sends on the
first model call. Gate evaluation lives here so the meter and the live path
share one implementation. Lazy-imports pipeline helpers.
"""

from __future__ import annotations

import time
from typing import Any
from services.lookup_budget import max_lookups


def evaluate_ask_plan_gates(
    *,
    chat_model: str,
    messages: list,
    session_files: list | None,
    user_id: str,
    session_id: str | None,
    web_search_enabled: bool,
) -> dict[str, Any]:
    """Run the Ask/Plan availability gates. Read-only (no set_setting)."""
    from services.pipeline.llm_calls import _should_use_ollama, _get_client
    from services.pipeline.model_caps import _is_claude_model, _is_gpt_model
    from services.grok_provider import _is_grok_model
    from services.pipeline.chat_stream import (
        _ask_plan_last_user_text,
        _session_offers_sheet_tools,
    )
    from database import get_setting

    _ask_plan_has_files = bool(session_files)
    _ask_plan_is_ollama = _should_use_ollama(chat_model, user_id)
    _local_tool_turn = False
    if _ask_plan_is_ollama:
        try:
            from services.offline.ollama_models import tools_supported
            from services.offline.offline_client import resolve_offline_model
            _local_tool_turn = tools_supported(resolve_offline_model())
        except Exception:
            _local_tool_turn = False

    _gh_nat_enabled = False
    _gh_nat_installs: list = []
    _gh_known_repos: list = []
    _gh_session_target = None
    if not _ask_plan_is_ollama:
        try:
            from services.github_natural_tag import (
                natural_github_availability,
                get_known_repos,
                get_session_target,
                merge_target_first,
            )
            _gh_nat_enabled, _gh_nat_installs = natural_github_availability(
                user_id, dlog=lambda *a, **k: None,
            )
            if _gh_nat_enabled:
                _gh_known_repos = get_known_repos(user_id, session_id, dlog=lambda *a, **k: None)
                _gh_session_target = get_session_target(session_id)
                _gh_known_repos = merge_target_first(_gh_known_repos, _gh_session_target)
        except Exception:
            _gh_nat_enabled = False

    _aws_connected = False
    try:
        from services.aws_cli import aws_connected as _aws_connected_fn
        _aws_connected = _aws_connected_fn(user_id)
    except Exception:
        _aws_connected = False

    _oa_search_enabled = False
    try:
        from services.openai_web_search import (
            model_uses_openai_web_search as _oa_model_ok,
            search_available as _oa_search_available,
        )
        if web_search_enabled and _oa_model_ok(chat_model) and not _ask_plan_is_ollama:
            _oa_search_enabled = bool(_oa_search_available(user_id))
    except Exception:
        _oa_search_enabled = False
    _ask_plan_websearch = _oa_search_enabled and not _is_grok_model(chat_model)

    _ask_plan_mcp = False
    _ask_plan_mcp_guidance = ""
    try:
        from services.mcp_client import mcp_offered as _mcp_offered, prompt_catalog as _mcp_catalog
        if not _ask_plan_is_ollama and _mcp_offered(user_id):
            _ask_plan_mcp = True
            if not _is_grok_model(chat_model):
                _ask_plan_mcp_guidance = _mcp_catalog(user_id, native=False)
    except Exception:
        _ask_plan_mcp = False
        _ask_plan_mcp_guidance = ""

    _repo_ctx = None
    if not _ask_plan_is_ollama:
        try:
            from services.repo_tools import session_repo as _session_repo
            _repo_ctx = _session_repo(session_id)
        except Exception:
            _repo_ctx = None
    _repo_tools = _repo_ctx is not None

    _git_tools = False
    if _repo_tools:
        try:
            from services.git_cli import git_agent_tools_enabled as _git_on
            _git_tools = bool(_git_on())
        except Exception:
            _git_tools = False

    _local_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.local_exec import local_available as _local_on
            _local_tools = bool(_local_on(user_id))
        except Exception:
            _local_tools = False

    _browser_agent_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.browser_agent.gate import browser_agent_available as _ba_on
            _browser_agent_tools = bool(_ba_on(user_id, chat_model))
        except Exception:
            _browser_agent_tools = False

    _screenshot_app_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.app_capture.gate import screenshot_app_available as _sa_on
            _screenshot_app_tools = bool(_sa_on(user_id, chat_model))
        except Exception:
            _screenshot_app_tools = False

    _deploy_watch_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.deploy_watch.gate import deploy_watch_available as _dw_on
            _deploy_watch_tools = bool(_dw_on(user_id, chat_model))
        except Exception:
            _deploy_watch_tools = False

    _process_tools = False
    if _repo_tools and not _ask_plan_is_ollama:
        try:
            from services.process_cli import process_agent_tools_enabled as _proc_on
            _process_tools = bool(_proc_on())
        except Exception:
            _process_tools = False

    _ask_plan_sheet_enabled = False
    if not _ask_plan_is_ollama:
        _ask_plan_sheet_enabled = _session_offers_sheet_tools(
            session_files, _ask_plan_last_user_text(messages),
        )

    _other_tools = (
        _ask_plan_has_files or _gh_nat_enabled or _aws_connected
        or _oa_search_enabled or _ask_plan_mcp or _repo_tools or _local_tools
        or _process_tools or _ask_plan_sheet_enabled or _browser_agent_tools
        or _screenshot_app_tools or _deploy_watch_tools
    )
    _plans_tools = False
    if user_id and not _ask_plan_is_ollama:
        try:
            from services.plan_search import user_has_plans as _user_has_plans
            _plans_tools = _user_has_plans(user_id)
        except Exception:
            _plans_tools = False

    _ask_plan_tools_enabled = (
        (_other_tools or _plans_tools) and not _ask_plan_is_ollama
    )

    _legacy_ws = str(get_setting("web_search_enabled", "false")).lower() == "true"
    _claude_web_search = (
        _is_claude_model(chat_model)
        and (bool(web_search_enabled) or _legacy_ws)
        and not _ask_plan_is_ollama
    )

    return {
        "ask_plan_has_files": _ask_plan_has_files,
        "ask_plan_is_ollama": _ask_plan_is_ollama,
        "local_tool_turn": _local_tool_turn,
        "gh_nat_enabled": _gh_nat_enabled,
        "gh_known_repos": _gh_known_repos,
        "gh_session_target": _gh_session_target,
        "aws_connected": _aws_connected,
        "oa_search_enabled": _oa_search_enabled,
        "ask_plan_websearch": _ask_plan_websearch,
        "ask_plan_mcp": _ask_plan_mcp,
        "ask_plan_mcp_guidance": _ask_plan_mcp_guidance,
        "repo_tools": _repo_tools,
        "git_tools": _git_tools,
        "local_tools": _local_tools,
        "browser_agent_tools": _browser_agent_tools,
        "screenshot_app_tools": _screenshot_app_tools,
        "deploy_watch_tools": _deploy_watch_tools,
        "process_tools": _process_tools,
        "ask_plan_sheet_enabled": _ask_plan_sheet_enabled,
        "plans_tools": _plans_tools,
        "ask_plan_tools_enabled": _ask_plan_tools_enabled,
        "claude_web_search": _claude_web_search,
        "is_claude": _is_claude_model(chat_model),
        "is_gpt": _is_gpt_model(chat_model),
        "is_grok": _is_grok_model(chat_model),
        "max_rounds": max_lookups(),
    }


def build_ask_plan_system_and_messages(
    *,
    messages: list,
    chat_model: str,
    session_files: list | None,
    project_memory: str | None,
    session_summary: str,
    pinned_context: list | None,
    symbol_context: str | None,
    file_content: str | None,
    web_search_enabled: bool,
    user_id: str,
    session_id: str | None,
    gates: dict[str, Any] | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Return {system_prompt, all_messages, flags} matching run_chat_stream assembly."""
    from services.pipeline.prompts import CHAT_PERSONA
    from services.pipeline.chat_stream import _ask_plan_build_tool_instructions
    from services.pipeline.common import parser
    from database import get_setting

    gates = gates or evaluate_ask_plan_gates(
        chat_model=chat_model,
        messages=messages,
        session_files=session_files,
        user_id=user_id,
        session_id=session_id,
        web_search_enabled=web_search_enabled,
    )

    _ask_plan_has_files = gates["ask_plan_has_files"]
    _ask_plan_tools_enabled = gates["ask_plan_tools_enabled"]
    _local_tool_turn = gates["local_tool_turn"]
    _local_tools = gates["local_tools"]
    _other_tools = (
        _ask_plan_has_files or gates["gh_nat_enabled"] or gates["aws_connected"]
        or gates["oa_search_enabled"] or gates["ask_plan_mcp"] or gates["repo_tools"]
        or gates["local_tools"] or gates["process_tools"]
        or gates["ask_plan_sheet_enabled"] or gates["browser_agent_tools"]
        or gates.get("screenshot_app_tools") or gates.get("deploy_watch_tools")
    )

    system_parts = [CHAT_PERSONA]
    # Tool-capable Ollama turns get run_local from the tool loop. Telling the
    # model it cannot run commands contradicts that list. Cloud turns are unchanged:
    # local_tool_turn is only set for Ollama.
    if not _local_tools and not _local_tool_turn:
        system_parts.append(
            "You cannot run commands in this mode. If the user needs tests run, tell them to switch to Edit."
        )

    if project_memory:
        system_parts.append(f"\n## Project Conventions & Memory\n{project_memory}")

    if session_summary and session_summary.strip():
        system_parts.append(
            "\n## EARLIER CONVERSATION (compacted)\n" + session_summary.strip()
        )

    if pinned_context:
        for pin in pinned_context:
            system_parts.append(
                f"\n## Pinned Context: {pin.get('label', pin.get('file_path', ''))}\n```\n{pin.get('content', '')}\n```"
            )

    symbol_maps_by_name: dict = {}
    file_content_lookup: dict = {}
    if (_ask_plan_has_files and _ask_plan_tools_enabled) or (
        _local_tool_turn and _ask_plan_has_files
    ):
        for sf in session_files or []:
            fname = sf.get("filename", "") or ""
            content = sf.get("content", "") or ""
            if not fname:
                continue
            file_content_lookup[fname] = content
            try:
                symbol_maps_by_name[fname] = (parser.parse(content, fname), sf)
            except Exception:
                symbol_maps_by_name[fname] = (None, sf)
        _idx_lines = [
            f"- {fn} ({len((c or '').splitlines())} lines)"
            for fn, c in file_content_lookup.items()
        ]
        system_parts.append(
            "\n## Session Files (index only)\n" + "\n".join(_idx_lines)
        )
    elif gates.get("ask_plan_is_ollama") and not _local_tool_turn:
        # Non-tool Ollama has no read_file tool. _other_tools is true whenever
        # files exist, which used to skip the preview and send no file text.
        from services.offline.offline_pipeline import ask_file_block as _ask_file_block
        _block = _ask_file_block(session_files, file_content)
        if _block:
            system_parts.append("\n" + _block)
    elif not _other_tools and file_content and not _local_tool_turn:
        lines = file_content.splitlines()
        preview = "\n".join(lines[:300])
        if len(lines) > 300:
            preview += f"\n... [{len(lines) - 300} more lines not shown]"
        system_parts.append(
            f"\nActive file content (first 300 lines):\n```\n{preview}\n```"
        )

    if _ask_plan_tools_enabled:
        system_parts.append(_ask_plan_build_tool_instructions(
            has_files=_ask_plan_has_files,
            gh_enabled=gates["gh_nat_enabled"],
            gh_known_repos=gates["gh_known_repos"],
            max_rounds=gates["max_rounds"],
            aws_enabled=gates["aws_connected"],
            websearch_enabled=gates["ask_plan_websearch"],
            mcp_guidance=gates["ask_plan_mcp_guidance"],
            working_branch=gates["gh_session_target"],
            repo_enabled=gates["repo_tools"],
            git_enabled=gates["git_tools"],
            local_enabled=gates["local_tools"],
            process_enabled=gates["process_tools"],
            sheet_enabled=gates["ask_plan_sheet_enabled"],
            browser_agent_enabled=gates["browser_agent_tools"],
            screenshot_app_enabled=bool(gates.get("screenshot_app_tools")),
            plans_enabled=gates["plans_tools"],
            deploy_watch_enabled=bool(gates.get("deploy_watch_tools")),
        ))

    # Research-off hint (same as chat_stream)
    try:
        from services.research_intent import (
            message_requests_web_research as _asks_research,
            research_off_hint as _research_off_hint,
        )
        _ask_plan_research_on = bool(web_search_enabled) or (
            str(get_setting("web_search_enabled", "false")).lower() == "true"
        )
        from services.pipeline.chat_stream import _ask_plan_last_user_text
        _ask_user_text = _ask_plan_last_user_text(messages)
        _research_hint = ""
        if not _ask_plan_research_on and _asks_research(_ask_user_text):
            from services.openai_web_search import research_offered as _research_offered
            _research_hint = _research_off_hint(
                _ask_user_text,
                flag_on=False,
                offered=_research_offered(chat_model, user_id),
                is_agent_task=False,
            )
    except Exception:
        _research_hint = ""
    if _research_hint:
        system_parts.append("\n" + _research_hint)

    try:
        from services.openai_web_search import web_search_on_block as _ws_on_block_fn
        from services.pipeline.model_caps import _is_claude_model
        from services.grok_provider import _is_grok_model
        _legacy_ws = str(get_setting("web_search_enabled", "false")).lower() == "true"
        if _is_claude_model(chat_model) and (bool(web_search_enabled) or _legacy_ws):
            _ws_provider = "claude"
        elif _is_grok_model(chat_model) and gates["oa_search_enabled"]:
            _ws_provider = "grok"
        elif gates["ask_plan_websearch"]:
            _ws_provider = "gpt"
        else:
            _ws_provider = ""
        _ws_on_block = _ws_on_block_fn(_ws_provider)
    except Exception:
        _ws_on_block = ""
    if _ws_on_block:
        system_parts.append("\n" + _ws_on_block)

    if symbol_context:
        system_parts.append(f"\nFocused symbol context:\n```\n{symbol_context}\n```")

    try:
        from services.domain_guides import domain_guides_block as _domain_guides_block
        from services.pipeline.chat_stream import _ask_plan_last_user_text as _dg_last_user
        _dg_msg = _dg_last_user(messages)
        _dg_paths = [
            (sf.get("filename") or "")
            for sf in (session_files or [])
            if isinstance(sf, dict)
        ]
        _domain_block = _domain_guides_block(message=_dg_msg, paths=_dg_paths)
        if _domain_block:
            system_parts.append("\n" + _domain_block)
    except Exception:
        pass

    try:
        from services.change_ledger import ledger_system_block
        _ledger = ledger_system_block(session_id or "", plan_build=False, agent_task=False, can_act=False)
        if _ledger:
            system_parts.append(_ledger)
    except Exception:
        pass

    system_prompt = "\n".join(system_parts)
    all_messages = [{"role": "system", "content": system_prompt}] + list(messages or [])
    if mode == 'ask' and not gates['ask_plan_is_ollama'] and all_messages[-1].get('role') == 'user':
        from services.plan_artifact import with_saved_plan_reference
        last = all_messages[-1]
        if isinstance(last.get('content'), str):
            all_messages[-1] = {**last, 'content': with_saved_plan_reference(
                last['content'], session_id, user_id)}

    return {
        "system_prompt": system_prompt,
        "all_messages": all_messages,
        "gates": gates,
        "file_content_lookup": file_content_lookup,
        "symbol_maps_by_name": symbol_maps_by_name,
    }


def compose_ask_plan_count_payload(
    *,
    draft: str,
    mode: str,
    chat_model: str,
    conversation_history: list,
    session_files: list,
    project_memory: str | None,
    session_summary: str,
    web_search_enabled: bool,
    user_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Build the first-request count payload for Ask/Plan (draft not yet inserted)."""
    from routers.chat import _build_mode_history, _mode_directive
    from services.prompt_cache import claude_system_blocks, claude_cache_control
    from services.pipeline.model_caps import (
        _get_thinking_kwargs,
        _get_effort_kwargs,
        _is_claude_model,
        _is_gpt_model,
    )
    from services.grok_provider import _is_grok_model

    history = list(conversation_history or [])
    # Mirror smart_stream: draft is appended after load (not yet in DB).
    history.append({"role": "user", "content": draft})
    messages = _build_mode_history(history)

    directive = ""
    try:
        directive = _mode_directive(mode) or ""
    except Exception:
        directive = ""
    if directive and messages and messages[-1].get("role") == "user":
        last = messages[-1]
        content = last.get("content") or ""
        messages[-1] = {**last, "content": f"{directive}\n\n{content}"}

    built = build_ask_plan_system_and_messages(
        mode=mode,
        messages=messages,
        chat_model=chat_model,
        session_files=session_files,
        project_memory=project_memory,
        session_summary=session_summary or "",
        pinned_context=None,
        symbol_context=None,
        file_content=None,
        web_search_enabled=web_search_enabled,
        user_id=user_id,
        session_id=session_id,
    )
    gates = built["gates"]
    all_messages = built["all_messages"]
    sys_text = built["system_prompt"]

    result: dict[str, Any] = {
        "provider": (
            "claude" if _is_claude_model(chat_model)
            else "openai" if _is_gpt_model(chat_model)
            else "grok" if _is_grok_model(chat_model)
            else "unknown"
        ),
        "gates": gates,
        "all_messages": all_messages,
        "available": True,
        "reason": "",
    }

    if gates["ask_plan_is_ollama"]:
        result["available"] = False
        result["reason"] = "offline"
        result["hidden"] = True
        return result

    if _is_grok_model(chat_model):
        result["available"] = False
        result["reason"] = "grok_no_full_request_counter"
        return result

    if gates['ask_plan_tools_enabled'] or gates['claude_web_search']:
        from services.lookup_budget import budget_note, with_budget, boundary, DEADLINE_S
        limit = gates['max_rounds']
        all_messages = with_budget(all_messages, budget_note(
            0, limit, 0, DEADLINE_S, boundary(0, limit, 0, DEADLINE_S)))
    if _is_claude_model(chat_model):
        _claude_msgs = [m for m in all_messages if m.get("role") != "system"]
        tools = None
        if gates["claude_web_search"]:
            from services.claude_web_search import build_web_search_tool
            tools = [build_web_search_tool()]
        kwargs: dict[str, Any] = {
            "model": chat_model,
            "system": claude_system_blocks(sys_text or "You are a helpful assistant."),
            "messages": _claude_msgs,
            "cache_control": claude_cache_control(),
        }
        kwargs.update(_get_thinking_kwargs(chat_model, 8000))
        kwargs.update(_get_effort_kwargs(chat_model))
        if tools:
            kwargs["tools"] = tools
        result["claude_kwargs"] = kwargs
        return result

    if _is_gpt_model(chat_model):
        result["openai_messages"] = all_messages
        result["openai_tools"] = None  # first-request tools vary; count messages first
        return result

    result["available"] = False
    result["reason"] = "unsupported_model"
    return result
