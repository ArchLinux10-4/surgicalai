# ⚡ SurgicalAI

**A local-first AI coding assistant and dev-ops control center.**
Surgical, AST-aware code edits, multi-step autonomous agent runs, a fully offline mode, and built-in panels for GitHub, Railway, Vercel, and Linear — all running on your own machine.

---

## Features

### Coding modes
- **Full chat** — a regular AI coding assistant chat with file/project context.
- **Surgical mode** — the AI reads a file's AST symbol map (not raw text), plans an exact change, and returns only the modified block. Every change shows a diff and a confidence score before it touches disk. File backups are taken automatically before every write.
- **Agent mode** — multi-step autonomous task planning and execution (Claude models only). Tasks are tracked per session/run, can be cancelled individually or all at once, and show live progress in a dedicated Mission Control panel.
- **Whole-file rewrite** — used automatically when Offline Mode is active (see below).

### Models
- Cloud: Claude (Sonnet 5.6, Sonnet 5.5, Sonnet 5, Opus, Haiku) and OpenAI (GPT-5.x family, o-series, GPT-4.1) — bring your own API key, stored encrypted in your local database (never in a cloud secret store).
- **Offline Mode** — run entirely without a cloud API key using **Ollama + Qwen2.5-Coder:7b**. Fully isolated codebase (`backend/services/offline/`) that never touches the Claude/OpenAI pipeline; is used whenever the offline switch is on or a local model is picked, even with a cloud key saved. Scoped deliberately to **plain chat + whole-file rewrite** — agent mode, tool-calling, and diff-style edits are evidence-backed as unreliable at the 7B scale and are intentionally not attempted offline.

### Multi-language AST support
- **Python** — native `ast` module (gold-standard accuracy).
- **JavaScript / TypeScript / JSX / TSX** — `tree-sitter`, with automatic regex-based error recovery when the grammar chokes on unusual syntax, and a full regex fallback if `tree-sitter` isn't available.
- Also supported: Go, Rust, Java, HTML, CSS, Markdown — plus a generic fallback for any other file type.

### Multi-user & auth
- First run creates an admin account; admins can create additional users, reset passwords, and see online/idle/offline presence.
- JWT-based sessions, bcrypt password hashing, self-service password change with complexity rules enforced server-side.

### Integrations (token-based, no OAuth app setup required)
Paste a personal API token in Settings for any of these — it's encrypted and stored per-user in your local database:
- **GitHub** — native PAT integration, plus a GitHub App flow for repo access.
- **Railway** — projects, deployments, and build/runtime logs via Railway's GraphQL API.
- **Vercel** — projects, deployments, and deployment logs via Vercel's REST API.
- **Linear** — search/list issues, view details, comment, and mark issues done.
- **Deploy Watcher** — polls your latest Vercel/Railway deployment and automatically extracts error lines from failed build logs.

### Other tools
- **Image Studio** — GPT-image generation and editing (multi-turn), via OpenAI's Responses API.
- **DataLab** — natural-language spreadsheet/CSV transforms (feature-flagged).
- Monaco-based code editor, Git panel (status/diff/commit), Live Preview, Test Runner panel, session file tray, and one-click session/all-file downloads.
- Voice input for chat.

### Data & privacy
- SQLite by default; automatically uses Postgres if `DATABASE_URL` is set.
- API keys and integration tokens are encrypted and stored in your own database — never sent anywhere except the relevant provider (OpenAI, Anthropic, GitHub, Railway, Vercel, Linear).
- File backups stored at `.surgicalai_backups/` next to each modified file.

---

**Deploying?** See [DEPLOYMENT.md](DEPLOYMENT.md) for hosted web, Mac app releases, and Docker rebuilds.

## Requirements

- Python 3 with `pip`
- Node.js with `npm`
- (Optional) [Ollama](https://ollama.com) — only needed if you want Offline Mode

`install.sh` verifies these are present before doing anything else.

---

## Install

```bash
cd surgicalai
chmod +x install.sh start.sh start-dev.sh
./install.sh
```

This will:
1. Create a Python virtual environment and install backend dependencies
2. Install frontend dependencies and build the production bundle
3. Optionally set up **Offline Mode** (interactive — asks whether you're on macOS Apple Silicon or Linux, then installs Ollama, starts its server, and pulls `qwen2.5-coder:7b`)

Every step logs full detail to `install-debug.log`, so a failed run can be diagnosed without reproducing it. Offline Mode setup is entirely optional and non-fatal — declining it, or a failure during it, never blocks the rest of the install.

Supported platforms: **Debian Linux** and **macOS (Apple Silicon)**.

---

## Desktop app (native Browser tab)

For a Cursor-like browser (native Chromium view on your GPU instead of a streamed canvas), run SurgicalAI in Docker as usual, then in another terminal:

```bash
./desktop.sh
```

The shell loads `http://127.0.0.1:8000` by default. Override with `SURGICALAI_URL` (and `SURGICALAI_BACKEND` if the API is elsewhere). The first run installs Electron under `desktop/`.

Without the desktop app, the Browser tab still works in your normal browser using **Stream** mode (headless Chromium in Docker) or **Preview** for localhost (iframe).

**Stream image quality** (the canvas JPEG): defaults to quality 70. In `docker-compose.yml` (or `.env.local` loaded by compose), set `SURGICALAI_BROWSER_SCREENCAST_QUALITY: "90"` (40–100) and rebuild. Optional: `SURGICALAI_BROWSER_DSF: "2"` for a sharper page capture (max 2). After the page is still for ~0.7s, sharpen swaps in a PNG frame unless a text field is focused (caret blink). Best quality: `./desktop.sh` (native view, not a JPEG stream).

### Mac app (download and drag to Applications)

For users who should not install Docker, Python, or Node: build an Apple Silicon disk image, publish it on [GitHub Releases](https://github.com/ArchLinux10-4/surgicalai/releases) (`mac-vX.Y.Z` tags), and they drag **SurgicalAI** into **Applications**.

**Install (end users):**
1. Download `SurgicalAI-X.Y.Z-arm64.dmg` from a release.
2. Open the disk image and drag **SurgicalAI** to **Applications**.
3. First launch: macOS may block the app. Open **System Settings → Privacy & Security** and choose **Open Anyway** (this can repeat after each downloaded update until the app is signed with an Apple Developer ID).

The installed app starts its own server. It does not use Docker. Your existing Docker or `./start.sh` setup is unchanged.

**Data and updates:** Chats, settings, and saved API keys live in `~/Library/Application Support/surgicalai-desktop/.surgicalai` (not inside the app). When you install a newer version over the old one, that folder is kept; the app also keeps automatic database backups under `backups/` there. Feature toggles (git, local computer, processes, web search, review) default on for new installs; offline mode defaults off. An update never resets a value you already saved. From 0.1.5 on, **Help → Check for Updates** installs the new app into **Applications** and reopens it. When you update from 0.1.116 or newer, a progress window shows every step (download, prepare, close app, install, restart) and stays on screen until the new app's window appears, so the Mac is never left looking idle during an update. Do not open the disk image from the browser for an update: macOS blocks that download because the app is unsigned. The first copy, if it was downloaded in a browser, can still need **System Settings → Privacy & Security → Open Anyway** once.

**Remove completely:** Drag SurgicalAI to the Trash, then delete `~/Library/Application Support/surgicalai-desktop/`.

**GitHub in the Mac app:** Settings → GitHub has the same GitHub App panel as the hosted app. The App's private key is never shipped, so the Mac app signs in with GitHub's device flow instead: click **Connect GitHub**, enter the short code on github.com, then install the App on your account or org and choose repositories. The app then acts with your own App token, limited to the repositories you chose and the permissions the App was granted. New connections start read-only; switch to **Read + write** to let the git agent push, open pull requests, and merge. A personal access token still works as a fallback. This needs **Enable Device Flow** turned on and **user-to-server token expiration** opted out in the GitHub App's settings (the Mac app cannot refresh expiring tokens, which would need the App's client secret).

**Agent processes (local Mac app):** With a repository folder open, agents can start long-running commands (for example `npm run dev`) in a PTY per chat. You approve starts and terminal input from the same approval card pattern as git and local commands. A **Processes** chip by the composer lists running jobs, streams output, and lets you stop or ask the agent about them. Toggle the tool under Settings → Agent processes. Not available on hosted installs or without an open folder. In Docker, published URLs are container ports unless you forward them.

**Project preview (local Mac app):** When Sandpack cannot render a real app, open a file preview and choose **Run dev server**. SurgicalAI runs that folder's `npm install` (only after you confirm the command and the folder) and then its `dev` or `start` script as a normal process on this Mac, and opens the printed localhost URL in the in-app Browser. It is not a virtual machine. The server stops when you press Stop, close the chat, or quit. Edits stay in the chat until you save them to the folder, unless that folder has auto-apply on. Hosted installs (Vercel and Railway) and Docker keep Sandpack only. Node.js is not bundled in the app; a Mac without it shows "Install Node.js to run project previews."

To verify this feature against a built dmg (real Vite project, real `npm install`, the packaged app driven over CDP; needs network): `node scripts/e2e-project-preview.mjs desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg`. Set `E2E_SHOTS=<dir>` to keep a screenshot per step.

To verify that a plan's Build streams live code in the Plan view (fake slow model server, packaged app over CDP, no API keys needed): `node scripts/e2e-plan-build-stream.mjs desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg [--view plan|chat] [--model gpt-6.2-sol]`. `scripts/e2e_plan_stream.py` is the backend-only version of the same check.

**Not included in the Mac app:** bundled Git or the AWS CLI. Git and AWS still work if those tools are already on your Mac.

**Offline mode:** the Mac app includes Ollama and runs its own copy on this Mac, with cloud models turned off. Models are not downloaded until you press Download in Settings → Models. Three optional large models need a 32 GB Mac: **Qwen3.8 27B** (~18 GB download), **Muse Glimmer 1.5 30B** (~19 GB) and **Qwen4 35B-A3B** (~37 GB, very slow at 32 GB). They can read files, images, spreadsheets and the open folder, and in Edit mode, after you approve a card, run commands, processes and local git changes inside a sandbox with no internet. With Browser agent tools on, they can open pages served by this Mac in a separate window. Qwen2.5-Coder 7B and Qwen3 14B Uncensored can only read. While offline, the local model summarizes long chats and updates "Your memory", cloud models do not see that memory or recall offline chats, the app does not check Anthropic credits, and it looks for updates only when you choose **Help → Check for Updates**. The three large models can also draft a plan and Build it on this Mac, ending in changes you review; Build does not run a local QA pass. What can still go out: Resume, and Build with a smaller local model, use a cloud model after you confirm; continuing an offline chat on a cloud model sends its history; a save that fails can send that file's code to Claude; and features you open that use an online service still do.

**Semantic code search (local Mac app, off by default):** Settings → Models → Semantic code search lets the agent find code by meaning ("where do we retry failed payments") when it does not know what anything is called. It uses the Ollama app that ships with SurgicalAI and a one-time ~0.64 GB embedding model (`qwen3-embedding:0.6b`); your code is turned into vectors on this Mac and never leaves it. Indexing runs in the background and resumes if you quit, and Settings shows an estimate from your own Mac's speed. The first index of a large folder takes minutes (about 9 minutes for this 721-file repo on an M1 Max, roughly 3x longer with no GPU). Measured on this repo: the right file is in the top 5 for 9 of 12 test questions and in the top 10 for 11 of 12. Hosted installs do not have it. `scripts/eval_semantic.py` reproduces the measurement.

**Build (maintainers, Apple Silicon Mac):** See [AGENTS.md](AGENTS.md) for the full checklist agents should follow after Mac-facing changes (merge alone does not update installed apps via **Help → Check for Updates**).

```bash
# bump "version" in desktop/package.json, commit, push to main
./scripts/build-mac-app.sh
# or for a release build (clean tree, on origin/main):
./scripts/build-mac-app.sh --release
gh release create mac-vX.Y.Z desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg \
  --target "$(git rev-parse HEAD)" --latest=false \
  --title "SurgicalAI X.Y.Z" --notes "What changed"
```

The build caches its slow, rarely changing inputs in `~/Library/Caches/SurgicalAI-build` (the Python runtime and its pip dependencies, the Ollama app, the pinned downloads, `node_modules`, and the built frontend). Each entry is keyed by a hash of what produced it, so a changed input always rebuilds and an unchanged one is reused: a Python-only change skips the frontend build, and a frontend-only change skips the Python and Ollama setup. The Python dependency entry also expires after 7 days (`SURGICALAI_DEPS_TTL_DAYS`) because `requirements.txt` uses `>=`. `./scripts/build-mac-app.sh --fresh` ignores the cache and `--clean-cache` deletes it. The build prints time per stage and which cache entries hit at the end. Packaging, signing and the dmg smoke test always run.

Developers who use `./desktop.sh` against Docker on port 8000 are unaffected.

## Run

**Production mode** (uses the built frontend):
```bash
./start.sh
```

**Dev mode** (hot reload on both backend + frontend):
```bash
./start-dev.sh
```

---

## First-Time Setup

1. Open the app — the first visit prompts you to create an admin account.
2. Go to **Settings** and either:
   - Add an OpenAI and/or Anthropic API key, or
   - Turn on **Offline Mode** if you ran the Ollama setup during install.
3. (Optional) Connect GitHub, Railway, Vercel, and/or Linear from their Settings panels by pasting a personal API token — no OAuth app registration needed.
4. Open a project folder from the sidebar and start chatting, or switch to **Surgical** mode for AST-aware targeted edits, or use **Agent mode** for multi-step autonomous tasks (Claude models only).

---

## Let agents use your Mac

The Docker app cannot run macOS commands by itself. `./docker-rebuild-local.sh` installs a small helper in your user session (`com.surgicalai.folder-helper`). It listens on `127.0.0.1:18765` and is the only process that runs commands or writes files on the Mac.

It is on by default (**Settings → This Mac → Let agents use my computer**); turn it off there any time. The Mac app starts its own copy of the helper when it opens, so the LaunchAgent is only needed for Docker.

What the agent can do, and when it asks:

- Reads (`ls`, `cat`, `rg`, and listing a folder) run immediately inside the open folder.
- Changes, installs, and network commands show an approval card. **Allow once** runs it this time. **Always allow** remembers that command prefix.
- Deletes, shell scripts (`bash -lc`), dotfiles, and paths outside the open folder always ask. They cannot be set to Always allow.
- `git`, `gh`, and `aws` keep their own tools. `sudo` is refused.

The helper token is `~/.surgicalai/local-agent-token` (mode 0600). Each call is appended to `~/.surgicalai/local-agent.log` with the command path and exit code, not the file contents. Turn the setting off to remove the tool from new chats. A command result is shown in full or not at all: output over 100,000 characters is refused with a hint to narrow the command, because a cut listing can hide the rows that matter. Ask and Plan can run 8 read commands per message.

The first time the helper touches Desktop, Documents, or Downloads, macOS asks for Files and Folders access for that folder. Allow it. Full Disk Access is not required.

---

## Project Structure

```
surgicalai/
├── backend/
│   ├── main.py                        # FastAPI entry point
│   ├── database.py                    # SQLite/Postgres, settings, users, chat history
│   ├── auth_utils.py / crypto_utils.py # JWT + encrypted key storage
│   ├── requirements.txt
│   ├── models/schemas.py              # Pydantic models
│   ├── services/
│   │   ├── ast_parser.py              # Multi-language AST/symbol-map parser
│   │   ├── pipeline/                  # Architect + Surgeon package (facade + modules; see AGENTS.md)
│   │   ├── surgical_editor.py         # Applies validated changes to files
│   │   ├── task_planner.py / task_runner.py  # Agent mode (Claude-only)
│   │   ├── offline/                   # Isolated Offline Mode (Ollama/Qwen2.5-Coder)
│   │   ├── datalab/                   # Spreadsheet/CSV transform engine
│   │   ├── github_app_auth.py, github_context_tools.py, github_natural_tag.py
│   │   ├── deploy_status.py
│   │   └── git_service.py
│   └── routers/
│       ├── auth.py                    # Login, setup, admin user management
│       ├── chat.py                    # Chat sessions + streaming
│       ├── surgical.py / tasks.py     # Surgical apply / agent task control
│       ├── files.py / session_files.py
│       ├── git.py / github.py / github_app.py
│       ├── railway.py / vercel.py / linear.py / deploy_watch.py
│       ├── images.py                  # Image Studio
│       ├── datalab.py
│       └── settings.py
├── frontend/
│   └── src/
│       ├── App.tsx, stores/appStore.ts (Zustand), types/index.ts
│       └── components/
│           ├── Layout.tsx, Sidebar.tsx, ChatPanel.tsx, CodePanel.tsx
│           ├── SurgicalPanel.tsx, DiffView.tsx, InlineDiffCard.tsx
│           ├── AgentMissionControl.tsx, TaskListPanel.tsx
│           ├── GitHubPanel.tsx, GitHubAppPanel.tsx, GitHubCommitModal.tsx
│           ├── RailwayPanel.tsx, VercelPanel.tsx, LinearPanel.tsx
│           ├── DeployStatusPanel.tsx, DeployWatcher.tsx
│           ├── ImageStudio.tsx, DataLabModal.tsx, LivePreview.tsx
│           ├── TestRunnerPanel.tsx, AdminUsersPanel.tsx, SettingsModal.tsx
│           └── DownloadAllButton.tsx, DownloadSessionButton.tsx
├── install.sh
├── start.sh
└── start-dev.sh
```

---

## Git from chat

With an open folder and GitHub connected, the agent can run git on that folder. The classifier and runner are `backend/services/git_cli.py`. It is on by default; turn it off in Settings → Git. Reads and commits on a branch other than the default run on their own. Push, opening a pull request, and merging wait for an approval card. `reset --hard`, force push, and rebase are refused.

On the hosted web app, the GitHub App installation token is passed only in the environment of that git command. On the Mac app, the token from device sign-in (or, as a fallback, the personal access token from Settings → GitHub) is used the same way. No token is written to `.git/config`. Repo hooks still run. On a Linux Docker host, files created in a bind-mounted folder are owned by the container user. Docker Desktop on macOS maps that back to your user.

## Troubleshooting

**Backend won't start:**
```bash
cd backend && python3 -m pip install -r requirements.txt
```

**Frontend not loading:**
```bash
cd frontend && npm install && npm run build
```

**API key issues:** Settings → re-enter and verify your key for the provider you're using.

**Port 8000 in use:**
```bash
kill $(lsof -ti:8000) && ./start.sh
```

**Offline Mode setup failed:** re-run `./install.sh` any time, or check `install-debug.log` for the exact error (port conflicts, missing `zstd`, or a slow model pull are the most common causes).

**Integration not connecting (GitHub/Railway/Vercel/Linear):** make sure the pasted token has the right scopes for that provider, and check Settings → the integration's panel for the specific error returned by their API.
