#!/usr/bin/env bash
# Get the latest SurgicalAI code and install the Mac app.
#
#   ./update-mac-app.sh
#
# Pulls origin/main, builds desktop/dist/SurgicalAI-*-arm64.dmg, then replaces
# /Applications/SurgicalAI.app. Accounts, keys, and chats stay in
# ~/Library/Application Support/SurgicalAI. This script never deletes that folder.
set -euo pipefail
_src="${BASH_SOURCE[0]}"
while [ -L "$_src" ]; do
  _dir="$(cd -P "$(dirname "$_src")" && pwd)"
  _src="$(readlink "$_src")"
  case "$_src" in
    /*) ;;
    *) _src="$_dir/$_src" ;;
  esac
done
cd "$(cd -P "$(dirname "$_src")" && pwd)"

SETTINGS="$HOME/Library/Application Support/SurgicalAI"
DEST="/Applications/SurgicalAI.app"

branch="$(git rev-parse --abbrev-ref HEAD)"
[ "$branch" = "main" ] || { echo "On '$branch', not main. Switch to main first."; exit 1; }

echo "Updating the Mac app from GitHub."
echo "Leaving accounts, keys, and chats in:"
echo "  $SETTINGS"

stashed=0
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Setting aside local edits so the pull can finish. They are restored afterward."
  git stash push -m "update-mac-app"
  stashed=1
fi

restore_stash() {
  if [ "$stashed" -eq 1 ]; then
    git stash pop || echo "Local edits are still in git stash. Run: git stash pop"
  fi
}

if ! git fetch origin || ! git pull --ff-only origin main; then
  restore_stash
  exit 1
fi
if [ "$stashed" -eq 1 ]; then
  if ! git stash pop; then
    echo "The pull worked, but local edits conflict. Resolve them, then run this script again."
    exit 1
  fi
  stashed=0
fi

./scripts/build-mac-app.sh

DMG="$(ls -1t desktop/dist/SurgicalAI-*-arm64.dmg | head -1)"
[ -n "$DMG" ] && [ -f "$DMG" ] || { echo "Build finished but no disk image was found."; exit 1; }

echo "Installing $DMG"
osascript -e 'tell application "SurgicalAI" to quit' >/dev/null 2>&1 || true
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  pgrep -x SurgicalAI >/dev/null 2>&1 || break
  sleep 0.5
done

attached="$(hdiutil attach -nobrowse -readonly "$DMG" 2>&1)"
mount=""
while IFS= read -r line; do
  case "$line" in
    *'/Volumes/'*) mount="/Volumes/${line#*\/Volumes/}" ;;
  esac
done <<<"$attached"
mount="${mount%"${mount##*[![:space:]]}"}"
[ -n "$mount" ] || { echo "Could not mount $DMG"; exit 1; }
cleanup_mount() { hdiutil detach "$mount" -force >/dev/null 2>&1 || true; }
trap cleanup_mount EXIT
app="$(find "$mount" -maxdepth 3 -name SurgicalAI.app -type d -print -quit)"
[ -n "$app" ] || { echo "The disk image does not contain SurgicalAI.app."; exit 1; }
rm -rf "$DEST"
ditto "$app" "$DEST"
xattr -dr com.apple.quarantine "$DEST" || true
trap - EXIT
cleanup_mount

echo ""
echo "Installed: $DEST"
echo "Disk image: $PWD/$DMG"
echo "Settings kept: $SETTINGS"
open "$DEST"
