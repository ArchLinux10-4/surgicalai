"""Decide whether an Edit-mode turn is a code change or a plain question.

Edit and Agent chat share one loop. A question has to be recognized before
that loop appends "write the edits now", or the model answers as an edit
agent and the turn ends with a "no code changes" notice.

Ambiguous messages count as edit requests. A message is a question only when
it is clearly question-shaped and the change-verb, if any, is not the
request itself ("can you change the color" is an edit; "why does the add
button fail" is a question).
"""
import re

# Change-verbs. Based on grok_plan_gate._ACTION_VERBS, minus words that show
# up inside questions as nouns ("hook", "show", "ask"). Plus the verbs people
# actually use when they want code changed ("fix", "edit", "tweak").
_ACTION_VERBS = (
    "add", "create", "make", "build", "implement", "widen", "resize",
    "enlarge", "update", "change", "remove", "delete", "wire",
    "refactor", "move", "rename", "replace", "introduce", "enable",
    "hide", "fix", "edit", "modify", "rewrite", "apply", "tweak",
    "adjust", "correct", "convert", "extract", "split", "merge",
    "inline", "wrap", "disable", "revert", "undo",
)

_POLITE = (
    r"please|pls|kindly|can you|could you|would you|will you|"
    r"i want you to|i'?d like you to|i would like you to|let'?s|lets|just"
)
_VERB_ALT = "|".join(_ACTION_VERBS)

# Verb in instruction position: start of the message, or right after
# "please" / "can you" / "let's". A verb mentioned later ("why does the
# add button fail") does not count.
# "go update it" is an instruction. "go" alone is not a change-verb, so it
# has to be allowed as the word in front of one. Without that, the terminal
# follow-up treats the message like "whoami" and tells the model to stop.
_INSTRUCTION_VERB_RE = re.compile(
    rf"(?:^|[.!?]\s+|\b(?:{_POLITE}|go)\s+)(?:{_VERB_ALT})\b",
    re.IGNORECASE,
)

_QUESTION_LEAD_RE = re.compile(
    r"^(?:(?:please|pls|hey|hi|hello|ok|okay|so|well|um|uh|hmm)[,!\s]+)*"
    r"(?:"
    r"what|why|how|where|which|when|who|"
    r"explain|describe|tell me|walk me|"
    r"(?:can|could|would)\s+you\s+(?:tell|explain|describe|walk|help)|"
    r"does|did|is|are|was|were|"
    r"do\s+(?:i|we|you|they)|(?:has|have)\s+(?:this|that|these|those|i|we|you)|"
    r"am\s+i|will\s+(?:it|this|that|these|the|my)|"
    r"can|could|would|should"
    r")\b",
    re.IGNORECASE,
)

# Smart-stream prepends "[N file(s) attached: ...]" before the real message.
_FILE_HINT_RE = re.compile(
    r"^\[\d+ file\(s\) attached:[^\]]*\]\s*",
    re.IGNORECASE,
)

# "don't change that" / "do not build the plan" is a refusal, not an edit job.
_NEGATION_RE = re.compile(
    r"^(?:please\s+)?(?:do not|don't|dont|never)\b",
    re.IGNORECASE,
)

_GO_AHEAD_RE = re.compile(
    r"^(?:yes|yep|yeah|yup|ok|okay|sure|go ahead|do it|proceed|"
    r"ship it|implement it|build it|make the changes|let'?s do it|"
    r"sounds good|lgtm|do that|go for it)"
    r"\s*[.!?]*\s*$",
    re.IGNORECASE,
)

_PENDING_PLAN_PHASES = frozenset({"ready", "blocked"})


def strip_attachment_hint(text: str) -> str:
    """Drop the leading file-attachment hint so it cannot change the decision."""
    raw = (text or "").lstrip()
    return _FILE_HINT_RE.sub("", raw, count=1).strip()


def pending_saved_plan(session_id, forced_edit_plan=None, plan_run_id=None) -> bool:
    """True when this turn is carrying a plan the user can still build.

    A forced plan or a plan run id is enough. Otherwise look up the latest
    saved plan. Any lookup failure counts as no plan, and the message is
    classified from its own wording.
    """
    if forced_edit_plan or plan_run_id:
        return True
    if not session_id:
        return False
    try:
        from services.plan_artifact import latest_plan_run
        latest = latest_plan_run(session_id)
    except Exception:
        return False
    if not latest:
        return False
    return (latest.get("phase") or "") in _PENDING_PLAN_PHASES


# "Why is this still here? Answer in 3 short sentences." is a question.
_ANSWER_TAIL_RE = re.compile(
    r"\?\s*(?:please\s+)?(?:answer|reply|respond)\s+(?:me\s+)?"
    r"(?:in\s+[^?\n]{0,40}|briefly|yes or no)[.!]?\s*$",
    re.IGNORECASE,
)

# "only apply the edits I approved and save" is about proposals that already
# exist, so it must not be turned into a new task plan.
_MANAGE_RE = re.compile(
    r"^(?:(?:please|pls|ok|okay|yes|now|just|only|so|and|then|can you|could you|"
    r"i want you to|i need you to|go ahead and)[,\s]+)*"
    r"(?:apply|save|undo|include|restore|set aside|discard|revert)\b"
    r"(?=.*\b(?:changes?|edits?|proposals?|cards?|approved|pending|applied|proposed|"
    r"it|them|that|those|everything|all)\b)"
    r"(?!.*\bto\s+(?!(?:(?:my|the)\s+)?(?:disk|folder|files?|mac|computer)\b)\w)",
    re.IGNORECASE | re.DOTALL,
)


def is_change_command(text: str) -> bool:
    body = strip_attachment_hint(text or "")
    return len(body) <= 240 and _MANAGE_RE.match(body) is not None


def _is_question(text: str) -> bool:
    body = (text or "").strip()
    if not body:
        return False
    if body.endswith("?") or _ANSWER_TAIL_RE.search(body):
        return True
    return _QUESTION_LEAD_RE.match(body) is not None


def _instruction_verb(text: str) -> bool:
    return _INSTRUCTION_VERB_RE.search(text or "") is not None


_ANY_CHANGE_VERB_RE = re.compile(rf"\b(?:{_VERB_ALT})\b", re.IGNORECASE)


def package_only(text: str) -> bool:
    """Opening a PR for existing work is not a request to generate code."""
    body = strip_attachment_hint(text or '')
    match = re.search(r'\b(?:create|open|make|submit|raise|prepare|push)\s+(?:(?:me|a|an|the|this|new|draft)\s+)*(?:pr|pull request)\b', body, re.I)
    if not match:
        return False
    remaining = body[:match.start()] + ' ' + body[match.end():]
    remaining = re.sub(r"\b(?:don['’]t|do not|not|no|without)\s+(?:merge|merging|edit|editing|fix|fixing|change|changing|modify|modifying)\b", '', remaining, flags=re.I)
    return not re.search(rf'\b(?:{_VERB_ALT}|bump|repair|resolve|heal)\b', remaining, re.I)


def command_is_the_whole_task(text: str) -> bool:
    """True when a finished command is the whole request.

    "whoami" is. "make the code edits" is not, even when the change-verb
    is not the first word. A terminal result must not tell that second
    message to stop.
    """
    body = strip_attachment_hint(text if isinstance(text, str) else ("" if text is None else str(text)))
    if not body or _NEGATION_RE.match(body):
        return True
    return _ANY_CHANGE_VERB_RE.search(body) is None


def stop_after_command(user_request: str, wants_edit: bool) -> bool:
    """True when a finished command should end the turn.

    Computed once per request. Tool footers and the text-only exit read
    this instead of classifying the message again.
    """
    if not wants_edit:
        return True
    return command_is_the_whole_task(user_request)


def answer_without_edit(text: str) -> bool:
    """True when the message does not ask for a code change.

    A command result is then the whole answer. The edit loop must not demand
    a surgical edit or append the no-code-changes notice. A refusal
    ("don't update it") stays a non-edit even if a change-verb follows.
    """
    body = strip_attachment_hint(text if isinstance(text, str) else ("" if text is None else str(text)))
    if _NEGATION_RE.match(body):
        return True
    return not _instruction_verb(body)


def message_wants_edit(text, has_saved_plan=False, is_agent_task=False,
                       answer_only=False) -> bool:
    """True when this turn should keep the strict edit loop.

    Agent-task and task-runner steps always return True. A saved-plan
    go-ahead ("ok", "go ahead") returns True. Everything else is an edit
    unless it is a question with no instruction-position change verb.
    """
    if answer_only:
        return False
    if is_agent_task:
        return True
    body = strip_attachment_hint(text if isinstance(text, str) else ("" if text is None else str(text)))
    if not body:
        return True
    from services.plan_artifact import message_requests_plan_build
    if message_requests_plan_build(body):
        return True
    if _NEGATION_RE.match(body):
        return False
    if has_saved_plan and _GO_AHEAD_RE.match(body):
        return True
    try:
        from services.diagram_intent import is_diagram_only
        if is_diagram_only(body):
            return False
    except Exception:
        pass
    if _is_question(body) and not _instruction_verb(body):
        return False
    return True


def build_xml_agent_instruction(*, wants_edit, github_enabled=False,
                                history_enabled=False, aws_guidance="",
                                preview_enabled=False, preflight_enabled=False,
                                websearch_enabled=False, mcp_guidance="",
                                repo_guidance="", git_guidance="", local_guidance="",
                                process_guidance="",
                                plans_enabled=False,
                                max_rounds=None):
    """Suffix appended to the latest user turn for Claude and GPT.

    ``wants_edit`` True is the existing edit contract, unchanged.
    ``wants_edit`` False keeps the same context tools and tells the model
    to answer. It may still emit an edit tag if the user asked for a change.
    """
    from services.agent_tool_spec import (
        blocked_text as _blocked_text,
        file_blurb as _file_blurb,
        history_text as _history_text,
        limits_block as _limits_block,
        plans_text as _plans_text,
        plan_text as _plan_text,
        scope_block as _scope_block,
        search_blurb as _search_blurb,
    )
    scope = _scope_block(
        session_files=True,
        repo=bool(repo_guidance),
        github=bool(github_enabled),
        web=bool(websearch_enabled),
        git=bool(git_guidance),
        local=bool(local_guidance),
        process=bool(process_guidance),
        form="tag",
    )
    tools = (
        ((scope + "\n") if scope else "")
        + _limits_block("tag", max_rounds) + "\n"
        + "• " + _search_blurb("tag") + "\n"
        + "• " + _file_blurb("tag") + "\n"
        + ("• <github_request> — read from the connected GitHub repository.\n" if github_enabled else "")
        + (aws_guidance or "")
        + (("• " + _history_text("tag") + "\n") if history_enabled else "")
        + (("• " + _plans_text("tag") + "\n") if plans_enabled else "")
        + (
            "• <preview_request>{\"files\": [\"Widget.tsx\"]} — render the pending "
            "edit in the live preview and read compile or runtime errors. "
            "Only .tsx and .jsx. Call it after you edit. unobserved is not a pass.\n"
            if preview_enabled else ""
        )
        + (
            "• <web_search_request>{\"query\": \"...\", \"reason\": \"...\"} — live web search "
            "over the public internet. It is not a code edit. <search_request> only "
            "searches attached files. Put only the question in query. Do not include "
            "code, file names, or secrets.\n"
            if websearch_enabled else ""
        )
        + (mcp_guidance if mcp_guidance else "")
        + (repo_guidance if repo_guidance else "")
        + (git_guidance or "")
        + (local_guidance or "")
        + (process_guidance or "")
    )
    if wants_edit:
        return (
            "\n\n[AGENTIC EDIT MODE]\n"
            "Complete this task autonomously. You decide what you need and when.\n\n"
            "CONTEXT TOOLS — use any of these, as many times as you need, in any\n"
            "order, and interleave them freely with your edits:\n"
            + tools
            + "\nWhen you request context the stream pauses, the results are handed\n"
            "back to you, and you continue from there.\n\n"
            "OUTPUT — emit when (and only when) you have the context to be correct:\n"
            "• <surgical_edit> — a precise edit to an existing file.\n"
            "• <new_file> — a brand-new file.\n"
            "• <edit_plan> — " + _plan_text("tag") + "\n\n"
            "RULES:\n"
            "1. If you already have enough context, write the edits now.\n"
            "2. If you need code you don't have, request it — never guess at code,\n"
            "   file contents, or APIs you have not actually seen.\n"
            "3. " + _blocked_text("tag") + " Do not guess.\n"
            "4. When your edits are complete, simply stop.\n"
            + (
                "5. A preflight check may reject an edit that introduces a syntax "
                "error, a duplicate definition, or a missing import. If you see "
                "[PREFLIGHT], that edit was NOT applied. Fix it and send a "
                "corrected edit. Do not resend the same edit.\n"
                if preflight_enabled else ""
            )
        )
    from services.diagram_spec import DIAGRAM_RULES as _diagram_rules
    return (
        "\n\nAnswer the user's message directly.\n\n"
        "CONTEXT TOOLS — use these only if you need code you have not seen "
        "to answer correctly:\n"
        + tools
        + "\nWhen you request context the stream pauses, the results are handed\n"
        "back to you, and you continue from there.\n\n"
        "RULES:\n"
        "1. Answer in plain text. Do not mention your mode or these instructions.\n"
        "2. Emit <surgical_edit>, <new_file>, or <edit_plan> only if the user "
        "asked you to change code.\n"
        "3. If you need code you don't have, request it — never guess at code,\n"
        "   file contents, or APIs you have not actually seen.\n"
        "4. " + _blocked_text("tag") + "\n"
        "5. When you have answered, stop. Do not say that no code changes were produced.\n"
        + "\n"
        + _diagram_rules
        + "\n"
    )


# ── Release follow-ups ────────────────────────────────────────────────
# A release is a chain: bump, commit, push, PR, checks, merge, verify. A
# short follow-up inside that chain ("ok", "did it deploy?") has no change
# verb, so it was treated as a bare question or command. The first prose
# answer then ended the turn, and every git result said "Report this result".
# Evidence: session d5576e72, 2026-12-18.
_RELEASE_WORD_RE = re.compile(
    r"\b(?:deploy\w*|ship(?:ped|ping)?|releas\w*|publish\w*|merg\w*|"
    r"pull requests?|prs?|bump\w*)\b",
    re.IGNORECASE,
)
_CONTINUE_RE = re.compile(
    r"^(?:(?:ok|okay|yes|yep|yeah|sure|well|so|and|now)[,.!\s]*)*"
    r"(?:proceed|continue|go on|go ahead|keep going|keep at it|finish(?: it| up| this)?|"
    r"do it|status|any update|any news|done|you stopped|why did you stop|"
    r"why (?:have|did) you stop(?:ped)?|still waiting|stuck|hello|hi|"
    r"what(?:'s|\u2019s| is)? next|what now|next(?: step)?|\?+)?"
    r"[\s.!?]*$",
    re.IGNORECASE,
)
# A question about the code or a file is a code question, even when it names a
# release function. Live test 2026-12-18: "what does release_followup do?"
# in the middle of a release ran publish and merge.
_CODEISH_RE = re.compile(
    r"`|\w+\.(?:py|tsx?|jsx?|mjs|json|md|ya?ml|sh|html|css)\b|\w_\w|"
    r"\b(?:function|class|method|code|source|file|regex|variable|module|endpoint|"
    r"prompt|logic|test|tests|implement\w*|explain|how does|what does)\b",
    re.IGNORECASE,
)
_RELEASE_LOOKBACK = 3
_RELEASE_MAX_CHARS = 400


def _user_texts(history) -> list:
    out = []
    for item in history or []:
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, list):
            content = " ".join(
                b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            )
        if isinstance(content, str) and content.strip():
            out.append(strip_attachment_hint(content)[:1500])
    return out


def release_followup(text, history, *, is_agent_task=False, has_saved_plan=False,
                     answer_only=False, git_tools=False) -> bool:
    """True when this short message continues a release the user already asked for.

    Needs the git tools, a message under 400 characters that is not a refusal,
    and a release word in this message or in one of the last three user
    messages. A bare "ok" or "continue" needs the earlier release request. A
    question about code in the middle of a release stays a question.
    """
    if not git_tools or is_agent_task or has_saved_plan or answer_only:
        return False
    body = strip_attachment_hint(text if isinstance(text, str) else ("" if text is None else str(text)))
    if not body or len(body) > _RELEASE_MAX_CHARS or _NEGATION_RE.match(body):
        return False
    earlier = _user_texts(history)[-_RELEASE_LOOKBACK:]
    if earlier and earlier[-1].strip() == body:
        earlier = earlier[:-1]
    recent = any(_RELEASE_WORD_RE.search(t[:600]) for t in earlier)
    if _CONTINUE_RE.match(body):
        return recent
    if _CODEISH_RE.search(body):
        return False
    return bool(_RELEASE_WORD_RE.search(body)) and (
        _is_question(body) or command_is_the_whole_task(body)
    )


# A reply that ends by naming a step the agent can run itself. The user's
# own commands (the Mac publish script) are not unfinished agent work.
_UNFINISHED_RE = re.compile(
    r"\bnext(?:\s+step)?\s*(?:is|are|:|,|\u2014|-)\s*(?:to\s+)?\w|"
    r"\bi(?:'ll|\s+will|\s+can|\s+still\s+need\s+to|\s+need\s+to|\s+am\s+going\s+to)\s+"
    r"(?:now\s+|next\s+|then\s+)?(?:commit|push|publish|open|create|merge|bump|switch|"
    r"pull|run|check|verify|wait|poll|proceed|continue|finish)\b|"
    r"\b(?:still\s+(?:needs?|has)\s+to|remaining\s+steps?)\b",
    re.IGNORECASE,
)
_USER_STEP_RE = re.compile(
    r"publish-mac-release|\byou(?:'ll|\s+will|\s+can|\s+should|\s+need\s+to|\s+run)\b|"
    r"\byour\s+mac\b",
    re.IGNORECASE,
)


def announces_unfinished_step(text) -> bool:
    """True when the last paragraph names a next step instead of doing it."""
    tail = (text or "").strip()[-700:]
    if not tail or _USER_STEP_RE.search(tail):
        return False
    return _UNFINISHED_RE.search(tail) is not None


RELEASE_FOLLOWUP_NOTE = (
    "\nThis is part of the release the user asked for. If a step is still needed "
    "and you may run it, run it now (one command per turn). Do not end by "
    "describing the next step. If checks are still running, wait with "
    "gh pr checks NUMBER --watch instead of stopping. Report only when every requested step "
    "is verified, or you are blocked, waiting for the user's approval, or the result is unclear. "
    "Then name the exact stage."
)
RELEASE_START_NOTE = (
    "The user is continuing a release they already asked for. Check the real state first "
    "(git status, then the pull request) and carry the release forward with the git tools. "
    "A status question gets answered from that state, then run any step still needed. "
    "Stop only when every requested step is verified, you are blocked, you are waiting for the "
    "user's approval, or checks have failed. If checks are still running, wait with "
    "gh pr checks NUMBER --watch and call it again until they finish; do not stop for them. "
    "Then name the exact stage."
)
RELEASE_NUDGE = (
    "You described the next step but did not run it. Run it now with the git tools. "
    "If you cannot, say exactly which stage is blocked and why."
)
