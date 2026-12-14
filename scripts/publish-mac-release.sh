#!/usr/bin/env bash
# Build the Mac app, smoke-test it, and publish the dmg.
# Version comes from desktop/package.json. Bump that and merge it to main first.
# Usage: ./scripts/publish-mac-release.sh "release notes"
# Release notes are required. Users see them in Help -> Check for Updates.
# You can also set MAC_RELEASE_NOTES instead of passing an argument.
set -euo pipefail

_src="${BASH_SOURCE[0]}"
while [ -L "$_src" ]; do
  _dir="$(cd -P "$(dirname "$_src")" && pwd)"
  _src="$(readlink "$_src")"
  case "$_src" in /*) ;; *) _src="$_dir/$_src" ;; esac
done
ROOT="$(cd -P "$(dirname "$_src")/.." && pwd)"
cd "$ROOT"

NOTES="${1:-${MAC_RELEASE_NOTES:-}}"
# Trim leading and trailing whitespace.
NOTES="$(printf '%s' "$NOTES" | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//')"
if [ -z "$NOTES" ]; then
  echo "Release notes are required. Users see them in Help → Check for Updates."
  echo "Usage: ./scripts/publish-mac-release.sh \"What changed\""
  exit 1
fi
if printf '%s' "$NOTES" | grep -Eq '^Mac release [0-9]+\.[0-9]+\.[0-9]+\.?$'; then
  echo "Release notes cannot be the generic \"Mac release X.Y.Z.\" text. Say what changed."
  exit 1
fi

if [ "$(uname -m)" != "arm64" ]; then
  echo "Apple Silicon (arm64) required."
  exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes. Commit or stash them first."
  exit 1
fi
git fetch origin main
if ! git branch -r --contains HEAD | grep -q 'origin/main'; then
  echo "HEAD must be on origin/main."
  exit 1
fi

VERSION="$(node -p "require('./desktop/package.json').version")"
TAG="mac-v${VERSION}"
DMG="desktop/dist/SurgicalAI-${VERSION}-arm64.dmg"

if gh release view "$TAG" >/dev/null 2>&1; then
  echo "${TAG} already exists. Bump desktop/package.json and merge that to main first."
  exit 1
fi

echo "Building ${VERSION}..."
./scripts/build-mac-app.sh --release

if [ ! -f "$DMG" ]; then
  echo "Smoke test did not produce ${DMG}. Nothing was published."
  exit 1
fi

SHA="$(shasum -a 256 "$DMG" | awk '{print $1}')"
echo "Publishing ${TAG}..."
gh release create "$TAG" "$DMG" \
  --target "$(git rev-parse HEAD)" \
  --latest=false \
  --title "SurgicalAI ${VERSION}" \
  --notes "$NOTES"

git push origin "HEAD:release/${VERSION}"

if launchctl print "gui/$(id -u)/com.surgicalai.folder-helper" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$(id -u)/com.surgicalai.folder-helper" \
    && echo "Restarted the Mac helper so it picks up this build."
fi

echo ""
echo "Published: https://github.com/ArchLinux10-4/surgicalai/releases/tag/${TAG}"
echo "sha256: ${SHA}"
echo "Help → Check for Updates on an older install should offer ${VERSION}."
