# Notes for coding agents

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
   `--release` requires a **clean** working tree and `HEAD` contained in `origin/main` ([scripts/build-mac-app.sh](scripts/build-mac-app.sh)).
4. **Publish** the dmg (tag must match the bumped version):
   ```bash
   gh release create mac-vX.Y.Z desktop/dist/SurgicalAI-X.Y.Z-arm64.dmg \
     --target "$(git rev-parse HEAD)" --latest=false \
     --title "SurgicalAI X.Y.Z" --notes "What changed"
   ```
   Keep `--latest=false` so the existing `stable` release can keep the GitHub **Latest** badge; Mac clients use the highest `mac-v*` version, not `latest`.

5. **Verify** from an older installed build: **Help → Check for Updates** should offer X.Y.Z and the notes you wrote.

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