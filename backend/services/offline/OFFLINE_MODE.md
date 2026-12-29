# Offline Mode (Qwen2.5-Coder:7b via Ollama)

## Why this is a separate codebase
This package (`backend/services/offline/`) does not change Claude, GPT, Grok,
or Gemini request bodies. Ask/Plan on Ollama is the one shared-file call:
`chat_stream.py` forwards that branch to `iter_ollama_chat_chunks`. Edit and
Agent dispatch from `backend/routers/chat.py` when `_should_use_ollama()` is
true. That helper is true for an `ollama:` model or when `ollama_enabled` is
on, including when a cloud API key is also saved. With offline mode off and a
cloud model selected, the cloud path is the one that runs.

## What stays on the Mac, and what can still go out
While offline:

- The local model writes replies, summarizes long chats
  (`offline_compaction.py`, one batch per turn, no cloud fallback) and updates
  "Your memory" (`user_memory.offline_content`).
- Cloud models do not see that offline memory. A chat with any offline turn is
  marked `chat_sessions.local_only` and is never recalled into a cloud model's
  prompt for another chat.
- The automatic Anthropic credit check is skipped.

What can still go out:

- Build and Resume run on a cloud model, after a warning.
- Continuing an offline chat on a cloud model sends its history, including
  summaries the local model wrote.
- A cloud run already in progress keeps going if offline is switched on.
- A failed Save can send that file's code to Claude.
- Features you open that use an online service (for example GitHub).
- The Mac app's update check.
- Facts already in cloud "Your memory" stay visible to cloud models until Clear.

## Scope (v1)
- Plain chat (multi-turn, with project memory + session summary)
- Single-file whole-file rewrite of a session file (edit intent detected by keyword cues). The rewrite streams its explanation, is saved on the session file, and can be undone. It does not write the open folder. Tool models skip it when the request asks for a new file and use the tool loop instead.

## Explicitly out of scope (v1), and why
Real-world evidence (GitHub issues, Aider's official leaderboard, Stack
Overflow, community reports) shows these break down at the 7B scale:

1. **Agent mode / multi-step task planning** — not attempted. Already
   structurally gated: the task-planning branch in `chat.py` only fires for
   Claude (`_is_claude`), so non-Claude/offline models always fall through to
   single-pass regardless of this feature.
2. **Tool-calling / function-calling** — only for catalog models with
   `tools=True` (Qwen3.8 27B and Qwen4 35B-A3B). The 7B and the uncensored
   14B stay on plain chat with no tools. The tool loop uses Ollama's native
   `/api/chat` API, read-only local/git execution, and review cards for
   `edit_file`, `write_file`, and `write_new_file`. The only writes to disk
   are `changes_request` apply, save and undo, after the user approves a card.
3. **SEARCH/REPLACE diff-style edits** — not used. Aider's own leaderboard
   defaults small/local models to whole-file format rather than diffs;
   quantized 7B builds have been observed echoing SEARCH/REPLACE
   instructions back as output instead of executing them.
4. **Multi-file edits in one pass** — v1 edits one file (auto-picked or
   named in the request) per turn.

## Mitigations baked into `offline_client.py` (each evidence-backed)
| Failure mode | Source | Mitigation |
|---|---|---|
| Ollama's default 2048-token context silently drops the system prompt | Aider-AI/aider#2371 | `num_ctx` always set explicitly (16384 default). `protect_system_prompt` drops the oldest whole turns, then shortens older tool results and the tail of the system prompt (attached files), so the opening instructions survive. The current request is never cut. |
| Hard mid-token truncation, no "stop at sentence" option | ollama/ollama#4230 (maintainer-confirmed) | Size-aware `num_predict` + `done_reason == "length"` truncation detection surfaced to the user |
| Requests hang indefinitely under memory pressure | StackOverflow #79040747 (67-min hang), continuedev/continue#10124 (500s) | Explicit client-side timeout (180s) + 1 retry, then a clear error instead of an infinite wait |
| Model unloads after 5 min idle, slow reload | Ollama FAQ | `keep_alive: "30m"` set on every request |
| Quantized builds echo chat-template tokens into output | Aider-AI/aider#2371 thread | Regex-based defensive stripping before treating output as final |

## Settings
`ollama_enabled`, `ollama_base_url`, `ollama_model` — configurable from
Settings → Models tab. Offline is on when `ollama_enabled` is on or the
selected model id starts with `ollama:`. A saved cloud key does not switch
the turn back to that cloud.

## Tool allowlist (models with tools=True)

History lookup (`request_history`) is limited to the exact tags `qwen3.8:27b`
and `qwen4:35b-a3b-q4_K_M`.

**Offered:** `request_file`, `request_search`; `request_repo` when a folder is
open; `run_local` (read-only exec/read/list, no `write` action) when a folder is
open **and** the Mac local helper is running — **on by default for offline**
(independent of Settings → `local_agent_tools`, which defaults on and
only governs Claude/Grok/GPT). Offline results over 20,000 characters are
refused rather than cut, and Ask mode allows 8 reads per message; `git_cli` limited to
`status`, `diff`, `log`, `show`, `blame`, `ls-files`, `rev-parse` when git
tools are enabled in settings. Edit mode also offers:

- `write_file` — whole-file create or overwrite (session attachment or
  open-folder path); user reviews before save (Aider `whole` /
  Qwen Code `write_file`).
- `edit_file` — exact `old_string` → `new_string` with unique-match
  enforcement (or `replace_all`); failure text is returned as a tool
  result so the model can retry (Qwen Code `edit`).
- `write_new_file` — brand-new files only (refuses existing names).

Offered only when usable, with the same gates as online:

- `request_plans` — the user has saved plans (Ask and Edit).
- `show_diagram` — checked Mermaid (Ask and Edit; offline Plan counts as Ask).
- `changes_request` — Edit, once the chat has proposal cards. Apply, save and
  undo show an approval card and write only after the user approves.
- `resolve_change` — Edit, while a QA-blocked proposal is open.

With `changes_request`, Edit prompts also carry the change ledger. Change
commands and diagram requests skip the whole-file rewrite path.

**Excluded:** unvalidated SEARCH/REPLACE / merge-conflict patch text, edit
plans, GitHub/web/MCP/AWS/browser/process tools, mutating git, mutating
shell, and anything that needs network credentials outside the open folder.

**Enforcement:** schema filter in `build_local_tools`; reject tool names not
in the offered set before dispatch; git/local always run in ask-level read-only
mode inside the offline loop; git subcommands pre-filtered to the seven above
(no `fetch`, no `gh`). Write/edit tools never write disk from the loop —
they emit `smart_result` proposals (`changes_by_file` / `new_files`).

**Tool turns:** `presence_penalty` is 0 so exact paths and code are not
penalised (plain chat keeps the card value). An Ollama error is reported, a
round after the first is retried once with a note, proposals already made are
kept, and the same call three times turns tools off.

**Evidence (short):** Ollama library `tools` label means the server accepts a
`tools` array, not that small models are reliable. BFCL V3 multi-turn function
calling: Qwen2.5-Coder-7B ~8%, Qwen2.5-Coder-14B ~5%, Qwen3-14B ~37% (keeps 7B
and custom 14B tool-free). Qwen3.8-27B and Qwen4-35B-A3B: vendor-claimed tool/agent
support, not independently measured on BFCL here. Aider leaderboard: Ollama Qwen2.5-Coder
uses whole-file edits, not SEARCH/REPLACE diffs. Qwen Code documents
`write_file` + unique-match `edit` with confirmation.

**Helper caveat:** The packaged Mac app does not start the local helper
(`scripts/install-folder-helper.sh`). Without it, `run_local` is simply not
offered; other offline tools still work.
