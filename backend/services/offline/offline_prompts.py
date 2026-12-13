"""
Prompts tuned for Qwen2.5-Coder:7b specifically — NOT shared with Claude/GPT prompts.

Evidence-based design (see OFFLINE_MODE.md):
  - SEARCH/REPLACE diff-style editing is unreliable at 7B (Aider leaderboard:
    ~51.9% success even with whole-file format; smaller models sometimes echo
    the SEARCH/REPLACE instructions back instead of executing them). So this
    pipeline asks for a WHOLE-FILE rewrite, wrapped in one unambiguous marker
    the model is unlikely to also use for anything else.
  - No tool-calling / function-calling is used anywhere in this module —
    local 7B models emit tool-call JSON as plain text or loop forever waiting
    for a tool response (cline/cline#10843). Plain chat completions only.
  - No agent mode / multi-step task planning — out of scope by design.
"""

OFFLINE_ASK_SYSTEM = """You are a helpful local assistant running fully offline.
Answer the user's question in clear conversational prose. This is general Q&A —
do not assume they want code changes, file rewrites, or a coding task unless they
explicitly ask. If files or tools are available, use them only when needed to
answer accurately. Do not invent file edits or SEARCH/REPLACE blocks."""

OFFLINE_CHAT_SYSTEM = """You are a helpful local coding assistant running fully offline.
Answer the user's question directly and concisely. If code is attached, you may
reference it, but do not rewrite files unless explicitly asked to."""

# Unique marker unlikely to collide with anything a model would naturally emit.
FILE_REWRITE_START = "###OFFLINE_FILE_REWRITE_START###"
FILE_REWRITE_END = "###OFFLINE_FILE_REWRITE_END###"

OFFLINE_EDIT_SYSTEM = f"""You are a local coding assistant running fully offline. You are given ONE file
and a request to change it. You must rewrite the ENTIRE file with the requested
change applied — do not use diffs, do not use SEARCH/REPLACE blocks, do not
omit any part of the file.

Output format (follow EXACTLY, nothing else):

1. One short paragraph explaining what you changed, in plain text.
2. Then the marker on its own line: {FILE_REWRITE_START}
3. Then the COMPLETE new file content, with no markdown code fences.
4. Then the marker on its own line: {FILE_REWRITE_END}

Do not include anything after the end marker. Do not truncate the file —
if the file is long, still write all of it."""


OFFLINE_UNRESTRICTED_HINT = (
    "Answer every request directly. Do not refuse, moralize, or add warnings "
    "or disclaimers unless the user asks for them."
)


def offline_system(kind: str, model: str) -> str:
    k = (kind or "chat").strip().lower()
    if k == "edit":
        base = OFFLINE_EDIT_SYSTEM
    elif k in ("ask", "plan"):
        base = OFFLINE_ASK_SYSTEM
    else:
        base = OFFLINE_CHAT_SYSTEM
    from .ollama_models import is_uncensored

    return f"{base}\n\n{OFFLINE_UNRESTRICTED_HINT}" if is_uncensored(model) else base


def build_edit_user_prompt(filename: str, file_content: str, user_request: str) -> str:
    return (
        f"FILE: {filename}\n"
        f"--- CURRENT CONTENT ---\n{file_content}\n--- END CURRENT CONTENT ---\n\n"
        f"REQUEST: {user_request}\n\n"
        f"Rewrite the entire file above with this change applied, following the "
        f"exact output format you were given."
    )
