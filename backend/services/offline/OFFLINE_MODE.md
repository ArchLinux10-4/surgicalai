# Offline Mode (local models via Ollama)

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

- Large local models draft plans and Build them here (`offline_plan_build.py`): one Edit tool loop
  per step over an in-memory copy of the files, linted, ending in review cards. No disk writes, no QA.
- Resume, and Build with a smaller local model, run on a cloud model after a warning.
- Continuing an offline chat on a cloud model sends its history, including
  summaries the local model wrote.
- A cloud run already in progress keeps going if offline is switched on.
- A failed Save can send that file's code to Claude.
- Features you open that use an online service (for example GitHub).
- The Mac app's update check, only from Help → Check for Updates while offline.

The Mac app runs its own headless Ollama on loopback with cloud models off.
Remote Ollama addresses are refused, and remote images in replies are not loaded.
- Facts already in cloud "Your memory" stay visible to cloud models until Clear.

## Scope (v1)
- Plain chat (multi-turn, with project memory + session summary)
- Single-file whole-file rewrite of a session file (edit intent detected by keyword cues). The rewrite streams its explanation and arrives as a change to review; nothing is saved until it is applied. A cut-off rewrite proposes nothing. Tool models skip it when the request asks for a new file and use the tool loop instead.

## Explicitly out of scope (v1), and why
Real-world evidence (GitHub issues, Aider's official leaderboard, Stack
Overflow, community reports) shows these break down at the 7B scale:

1. **Agent mode / multi-step task planning** — not attempted. Already
   structurally gated: the task-planning branch in `chat.py` only fires for
   Claude (`_is_claude`), so non-Claude/offline models always fall through to
   single-pass regardless of this feature.
2. **Tool-calling** — see the tool levels below.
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

## Context window (large models)
This picker is for the native Mac app and a local checkout. Hosted
Railway + Vercel deployments do not run Ollama and reject the setting.

Muse Glimmer 1.5 supports up to 1,048,576 tokens. Settings → Models shows a
Context window picker for that model. Leaving the setting unset keeps the
32,768-token catalog default used for agent work. A chosen value is clamped
to 32,768–1,048,576.

The comfort cap is a RAM heuristic, not a hard memory limit (measured on an
M5 Max 48 GB, oMLX 0.8.9, 4-bit, drafter off: 21 tok/s / 17.1 GB at 32k,
19.9 tok/s / 18.0 GB at 64k, 18.6 tok/s / 19.6 GB at 128k):

| This Mac | Comfort cap |
|---|---|
| 32 GB or less | 65,536 |
| 48 GB or less | 262,144 |
| 64 GB or less | 524,288 |
| more, or RAM unknown | 1,048,576 |

A value above the comfort cap needs the "Use anyway" confirmation in Settings
and `offline_context_window_confirmed` on save. The choice is stored as
`offline_context_window` (0 means the default) and applies only to models with a
documented ceiling, so it never enlarges another model's window. Qwen3.8 27B and Qwen4 35B-A3B keep
the fixed 32,768 default until their ceilings are documented the same way.

DFlash-2 speculative decoding needs no setting. The Ollama tag
`muse-glimmer-1.5:30b-q4_K` already bundles Meta's DFlash-2 draft model, and
Ollama runs it automatically.

## Tool levels

| Level | Models | Tools |
|---|---|---|
| Large | Qwen3.8 27B, Muse Glimmer 1.5 30B, Qwen4 35B-A3B | Everything below; several reading calls per reply |
| Read only | Qwen2.5-Coder 7B, Qwen3 14B Uncensored | `request_file`, `request_search`, `request_repo`, `request_history`, `request_plans`, `request_sheet` |

The 7B and 14B keep the whole-file rewrite path for edit requests.

**Large, Ask and Edit:** file, search, folder, history, plans and diagrams;
`request_sheet` (read only in Ask); `find_callers`, `find_usages`, `get_lines`;
images; `screenshot_app` (approval card); `report_blocked`; `read_browser` (only
with Settings → Browser agent tools on); `run_local` reads; `git_cli` reads.

**Large, Edit only:** `write_file`, `edit_file`, `write_new_file` (review cards);
`changes_request`, `resolve_change`; `use_browser`; `run_local` commands,
`run_process`, and `git add/commit/branch/stash/switch`, each approved on a card.
There is no "always allow" offline.

**Never offered:** GitHub, web search, AWS, deploy watching, MCP, preview,
push, fetch and pull.

## Command sandbox

`scripts/sandbox_profile.py` wraps every offline command, process and git call
on macOS. A sandboxed command reaches only this computer, not the helper,
backend or Ollama ports; cannot read SurgicalAI's data, SSH, AWS, GPG, Ollama
keys or Keychains; writes only to the project and temp folders, never
`.git/hooks` or `.git/config`; and cannot start programs through `launchctl`,
`open` or AppleScript. The profile is tested on the Mac before first use, and
nothing runs if the test fails.

Limits: `run_local` needs the current Mac helper (an older one already on port
18765 is reused and runs nothing offline). Processes and git changes need the
backend on macOS, not Docker. A server you already run on another local port
that forwards to the internet is reachable.

## Offline browser

A separate Electron window with its own session: a dead proxy for everything
except this computer, no non-proxied WebRTC, no downloads or permissions, and
the three service ports blocked.

**Enforcement:** schema filter in `build_local_tools` plus the added tools;
names not offered are rejected before dispatch. Write/edit tools never write
disk from the loop; they emit `smart_result` proposals.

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

**Helper:** the Mac app starts its own helper; a checkout uses
`scripts/install-folder-helper.sh`. Without it, `run_local` is not offered; other offline tools still work.
