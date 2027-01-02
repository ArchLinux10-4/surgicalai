"""services.pipeline.chat_stream: moved verbatim from services/pipeline.py (see scripts/refactor/split_pipeline.py)."""

import os as _os
import asyncio
import json
import re
import time
from database import get_setting
from services.claude_web_search import (
    ClaudeWebSearchStreamTracker as _ClaudeWebSearchStreamTracker,
    build_web_search_tool as _build_claude_web_search_tool,
)
from services.grok_ask_plan_native import run_grok_ask_plan_native_stream as _grok_run_ask_plan_native_stream
from services.ask_plan_empty import empty_answer_text as _ask_plan_empty_answer
from services.cli_approval import approval_wait_s as _approval_wait_s
from services.tool_markup import (
    close_dangling_tags,
    has_malformed_tool_markup,
    strip_dangling_markup,
)
from services.grok_provider import (
    _is_grok_model,
    get_grok_client,
)
from services.grok_retry import (
    grok_api_error_fields as _grok_api_error_fields,
    grok_chat_create_with_billing_guard as _grok_chat_create_with_billing_guard,
)
from services.prompt_cache import (
    claude_cache_control,
    claude_system_blocks,
)
from typing import Optional
from .common import (
    AsyncAnthropic,
    HAS_GOOGLE_GENAI,
    _DEFAULT_ARCH_MODEL,
    _dlog,
    _google_genai,
    _google_types,
    _sse_line,
    parser,
)
from .file_context import (
    _resolve_search_multifile,
)
from .file_requests import (
    _parse_filereq_content,
    _parse_history_content,
    _parse_search_content,
    _parse_sheet_content,
    file_not_found_message,
    resolve_chat_file,
)
from .llm_calls import (
    _chat_create,
    _friendly_error,
    _gemini_metered,
    _get_anthropic_key,
    _get_client,
    _get_client_for_model,
    _get_gemini_key,
    _iter_openai_stream_chunks,
    _ollama_chat,
    _record_ollama_stream_usage,
    _should_use_ollama,
)
from .model_caps import (
    _get_effort_kwargs,
    _get_thinking_kwargs,
    _is_claude_model,
    _is_gemini_model,
    _is_gpt_model,
    _max_output_tokens,
    _supports_thinking,
)
from .prompts import (
    CHAT_PERSONA,
)

# DEPRECATED: Use run_chat_stream() instead. This sync version is kept for backward compat only.
def run_chat(
    messages: list,
    file_content: Optional[str] = None,
    symbol_context: Optional[str] = None,
    model: Optional[str] = None,
    pinned_context: Optional[list] = None,
    project_memory: Optional[str] = None,
    user_id: str = ""
) -> str:
    """
    Standard chat (non-surgical). Uses configured model.
    Streams response and returns full text.
    DEPRECATED: prefer run_chat_stream() for all new callers.
    """
    chat_model = model or get_setting("architect_model", _DEFAULT_ARCH_MODEL)

    system_parts = [CHAT_PERSONA]

    # Inject project memory
    if project_memory:
        system_parts.append(f"\n## Project Conventions & Memory\n{project_memory}")

    # Inject pinned context
    if pinned_context:
        for pin in pinned_context:
            system_parts.append(f"\n## Pinned Context: {pin.get('label', pin.get('file_path', ''))}\n```\n{pin.get('content', '')}\n```")

    if file_content:
        lines = file_content.splitlines()
        preview = "\n".join(lines[:300])
        if len(lines) > 300:
            preview += f"\n... [{len(lines) - 300} more lines not shown]"
        system_parts.append(f"\nActive file content (first 300 lines):\n```\n{preview}\n```")

    if symbol_context:
        system_parts.append(f"\nFocused symbol context:\n```\n{symbol_context}\n```")

    system_prompt = "\n".join(system_parts)
    all_messages = [{"role": "system", "content": system_prompt}] + messages

    if _should_use_ollama(chat_model):
        return _ollama_chat(all_messages, chat_model)

    # NOTE (Grok): `chat_model` is user-selectable (`model or
    # get_setting("architect_model", ...)`), so an unguarded
    # `_get_client(user_id)` here would send a `grok-*` selection to
    # api.openai.com with the wrong key/model. Route Grok to xAI's endpoint;
    # GPT behaviour is byte-identical (same client, same call, same kwargs).
    if _is_grok_model(chat_model):
        _dlog("run_chat_grok_client", model=chat_model, user_id=user_id)
        client = get_grok_client(user_id, dlog=_dlog)
    else:
        client = _get_client(user_id)
    response = _chat_create(client,
        model=chat_model,
        messages=all_messages,
        temperature=float(get_setting("temperature_architect", "0.0")),
        stream=False
    )

    return response.choices[0].message.content


# Ask/Plan is READ-ONLY by design — it can look at the connected GitHub
# repo the same way Edit mode can, but it must never write. push_files and
# push_session_file are deliberately left OFF the tool list; even if the
# model ignores that and emits one anyway, run_chat_stream blocks it in
# code before execute_github_request is ever called (belt-and-suspenders,
# not just a prompt request).
_ASK_PLAN_GH_WRITE_TOOLS = frozenset({"push_files", "push_session_file"})


def _ask_plan_last_user_text(messages: list) -> str:
    for _um in reversed(messages or []):
        if not isinstance(_um, dict) or _um.get("role") != "user":
            continue
        _uc = _um.get("content")
        if isinstance(_uc, str):
            return _uc
        if isinstance(_uc, list):
            return " ".join(
                p.get("text", "") for p in _uc
                if isinstance(p, dict) and isinstance(p.get("text"), str)
            )
    return ""


def _session_offers_sheet_tools(session_files, user_text: str) -> bool:
    try:
        from services.datalab.config import datalab_enabled, is_spreadsheet
        if not datalab_enabled():
            return False
        _has_sheet = any(
            is_spreadsheet(
                str(sf.get("filename") or ""),
                str(sf.get("file_type") or ""),
            )
            or str(sf.get("file_type") or "").lower() in ("csv", "excel")
            for sf in (session_files or [])
            if isinstance(sf, dict)
        )
        _mentions = bool(re.search(
            r"\b(spreadsheet|csv|xlsx|xlsm|excel|workbook)\b",
            user_text or "",
            re.IGNORECASE,
        ))
        return _has_sheet or _mentions
    except Exception:
        return False


def _gh_prompt_bits(known_repos, working_branch=None) -> str:
    """Ask/Plan GitHub instructions, generated from the shared tool catalogue."""
    from services.github_tool_spec import render_selection_table, render_tool_list
    repos = [r for r in (known_repos or []) if isinstance(r, str) and "/" in r]
    if repos:
        owner, repo = repos[0].split("/", 1)
        known = (
            "KNOWN REPOS (use these exactly as owner/repo, most recent first): "
            + ", ".join(repos)
            + "\n"
        )
        if len(repos) == 1:
            known += f"Default repo: {repos[0]} (you may omit owner and repo).\n"
    else:
        owner, repo = "OWNER", "<repo name>"
        from services.github_natural_tag import LOOKUP_BEFORE_ANSWER
        known = LOOKUP_BEFORE_ANSWER + "\n"
    example = (
        '{"tool": "list_prs", "args": {"owner": "%s", "repo": "%s", "state": "all", "limit": 5}}'
        % (owner, repo)
    )
    branch_line = ""
    if working_branch:
        from services.github_natural_tag import working_branch_line as _working_branch_line
        branch_line = _working_branch_line(working_branch)
    prefix = (branch_line + "\n") if branch_line else ""
    return (
        prefix
        + known
        + "Which tool:\n"
        + render_selection_table()
        + "\n\nTools:\n"
        + render_tool_list(known_repo=repos[0] if len(repos) == 1 else None, include_write=False)
        + "\n\n<github_request>"
        + example
        + "</github_request>\n"
        + "ONE tag, then stop. If the result says TRUNCATED, call read_file again "
        + "with the start_line it gives you. If a result is an error, follow it "
        + "instead of repeating the call.\n"
    )


def _ask_plan_build_tool_instructions(
    *, has_files: bool, gh_enabled: bool, gh_known_repos: list, max_rounds: int,
    aws_enabled: bool = False, websearch_enabled: bool = False,
    mcp_guidance: str = "",
    working_branch=None,
    repo_enabled: bool = False,
    git_enabled: bool = False,
    local_enabled: bool = False,
    process_enabled: bool = False,
    sheet_enabled: bool = False,
    browser_agent_enabled: bool = False,
    screenshot_app_enabled: bool = False,
    plans_enabled: bool = False,
    deploy_watch_enabled: bool = False,
) -> str:
    """
    Composes the Ask/Plan tool-instructions system-prompt block from
    whichever tags are actually usable this turn: <search_request>/
    <file_request>/<history_request> require attached session_files,
    <github_request> requires a connected + verified GitHub installation.
    Built dynamically (rather than one fixed string covering both) so the
    model is only ever told about tags it can actually use — including the
    has_files=False, gh_enabled=True combination (GitHub connected, no file
    attached) that the previous fixed-string version could never describe
    correctly, since it was only ever reached when has_files was True.
    Only called when at least one of has_files/gh_enabled is True (see
    _ask_plan_tools_enabled gate in run_chat_stream) — never emits an
    empty/no-op tools block.

    <history_request> (all-modes rollout, additive): gated on has_files —
    `session_files` is loaded as ALL files ever attached to this session
    (see chat.py: `SELECT ... FROM session_files WHERE session_id = ?`), so
    has_files=True is already the correct signal that this session may have
    file-version history worth offering the tool for. Reuses
    search_file_version_history() verbatim (same function Agent mode's
    handler calls) — degrades gracefully when a file has no history yet, so
    advertising it unconditionally whenever has_files is True carries no new
    failure mode.
    """
    from services.work_notes import GUIDANCE as _work_note_guidance
    parts = ["## Tools available in this conversation", _work_note_guidance]
    tag_blocks: list = []

    if has_files:
        from services.agent_tool_spec import (
            file_blurb as _file_blurb,
            history_text as _history_text,
            limits_block as _limits_block,
            search_blurb as _search_blurb,
        )
        parts.append(
            "The file index above is names/sizes only — you have NOT been "
            "shown file contents. Do NOT guess about code you have not seen."
        )
        parts.append(_limits_block("tag", max_rounds))
        tag_blocks.append(_search_blurb("tag"))
        tag_blocks.append(_file_blurb("tag"))
        tag_blocks.append(_history_text("tag"))

    if sheet_enabled:
        from services.agent_tool_spec import sheet_text as _sheet_text
        tag_blocks.append(
            _sheet_text("tag")
            + "\nIn Ask/Plan mode only inspect and query are available — "
            "switch to Agent/Edit to transform, edit, or create."
        )

    if gh_enabled:
        tag_blocks.append(
            "You can read the connected GitHub repository (read-only in "
            "this mode — you cannot push, commit, or edit files here).\n\n"
            + _gh_prompt_bits(gh_known_repos, working_branch)
            + "\nIf the user wants an actual code change made or pushed, tell "
            "them to switch to Agent/Edit mode — this mode can only look, "
            "not write."
        )

    if aws_enabled:
        from services.aws_cli import aws_agent_guidance
        tag_blocks.append(aws_agent_guidance())

    if git_enabled:
        from services.agent_tool_spec import git_cli_text as _git_cli_text
        tag_blocks.append(_git_cli_text("tag"))

    if local_enabled:
        from services.agent_tool_spec import local_text as _local_text
        tag_blocks.append(_local_text("tag", process_offered=bool(process_enabled)))

    if process_enabled:
        from services.agent_tool_spec import process_text as _process_text
        tag_blocks.append(_process_text("tag"))

    if browser_agent_enabled:
        from services.browser_agent.spec import browser_text as _ba_text
        tag_blocks.append(_ba_text("tag", "ask"))

    if screenshot_app_enabled:
        from services.app_capture.spec import screenshot_app_text as _sa_text
        tag_blocks.append(_sa_text("tag"))

    if websearch_enabled:
        tag_blocks.append(
            '<web_search_request>{"query": "what to look up", "reason": "why"}'
            "</web_search_request>\n"
            "Live web search is available. This tag searches the public internet. "
            "It is not a code edit. <search_request> only searches attached files. "
            "Put only the question in query. Do not include code, file names, or secrets."
        )

    if mcp_guidance:
        tag_blocks.append(mcp_guidance)

    if repo_enabled:
        from services.agent_tool_spec import repo_text as _repo_text
        tag_blocks.append(_repo_text("tag"))

    if plans_enabled:
        from services.agent_tool_spec import plans_text as _plans_text
        tag_blocks.append(_plans_text("tag"))

    if deploy_watch_enabled:
        from services.deploy_watch.spec import deploy_watch_text as _dw_text
        tag_blocks.append(_dw_text("tag"))

    from services.agent_tool_spec import scope_block as _scope_block
    _scope = _scope_block(
        session_files=has_files, repo=repo_enabled, github=gh_enabled,
        web=websearch_enabled, git=git_enabled, local=local_enabled,
        process=process_enabled, form="tag",
    )
    if _scope:
        parts.append(_scope)
    parts.append("\n\n".join(tag_blocks))
    parts.append(
        "Emit ONLY ONE tag at a time, then STOP your response immediately — "
        "the results will be returned to you and you may continue. You may "
        f"use these tags across multiple turns of this exchange (up to "
        f"{max_rounds} rounds) before giving your final answer in plain "
        "prose (no tags in your final answer)."
    )
    if gh_enabled or repo_enabled:
        from services.github_natural_tag import LOOKUP_BEFORE_ANSWER
        parts.append(LOOKUP_BEFORE_ANSWER)
    return "\n" + "\n\n".join(parts) + "\n"


def _ask_plan_strip_tool_tags(text: str) -> str:
    """Scrub raw <search_request>/<file_request>/<github_request>/
    <history_request> markup before it can ever reach the user — shared by
    every model backend."""
    text = re.sub(r'<search_request>.*?</search_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<file_request>.*?</file_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<github_request>.*?</github_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<history_request>.*?</history_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<aws_cli>.*?</aws_cli>', '', text, flags=re.DOTALL)
    text = re.sub(r'<git_cli>.*?</git_cli>', '', text, flags=re.DOTALL)
    text = re.sub(r'<local_cli>.*?</local_cli>', '', text, flags=re.DOTALL)
    text = re.sub(r'<process_cli>.*?</process_cli>', '', text, flags=re.DOTALL)
    text = re.sub(r'<browser_cli>.*?</browser_cli>', '', text, flags=re.DOTALL)
    text = re.sub(r'<screenshot_app>.*?</screenshot_app>', '', text, flags=re.DOTALL)
    text = re.sub(r'<web_search_request>.*?</web_search_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<mcp_request>.*?</mcp_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<repo_request>.*?</repo_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<sheet_request>.*?</sheet_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<plans_request>.*?</plans_request>', '', text, flags=re.DOTALL)
    text = re.sub(r'<deploy_watch>.*?</deploy_watch>', '', text, flags=re.DOTALL)
    text = re.sub(r'<resolve_change>.*?</resolve_change>', '', text, flags=re.DOTALL)
    text = re.sub(r'<changes_request>.*?</changes_request>', '', text, flags=re.DOTALL)
    return text.strip()


_ASK_PLAN_MALFORMED_NUDGE = (
    "Your last message contained a tool call that was not closed correctly, so "
    "nothing ran. A tool call is exactly one tag with the JSON inside, for "
    'example <repo_request>{"tool":"git_status"}</repo_request>, and nothing '
    "after it. Send the call again, or write your final answer with no tool tags."
)


# Claude only. Ask/Plan gives Claude its repo/file/git tools as text tags, and the
# only native tool in the request is Anthropic's web_search. With that one native
# tool present Claude sometimes (a) calls tools by name that were never declared,
# which arrives as tool_use blocks with no text, or (b) calls web_search with a
# dummy query ("placeholder", "noop") just to keep going.
_CLAUDE_TAG_TOOLS_NOTE = (
    "How tools work here: every tool except web_search is a text tag you write "
    "in your reply, such as <repo_request>{\"tool\":\"search_repo\",...}</repo_request>. "
    "They are not native tool calls, so never call them by name. "
    "web_search is the only native tool. Use it only when the user's question "
    "needs current information from the public web, and give it a real query "
    "taken from the question. Never call it as a placeholder, a test, or a way "
    "to keep going. To read or search the repository, use the tags."
)
_CLAUDE_UNDECLARED_TOOL_RESULT = (
    "That is not a native tool, so nothing ran. Write the call as a text tag in "
    'your reply instead, for example <repo_request>{"tool":"search_repo",...}'
    "</repo_request>, or write your final answer with no tool call."
)


def _claude_undeclared_tool_results(content) -> list:
    """tool_result blocks answering every client-side tool_use in a Claude reply.

    Only ever used for tool_use blocks the request never declared. Server tool
    blocks (web_search) are not included; Anthropic already answered those.
    """
    out = []
    for b in (content or []):
        if getattr(b, "type", "") == "tool_use":
            out.append({
                "type": "tool_result",
                "tool_use_id": getattr(b, "id", ""),
                "content": _CLAUDE_UNDECLARED_TOOL_RESULT,
                "is_error": True,
            })
    return out


def _ask_plan_execute_tool_round(
    *, sr_match, fr_match, gr_match, hr_match=None, aws_match=None, rr_match=None,
    sheet_match=None,
    plans_match=None,
    symbol_maps_by_name, file_content_lookup, user_id, session_id, tool_round,
    known_repos=None, gh_seen=None, activity=None, requested_images=None,
):
    """
    Executes whichever tag(s) the model emitted this round, reusing the
    exact same _resolve_search_multifile / _parse_filereq_content /
    _parse_search_content / execute_github_request / _parse_history_content /
    search_file_version_history helpers Edit/Agent mode's agent loop already
    relies on. Shared by the Claude native loop and the OpenAI-compatible
    (GPT/Gemini) loop so a future fix to search/file/GitHub/history tool
    behavior only has to be made once.
    `hr_match` (all-modes rollout, additive, default None so every existing
    caller/test that omits it is unaffected) mirrors sr_match/fr_match/
    gr_match's `.group(1)`-bearing contract — including grok_ask_plan_native.py's
    duck-typed `_FakeMatch`, so the Grok native path can reuse this
    unmodified too.
    Returns the list of result strings to feed back to the model.
    """
    from services.github_natural_tag import (
        parse_github_request, execute_github_request, shape_github_result,
    )
    from services.github_context_tools import gh_error
    from services.repo_tools import session_repo as _session_repo_for_filereq

    tool_parts = []
    try:
        _repo_open_ask_plan = _session_repo_for_filereq(session_id) is not None
    except Exception:
        _repo_open_ask_plan = False

    def _finish(kind, before):
        if activity is None:
            return
        activity.finish(kind, "\n\n".join(tool_parts[before:]))

    if sr_match:
        _before = len(tool_parts)
        sr_data = _parse_search_content(sr_match.group(1))
        sr_terms = sr_data.get("terms", []) if isinstance(sr_data, dict) else []
        if sr_terms:
            sr_result = _resolve_search_multifile(sr_terms, symbol_maps_by_name, file_content_lookup)
            tool_parts.append(f"Search results for {sr_terms}:\n{sr_result}")
            _dlog("ask_plan_search_executed", session_id=session_id, user_id=user_id,
                  tool_round=tool_round, terms=sr_terms, result_chars=len(sr_result))
        _finish("search", _before)
    if fr_match:
        _before = len(tool_parts)
        fr_names = _parse_filereq_content(fr_match.group(1))
        for fr_fn in fr_names[:5]:
            from services.ask_file_images import image_payload
            fr_fn, fr_content, fr_cands = resolve_chat_file(fr_fn, file_content_lookup, for_vision=True)
            sf = symbol_maps_by_name.get(fr_fn, (None, None))[1] or {}
            if fr_content and image_payload(fr_content, sf):
                if len(fr_cands) > 1:
                    tool_parts.append(f'Ambiguous image name; request an exact path: {fr_cands[:5]}')
                elif requested_images is None:
                    tool_parts.append(f'FILE: {fr_fn} (image unavailable in this mode)')
                else:
                    tool_parts.append(requested_images.request(fr_fn, fr_content))
            elif fr_content:
                tool_parts.append(f"FILE: {fr_fn} ({len(fr_content.splitlines())} lines)\n```\n{fr_content}\n```")
            else:
                tool_parts.append(
                    file_not_found_message(fr_fn, fr_cands, _repo_open_ask_plan))
        _dlog("ask_plan_file_fetched", session_id=session_id, user_id=user_id,
              tool_round=tool_round, requested=fr_names[:5])
        _finish("file", _before)
    if gr_match:
        _before = len(tool_parts)
        gr_parsed = parse_github_request(
            gr_match.group(1), dlog=_dlog, known_repos=known_repos)
        if not gr_parsed:
            tool_parts.append(gh_error(
                "bad_json",
                reason="the body was not valid JSON",
                example=json.dumps(
                    {"tool": "list_prs", "args": {"owner": "acme", "repo": "app", "state": "all"}},
                    separators=(",", ":"),
                ),
            ))
        elif gr_parsed.get("_error"):
            tool_parts.append(gr_parsed["_error"])
        elif gr_parsed.get("tool") in _ASK_PLAN_GH_WRITE_TOOLS:
            _dlog("ask_plan_github_write_blocked", session_id=session_id,
                  user_id=user_id, tool_round=tool_round,
                  tool=gr_parsed.get("tool"))
            tool_parts.append(
                f"'{gr_parsed.get('tool')}' is not available in this mode — "
                "Ask/Plan is read-only. Tell the user to switch to Agent/Edit "
                "mode to make and push that change.")
        else:
            _gh_args = gr_parsed.get("args") if isinstance(gr_parsed.get("args"), dict) else {}
            _gh_sig = (
                gr_parsed.get("tool"),
                json.dumps(_gh_args, sort_keys=True, default=str),
            )
            _seen = gh_seen if isinstance(gh_seen, dict) else None
            if _seen is not None and _gh_sig in _seen:
                tool_parts.append(
                    f"You already have this result above (round {_seen[_gh_sig]}). "
                    "Use it to answer, or request something different."
                )
                _dlog("ask_plan_github_repeat_skipped", session_id=session_id,
                      user_id=user_id, tool_round=tool_round, tool=gr_parsed.get("tool"))
            else:
                gr_result = execute_github_request(
                    gr_parsed, user_id, dlog=_dlog, session_id=session_id,
                    known_repos=known_repos,
                )
                if _seen is not None:
                    _seen[_gh_sig] = tool_round
                from services.limits import GITHUB_READ_MAX_CHARS as _gh_read_cap
                tool_parts.append(
                    f"GitHub {gr_parsed.get('tool')} result:\n"
                    f"{shape_github_result(str(gr_result), _gh_read_cap)}"
                )
                _dlog("ask_plan_github_executed", session_id=session_id, user_id=user_id,
                      tool_round=tool_round, tool=gr_parsed.get("tool"),
                      result_chars=len(gr_result))
        _finish("github", _before)
    if hr_match:
        _before = len(tool_parts)
        # All-modes rollout: same handler shape as Agent mode's <history_request>
        # branch in natural_conversation_pipeline (agent_history_* dlog names
        # mirrored here as ask_plan_history_* so both paths are distinguishable
        # in an exported log, but easy to find via the shared "history" substring).
        from routers.session_files import search_file_version_history
        _hd = _parse_history_content(hr_match.group(1))
        if not _hd:
            _dlog("ask_plan_history_parse_failed", session_id=session_id,
                  user_id=user_id, tool_round=tool_round,
                  raw_preview=hr_match.group(1)[:200])
            tool_parts.append(
                "Your <history_request> was not valid JSON (needs at least "
                '{"filename": "..."}). Optional: "view" (list or diff), '
                '"version" (a number, first, or last), "compare_to" (a version '
                "number), and \"query\". Emit a corrected <history_request>, "
                "or answer with what you already know.")
        else:
            _hr_fn = _hd.get("filename", "")
            _hr_query = _hd.get("query")
            _dlog("ask_plan_history_requested", session_id=session_id,
                  user_id=user_id, tool_round=tool_round,
                  filename=_hr_fn, query=_hr_query, view=_hd.get("view"),
                  version=_hd.get("version"))
            try:
                _hr_result = search_file_version_history(
                    session_id, _hr_fn, query=_hr_query, dlog=_dlog,
                    view=_hd.get("view"), version=_hd.get("version"),
                    compare_to=_hd.get("compare_to"))
                if _hr_result.get("found"):
                    _hr_body = ("\n\n".join(_hr_result["matches"])
                                if "matches" in _hr_result
                                else _hr_result.get("content", ""))
                else:
                    _hr_body = _hr_result.get("message", "No history found.")
                tool_parts.append(_hr_body)
                _dlog("ask_plan_history_executed", session_id=session_id,
                      user_id=user_id, tool_round=tool_round,
                      filename=_hr_fn, found=bool(_hr_result.get("found")),
                      result_chars=len(_hr_body))
            except Exception as _hr_err:
                _dlog("ask_plan_history_error", session_id=session_id,
                      user_id=user_id, tool_round=tool_round,
                      filename=_hr_fn, error=str(_hr_err)[:300])
                tool_parts.append(
                    f"Could not search file history for '{_hr_fn}': "
                    f"{str(_hr_err)[:150]}")
        _finish("history", _before)
    if rr_match:
        _before = len(tool_parts)
        from services.repo_tools import parse_repo_request, execute_repo_tool
        parsed = parse_repo_request(rr_match.group(1))
        if not parsed:
            tool_parts.append(
                'The <repo_request> body was not valid JSON. Use {"tool":"git_status"}.'
            )
        else:
            tool_parts.append(execute_repo_tool(
                session_id, user_id, parsed, content_lookup=file_content_lookup,
            ))
            _dlog("ask_plan_repo_executed", session_id=session_id, user_id=user_id,
                  tool_round=tool_round, tool=(parsed.get("tool") if isinstance(parsed, dict) else ""))
        _finish("repo", _before)
    if plans_match:
        _before = len(tool_parts)
        import json as _json
        try:
            _pd = _json.loads(plans_match.group(1) or "{}")
        except Exception:
            _pd = None
        if not isinstance(_pd, dict):
            tool_parts.append(
                'Your <plans_request> was not valid JSON. Use {"action":"search","query":"words"} '
                'or {"action":"read","plan_id":"..."}.'
            )
        else:
            from services.plan_search import execute_plans_request
            tool_parts.append(execute_plans_request(user_id or "", _pd))
        _finish("plans", _before)
    if sheet_match:
        _before = len(tool_parts)
        _sd = _parse_sheet_content(sheet_match.group(1))
        if isinstance(_sd, dict) and "_invalid" in _sd:
            tool_parts.append(
                "Your <sheet_request> was not valid JSON. Split into smaller calls: "
                'inspect first. Example: {"action":"inspect","file":"data.xlsx"}'
            )
            _dlog("ask_plan_sheet_parse_failed", session_id=session_id,
                  user_id=user_id, tool_round=tool_round)
        else:
            from services.sheet_tools import run_sheet_action, SheetToolError
            try:
                _sheet_body = run_sheet_action(
                    session_id or "", _sd if isinstance(_sd, dict) else {},
                    read_only=True,
                )
                tool_parts.append(_sheet_body)
                _dlog("ask_plan_sheet_executed", session_id=session_id,
                      user_id=user_id, tool_round=tool_round,
                      action=str((_sd or {}).get("action")),
                      result_chars=len(_sheet_body))
            except SheetToolError as _sh_err:
                tool_parts.append(str(_sh_err))
                _dlog("ask_plan_sheet_blocked", session_id=session_id,
                      user_id=user_id, tool_round=tool_round,
                      error=str(_sh_err)[:200])
            except Exception as _sh_err:
                tool_parts.append(f"Sheet request failed: {str(_sh_err)[:200]}")
                _dlog("ask_plan_sheet_error", session_id=session_id,
                      user_id=user_id, tool_round=tool_round,
                      error=str(_sh_err)[:300])
        _finish("sheet", _before)
    # AWS is not run here. Ask/Plan loops call resolve_aws_call, which
    # applies the read-only gate, the three-command stop, and file capture.
    # Git is not run here. Ask/Plan loops call resolve_git_call, which
    # applies the read-only gate and the three-command stop.
    # The local Mac tool is not run here. Ask/Plan loops call resolve_local_call,
    # which applies the read-only gate and the three-command stop.
    return tool_parts


async def run_chat_stream(
    messages: list,
    file_content: Optional[str] = None,
    symbol_context: Optional[str] = None,
    model: Optional[str] = None,
    pinned_context: Optional[list] = None,
    project_memory: Optional[str] = None,
    user_id: str = "",
    session_id: Optional[str] = None,
    session_files: Optional[list] = None,
    mode: Optional[str] = None,
    web_search_enabled: bool = False,
    client_inbox=None,
    steer_inbox=None,
    session_summary: str = "",
    research_budget=None,
):
    """
    Streaming version of run_chat. Yields SSE chunks.

    ``mode`` (optional, additive): "ask" or "plan" when this call originates
    from the chat.py Ask/Plan branch; None for plain /api/chat/stream calls.
    Purely a label — every existing caller that omits it keeps working
    unchanged. Only consumed by the Grok-native Ask/Plan tool loop below (to
    pick the right ASK/PLAN wording in its reinforcement text); Claude/GPT/
    Gemini behavior does not depend on it at all.
    Used by the /api/chat/stream endpoint and by the Ask/Plan mode branch.

    ``web_search_enabled`` (optional, additive): per-message opt-in for
    Claude's native web-search tool, mirroring the Edit/Agent "Research"
    checkbox (`run_natural_pipeline_stream`'s ``web_search_enabled`` param —
    see chat.py's `web_search_research_session_{session_id}` setting, read
    fresh per turn). Only consumed when ``mode in ("ask", "plan")`` — see the
    Claude branch below. Kept OR'd with the legacy global `web_search_enabled`
    Settings toggle (not replaced) so any user who already turned that on
    keeps working exactly as before; this param only ADDS a second, per-
    message way to opt in, matching the nicer Edit/Agent UX. Defaults to
    False so every existing caller that omits it (the plain /api/chat/stream
    endpoint, and any test that doesn't pass it) is byte-for-byte unaffected.

    `session_files` (optional): when provided, this enables the
    <search_request>/<file_request> tag tools the Edit pipeline already has
    (proven pattern, reused verbatim) so Ask/Plan can inspect real code
    instead of only seeing a 300-line preview of one file.

    GitHub read access (<github_request>, same as Edit mode) is enabled
    independently of `session_files` — a user asking "what's in my repo?"
    in Ask/Plan mode should not need to attach a file first. This mirrors
    Edit mode, where GitHub access never depended on file attachments.
    FIX (2026-08-01): previously the entire tool loop — including GitHub —
    was gated on `bool(session_files)`, so Ask/Plan got zero search/GitHub
    tools whenever no file was attached, for every model (Grok, GPT,
    Claude alike). Confirmed via production debug log
    surgical_debug_05b9699e.jsonl: `ask_plan_tools_enabled` never fired for
    mode=ask/mode=plan turns with no attached files, while mode=edit turns
    in the same session showed full `gh_known_repos` /
    `natural_github_tag_registered` / `agent_loop_start(github_enabled=True)`
    activity. When neither files nor GitHub are available, the loop stays
    off so legacy live-token streaming (byte-identical to before) is kept —
    zero regression risk to existing working paths.
    """
    chat_model = model or get_setting("architect_model", _DEFAULT_ARCH_MODEL)
    _model_used = chat_model
    # Claude-only web research sources for this turn (empty for every other
    # provider/path — see the `_is_claude_model` branch below). Surfaced on
    # the final `done` event so chat.py can persist a Sources list next to
    # the message, the same way it already persists the `model` tag.
    _web_search_sources_final: list = []
    _ask_plan_has_files = bool(session_files)
    _ask_plan_is_ollama = _should_use_ollama(chat_model)
    _local_tool_turn = False
    if _ask_plan_is_ollama:
        from services.offline.ollama_models import tools_supported
        from services.offline.offline_client import resolve_offline_model
        _local_tool_turn = tools_supported(resolve_offline_model())

    # ── GitHub read access for Ask/Plan (additive, flag-gated) ──────────
    # Checked BEFORE _ask_plan_tools_enabled is decided (not nested inside
    # it) so GitHub availability alone can turn the tool loop on, even with
    # zero session_files attached. Reuses the exact same
    # natural_github_availability/get_known_repos/execute_github_request
    # helpers the Edit pipeline already relies on — no new GitHub logic.
    # Read-only in this mode: push_files and push_session_file are blocked
    # in code below even if requested.
    _gh_nat_enabled = False
    _gh_nat_installs: list = []
    _gh_known_repos: list = []
    _gh_session_target = None
    _ask_plan_gh_seen: dict = {}
    if not _ask_plan_is_ollama:
        try:
            from services.github_natural_tag import (
                natural_github_availability, parse_github_request,
                execute_github_request, get_known_repos,
                get_session_target, merge_target_first,
            )
            _gh_nat_enabled, _gh_nat_installs = natural_github_availability(
                user_id, dlog=_dlog)
            if _gh_nat_enabled:
                _gh_known_repos = get_known_repos(user_id, session_id, dlog=_dlog)
                _gh_session_target = get_session_target(session_id)
                _gh_known_repos = merge_target_first(_gh_known_repos, _gh_session_target)
        except Exception as _gh_nat_err:
            _gh_nat_enabled = False
            _dlog("ask_plan_github_setup_error", session_id=session_id,
                  user_id=user_id, error=str(_gh_nat_err))

    _aws_connected = False
    try:
        from services.aws_cli import aws_connected as _aws_connected_fn
        _aws_connected = _aws_connected_fn(user_id)
    except Exception:
        _aws_connected = False

    # Tools (search/file tag loop) are enabled for every cloud backend
    # (Claude native tool-round loop below, GPT/Gemini share one
    # OpenAI-compatible tool-round loop) as soon as EITHER attached files
    # OR a connected GitHub repo give the model something real to look at.
    # Ollama is the only hard exclusion — it runs a fully separate offline
    # streaming path (see _should_use_ollama branch below) that never
    # reaches this tag protocol either way, in Edit mode or here. If
    # neither files nor GitHub are available, the loop stays off so the
    # legacy live-token streaming path (byte-identical to before this fix)
    # still runs for plain chat with nothing to search.
    # GPT and Grok can search the web when Research is on. This alone is
    # enough to enter the tool loop, so a question with no files still searches.
    # Gemini and Ollama are excluded by model_uses_openai_web_search.
    _oa_search_enabled = False
    _oa_search_client = None
    try:
        from services.openai_web_search import (
            model_uses_openai_web_search as _oa_model_ok,
            search_available as _oa_search_available,
        )
        if web_search_enabled and _oa_model_ok(chat_model) and not _ask_plan_is_ollama:
            _oa_search_enabled = bool(_oa_search_available(user_id))
        if _oa_search_enabled:
            _oa_search_client = _get_client(user_id)
    except Exception as _oa_gate_err:
        _oa_search_enabled = False
        _oa_search_client = None
        _dlog("openai_web_search_gate_error", session_id=session_id,
              user_id=user_id, error=str(_oa_gate_err)[:200])
    _ask_plan_websearch = _oa_search_enabled and not _is_grok_model(chat_model)
    _dlog("openai_web_search_gate", session_id=session_id, user_id=user_id,
          model=chat_model, requested=web_search_enabled,
          enabled=_oa_search_enabled, tag_tool=_ask_plan_websearch)
    _ask_plan_mcp = False
    _ask_plan_mcp_guidance = ""
    try:
        from services.mcp_client import (
            mcp_offered as _mcp_offered,
            prompt_catalog as _mcp_catalog,
        )
        if not _ask_plan_is_ollama and _mcp_offered(user_id):
            _ask_plan_mcp = True
            if not _is_grok_model(chat_model):
                _ask_plan_mcp_guidance = _mcp_catalog(user_id, native=False)
    except Exception as _mcp_gate_err:
        _ask_plan_mcp = False
        _ask_plan_mcp_guidance = ""
        _dlog("mcp_gate_error", session_id=session_id, user_id=user_id,
              error=str(_mcp_gate_err)[:200])
    _repo_ctx = None
    if not _ask_plan_is_ollama:
        try:
            from services.repo_tools import session_repo as _session_repo
            _repo_ctx = _session_repo(session_id)
        except Exception as _repo_gate_err:
            _repo_ctx = None
            _dlog("ask_plan_repo_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_repo_gate_err)[:200])
    _repo_tools = _repo_ctx is not None
    _git_tools = False
    if _repo_tools:
        try:
            from services.git_cli import git_agent_tools_enabled as _git_on
            _git_tools = bool(_git_on())
        except Exception as _git_gate_err:
            _git_tools = False
            _dlog("ask_plan_git_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_git_gate_err)[:200])
    _local_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.local_exec import local_available as _local_on
            _local_tools = bool(_local_on(user_id))
        except Exception as _local_gate_err:
            _local_tools = False
            _dlog("ask_plan_local_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_local_gate_err)[:200])
    _browser_agent_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.browser_agent.gate import browser_agent_available as _ba_on
            _browser_agent_tools = bool(_ba_on(user_id, chat_model))
        except Exception as _ba_gate_err:
            _browser_agent_tools = False
            _dlog("ask_plan_browser_agent_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_ba_gate_err)[:200])
    _screenshot_app_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.app_capture.gate import screenshot_app_available as _sa_on
            _screenshot_app_tools = bool(_sa_on(user_id, chat_model))
        except Exception as _sa_gate_err:
            _screenshot_app_tools = False
            _dlog("ask_plan_screenshot_app_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_sa_gate_err)[:200])
    _deploy_watch_tools = False
    if not _ask_plan_is_ollama:
        try:
            from services.deploy_watch.gate import deploy_watch_available as _dw_on
            _deploy_watch_tools = bool(_dw_on(user_id, chat_model))
        except Exception as _dw_gate_err:
            _deploy_watch_tools = False
            _dlog("ask_plan_deploy_watch_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_dw_gate_err)[:200])
    _process_tools = False
    if _repo_tools and not _ask_plan_is_ollama:
        try:
            from services.process_cli import process_agent_tools_enabled as _proc_on
            _process_tools = bool(_proc_on())
        except Exception as _proc_gate_err:
            _process_tools = False
            _dlog("ask_plan_process_gate_error", session_id=session_id, user_id=user_id,
                  error=str(_proc_gate_err)[:200])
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
        (_other_tools or _plans_tools)
        and not _ask_plan_is_ollama
    )
    try:
        from services.local_exec import local_gate_report as _ask_local_report
        _ask_local = _ask_local_report()
    except Exception:
        _ask_local = {}
    _dlog("ask_plan_tools_gate_evaluated", session_id=session_id, user_id=user_id,
          local_report=_ask_local,
          model=chat_model, has_files=_ask_plan_has_files,
          github_enabled=_gh_nat_enabled, is_ollama=_ask_plan_is_ollama,
          tools_enabled=_ask_plan_tools_enabled, repo_enabled=_repo_tools)
    from services.lookup_budget import max_lookups, boundary, instruction, INCOMPLETE, budget_note, with_budget
    _research = research_budget if research_budget is not None else {}
    _ASK_PLAN_MAX_ROUNDS = _research.setdefault('limit', max_lookups())
    _lookup_state = {}
    _dlog('ask_plan_max_rounds_configured', session_id=session_id, user_id=user_id,
          model=chat_model, max_rounds=_ASK_PLAN_MAX_ROUNDS, synthesis_reserved=True)
    # Wall-clock backstop, same purpose/value as Edit mode's
    # STREAMING_PHASE_DEADLINE_S (services/pipeline.py ~14430/14898). Separate
    # local constant — does NOT touch or share state with Edit mode's
    # PIPELINE_DEADLINE_S / STREAMING_PHASE_DEADLINE_S governors.
    from services.lookup_budget import DEADLINE_S as _ASK_PLAN_DEADLINE_S
    _ask_plan_t0 = _research.setdefault('started', time.time())

    # Shared Ask/Plan system+message assembly (also used by the context-usage meter).
    from services.context_usage.compose_ask_plan import build_ask_plan_system_and_messages
    from services.pipeline.model_caps import _is_gpt_model as _is_gpt_model_cu
    _ask_plan_gates = {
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
        "claude_web_search": False,  # unused by system assembly
        "is_claude": _is_claude_model(chat_model),
        "is_gpt": _is_gpt_model_cu(chat_model),
        "is_grok": _is_grok_model(chat_model),
        "max_rounds": _ASK_PLAN_MAX_ROUNDS,
    }
    _ask_plan_built = build_ask_plan_system_and_messages(
        mode=mode,
        messages=messages,
        chat_model=chat_model,
        session_files=session_files,
        project_memory=project_memory,
        session_summary=session_summary or "",
        pinned_context=pinned_context,
        symbol_context=symbol_context,
        file_content=file_content,
        web_search_enabled=web_search_enabled,
        user_id=user_id,
        session_id=session_id,
        gates=_ask_plan_gates,
    )
    system_prompt = _ask_plan_built["system_prompt"]
    all_messages = _ask_plan_built["all_messages"]
    symbol_maps_by_name = _ask_plan_built["symbol_maps_by_name"]
    file_content_lookup = _ask_plan_built["file_content_lookup"]
    from services.ask_file_images import RequestedImages
    _file_images = RequestedImages()
    if _ask_plan_tools_enabled:
        _dlog("ask_plan_tools_enabled", session_id=session_id, user_id=user_id,
              model=chat_model, num_files=len(file_content_lookup),
              github_enabled=_gh_nat_enabled, known_repos=_gh_known_repos)

    try:
        def sse(obj):
            return _sse_line(obj)

        if _local_tool_turn:
            from services.offline.offline_tools import run_local_tool_loop
            async for _loc_chunk in run_local_tool_loop(
                mode="plan" if mode == "plan" else "ask",
                messages=all_messages,
                session_files=session_files or [],
                session_id=session_id or "",
                user_id=user_id or "",
                dlog=_dlog,
            ):
                yield _loc_chunk
        elif _ask_plan_tools_enabled and (_is_grok_model(chat_model) or _is_gpt_model(chat_model)):
            # Native tools for Grok and GPT. Both narrate an XML tag instead of
            # emitting one (session dff697c8: gpt-6-luna said "I can check" and
            # stopped). Gemini and Claude stay on the tag loop below.
            _grok_ask_plan_effective_mode = (mode or "ask").strip().lower()
            if _grok_ask_plan_effective_mode not in ("ask", "plan"):
                _grok_ask_plan_effective_mode = "ask"
            _dlog(
                "run_chat_stream_grok_ask_plan_native" if _is_grok_model(chat_model)
                else "run_chat_stream_gpt_ask_plan_native",
                session_id=session_id, model=chat_model, user_id=user_id,
                mode=_grok_ask_plan_effective_mode,
            )
            _grok_client = _get_client_for_model(chat_model, user_id, session_id=session_id)

            if _is_gpt_model(chat_model):
                def _plan_chat_create(_client, model, messages, **_kwargs):
                    return _chat_create(
                        _client, model, messages,
                        session_id=session_id or "", **_kwargs,
                    )
            else:
                def _plan_chat_create(_client, model, messages, **_kwargs):
                    return _grok_chat_create_with_billing_guard(
                        _client, model=model, messages=messages,
                        dlog=_dlog, session_id=session_id or "", user_id=user_id or "",
                        **_kwargs,
                    )

            async for _gchunk in _grok_run_ask_plan_native_stream(
                client=_grok_client,
                chat_model=chat_model,
                all_messages=all_messages,
                mode=_grok_ask_plan_effective_mode,
                gh_nat_enabled=_gh_nat_enabled,
                gh_known_repos=_gh_known_repos,
                # All-modes rollout: same has_files gate as the Claude/GPT/
                # Gemini tag loop above (_ask_plan_build_tool_instructions) —
                # not is_agent_task, this is Ask/Plan, not Edit/Agent.
                history_enabled=_ask_plan_has_files,
                aws_enabled=_aws_connected,
                websearch_enabled=_oa_search_enabled,
                mcp_enabled=_ask_plan_mcp,
                repo_enabled=_repo_tools,
                git_enabled=_git_tools,
                local_enabled=_local_tools,
                process_enabled=_process_tools,
                sheet_enabled=_ask_plan_sheet_enabled,
                plans_enabled=_plans_tools,
                browser_agent_enabled=_browser_agent_tools,
                screenshot_app_enabled=_screenshot_app_tools,
                deploy_watch_enabled=_deploy_watch_tools,
                openai_client=_oa_search_client,
                web_search_sources=_web_search_sources_final,
                client_inbox=client_inbox,
                steer_inbox=steer_inbox,
                symbol_maps_by_name=symbol_maps_by_name,
                file_content_lookup=file_content_lookup,
                execute_tool_round_fn=_ask_plan_execute_tool_round,
                requested_images=_file_images,
                chat_create_fn=_plan_chat_create,
                iter_chunks_fn=_iter_openai_stream_chunks,
                max_rounds=_ASK_PLAN_MAX_ROUNDS,
                deadline_s=_ASK_PLAN_DEADLINE_S, lookup_state=_lookup_state,
                research_budget=_research,
                session_id=session_id, user_id=user_id, dlog=_dlog,
            ):
                yield _gchunk
        elif _ask_plan_tools_enabled and not _is_claude_model(chat_model):
            # ── GPT / Gemini shared tool loop ──
            # Same <search_request>/<file_request>/<github_request> tag
            # protocol as the Claude branch below, routed through the one
            # OpenAI-compatible client Edit mode already uses for both
            # GPT and Gemini (_get_client_for_model). Buffered per round
            # (never streamed live) because a tag can split across
            # chunks and must never leak raw markup to the user.
            _oai_client = _get_client_for_model(chat_model, user_id, session_id=session_id)
            _oai_msgs = list(all_messages)
            _cg_base_len = len(_oai_msgs)
            _tool_round = _research.get('used', 0)
            _ask_plan_malformed_retries = 0
            _aws_calls = 0
            _git_calls = 0
            _local_calls = 0
            _browser_agent_calls = 0
            _screenshot_app_calls = 0
            _pending_vision_b64 = None
            _process_calls = 0
            _deploy_watch_calls = 0
            _mcp_calls = 0
            _oa_budget = None
            if _ask_plan_websearch:
                from services.openai_web_search import SearchBudget as _OaSearchBudget
                _oa_budget = _OaSearchBudget()
            if steer_inbox is not None:
                yield sse({"type": "steer_ready"})
            from services.tool_activity import ToolTracker as _ToolTracker
            _ask_tracker = _ToolTracker(agent=chat_model, dlog=_dlog)
            while True:
                _ask_tracker.introduce()
                if _tool_round > 0 and steer_inbox is not None:
                    from services.steering import apply_steer_at_boundary as _apply_steer
                    _oai_msgs, _steer_evs = _apply_steer(
                        _oai_msgs, steer_inbox, session_id or "")
                    for _sev in _steer_evs:
                        yield sse(_sev)
                _elapsed = time.time() - _ask_plan_t0 - _approval_wait_s(client_inbox)
                _closing = boundary(_tool_round, _ASK_PLAN_MAX_ROUNDS, _elapsed, _ASK_PLAN_DEADLINE_S)
                if _closing == 'expired':
                    _lookup_state['lookup_end'] = 'incomplete'
                    yield sse({'type': 'token', 'content': INCOMPLETE})
                    break
                if _closing:
                    _lookup_state['lookup_end'] = _closing
                    _oai_msgs.append({'role': 'user', 'content': instruction(mode)})
                    _dlog('ask_plan_synthesis', session_id=session_id, user_id=user_id,
                          tool_round=_tool_round, reason=_closing, elapsed_s=round(_elapsed, 1))
                    yield sse({'type': 'progress', 'content':
                               f'Finishing from {_tool_round} lookup rounds · checking evidence and gaps…'})
                from services.context_guard import fit_messages as _cg_fit
                _note = budget_note(_tool_round, _ASK_PLAN_MAX_ROUNDS, _elapsed,
                                    _ASK_PLAN_DEADLINE_S, _closing)
                _cg = _cg_fit(
                    _oai_msgs, model=chat_model, base_len=_cg_base_len,
                    extra_chars=len(_note) + 32, max_output=_max_output_tokens(chat_model),
                    result_marker=None, stub_suffix="",
                    where="ask_plan_openai", dlog=_dlog,
                    session_id=session_id or "", user_id=user_id or "")
                if _cg.acted:
                    _oai_msgs = _cg.messages
                    yield sse({"type": "progress",
                               "content": f"Freed ~{max(1, _cg.freed_tokens // 1000)}k tokens of old tool output to stay within the context window"})
                if _cg.hard_stop:
                    _lookup_state["lookup_end"] = "incomplete"
                    _dlog("context_guard_hard_stop", session_id=session_id, user_id=user_id,
                          where="ask_plan_openai", est_tokens=_cg.est_after, hard=_cg.hard)
                    yield sse({"type": "token", "content":
                               "I gathered a lot of material and reached the model's context limit before finishing. Ask about one specific part and I'll go deeper."})
                    break
                _dlog("run_chat_stream_openai_compat", model=chat_model, user_id=user_id,
                      session_id=session_id, tool_round=_tool_round,
                      tools_enabled=_ask_plan_tools_enabled)
                _oai_stream = _chat_create(
                    _oai_client, model=chat_model, messages=with_budget(
                        _oai_msgs, _note, nudge=_ASK_PLAN_MALFORMED_NUDGE),
                    temperature=float(get_setting("temperature_architect", "0.0")),
                    stream=True,
                    session_id=session_id or "",
                )
                _round_text = ""
                for _chunk in _iter_openai_stream_chunks(_oai_stream, model=chat_model,
                                                          session_id=session_id, user_id=user_id):
                    _delta = _chunk.choices[0].delta
                    if _delta.content:
                        _round_text += _delta.content

                _round_text, _n_fixed = close_dangling_tags(_round_text)
                if _n_fixed:
                    _dlog("ask_plan_dangling_tag_repaired", session_id=session_id,
                          user_id=user_id, model=chat_model, tool_round=_tool_round,
                          count=_n_fixed, web_search_enabled=_ask_plan_websearch)
                _sr_match = re.search(r'<search_request>\s*(.*?)\s*</search_request>', _round_text, re.DOTALL)
                _fr_match = re.search(r'<file_request>\s*(.*?)\s*</file_request>', _round_text, re.DOTALL)
                _gr_match = (
                    re.search(r'<github_request>\s*(.*?)\s*</github_request>', _round_text, re.DOTALL)
                    if _gh_nat_enabled else None
                )
                _rr_match = (
                    re.search(r'<repo_request>\s*(.*?)\s*</repo_request>', _round_text, re.DOTALL)
                    if _repo_tools else None
                )
                # All-modes rollout: gated on _ask_plan_has_files, same condition
                # search/file use above — see _ask_plan_build_tool_instructions.
                _hr_match = (
                    re.search(r'<history_request>\s*(.*?)\s*</history_request>', _round_text, re.DOTALL)
                    if _ask_plan_has_files else None
                )
                _aws_match = (
                    re.search(r'<aws_cli>\s*(.*?)\s*</aws_cli>', _round_text, re.DOTALL)
                    if _aws_connected else None
                )
                _git_match = (
                    re.search(r'<git_cli>\s*(.*?)\s*</git_cli>', _round_text, re.DOTALL)
                    if _git_tools else None
                )
                _local_match = (
                    re.search(r'<local_cli>\s*(.*?)\s*</local_cli>', _round_text, re.DOTALL)
                    if _local_tools else None
                )
                _browser_match = (
                    re.search(r'<browser_cli>\s*(.*?)\s*</browser_cli>', _round_text, re.DOTALL)
                    if _browser_agent_tools else None
                )
                _screenshot_match = (
                    re.search(r'<screenshot_app>\s*(.*?)\s*</screenshot_app>', _round_text, re.DOTALL)
                    if _screenshot_app_tools else None
                )
                _process_match = (
                    re.search(r'<process_cli>\s*(.*?)\s*</process_cli>', _round_text, re.DOTALL)
                    if _process_tools else None
                )
                _deploy_match = (
                    re.search(r'<deploy_watch>\s*(.*?)\s*</deploy_watch>', _round_text, re.DOTALL)
                    if _deploy_watch_tools else None
                )
                _wr_match = (
                    re.search(
                        r'<web_search_request>\s*(.*?)\s*</web_search_request>',
                        _round_text, re.DOTALL)
                    if _ask_plan_websearch else None
                )
                _mcp_match = (
                    re.search(
                        r'<mcp_request>\s*(.*?)\s*</mcp_request>',
                        _round_text, re.DOTALL)
                    if _ask_plan_mcp else None
                )
                _sheet_match = (
                    re.search(r'<sheet_request>\s*(.*?)\s*</sheet_request>', _round_text, re.DOTALL)
                    if _ask_plan_sheet_enabled else None
                )
                _plans_match = (
                    re.search(r'<plans_request>\s*(.*?)\s*</plans_request>', _round_text, re.DOTALL)
                    if _plans_tools else None
                )

                _ask_plan_elapsed = time.time() - _ask_plan_t0 - _approval_wait_s(client_inbox)
                _ask_plan_no_more_tools = (
                    not _sr_match and not _fr_match and not _gr_match and not _rr_match
                    and not _hr_match and not _aws_match and not _git_match and not _local_match
                    and not _process_match and not _wr_match
                    and not _mcp_match and not _sheet_match and not _plans_match and not _browser_match
                    and not _screenshot_match and not _deploy_match
                )
                _ask_plan_round_cap_hit = bool(_closing)
                _ask_plan_deadline_hit = _ask_plan_elapsed >= _ASK_PLAN_DEADLINE_S
                if ((_closing or _ask_plan_deadline_hit) and
                        (not _ask_plan_no_more_tools or not _round_text.strip()
                         or has_malformed_tool_markup(_round_text))):
                    _lookup_state['lookup_end'] = 'incomplete'
                    yield sse({'type': 'token', 'content': INCOMPLETE})
                    break
                if (_ask_plan_no_more_tools
                        and not _ask_plan_round_cap_hit
                        and not _ask_plan_deadline_hit
                        and _ask_plan_malformed_retries < 2
                        and has_malformed_tool_markup(_round_text)):
                    _ask_plan_malformed_retries += 1
                    _dlog("ask_plan_malformed_tool_markup", session_id=session_id,
                          user_id=user_id, model=chat_model, tool_round=_tool_round,
                          attempt=_ask_plan_malformed_retries,
                          web_search_enabled=_ask_plan_websearch,
                          tail=_round_text[-160:])
                    _oai_msgs.append({
                        "role": "assistant",
                        "content": strip_dangling_markup(_round_text) or "(tool call not sent)",
                    })
                    _oai_msgs.append({"role": "user", "content": _ASK_PLAN_MALFORMED_NUDGE})
                    continue
                if _ask_plan_no_more_tools or _ask_plan_round_cap_hit or _ask_plan_deadline_hit:
                    _clean_text = _ask_plan_strip_tool_tags(_round_text) if (_sr_match or _fr_match or _gr_match or _rr_match or _hr_match or _aws_match or _git_match or _local_match or _process_match or _wr_match or _mcp_match or _sheet_match or _plans_match or _browser_match or _screenshot_match or _deploy_match) else _round_text
                    if not _clean_text.strip():
                        _clean_text = _ask_plan_empty_answer()
                    _clean_text = strip_dangling_markup(_clean_text) or _clean_text
                    yield sse({"type": "token", "content": _clean_text})
                    _ask_plan_reason = (
                        "model_finished" if _ask_plan_no_more_tools
                        else "budget_exhausted_deadline" if _ask_plan_deadline_hit
                        else "budget_exhausted_rounds"
                    )
                    _dlog("ask_plan_tool_final_answer", session_id=session_id, user_id=user_id,
                          tool_round=_tool_round, chars=len(_clean_text), reason=_ask_plan_reason,
                          elapsed_s=round(_ask_plan_elapsed, 1))
                    break

                _ask_tracker.introduce(_round_text, tagged=True)
                _tool_parts = None
                _pending_vision_b64 = None
                if _git_match:
                    from services.git_cli import resolve_git_call as _resolve_git
                    _git_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("git", (_git_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _git_ev in _resolve_git(
                        (_git_match.group(1) or "").strip(),
                        mode or "ask",
                        _git_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _git_ev.get("type") == "git_done":
                            _git_done = _git_ev
                        else:
                            _o = _ask_tracker.observe(_git_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_git_ev)
                    if _git_done.get("counted"):
                        _git_calls += 1
                    _git_note = _git_done.get("note") or ""
                    _end = _ask_tracker.end(_git_note)
                    if _end:
                        yield sse(_end)
                    if _git_done.get("stop"):
                        from services.git_cli import render_git_outcome as _render_git_outcome
                        _git_block = _render_git_outcome([_git_done])
                        if _git_block:
                            yield sse({"type": "token", "content": "\n\n" + _git_block})
                        break
                    _tool_parts = [_git_note]
                elif _aws_match:
                    from services.aws_cli import resolve_aws_call as _resolve_aws, split_intent as _split_aws_intent
                    _aws_intent, _proposed = _split_aws_intent((_aws_match.group(1) or "").strip())
                    _aws_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("aws", (_aws_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _aws_ev in _resolve_aws(
                        _proposed,
                        _aws_intent,
                        mode or "ask",
                        _aws_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _aws_ev.get("type") == "aws_done":
                            _aws_done = _aws_ev
                        else:
                            _o = _ask_tracker.observe(_aws_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_aws_ev)
                    if _aws_done.get("counted"):
                        _aws_calls += 1
                    _tool_parts = [_aws_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _local_match:
                    from services.local_exec import resolve_local_call as _resolve_local
                    _local_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("local", (_local_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _local_ev in _resolve_local(
                        (_local_match.group(1) or "").strip(),
                        mode or "ask",
                        _local_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                        session_files=session_files,
                        content_lookup=file_content_lookup,
                    ):
                        if _local_ev.get("type") == "local_done":
                            _local_done = _local_ev
                        else:
                            _o = _ask_tracker.observe(_local_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_local_ev)
                    if _local_done.get("counted"):
                        _local_calls += 1
                    if _local_done.get("staged"):
                        from services.local_exec import index_staged
                        index_staged(_local_done, symbol_maps_by_name)
                        yield sse({"type": "session_files_refresh"})
                    _tool_parts = [_local_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _browser_match:
                    from services.browser_agent.grammar import parse_body as _ba_parse
                    from services.browser_agent.runner import run_browser_call as _run_browser
                    _ba_data = _ba_parse(_browser_match.group(1) or "")
                    _ba_done = {"note": ""}
                    _ev = _ask_tracker.start("browser_agent", _ba_data, turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _ba_ev in _run_browser(
                        _ba_data, mode or "ask", _browser_agent_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _ba_ev.get("type") == "browser_done":
                            _ba_done = _ba_ev
                        else:
                            _o = _ask_tracker.observe(_ba_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_ba_ev)
                    _browser_agent_calls += 1
                    _tool_parts = [_ba_done.get("note") or "Browser call returned nothing."]
                    if _ba_done.get("image_jpeg_b64"):
                        _pending_vision_b64 = _ba_done["image_jpeg_b64"]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _screenshot_match:
                    from services.app_capture.runner import run_app_capture_call as _run_sa
                    _sa_done = {"note": ""}
                    _ev = _ask_tracker.start("app_capture", {}, turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _sa_ev in _run_sa(
                        {}, mode or "ask", _screenshot_app_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                        model=chat_model,
                    ):
                        if _sa_ev.get("type") == "app_capture_done":
                            _sa_done = _sa_ev
                        else:
                            _o = _ask_tracker.observe(_sa_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_sa_ev)
                    _screenshot_app_calls += 1
                    _tool_parts = [_sa_done.get("note") or "Screenshot returned nothing."]
                    if _sa_done.get("image_jpeg_b64"):
                        _pending_vision_b64 = _sa_done["image_jpeg_b64"]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _process_match:
                    from services.process_cli import resolve_process_call as _resolve_process
                    _proc_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("process", (_process_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _proc_ev in _resolve_process(
                        (_process_match.group(1) or "").strip(),
                        mode or "ask",
                        _process_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                    ):
                        if _proc_ev.get("type") == "process_done":
                            _proc_done = _proc_ev
                        else:
                            _o = _ask_tracker.observe(_proc_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_proc_ev)
                    if _proc_done.get("counted"):
                        _process_calls += 1
                    _tool_parts = [_proc_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _wr_match:
                    import asyncio as _ws_asyncio
                    from services.openai_web_search import (
                        INVALID_NOTE as _ws_invalid,
                        feedback_text as _ws_feedback,
                        merge_sources as _ws_merge,
                        parse_web_search_request as _parse_ws,
                        perform_search as _ws_perform,
                        sse_events as _ws_events,
                    )
                    _ev = _ask_tracker.start("web", (_wr_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    _ws_parsed = _parse_ws(_wr_match.group(1) or "")
                    if not _ws_parsed:
                        _tool_parts = [_ws_invalid]
                    else:
                        _ws_query = _ws_parsed["query"]
                        if _oa_budget is None:
                            _ws_status, _ws_note = ("disabled", "Web search is not available.")
                        else:
                            _ws_status, _ws_note = _oa_budget.check(_ws_query)
                        if _ws_status != "ok":
                            _dlog("ask_plan_web_search_skipped",
                                  session_id=session_id, user_id=user_id,
                                  status=_ws_status, query=_ws_query[:200])
                            _tool_parts = [_ws_note or "Web search was not run."]
                        else:
                            _dlog("ask_plan_web_search_requested",
                                  session_id=session_id, user_id=user_id,
                                  query=_ws_query[:200])
                            _dlog("web_search_emitted", session_id=session_id,
                                  user_id=user_id, provider="gpt", mode="ask_plan")
                            for _ws_ev in _ws_events(_ws_query, {"sources": [], "error": None})[:2]:
                                yield sse(_ws_ev)
                            try:
                                _ws_result = await _ws_asyncio.to_thread(
                                    _ws_perform, _oai_client, _ws_query, _oa_budget)
                            except Exception as _ws_err:
                                _ws_result = {
                                    "text": "", "queries": [], "sources": [],
                                    "error": str(_ws_err)[:200],
                                }
                                if _oa_budget is not None:
                                    _oa_budget.record(False, _ws_query)
                                _dlog("ask_plan_web_search_error",
                                      session_id=session_id, user_id=user_id,
                                      error=str(_ws_err)[:200])
                            for _ws_ev in _ws_events(_ws_query, _ws_result)[2:]:
                                yield sse(_ws_ev)
                            _web_search_sources_final = _ws_merge(
                                _web_search_sources_final, _ws_result.get("sources") or [])
                            _dlog("ask_plan_web_search_done",
                                  session_id=session_id, user_id=user_id,
                                  query=_ws_query[:200],
                                  source_count=len(_ws_result.get("sources") or []),
                                  error=(_ws_result.get("error") or "")[:200])
                            _tool_parts = [_ws_feedback(_ws_query, _ws_result)]
                    _end = _ask_tracker.end("\n".join(_tool_parts or []))
                    if _end:
                        yield sse(_end)
                elif _deploy_match:
                    from services.deploy_watch.runner import resolve_deploy_watch_call as _resolve_deploy
                    _dw_done = {"note": "", "counted": False}
                    _ev = _ask_tracker.start("deploy_watch", (_deploy_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _dw_ev in _resolve_deploy(
                        (_deploy_match.group(1) or "").strip(),
                        mode or "ask",
                        _deploy_watch_calls,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _dw_ev.get("type") == "deploy_watch_done":
                            _dw_done = _dw_ev
                        else:
                            _o = _ask_tracker.observe(_dw_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_dw_ev)
                    if _dw_done.get("counted"):
                        _deploy_watch_calls += 1
                    _tool_parts = [_dw_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _mcp_match:
                    from services.mcp_client import resolve_mcp_call as _resolve_mcp
                    _mcp_done = {"note": "", "counted": False}
                    _ev = _ask_tracker.start("mcp", (_mcp_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _mcp_ev in _resolve_mcp(
                        (_mcp_match.group(1) or "").strip(),
                        user_id=user_id,
                        client_inbox=client_inbox,
                        calls_so_far=_mcp_calls,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _mcp_ev.get("type") == "mcp_done":
                            _mcp_done = _mcp_ev
                        else:
                            _o = _ask_tracker.observe(_mcp_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_mcp_ev)
                    if _mcp_done.get("counted"):
                        _mcp_calls += 1
                    _tool_parts = [_mcp_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                else:
                    yield sse({"type": "progress", "content": "🔍 Looking at the code…"})
                if _tool_parts is None:
                    for _ev in _ask_tracker.begin_tags(
                        sr=_sr_match, fr=_fr_match, gr=_gr_match,
                        hr=_hr_match, rr=_rr_match, sh=_sheet_match, pl=_plans_match,
                    ):
                        yield sse(_ev)
                    _tool_parts = await asyncio.to_thread(
                        _ask_plan_execute_tool_round,
                        sr_match=_sr_match, fr_match=_fr_match, gr_match=_gr_match,
                        hr_match=_hr_match, aws_match=None, rr_match=_rr_match,
                        sheet_match=_sheet_match,
                        plans_match=_plans_match,
                        symbol_maps_by_name=symbol_maps_by_name,
                        file_content_lookup=file_content_lookup,
                        user_id=user_id, session_id=session_id, tool_round=_tool_round,
                        known_repos=_gh_known_repos, gh_seen=_ask_plan_gh_seen,
                        activity=_ask_tracker, requested_images=_file_images,
                    )
                    for _ev in _ask_tracker.drain_ends():
                        yield sse(_ev)

                if not _tool_parts:
                    yield sse({"type": "token",
                               "content": strip_dangling_markup(_ask_plan_strip_tool_tags(_round_text))
                               or _ask_plan_empty_answer()})
                    break

                _oai_msgs.append({"role": "assistant", "content": _round_text})
                _tool_text = "\n\n".join(_tool_parts)
                if _image_parts := _file_images.take():
                    _oai_msgs.append({"role": "user", "content": [
                        {"type": "text", "text": _tool_text}, *_image_parts]})
                elif _pending_vision_b64:
                    _oai_msgs.append({"role": "user", "content": [
                        {"type": "text", "text": _tool_text},
                        {"type": "image_url", "image_url": {
                            "url": "data:image/jpeg;base64," + _pending_vision_b64,
                        }},
                    ]})
                    _pending_vision_b64 = None
                else:
                    _oai_msgs.append({"role": "user", "content": _tool_text})
                _tool_round += 1
                _research['used'] = _tool_round
            for _ev in _ask_tracker.close_all():
                yield sse(_ev)
            if steer_inbox is not None:
                yield sse({"type": "steer_closed"})
                from services.steering import flush_unapplied as _flush_steer
                for _uev in _flush_steer(steer_inbox):
                    yield sse(_uev)
        elif _is_gemini_model(chat_model) and HAS_GOOGLE_GENAI and not _ask_plan_is_ollama:
            # ── Gemini streaming with native thinking blocks ──
            gemini_key = _get_gemini_key(user_id)
            gclient = _google_genai.Client(api_key=gemini_key)
            system_text = next((m["content"] for m in all_messages if m["role"] == "system"), "")
            gemini_contents = [
                {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                for m in all_messages if m["role"] != "system"
            ]
            thinking_cfg = None
            if _supports_thinking(chat_model):
                thinking_cfg = _google_types.ThinkingConfig(thinking_budget=10000)
            gcfg = _google_types.GenerateContentConfig(
                system_instruction=system_text or None,
                thinking_config=thinking_cfg,
            )
            in_thinking = False
            async for gchunk in _gemini_metered(await gclient.aio.models.generate_content_stream(
                model=chat_model, contents=gemini_contents, config=gcfg
            ), chat_model):
                for gpart in (gchunk.candidates or [{}])[0].content.parts if (gchunk.candidates and gchunk.candidates[0].content) else []:
                    is_thought = getattr(gpart, "thought", False)
                    if is_thought:
                        if not in_thinking:
                            yield sse({"type": "thinking_start", "content": ""})
                            in_thinking = True
                        if gpart.text:
                            yield sse({"type": "thinking", "content": gpart.text})
                    else:
                        if in_thinking:
                            yield sse({"type": "thinking_end", "content": ""})
                            in_thinking = False
                        if gpart.text:
                            yield f"data: {json.dumps({'type': 'token', 'content': gpart.text})}\n\n"
            if in_thinking:
                yield sse({"type": "thinking_end", "content": ""})
        elif _is_gemini_model(chat_model) and not _ask_plan_is_ollama:
            # Fallback: Gemini via OpenAI-compat (no native thinking)
            gclient_oai = _get_client_for_model(chat_model, user_id, session_id=session_id)
            stream = _chat_create(gclient_oai, model=chat_model, messages=all_messages,
                                  temperature=float(get_setting("temperature_architect", "0.0")), stream=True)
            for chunk in stream:
                delta = chunk.choices[0].delta
                if delta.content:
                    yield f"data: {json.dumps({'type': 'token', 'content': delta.content})}\n\n"
        elif _should_use_ollama(chat_model):
            # Ask/Plan on Ollama. Transport, keep_alive, and sampling live in
            # services.offline. This branch only forwards the same SSE events.
            from services.offline.offline_client import iter_ollama_chat_chunks
            ollama_model = chat_model.replace("ollama:", "") if chat_model.startswith("ollama:") else get_setting("ollama_model", "qwen2.5-coder:7b")
            in_thinking = False
            _last_ollama = None
            async for data in iter_ollama_chat_chunks(all_messages, ollama_model):
                _last_ollama = data
                token = (data.get("message") or {}).get("content", "") or ""
                while token:
                    if not in_thinking:
                        ts = token.find("<think>")
                        if ts != -1:
                            before = token[:ts]
                            if before:
                                yield f"data: {json.dumps({'type': 'token', 'content': before})}\n\n"
                            yield sse({"type": "thinking_start", "content": ""})
                            in_thinking = True
                            token = token[ts + 7:]
                        else:
                            yield f"data: {json.dumps({'type': 'token', 'content': token})}\n\n"
                            token = ""
                    else:
                        te = token.find("</think>")
                        if te != -1:
                            tc = token[:te]
                            if tc:
                                yield sse({"type": "thinking", "content": tc})
                            yield sse({"type": "thinking_end", "content": ""})
                            in_thinking = False
                            token = token[te + 8:]
                        else:
                            yield sse({"type": "thinking", "content": token})
                            token = ""
            if in_thinking:
                yield sse({"type": "thinking_end", "content": ""})
            _record_ollama_stream_usage(_last_ollama, chat_model)
        elif _is_claude_model(chat_model):
            # ── Claude/Anthropic native streaming with thinking blocks ──
            anthropic_key = _get_anthropic_key(user_id)
            aclient = AsyncAnthropic(api_key=anthropic_key)
            # Anthropic API: system is a separate param, messages must not contain role=system
            _sys_text = next((m["content"] for m in all_messages if m["role"] == "system"), "")
            _claude_msgs = [m for m in all_messages if m["role"] != "system"]
            _cg_base_len = len(_claude_msgs)

            # ── Claude-only web research (Ask/Plan mode) ──────────────────
            # New, additive, opt-in via the `web_search_enabled` setting.
            # Anthropic's web_search tool is server-executed: Claude decides
            # when to search, Anthropic runs it, and results/citations stream
            # back as ordinary content blocks in this same `messages.stream()`
            # call — no extra round trip needed from us. See
            # services/claude_web_search.py for the full rationale.
            # FIX (Research checkbox parity): Ask/Plan previously could ONLY
            # get web search via the global, always-on `web_search_enabled`
            # Settings toggle -- there was no per-message way to turn it on
            # for a single turn, unlike Edit/Agent's "Research" checkbox
            # (run_natural_pipeline_stream's web_search_enabled param). OR'd
            # (not replaced) with the legacy global toggle so nobody who
            # already relies on that loses it -- this only adds the second,
            # per-message path the caller (chat.py) now also offers.
            _ws_global_setting = get_setting("web_search_enabled", "false").lower() == "true"
            _web_search_enabled = (
                mode in ("ask", "plan")
                and (web_search_enabled or _ws_global_setting)
            )
            _ws_tracker = (
                _ClaudeWebSearchStreamTracker(session_id=session_id, user_id=user_id)
                if _web_search_enabled else None
            )
            if _web_search_enabled and _ask_plan_tools_enabled:
                _sys_text = (_sys_text + "\n\n" if _sys_text else "") + _CLAUDE_TAG_TOOLS_NOTE
            if _web_search_enabled:
                _dlog("claude_web_search_enabled_for_turn", session_id=session_id,
                      user_id=user_id, model=chat_model, mode=mode,
                      via_per_message_checkbox=bool(web_search_enabled),
                      via_global_setting=_ws_global_setting,
                      checkbox_off_but_search_on=bool(not web_search_enabled and _ws_global_setting))
            _last_user_preview = ""
            for _m in reversed(_claude_msgs):
                if _m.get("role") == "user":
                    _c = _m.get("content")
                    _last_user_preview = (_c if isinstance(_c, str) else str(_c))[:160]
                    break
            _dlog("ask_plan_claude_turn_setup", session_id=session_id, user_id=user_id,
                  model=chat_model, mode=mode, msg_count=len(_claude_msgs),
                  system_chars=len(_sys_text or ""),
                  last_user_chars=len(_last_user_preview),
                  last_user_head=_last_user_preview,
                  gates={k: bool(v) for k, v in _ask_plan_gates.items()
                         if isinstance(v, (bool, int, str, list, dict, type(None)))
                         and k not in ("max_rounds", "gh_known_repos", "gh_session_target")},
                  max_rounds=_ASK_PLAN_MAX_ROUNDS)

            _tool_round = _research.get('used', 0)
            _aws_calls = 0
            _git_calls = 0
            _local_calls = 0
            _browser_agent_calls = 0
            _screenshot_app_calls = 0
            _pending_vision_b64 = None
            _process_calls = 0
            _deploy_watch_calls = 0
            _mcp_calls = 0
            if steer_inbox is not None:
                yield sse({"type": "steer_ready"})
            from services.tool_activity import ToolTracker as _ToolTracker
            _ask_tracker = _ToolTracker(agent=chat_model, dlog=_dlog)
            _ask_plan_empty_retries = 0
            _ask_plan_undeclared_replies = 0
            _ask_plan_malformed_retries = 0
            _ask_plan_low_effort = False
            while True:
                _ask_tracker.introduce()
                if _tool_round > 0 and steer_inbox is not None:
                    from services.steering import apply_steer_at_boundary as _apply_steer
                    _claude_msgs, _steer_evs = _apply_steer(
                        _claude_msgs, steer_inbox, session_id or "")
                    for _sev in _steer_evs:
                        yield sse(_sev)
                _elapsed = time.time() - _ask_plan_t0 - _approval_wait_s(client_inbox)
                _closing = boundary(_tool_round, _ASK_PLAN_MAX_ROUNDS, _elapsed, _ASK_PLAN_DEADLINE_S)
                if _closing == 'expired':
                    _lookup_state['lookup_end'] = 'incomplete'
                    yield sse({'type': 'token', 'content': INCOMPLETE})
                    break
                if _closing:
                    _lookup_state['lookup_end'] = _closing
                    _claude_msgs.append({'role': 'user', 'content': instruction(mode)})
                    _dlog('ask_plan_synthesis', session_id=session_id, user_id=user_id,
                          tool_round=_tool_round, reason=_closing, elapsed_s=round(_elapsed, 1))
                    yield sse({'type': 'progress', 'content':
                               f'Finishing from {_tool_round} lookup rounds · checking evidence and gaps…'})
                from services.context_guard import fit_messages as _cg_fit
                _note = budget_note(_tool_round, _ASK_PLAN_MAX_ROUNDS, _elapsed,
                                    _ASK_PLAN_DEADLINE_S, _closing) if (_ask_plan_tools_enabled or _web_search_enabled) else ""
                _cg = _cg_fit(
                    _claude_msgs, model=chat_model, base_len=_cg_base_len,
                    extra_chars=len(_sys_text or "") + len(_note), max_output=_max_output_tokens(chat_model),
                    result_marker=None, stub_suffix="",
                    where="ask_plan_claude", dlog=_dlog,
                    session_id=session_id or "", user_id=user_id or "")
                if _cg.acted:
                    _claude_msgs = _cg.messages
                    yield sse({"type": "progress",
                               "content": f"Freed ~{max(1, _cg.freed_tokens // 1000)}k tokens of old tool output to stay within the context window"})
                if _cg.hard_stop:
                    _lookup_state["lookup_end"] = "incomplete"
                    _dlog("context_guard_hard_stop", session_id=session_id, user_id=user_id,
                          where="ask_plan_claude", est_tokens=_cg.est_after, hard=_cg.hard)
                    yield sse({"type": "token", "content":
                               "I gathered a lot of material and reached the model's context limit before finishing. Ask about one specific part and I'll go deeper."})
                    break
                # A paused server tool must resume with its exact assistant tail.
                _paused = bool(_claude_msgs and _claude_msgs[-1].get("role") == "assistant")
                _claude_kwargs = {
                    "model": chat_model,
                    "max_tokens": _max_output_tokens(chat_model),
                    "system": claude_system_blocks(
                        _sys_text or "You are a helpful assistant."
                    ),
                    "messages": _claude_msgs if _paused else with_budget(
                        _claude_msgs, _note, nudge=_ASK_PLAN_MALFORMED_NUDGE),
                    "cache_control": claude_cache_control(),
                }
                if _paused and _note:
                    _claude_kwargs["system"].append({"type": "text", "text": _note})
                _claude_kwargs.update(_get_thinking_kwargs(chat_model, 8000))
                _claude_kwargs.update(_get_effort_kwargs(chat_model))
                if _ask_plan_low_effort and "output_config" in _claude_kwargs:
                    _claude_kwargs["output_config"] = {"effort": "low"}
                if _web_search_enabled and not _closing:
                    _claude_kwargs["tools"] = [_build_claude_web_search_tool()]
                _tail = _claude_msgs[-1] if _claude_msgs else {}
                _tail_c = _tail.get("content")
                _dlog("run_chat_stream_claude", model=chat_model, user_id=user_id,
                      session_id=session_id, tool_round=_tool_round,
                      tools_enabled=_ask_plan_tools_enabled,
                      web_search_enabled=_web_search_enabled,
                      declared_tools=[t.get("name") for t in (_claude_kwargs.get("tools") or [])],
                      msg_count=len(_claude_msgs),
                      tail_role=_tail.get("role"),
                      tail_chars=len(_tail_c) if isinstance(_tail_c, str) else None,
                      tail_head=(_tail_c[:200] if isinstance(_tail_c, str) else None),
                      low_effort=_ask_plan_low_effort,
                      empty_retries=_ask_plan_empty_retries,
                      thinking=bool(_claude_kwargs.get("thinking")),
                      effort=(_claude_kwargs.get("output_config") or {}).get("effort"))
                in_thinking = False
                _round_text = ""
                _round_thinking_chars = 0
                _round_thinking_head = ""
                _stop_reason = None
                _final_msg = None
                async with aclient.messages.stream(**_claude_kwargs) as _cstream:
                    async for event in _cstream:
                        if _ws_tracker is not None:
                            for _ws_sse_event in _ws_tracker.on_event(event):
                                _ws_type = _ws_sse_event.get("type")
                                if _ws_type == "web_search_start":
                                    _ev = _ask_tracker.start("web", "", turn=_tool_round)
                                    if _ev:
                                        yield sse(_ev)
                                elif _ws_type == "web_search_query":
                                    _ev = _ask_tracker.retarget(_ws_sse_event.get("content") or "")
                                    if _ev:
                                        yield sse(_ev)
                                elif _ws_type == "web_search_results":
                                    _n = len(_ws_sse_event.get("results") or [])
                                    _err = _ws_sse_event.get("error")
                                    _end = _ask_tracker.end(
                                        _err or f"{_n} result{'s' if _n != 1 else ''}",
                                        ok=False if _err else True,
                                    )
                                    if _end:
                                        yield sse(_end)
                                yield sse(_ws_sse_event)
                        event_type = getattr(event, "type", None)
                        if event_type == "content_block_start":
                            block = getattr(event, "content_block", None)
                            if block and getattr(block, "type", "") == "thinking":
                                in_thinking = True
                                yield sse({"type": "thinking_start", "content": ""})
                        elif event_type == "content_block_delta":
                            delta = getattr(event, "delta", None)
                            if delta:
                                thinking_chunk = getattr(delta, "thinking", None)
                                text_chunk = getattr(delta, "text", None)
                                if thinking_chunk:
                                    _round_thinking_chars += len(thinking_chunk)
                                    if len(_round_thinking_head) < 400:
                                        _round_thinking_head += thinking_chunk
                                    yield sse({"type": "thinking", "content": thinking_chunk})
                                elif text_chunk:
                                    _round_text += text_chunk
                                    if not _ask_plan_tools_enabled:
                                        # Legacy behavior: stream tokens live as they arrive.
                                        yield sse({"type": "token", "content": text_chunk})
                        elif event_type == "content_block_stop":
                            if in_thinking:
                                yield sse({"type": "thinking_end", "content": ""})
                                in_thinking = False
                    try:
                        _final_msg = await _cstream.get_final_message()
                        _stop_reason = getattr(_final_msg, "stop_reason", None)
                    except Exception as _fin_err:
                        _dlog("ask_plan_final_message_failed", session_id=session_id,
                              user_id=user_id, tool_round=_tool_round,
                              error=str(_fin_err)[:200])
                if in_thinking:
                    yield sse({"type": "thinking_end", "content": ""})
                _dlog("ask_plan_claude_round_done", session_id=session_id, user_id=user_id,
                      tool_round=_tool_round, stop_reason=_stop_reason,
                      text_chars=len(_round_text),
                      block_types=[getattr(b, "type", "?")
                                   for b in (getattr(_final_msg, "content", None) or [])],
                      tool_use_names=[getattr(b, "name", "?")
                                      for b in (getattr(_final_msg, "content", None) or [])
                                      if getattr(b, "type", "") == "tool_use"],
                      tool_use_inputs=[str(getattr(b, "input", ""))[:200]
                                       for b in (getattr(_final_msg, "content", None) or [])
                                       if getattr(b, "type", "") == "tool_use"],
                      server_tool_queries=[str((getattr(b, "input", None) or {}).get("query", ""))[:120]
                                           if isinstance(getattr(b, "input", None), dict) else ""
                                           for b in (getattr(_final_msg, "content", None) or [])
                                           if getattr(b, "type", "") == "server_tool_use"],
                      text_head=_round_text[:300],
                      thinking_chars=_round_thinking_chars,
                      thinking_head=_round_thinking_head[:400],
                      input_tokens=getattr(getattr(_final_msg, "usage", None), "input_tokens", None),
                      output_tokens=getattr(getattr(_final_msg, "usage", None), "output_tokens", None))

                if _ws_tracker is not None:
                    _web_search_sources_final = _ws_tracker.get_sources()

                if not _ask_plan_tools_enabled:
                    break  # legacy path already streamed live above — done.

                # ── Tool round: did Claude ask for search/file/github context? ──
                _round_text, _n_fixed = close_dangling_tags(_round_text)
                if _n_fixed:
                    _dlog("ask_plan_dangling_tag_repaired", session_id=session_id,
                          user_id=user_id, model=chat_model, tool_round=_tool_round,
                          count=_n_fixed, stop_reason=_stop_reason,
                          web_search_enabled=_web_search_enabled)
                _wr_match = None
                _sr_match = re.search(r'<search_request>\s*(.*?)\s*</search_request>', _round_text, re.DOTALL)
                _fr_match = re.search(r'<file_request>\s*(.*?)\s*</file_request>', _round_text, re.DOTALL)
                _gr_match = (
                    re.search(r'<github_request>\s*(.*?)\s*</github_request>', _round_text, re.DOTALL)
                    if _gh_nat_enabled else None
                )
                _rr_match = (
                    re.search(r'<repo_request>\s*(.*?)\s*</repo_request>', _round_text, re.DOTALL)
                    if _repo_tools else None
                )
                # All-modes rollout: gated on _ask_plan_has_files, same condition
                # search/file use above — see _ask_plan_build_tool_instructions.
                _hr_match = (
                    re.search(r'<history_request>\s*(.*?)\s*</history_request>', _round_text, re.DOTALL)
                    if _ask_plan_has_files else None
                )
                _aws_match = (
                    re.search(r'<aws_cli>\s*(.*?)\s*</aws_cli>', _round_text, re.DOTALL)
                    if _aws_connected else None
                )
                _git_match = (
                    re.search(r'<git_cli>\s*(.*?)\s*</git_cli>', _round_text, re.DOTALL)
                    if _git_tools else None
                )
                _local_match = (
                    re.search(r'<local_cli>\s*(.*?)\s*</local_cli>', _round_text, re.DOTALL)
                    if _local_tools else None
                )
                _browser_match = (
                    re.search(r'<browser_cli>\s*(.*?)\s*</browser_cli>', _round_text, re.DOTALL)
                    if _browser_agent_tools else None
                )
                _screenshot_match = (
                    re.search(r'<screenshot_app>\s*(.*?)\s*</screenshot_app>', _round_text, re.DOTALL)
                    if _screenshot_app_tools else None
                )
                _process_match = (
                    re.search(r'<process_cli>\s*(.*?)\s*</process_cli>', _round_text, re.DOTALL)
                    if _process_tools else None
                )
                _deploy_match = (
                    re.search(r'<deploy_watch>\s*(.*?)\s*</deploy_watch>', _round_text, re.DOTALL)
                    if _deploy_watch_tools else None
                )
                _mcp_match = (
                    re.search(
                        r'<mcp_request>\s*(.*?)\s*</mcp_request>',
                        _round_text, re.DOTALL)
                    if _ask_plan_mcp else None
                )
                _sheet_match = (
                    re.search(r'<sheet_request>\s*(.*?)\s*</sheet_request>', _round_text, re.DOTALL)
                    if _ask_plan_sheet_enabled else None
                )
                _plans_match = (
                    re.search(r'<plans_request>\s*(.*?)\s*</plans_request>', _round_text, re.DOTALL)
                    if _plans_tools else None
                )

                _undeclared_results = (
                    _claude_undeclared_tool_results(getattr(_final_msg, "content", None))
                    if (_stop_reason == "tool_use" and not _round_text.strip()
                        and _final_msg is not None) else []
                )
                if _stop_reason in ('refusal', 'max_tokens') and _round_text.strip():
                    _lookup_state['lookup_end'] = 'incomplete'
                    yield sse({'type': 'token', 'content': _ask_plan_strip_tool_tags(_round_text)})
                    break
                if not _closing and _undeclared_results and _ask_plan_undeclared_replies < 3:
                    # Claude called tools by name that were never declared. Answer
                    # each one with an error that points to the tag form, so the
                    # next round differs from the last instead of repeating it.
                    _ask_plan_undeclared_replies += 1
                    _claude_msgs.append({"role": "assistant", "content": _final_msg.content})
                    _claude_msgs.append({"role": "user", "content": _undeclared_results})
                    _dlog("ask_plan_claude_undeclared_tool_use", session_id=session_id,
                          user_id=user_id, tool_round=_tool_round,
                          attempt=_ask_plan_undeclared_replies,
                          names=[getattr(b, "name", "?") for b in _final_msg.content
                                 if getattr(b, "type", "") == "tool_use"])
                    continue
                if not _closing and not _round_text.strip() and _stop_reason != "refusal":
                    if _stop_reason == "pause_turn" and _final_msg is not None:
                        _claude_msgs.append({"role": "assistant", "content": _final_msg.content})
                        _dlog("ask_plan_claude_pause_turn_resumed", session_id=session_id,
                              user_id=user_id, tool_round=_tool_round)
                        _tool_round += 1
                        _research['used'] = _tool_round
                        if (_tool_round <= _ASK_PLAN_MAX_ROUNDS
                                and time.time() - _ask_plan_t0 - _approval_wait_s(client_inbox) < _ASK_PLAN_DEADLINE_S):
                            continue
                    elif _ask_plan_empty_retries < 2:
                        _ask_plan_empty_retries += 1
                        _ask_plan_low_effort = True
                        _dlog("ask_plan_claude_empty_round_retry", session_id=session_id,
                              user_id=user_id, tool_round=_tool_round,
                              attempt=_ask_plan_empty_retries, stop_reason=_stop_reason,
                              reason=("native_tool_use_not_declared"
                                      if _stop_reason == "tool_use" else "no_text"),
                              resends_identical_messages=True,
                              block_types=[getattr(b, "type", "?")
                                           for b in (getattr(_final_msg, "content", None) or [])])
                        continue
                _ask_plan_elapsed = time.time() - _ask_plan_t0 - _approval_wait_s(client_inbox)
                _ask_plan_no_more_tools = (
                    not _sr_match and not _fr_match and not _gr_match and not _rr_match
                    and not _hr_match and not _aws_match and not _git_match and not _local_match
                    and not _process_match and not _wr_match
                    and not _mcp_match and not _sheet_match and not _plans_match and not _browser_match
                    and not _screenshot_match and not _deploy_match
                )
                _ask_plan_round_cap_hit = bool(_closing)
                _ask_plan_deadline_hit = _ask_plan_elapsed >= _ASK_PLAN_DEADLINE_S
                if ((_closing or _ask_plan_deadline_hit) and
                        (not _ask_plan_no_more_tools or not _round_text.strip()
                         or has_malformed_tool_markup(_round_text))):
                    _lookup_state['lookup_end'] = 'incomplete'
                    yield sse({'type': 'token', 'content': INCOMPLETE})
                    break
                if (_ask_plan_no_more_tools
                        and not _ask_plan_round_cap_hit
                        and not _ask_plan_deadline_hit
                        and _ask_plan_malformed_retries < 2
                        and has_malformed_tool_markup(_round_text)):
                    _ask_plan_malformed_retries += 1
                    _dlog("ask_plan_malformed_tool_markup", session_id=session_id,
                          user_id=user_id, model=chat_model, tool_round=_tool_round,
                          attempt=_ask_plan_malformed_retries, stop_reason=_stop_reason,
                          web_search_enabled=_web_search_enabled,
                          tail=_round_text[-160:])
                    _claude_msgs.append({
                        "role": "assistant",
                        "content": strip_dangling_markup(_round_text) or "(tool call not sent)",
                    })
                    _claude_msgs.append({"role": "user", "content": _ASK_PLAN_MALFORMED_NUDGE})
                    continue
                if _ask_plan_no_more_tools or _ask_plan_round_cap_hit or _ask_plan_deadline_hit:
                    _clean_text = _ask_plan_strip_tool_tags(_round_text) if (_sr_match or _fr_match or _gr_match or _rr_match or _hr_match or _aws_match or _git_match or _local_match or _process_match or _wr_match or _mcp_match or _sheet_match or _plans_match or _browser_match or _screenshot_match or _deploy_match) else _round_text
                    if not _clean_text.strip():
                        _clean_text = _ask_plan_empty_answer(_stop_reason)
                    _clean_text = strip_dangling_markup(_clean_text) or _clean_text
                    yield sse({"type": "token", "content": _clean_text})
                    _ask_plan_reason = (
                        "model_finished" if _ask_plan_no_more_tools
                        else "budget_exhausted_deadline" if _ask_plan_deadline_hit
                        else "budget_exhausted_rounds"
                    )
                    _dlog("ask_plan_tool_final_answer", session_id=session_id, user_id=user_id,
                          tool_round=_tool_round, chars=len(_clean_text), reason=_ask_plan_reason,
                          elapsed_s=round(_ask_plan_elapsed, 1))
                    break

                _ask_tracker.introduce(_round_text, tagged=True)
                _tool_parts = None
                _pending_vision_b64 = None
                if _git_match:
                    from services.git_cli import resolve_git_call as _resolve_git
                    _git_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("git", (_git_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _git_ev in _resolve_git(
                        (_git_match.group(1) or "").strip(),
                        mode or "ask",
                        _git_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _git_ev.get("type") == "git_done":
                            _git_done = _git_ev
                        else:
                            _o = _ask_tracker.observe(_git_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_git_ev)
                    if _git_done.get("counted"):
                        _git_calls += 1
                    _git_note = _git_done.get("note") or ""
                    _end = _ask_tracker.end(_git_note)
                    if _end:
                        yield sse(_end)
                    if _git_done.get("stop"):
                        from services.git_cli import render_git_outcome as _render_git_outcome
                        _git_block = _render_git_outcome([_git_done])
                        if _git_block:
                            yield sse({"type": "token", "content": "\n\n" + _git_block})
                        break
                    _tool_parts = [_git_note]
                elif _aws_match:
                    from services.aws_cli import resolve_aws_call as _resolve_aws, split_intent as _split_aws_intent
                    _aws_intent, _proposed = _split_aws_intent((_aws_match.group(1) or "").strip())
                    _aws_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("aws", (_aws_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _aws_ev in _resolve_aws(
                        _proposed,
                        _aws_intent,
                        mode or "ask",
                        _aws_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _aws_ev.get("type") == "aws_done":
                            _aws_done = _aws_ev
                        else:
                            _o = _ask_tracker.observe(_aws_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_aws_ev)
                    if _aws_done.get("counted"):
                        _aws_calls += 1
                    _tool_parts = [_aws_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _local_match:
                    from services.local_exec import resolve_local_call as _resolve_local
                    _local_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("local", (_local_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _local_ev in _resolve_local(
                        (_local_match.group(1) or "").strip(),
                        mode or "ask",
                        _local_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                        session_files=session_files,
                        content_lookup=file_content_lookup,
                    ):
                        if _local_ev.get("type") == "local_done":
                            _local_done = _local_ev
                        else:
                            _o = _ask_tracker.observe(_local_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_local_ev)
                    if _local_done.get("counted"):
                        _local_calls += 1
                    if _local_done.get("staged"):
                        from services.local_exec import index_staged
                        index_staged(_local_done, symbol_maps_by_name)
                        yield sse({"type": "session_files_refresh"})
                    _tool_parts = [_local_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _browser_match:
                    from services.browser_agent.grammar import parse_body as _ba_parse
                    from services.browser_agent.runner import run_browser_call as _run_browser
                    _ba_data = _ba_parse(_browser_match.group(1) or "")
                    _ba_done = {"note": ""}
                    _ev = _ask_tracker.start("browser_agent", _ba_data, turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _ba_ev in _run_browser(
                        _ba_data, mode or "ask", _browser_agent_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                    ):
                        if _ba_ev.get("type") == "browser_done":
                            _ba_done = _ba_ev
                        else:
                            _o = _ask_tracker.observe(_ba_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_ba_ev)
                    _browser_agent_calls += 1
                    _tool_parts = [_ba_done.get("note") or "Browser call returned nothing."]
                    if _ba_done.get("image_jpeg_b64"):
                        _pending_vision_b64 = _ba_done["image_jpeg_b64"]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _screenshot_match:
                    from services.app_capture.runner import run_app_capture_call as _run_sa
                    _sa_done = {"note": ""}
                    _ev = _ask_tracker.start("app_capture", {}, turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _sa_ev in _run_sa(
                        {}, mode or "ask", _screenshot_app_calls, client_inbox,
                        user_id=user_id, dlog=_dlog, session_id=session_id or "",
                        model=chat_model,
                    ):
                        if _sa_ev.get("type") == "app_capture_done":
                            _sa_done = _sa_ev
                        else:
                            _o = _ask_tracker.observe(_sa_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_sa_ev)
                    _screenshot_app_calls += 1
                    _tool_parts = [_sa_done.get("note") or "Screenshot returned nothing."]
                    if _sa_done.get("image_jpeg_b64"):
                        _pending_vision_b64 = _sa_done["image_jpeg_b64"]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _process_match:
                    from services.process_cli import resolve_process_call as _resolve_process
                    _proc_done = {"note": "", "counted": False, "run": False}
                    _ev = _ask_tracker.start("process", (_process_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _proc_ev in _resolve_process(
                        (_process_match.group(1) or "").strip(),
                        mode or "ask",
                        _process_calls,
                        client_inbox,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                        root=((_repo_ctx or {}).get("root_path") or ""),
                    ):
                        if _proc_ev.get("type") == "process_done":
                            _proc_done = _proc_ev
                        else:
                            _o = _ask_tracker.observe(_proc_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_proc_ev)
                    if _proc_done.get("counted"):
                        _process_calls += 1
                    _tool_parts = [_proc_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _deploy_match:
                    from services.deploy_watch.runner import resolve_deploy_watch_call as _resolve_deploy
                    _dw_done = {"note": "", "counted": False}
                    _ev = _ask_tracker.start("deploy_watch", (_deploy_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _dw_ev in _resolve_deploy(
                        (_deploy_match.group(1) or "").strip(),
                        mode or "ask",
                        _deploy_watch_calls,
                        user_id=user_id,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _dw_ev.get("type") == "deploy_watch_done":
                            _dw_done = _dw_ev
                        else:
                            _o = _ask_tracker.observe(_dw_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_dw_ev)
                    if _dw_done.get("counted"):
                        _deploy_watch_calls += 1
                    _tool_parts = [_dw_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                elif _mcp_match:
                    from services.mcp_client import resolve_mcp_call as _resolve_mcp
                    _mcp_done = {"note": "", "counted": False}
                    _ev = _ask_tracker.start("mcp", (_mcp_match.group(1) or "").strip(), turn=_tool_round)
                    if _ev:
                        yield sse(_ev)
                    async for _mcp_ev in _resolve_mcp(
                        (_mcp_match.group(1) or "").strip(),
                        user_id=user_id,
                        client_inbox=client_inbox,
                        calls_so_far=_mcp_calls,
                        dlog=_dlog,
                        session_id=session_id or "",
                    ):
                        if _mcp_ev.get("type") == "mcp_done":
                            _mcp_done = _mcp_ev
                        else:
                            _o = _ask_tracker.observe(_mcp_ev)
                            if _o:
                                yield sse(_o)
                            yield sse(_mcp_ev)
                    if _mcp_done.get("counted"):
                        _mcp_calls += 1
                    _tool_parts = [_mcp_done.get("note") or ""]
                    _end = _ask_tracker.end(_tool_parts[0])
                    if _end:
                        yield sse(_end)
                else:
                    yield sse({"type": "progress", "content": "🔍 Looking at the code…"})
                if _tool_parts is None:
                    for _ev in _ask_tracker.begin_tags(
                        sr=_sr_match, fr=_fr_match, gr=_gr_match,
                        hr=_hr_match, rr=_rr_match, sh=_sheet_match, pl=_plans_match,
                    ):
                        yield sse(_ev)
                    _tool_parts = await asyncio.to_thread(
                        _ask_plan_execute_tool_round,
                        sr_match=_sr_match, fr_match=_fr_match, gr_match=_gr_match,
                        hr_match=_hr_match, aws_match=None, rr_match=_rr_match,
                        sheet_match=_sheet_match,
                        plans_match=_plans_match,
                        symbol_maps_by_name=symbol_maps_by_name,
                        file_content_lookup=file_content_lookup,
                        user_id=user_id, session_id=session_id, tool_round=_tool_round,
                        known_repos=_gh_known_repos, gh_seen=_ask_plan_gh_seen,
                        activity=_ask_tracker, requested_images=_file_images,
                    )
                    for _ev in _ask_tracker.drain_ends():
                        yield sse(_ev)

                if not _tool_parts:
                    yield sse({"type": "token",
                               "content": strip_dangling_markup(_ask_plan_strip_tool_tags(_round_text))
                               or _ask_plan_empty_answer(_stop_reason)})
                    break

                _claude_msgs.append({"role": "assistant", "content": _round_text})
                _tool_text = "\n\n".join(_tool_parts)
                if _image_parts := _file_images.take(claude=True):
                    _claude_msgs.append({"role": "user", "content": [
                        *_image_parts, {"type": "text", "text": _tool_text}]})
                elif _pending_vision_b64:
                    _claude_msgs.append({"role": "user", "content": [
                        {"type": "image", "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": _pending_vision_b64,
                        }},
                        {"type": "text", "text": _tool_text},
                    ]})
                    _pending_vision_b64 = None
                else:
                    _claude_msgs.append({"role": "user", "content": _tool_text})
                _tool_round += 1
                _research['used'] = _tool_round
            for _ev in _ask_tracker.close_all():
                yield sse(_ev)
            if steer_inbox is not None:
                yield sse({"type": "steer_closed"})
                from services.steering import flush_unapplied as _flush_steer
                for _uev in _flush_steer(steer_inbox):
                    yield sse(_uev)
        else:
            # ── OpenAI / GPT / Grok streaming ──
            # NOTE (Grok): this non-Claude branch fires for any GPT- or Grok-
            # selected `chat_model`; an unguarded `_get_client(user_id)` would
            # misroute Grok to api.openai.com. Route Grok to xAI; GPT path is
            # byte-identical.
            if _is_grok_model(chat_model):
                _dlog("run_chat_stream_grok_client", session_id=session_id,
                      model=chat_model, user_id=user_id)
                client = get_grok_client(user_id, dlog=_dlog, session_id=session_id)
            else:
                client = _get_client(user_id)
            stream = _chat_create(client,
                model=chat_model,
                messages=all_messages,
                temperature=float(get_setting("temperature_architect", "0.0")),
                stream=True,
                session_id=session_id or "",
            )
            for chunk in _iter_openai_stream_chunks(stream, model=chat_model,
                                                     session_id=session_id, user_id=user_id):
                delta = chunk.choices[0].delta
                if delta.content:
                    yield f"data: {json.dumps({'type': 'token', 'content': delta.content})}\n\n"
    except Exception as e:
        _stream_err = {
            "error_type": type(e).__name__,
            "error": str(e)[:300],
            "phase": "run_chat_stream",
        }
        try:
            _stream_err.update(_grok_api_error_fields(e))
            _stream_err["phase"] = "run_chat_stream"
        except Exception:
            pass
        _dlog("streaming_error",
              user_id=user_id, session_id=session_id, **_stream_err)
        yield sse({"type": "error", "content": _friendly_error(e)})

    _done_payload = {"type": "done", "content": "", "model": _model_used}
    _done_payload.update(_lookup_state)
    if _web_search_sources_final:
        # Claude-only (Ask/Plan mode with the setting on) — empty list for
        # every other provider/path, so this key is simply absent-in-effect
        # elsewhere. See services/claude_web_search.py.
        _done_payload["web_search_sources"] = _web_search_sources_final
        _dlog("claude_web_search_done", session_id=session_id, user_id=user_id,
              source_count=len(_web_search_sources_final))
    yield f"data: {json.dumps(_done_payload)}\n\n"
