# Offline Mode (Qwen2.5-Coder:7b via Ollama)

## Why this is a separate codebase
This package (`backend/services/offline/`) does not import from or modify
`services.pipeline`'s Claude/OpenAI logic. The only touchpoint outside this
folder is a single dispatch check in `backend/routers/chat.py`'s `/smart-stream`
handler, gated behind `_should_use_ollama()` (an existing, unmodified helper
in `pipeline.py`). If offline mode is off or a cloud key exists, the exact
original Claude/GPT code path runs unchanged.

## Scope (v1)
- Plain chat (multi-turn, with project memory + session summary)
- Single-file whole-file rewrite (edit intent detected by keyword cues)
- Manual review/apply of rewritten files — no auto-apply to disk

## Explicitly out of scope (v1), and why
Real-world evidence (GitHub issues, Aider's official leaderboard, Stack
Overflow, community reports) shows these break down at the 7B scale:

1. **Agent mode / multi-step task planning** — not attempted. Already
   structurally gated: the task-planning branch in `chat.py` only fires for
   Claude (`_is_claude`), so non-Claude/offline models always fall through to
   single-pass regardless of this feature.
2. **Tool-calling / function-calling** — only for catalog models with
   `tools=True` (currently Qwen3.8 27B). Smaller local models stay on plain
   chat with no tools. The tool loop uses Ollama's native `/api/chat` API,
   enforced read-only local/git execution, and proposal cards for new files —
   not in-place edits to existing files.
3. **SEARCH/REPLACE diff-style edits** — not used. Aider's own leaderboard
   defaults small/local models to whole-file format rather than diffs;
   quantized 7B builds have been observed echoing SEARCH/REPLACE
   instructions back as output instead of executing them.
4. **Multi-file edits in one pass** — v1 edits one file (auto-picked or
   named in the request) per turn.

## Mitigations baked into `offline_client.py` (each evidence-backed)
| Failure mode | Source | Mitigation |
|---|---|---|
| Ollama's default 2048-token context silently drops the system prompt | Aider-AI/aider#2371 | `num_ctx` always set explicitly (16384 default) |
| Hard mid-token truncation, no "stop at sentence" option | ollama/ollama#4230 (maintainer-confirmed) | Size-aware `num_predict` + `done_reason == "length"` truncation detection surfaced to the user |
| Requests hang indefinitely under memory pressure | StackOverflow #79040747 (67-min hang), continuedev/continue#10124 (500s) | Explicit client-side timeout (180s) + 1 retry, then a clear error instead of an infinite wait |
| Model unloads after 5 min idle, slow reload | Ollama FAQ | `keep_alive: "30m"` set on every request |
| Quantized builds echo chat-template tokens into output | Aider-AI/aider#2371 thread | Regex-based defensive stripping before treating output as final |

## Settings
`ollama_enabled`, `ollama_base_url`, `ollama_model` — configurable from
Settings → Models tab. Falls back to Ollama only when no cloud API key is
configured (existing `_should_use_ollama()` behavior, unchanged).

## Tool allowlist (Qwen3.8 27B only)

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

**Excluded:** unvalidated SEARCH/REPLACE / merge-conflict patch text, edit
plans, GitHub/web/MCP/AWS/browser/process tools, mutating git, mutating
shell, and anything that needs network credentials outside the open folder.

**Enforcement:** schema filter in `build_local_tools`; reject tool names not
in the offered set before dispatch; git/local always run in ask-level read-only
mode inside the offline loop; git subcommands pre-filtered to the seven above
(no `fetch`, no `gh`). Write/edit tools never write disk from the loop —
they emit `smart_result` proposals (`changes_by_file` / `new_files`).

**Evidence (short):** Ollama library `tools` label means the server accepts a
`tools` array, not that small models are reliable. BFCL V3 multi-turn function
calling: Qwen2.5-Coder-7B ~8%, Qwen2.5-Coder-14B ~5%, Qwen3-14B ~37% (keeps 7B
and custom 14B tool-free). Qwen3.8-27B: vendor-claimed tool/agent support, not
independently measured on BFCL here. Aider leaderboard: Ollama Qwen2.5-Coder
uses whole-file edits, not SEARCH/REPLACE diffs. Qwen Code documents
`write_file` + unique-match `edit` with confirmation.

**Helper caveat:** The packaged Mac app does not start the local helper
(`scripts/install-folder-helper.sh`). Without it, `run_local` is simply not
offered; other offline tools still work.
