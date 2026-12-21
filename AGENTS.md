# Notes for coding agents

**Deploying or releasing anything? Read [DEPLOYMENT.md](DEPLOYMENT.md) first.** It covers hosted web (Vercel + Railway), the Mac app, Docker, and what must happen before a merge. The Mac release checklist below is the source of truth for Mac builds.

## Shipping changes to the native Mac app

**Merging code to `main` does not update apps people already installed.** The packaged app runs Python and the frontend baked into its `.app` bundle. **Help → Check for Updates** only offers a build that is already on GitHub Releases.

### What the updater checks

Implemented in [desktop/src/pure.mjs](desktop/src/pure.mjs) (`latestMacRelease`) and [desktop/src/updates.mjs](desktop/src/updates.mjs):

- Fetches `https://api.github.com/repos/ArchLinux10-4/surgicalai/releases?per_page=30`
- Considers only non-draft, non-prerelease releases whose tag matches `mac-vX.Y.Z` (semver)
- Requires a release asset whose name ends with `-arm64.dmg`
- Compares that version to `app.getVersion()` from [desktop/package.json](desktop/package.json) at **build time**
- If the newest eligible tag is greater, the app downloads that dmg itself, copies `SurgicalAI.app` to `/Applications`, clears the quarantine flag, quits, and reopens. Do not send the dmg through the browser. A browser download sets `com.apple.quarantine`, and macOS then blocks the unsigned app with “Apple could not verify SurgicalAI.app”. The installer lives in [desktop/src/macUpdateInstall.mjs](desktop/src/macUpdateInstall.mjs).

Re-publishing the **same** version number with a new dmg does **not** help users who are already on that version; bump **patch** (or higher) every time you ship Mac-facing fixes.

### Maintainer checklist (after Mac-relevant changes land on `main`)

1. **Bump** `"version"` in [desktop/package.json](desktop/package.json) so it is **strictly higher** than the latest `mac-v*` tag on GitHub.
2. **Commit and push** that bump on `main` (or merge a PR that includes it).
3. **Build** on an Apple Silicon Mac with Node 22.12+:
   ```bash
   ./scripts/build-mac-app.sh --release
   ```
   `--release` requires a **clean** working tree and `HEAD` contained in `origin/main` ([scripts/build-mac-app.sh](scripts/build-mac-app.sh)). The script runs `scripts/smoke-mac-app.mjs` on the dmg before publishing; do not skip it.
4. **Boot markers:** `desktop/src/bootMarkers.mjs` defines filenames the update swap script watches. Do not remove or rename boot marker writing without updating `macUpdateInstall.mjs` and the smoke test. The update progress window also depends on `update-app-visible.json` (written by `main.mjs` on the first launch after an update) and on the `progress.json` protocol in `desktop/src/updateProgress.mjs`; keep the window a read-only viewer so a failure in it can never affect an install.
5. **Publish** the dmg (tag must match the bumped version):
   ```bash
   gh release create mac-vX.Y.Z desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg \
     --target "$(git rev-parse HEAD)" --latest=false \
     --title "SurgicalAI X.Y.Z" --notes "What changed"
   ```
   **Release notes are mandatory:** say what changed in plain language. Users read them in **Help → Check for Updates**. `./scripts/publish-mac-release.sh "What changed"` refuses to run without notes.

   Keep `--latest=false` so the existing `stable` release can keep the GitHub **Latest** badge; Mac clients use the highest `mac-v*` version, not `latest`.

6. **Verify** from an older installed build: **Help → Check for Updates** should offer X.Y.Z and the notes you wrote.

### Pin a stable baseline (rollbacks)

After a good ship, keep three pointers on the **same commit** as the `mac-vX.Y.Z` release (no need to reuse `mac-v*` tags):

1. **Versioned Mac release** — `mac-vX.Y.Z` + dmg (updater uses this; treat as immutable).
2. **Source branch** — `git push -u origin release/X.Y.Z` at that commit (safe checkout without moving tags).
3. **`stable` tag + release** — move annotated tag `stable` to that commit, refresh [stable release](https://github.com/ArchLinux10-4/surgicalai/releases/tag/stable) notes, attach the same dmg, keep `--latest` on **stable** (not on `mac-v*`).

### When to run this workflow

- Any change that should reach **packaged** users: backend, frontend, or desktop shell code copied into the dmg.
- **Not required** for Docker-only or `./start.sh` / unpackaged `./desktop.sh` workflows; those pick up `main` after a restart/rebuild.

### Do not

- Assume a merged PR alone updates installed Mac apps.
- Reuse a `mac-v` tag that already has a release (create the next semver instead).
- Run `npm ci` in the developer’s live repo tree for a release build; the script copies files to a temp dir (see build script).
- Commit secrets (`.env`, tokens) as part of release prep.

End-user install and data paths are documented in [README.md](README.md) under **Mac app**.

## Pipeline package layout

`backend/services/pipeline/` is a package. Callers import the facade (`services.pipeline`); implementation lives in leaf modules. The package was created by [scripts/refactor/split_pipeline.py](scripts/refactor/split_pipeline.py) from [scripts/refactor/module_map.json](scripts/refactor/module_map.json); that script is a retired one-time tool (it regenerated from the old monolith).

Allowed import DAG (layering test enforces this; nothing else):

- `common` → (nothing)
- `file_manifest`, `file_requests`, `model_caps`, `prompts` → `common`
- `llm_calls` → `common`, `model_caps`
- `file_context` → `common`, `file_manifest`, `file_requests`
- `chat_stream` → `common`, `file_context`, `file_requests`, `llm_calls`, `model_caps`, `prompts`
- `json_repair` → `common`
- `plan_window` → (nothing)
- `qa` → `common`, `json_repair`, `llm_calls`, `prompts`
- `snippet_apply` → `common`
- `natural_pipeline` → `common`, `file_context`, `file_manifest`, `file_requests`, `json_repair`, `llm_calls`, `model_caps`, `plan_window`, `prompts`, `qa`, `snippet_apply`
- `tool_specs` → (nothing)
- `smart_pipeline` → `common`, `file_context`, `file_manifest`, `json_repair`, `llm_calls`, `model_caps`, `prompts`, `qa`, `snippet_apply`, `tool_specs`
- `__init__` (facade) → every module above, leaf-first

Rules:

- Do **not** `import services.pipeline` or `from services.pipeline import …` from inside the package (use relative imports).
- Edit the **home module** that owns a name; tests and production code keep patching / importing the **facade** (`services.pipeline.X`). A permanent `_PipelineModule` shim in `__init__.py` forwards `setattr` so monkeypatches reach the moved functions.
- Modules are hand-maintained. After intentionally editing or removing a pipeline function, refresh snapshots with `cd backend && SURGICALAI_STATE_DIR="$(mktemp -d)" DATABASE_URL= .venv/bin/python ../scripts/refactor/make_manifests.py` (no `--base-sha`, Python 3.13, temp state dir) and review the diff.
- Source-reading tests use `backend/tests/pipeline_source.py` (`pipeline_source()` / `pipeline_files()`), not a hard-coded path to a single file.
- Gate regressions with `scripts/refactor_gate.sh` against the frozen known-failure lists under `backend/tests/data/`.
- Use `git blame -C -C <file>` to see pre-split authorship (moved lines are detected from `__init__.py` in the generate commit).

## Symbol labels (which symbol an edit names)

The model's `symbol` field is a hint, not evidence. [`backend/services/symbol_label.py`](backend/services/symbol_label.py) owns the label-to-symbol decision; `_fuzzy_find_symbol` is a thin wrapper over it.

- A file path (or `file::symbol`) is a file-level edit. The prompt tells the model to use the filename for an import or module constant, so it is a normal label and never names a symbol.
- A name resolves when it is exact, differs only in case or naming style, goes through an indexed ancestor (`A.b`), or appears as a whole word in a phrase. Several candidates, or none, give no answer. The edit's `old_code` or line numbers decide next (`resolve_symbol_for_edit`), then the correction round.
- Do not add similarity guessing (substring, shared words, shared letters, edit distance). An edit with no anchor replaces the whole symbol it was matched to, so a wrong pick destroys unrelated code. On this repo's files the old matcher was wrong 13% of the time.
- Measure any change to the matcher with `cd backend && .venv/bin/python tests/symbol_match_sim.py --examples`, and keep `tests/test_symbol_label_corpus.py` green.

## Domain guides (conditional agent prompts)

Area-specific prompt guides live in [`backend/services/domain_guides/`](backend/services/domain_guides/). They are **not** part of always-on prompts (`NATURAL_SYSTEM`, `PLAN_BEST_PRACTICES`, tool specs).

- Injected only when a guide’s match rule fires (`domain_guides_block` → Edit/Agent in `natural_pipeline`, Ask/Plan in `compose_ask_plan`, context meter in `compose_edit`).
- Unmatched turns get `""` — ordinary coding prompts must stay byte-identical aside from this empty path.
- Kill switch: setting `domain_guides=off`.
- Add a guide: new leaf module exporting a `Guide`, append it in `registry._load_guides()`, add cases in `tests/test_domain_guides.py`. Prefer `match="message"` for design/product asks; use `paths` / `message_and_paths` when a future area (e.g. infosec) should key off file paths.