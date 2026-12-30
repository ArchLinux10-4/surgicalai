# Deploying SurgicalAI

Read this before you merge, release, or tell anyone a change is "live". **Merging to `main` does not update every copy of the app.** There are four ways SurgicalAI runs, and each one picks up changes differently.

**For coding agents:** If the user asks to **deploy**, **ship**, or **release**, do **not** stop after merge and hosted auto-deploy. Unless the work is explicitly [hosted-only](#hosted-only-ship-rare), treat deploy as the [full product ship](#full-product-ship-default-for-most-prs) checklist (hosted **and** Mac). Saying "deployed" after only a PR merge is wrong for almost every feature change.

| Target | What it is | How it gets new code |
|---|---|---|
| Hosted web | Frontend on **Vercel**, backend on **Railway**, Postgres | Auto-deploy when `main` updates (see [Hosted web](#hosted-web-vercel--railway)) — **not sufficient for Mac users** |
| Mac app | Packaged `.app` with its own Python and frontend | **Only** a new GitHub Release (`mac-vX.Y.Z`) with a `*-arm64.dmg` — **Help → Check for Updates** does not see merge-to-`main` ([Mac app](#mac-app), [AGENTS.md](AGENTS.md)) |
| Docker (local) | `docker-compose.yml` on the developer's Mac | `./docker-pull-github-and-rebuild.sh` or `./docker-rebuild-local.sh` |
| Unpackaged local | `./start.sh`, `./start-dev.sh`, `./desktop.sh` | Pull `main` and restart |

Pick every row that must change. **Any change under `backend/`, `frontend/`, or `desktop/` that users should experience requires both hosted web and a Mac release**, because the `.app` bundles backend + frontend inside the dmg.

## Which script

The code is already on `main`. Run one of these from the repo root.

| You want | Run this |
|---|---|
| Pick an action from a menu (recommended) | `./scripts/menu.sh` |
| Mac app: build, test, and publish the dmg | `./scripts/publish-mac-release.sh "What changed"` |
| Docker: pull GitHub `main`, then rebuild | `./docker-pull-github-and-rebuild.sh` |
| Docker: rebuild the code already in this folder | `./docker-rebuild-local.sh` |
| Website (Vercel and Railway) | No script. Merging to `main` updates it. |

`./scripts/publish-mac-release.sh` reads the version from `desktop/package.json`. Bump that and merge it before you run the script. **Release notes are required.** Pass them as the argument: `./scripts/publish-mac-release.sh "What changed"` (or set `MAC_RELEASE_NOTES`). The script refuses an empty note or the generic "Mac release X.Y.Z." text, because users read the notes in **Help → Check for Updates**.

`./docker-pull-github-and-rebuild.sh` stops if you are not on `main` or you have uncommitted changes. `./docker-rebuild-local.sh` does not pull. Both keep accounts, keys, and settings.

## Full product ship (default for most PRs)

Use this when the change touches `backend/`, `frontend/`, or `desktop/` (features, fixes, agent tools, UI, config defaults, etc.). **Both tracks are required** unless [hosted-only](#hosted-only-ship-rare) applies.

| Step | Hosted web | Mac app |
|---:|---|---|
| 1 | Branch + PR; do not push to `main` directly | Same PR (version bump can be same PR or a fast-follow commit on `main`) |
| 2 | Pre-merge checks ([below](#before-you-merge-all-targets)) | Same |
| 3 | Merge to `main` | Merge version bump to `main` (`desktop/package.json` strictly above latest `mac-v*`) |
| 4 | Wait for Vercel + Railway deploy; `curl …/api/health` | `./scripts/build-mac-app.sh --release` on Apple Silicon, clean tree on `origin/main` |
| 5 | Smoke the feature on the Vercel site | `gh release create mac-vX.Y.Z …dmg --latest=false` ([Mac app](#mac-app)) |
| 6 | — | Verify **Help → Check for Updates** from an older installed build |

Do not mark the task done until **both** the health check **and** the updater (or an explicit user waiver of Mac) are satisfied.

## Hosted-only ship (rare)

Use this **only** when packaged users cannot be affected — for example Railway-only env var toggles with no code change, or docs/scripts outside the app bundle. **Not** for normal `backend/` / `frontend/` code changes: the Mac app copies those trees into the dmg at build time.

1. Branch, PR, merge to `main`.
2. Confirm Vercel + Railway deploy; `curl …/api/health`.
3. State clearly that **Mac users are unchanged** until a separate Mac release.

## The hosted/local split (read first)

`DATABASE_URL` decides the mode. In `backend/database.py`, `USE_POSTGRES = DATABASE_URL.startswith("postgres")`.

- **Hosted (Postgres):** Open Folder, `run_local`, and agent terminal processes are all off. Their routes return 404.
- **Local (SQLite):** those features are available.

Never set `DATABASE_URL` or `JWT_SECRET` in a local Docker or Mac setup. `DATABASE_URL` switches the app to hosted mode. Saved API keys decrypt with the secret stored in the database, so a different `JWT_SECRET` locks users out of their keys (see comments in `docker-compose.yml`).

## Before you merge (all targets)

1. Work on a branch and open a PR. Do not push to `main`.
2. Run only the tests that match the change. Do not run the whole suite by default. `scripts/refactor_gate.sh` runs everything, so use it only for pipeline refactors.
3. Compare failures to the frozen lists in `backend/tests/data/known_failures_*.txt`. Do not "fix" known baseline failures in an unrelated PR.
4. If you edited any top-level function in `backend/services/pipeline/`, regenerate the frozen manifests **with Python 3.13** and review the diff:
   ```bash
   cd backend && .venv/bin/python ../scripts/refactor/make_manifests.py
   git diff backend/tests/data
   ```
   Expect only changed hashes. No entries should be added or removed. Layout rules are in [AGENTS.md](AGENTS.md#pipeline-package-layout).
5. Tests that touch the database must patch `database.DB_PATH` and `database.DB_DIR` to a temp path. They are fixed when `database` is imported, so setting `SURGICALAI_STATE_DIR` inside a test is too late and writes to the real `~/.surgicalai`.
6. Frontend changes: run `npx tsc --noEmit` from `frontend/`.
7. Wait for PR checks. A Vercel preview deployment runs on every PR. Merge when it passes.
8. Never commit `.env`, `.env.local`, tokens, or keys.

## Hosted web (Vercel + Railway)

**Frontend (Vercel).** `vercel.json` rewrites every path to `/index.html` and disables caching for `/` and `/index.html`. Vercel builds a preview on each PR. The frontend reaches the backend through `VITE_API_URL` (see `frontend/.env.example`). Leave it empty for local dev, which uses relative `/api` paths.

**Backend (Railway).** `backend/railway.json` configures the service:
- builder: NIXPACKS
- start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- health check: `/api/health`
- restart: on failure

The root `Dockerfile` is the **local** image. Railway does not build it. Do not add local-only dependencies (Playwright, `requirements-local.txt`) to `backend/requirements.txt`.

**Cross-origin.** The backend allows the origins in the `ALLOWED_ORIGINS` env var (comma separated). When you add or change a frontend domain, update it on Railway, or the browser will block API calls.

**Not verifiable from the repo.** These live in the Vercel and Railway dashboards. Check them there instead of assuming:
- which branch auto-deploys (expected: `main`)
- the Railway service root directory (expected: `backend/`, since `railway.json` lives there)
- the values of `DATABASE_URL`, `JWT_SECRET`, `ALLOWED_ORIGINS`, and the GitHub App keys

If a change needs a new env var, say so in the PR description. Do not assume it exists.

**Verify after deploy:**
```bash
curl -fsS https://<railway-host>/api/health   # expect {"status":"ok",...}
```
Then load the Vercel site and confirm the new feature works against the hosted backend.

## Mac app

Run `./scripts/publish-mac-release.sh "What changed"` (notes are required). It does the build, the smoke test, and the GitHub release. The steps below are what that script runs.

The full checklist is in [AGENTS.md](AGENTS.md#shipping-changes-to-the-native-mac-app). That file is the source of truth. This section is the short version.

1. Bump `"version"` in `desktop/package.json`. It must be **strictly higher** than the newest `mac-v*` tag. Check with `gh release list`. Re-using a version does not help installed apps.
2. Merge that bump to `main`.
3. On an Apple Silicon Mac with Node 22.12+, from a clean tree whose `HEAD` is on `origin/main`:
   ```bash
   ./scripts/build-mac-app.sh --release
   ```
   It builds in a temp copy and takes several minutes (it re-signs every bundled `.so`). Before the dmg is copied into `desktop/dist`, `scripts/smoke-mac-app.mjs` boots the built app from the image (fresh data, first-time setup, authenticated chat UI). A failed smoke test aborts the build and leaves any previous `desktop/dist/*.dmg` untouched. Output: `desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg`. Do not run `npm ci` in the live repo tree.
4. Publish. The tag must match the version, and keep `--latest=false`:
   ```bash
   gh release create mac-vX.Y.Z desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg \
     --target "$(git rev-parse HEAD)" --latest=false \
     --title "SurgicalAI X.Y.Z" --notes "What changed"
   ```
   Always write real release notes. Users see them in the update dialog.
5. Verify from an older installed build: **Help → Check for Updates** must offer X.Y.Z with your notes.

Notes:
- The updater only offers releases tagged `mac-vX.Y.Z` that include a `*-arm64.dmg` asset and are not draft or prerelease.
- Never send the dmg through a browser. It gets the quarantine flag and macOS blocks the unsigned app. The in-app updater downloads it itself.
- After a good ship, pin a rollback baseline: a `release/X.Y.Z` branch and the `stable` tag and release on the same commit. Steps are in [AGENTS.md](AGENTS.md#pin-a-stable-baseline-rollbacks).
- Mac state lives in `~/Library/Application Support/surgicalai-desktop/.surgicalai`. An update keeps it and takes automatic DB backups under `backups/`. Schema changes must be additive (`CREATE TABLE IF NOT EXISTS`). `backend/tests/test_update_preserves_data.py` guards this.
- **In-app update rollback (0.1.21+):** the installer moves the current app to `previous-app/` under the state dir, swaps in the new build, then watches boot markers (`desktop/src/bootMarkers.mjs`). If the new app writes `boot-failed` or hangs without `boot-ok`, the swap script restores the previous app and writes `update-rolled-back.json`. Rollback on a clean quit is intentionally not attempted. Manual restore: copy `previous-app/SurgicalAI.app` back to `/Applications` if it is still there. The swap script is generated by the **installed** app, so automatic rollback applies from the **0.1.21 → 0.1.22** hop onward (not when upgrading from 0.1.19/0.1.20). `last-version` is written only after a successful UI boot (`boot-ok`), so a rolled-back app is not blocked by the downgrade guard.
- **Update progress window (0.1.116+):** something is on screen for the whole update, including while the app is quit and the files are swapped. The installing app writes progress to `progress.json` in its temp work folder (`desktop/src/updateProgress.mjs`) and starts a second, private launch of itself (`--sai-updater-helper`, routed at the top of `desktop/src/main.mjs`). That copy is built from the running app minus the Python, backend and Ollama payload (`buildHelperBundle`), so it takes a fraction of a second and survives the swap. It only reads the file. It closes when the new app writes `update-app-visible.json` (`recordAppVisible`, first launch after an update), or on done, rolled back, failed or cancelled. If it cannot start, the update runs exactly as before without it. `scripts/smoke-mac-app.mjs` proves the packaged build can start and close it. Like the swap script, this comes from the **installed** version: users first see it when updating *from* the version that ships it.
- The swap script moves the unpacked app into `/Applications` with a rename when the temp folder and `/Applications` are on the same volume (instant, however slow the disk), and falls back to `ditto` otherwise. The heavy unpack, with a progress bar, happens before the app quits.
- The Mac app ships the "Let agents use my computer" helper and starts it on launch. It does not ship Git or the AWS CLI.
- **Mac helper (`127.0.0.1:18765`):** only one runs at a time, and the app reuses whatever already answers there, including the background service from `docker-rebuild-local.sh`. That service runs `scripts/macos-folder-helper.py` from your checkout. The helper restarts itself within a few seconds when its files change (`git pull`, an edit or an app update). A helper started before 0.1.145 does not, so restart it once: `launchctl kickstart -k gui/$(id -u)/com.surgicalai.folder-helper`, or restart the Mac. A new file the helper imports must be added to `_SOURCES` in it and to the `cp` line in `scripts/build-mac-app.sh`.

## Docker (local)

```bash
./docker-pull-github-and-rebuild.sh   # git pull --ff-only origin main, then rebuild
./docker-rebuild-local.sh             # rebuild from the working tree, no pull
```

- The pull script refuses to run off `main` or with uncommitted changes.
- Both back up the live database from the `surgicalai-data` volume to `~/.surgicalai/docker-backups` (the last 5 are kept), rebuild with `docker compose up -d --build`, wait for the health check, and then **compare users, saved keys, and settings against the backup**. If anything changed, the script restores the backup.
- The app serves on `127.0.0.1:${SURGICALAI_PORT:-8000}`. Ports opened by agent processes inside the container are container ports. They are not reachable from the host unless forwarded.
- On macOS, `docker-rebuild-local.sh` also installs the folder helper (`com.surgicalai.folder-helper`, `127.0.0.1:18765`).

## Unpackaged local

```bash
./install.sh     # first time: venv, deps, frontend build
./start.sh       # production mode, uses the built frontend
./start-dev.sh   # hot reload for backend and frontend
./desktop.sh     # Electron shell against http://127.0.0.1:8000
```

These pick up `main` after a pull and restart. No release is needed.

## Quick decision guide

- **Default:** touched `backend/`, `frontend/`, or `desktop/` → [full product ship](#full-product-ship-default-for-most-prs) (hosted + Mac). Merging alone is not deploy.
- **Exception:** [hosted-only](#hosted-only-ship-rare) — document why Mac does not apply.
- Added a DB table or column: make it additive in both `_init_sqlite` and `_init_postgres`, and run `tests/test_update_preserves_data.py` (Mac updates preserve user data under `~/Library/Application Support/surgicalai-desktop/.surgicalai`).
- Added a new SSE event name: add it to both `backend/services/stream_events.py` and `frontend/src/api/streamEvents.ts` (a parity test compares them).
- Added or changed a tool: update the wiring parity tests (`test_agent_tool_spec.py`) and the pipeline manifests; assume Mac needs a release too.

## Do not

- Say a feature is deployed because a PR merged (hosted may be live; **Mac is not** without `mac-v*` + dmg).
- Run only the Railway/Vercel steps when the change lives in `backend/` or `frontend/` and users run the **packaged Mac app**.
- Re-use a `mac-v` tag or a version number that already has a release.
- Set `DATABASE_URL` or `JWT_SECRET` for local installs.
- Run `scripts/refactor_gate.sh` or the full test suite for a small change.
- Point tests at the real `~/.surgicalai` directory.
- Skip the Mac release when the change should reach packaged users.
