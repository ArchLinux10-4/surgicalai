#!/usr/bin/env bash
set -euo pipefail
_src="${BASH_SOURCE[0]}"
while [ -L "$_src" ]; do
  _dir="$(cd -P "$(dirname "$_src")" && pwd)"
  _src="$(readlink "$_src")"
  case "$_src" in /*) ;; *) _src="$_dir/$_src" ;; esac
done
ROOT="$(cd -P "$(dirname "$_src")/.." && pwd)"
RELEASE=0
if [ "${1:-}" = "--release" ]; then
  RELEASE=1
fi

if [ "$(uname -m)" != "arm64" ]; then
  echo "Apple Silicon (arm64) required."
  exit 1
fi
if ! node -e "const [a,b]=process.version.slice(1).split('.').map(Number); process.exit(a>22||(a===22&&b>=12)?0:1)"; then
  echo "Node 22.12+ required (found $(node -v))"
  exit 1
fi
if [ "$RELEASE" -eq 1 ]; then
  if [ -n "$(git -C "$ROOT" status --porcelain)" ]; then
    echo "Uncommitted changes. Commit or stash before --release."
    exit 1
  fi
  git -C "$ROOT" fetch origin main 2>/dev/null || true
  if ! git -C "$ROOT" branch -r --contains HEAD | grep -q 'origin/main'; then
    echo "HEAD must be on origin/main for --release."
    exit 1
  fi
fi

COMMIT="$(git -C "$ROOT" rev-parse HEAD)"
T="$(mktemp -d)"
cleanup() { rm -rf "$T"; }
trap cleanup EXIT

mkdir -p "$T/repo"
cd "$ROOT"
git ls-files -co --exclude-standard -z | rsync -a --from0 --files-from=- ./ "$T/repo/"

PIN="$T/repo/desktop/python-pin.json"
PY_ARCHIVE="$(python3 -c "import json; print(json.load(open('$PIN'))['archive'])")"
PY_TAG="$(python3 -c "import json; print(json.load(open('$PIN'))['releaseTag'])")"
PY_SHA="$(python3 -c "import json; print(json.load(open('$PIN'))['sha256'])")"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PY_TAG}/${PY_ARCHIVE}"

echo "Building frontend..."
(cd "$T/repo/frontend" && npm ci && npm run build)

echo "Fetching Python ${PY_ARCHIVE}..."
mkdir -p "$T/repo/desktop/build"
curl -fsSL "$PY_URL" -o "$T/repo/desktop/build/${PY_ARCHIVE}"
echo "${PY_SHA}  $T/repo/desktop/build/${PY_ARCHIVE}" | shasum -a 256 -c -
tar xzf "$T/repo/desktop/build/${PY_ARCHIVE}" -C "$T/repo/desktop/build"

grep -vi '^pytest' "$T/repo/backend/requirements.txt" > "$T/repo/desktop/build/req.txt"
"$T/repo/desktop/build/python/bin/python3" -m pip install --only-binary=:all: --no-cache-dir -r "$T/repo/desktop/build/req.txt"

OPIN="$T/repo/desktop/ollama-pin.json"
OLLAMA_URL="$(python3 -c "import json; print(json.load(open('$OPIN'))['url'])")"
OLLAMA_SHA="$(python3 -c "import json; print(json.load(open('$OPIN'))['sha256'])")"
echo "Fetching Ollama..."
curl -fsSL "$OLLAMA_URL" -o "$T/repo/desktop/build/Ollama-darwin.zip"
echo "${OLLAMA_SHA}  $T/repo/desktop/build/Ollama-darwin.zip" | shasum -a 256 -c -
rm -rf "$T/repo/desktop/build/Ollama.app"
unzip -q "$T/repo/desktop/build/Ollama-darwin.zip" -d "$T/repo/desktop/build"
test -d "$T/repo/desktop/build/Ollama.app"

RPIN="$T/repo/desktop/ripgrep-pin.json"
RG_URL="$(python3 -c "import json; print(json.load(open('$RPIN'))['url'])")"
RG_SHA="$(python3 -c "import json; print(json.load(open('$RPIN'))['sha256'])")"
RG_MEMBER="$(python3 -c "import json; print(json.load(open('$RPIN'))['binary'])")"
echo "Fetching ripgrep..."
curl -fsSL "$RG_URL" -o "$T/repo/desktop/build/ripgrep.tar.gz"
echo "${RG_SHA}  $T/repo/desktop/build/ripgrep.tar.gz" | shasum -a 256 -c -
rm -rf "$T/repo/desktop/build/bin"
mkdir -p "$T/repo/desktop/build/bin"
tar xzf "$T/repo/desktop/build/ripgrep.tar.gz" -C "$T/repo/desktop/build" "$RG_MEMBER"
mv "$T/repo/desktop/build/$RG_MEMBER" "$T/repo/desktop/build/bin/rg"
chmod +x "$T/repo/desktop/build/bin/rg"
test -x "$T/repo/desktop/build/bin/rg"

rsync -a --exclude tests --exclude __pycache__ --exclude .venv --exclude '.env*' --exclude '*.db' \
  "$T/repo/backend/" "$T/repo/desktop/build/backend/"
rm -rf "$T/repo/desktop/build/helper"
mkdir -p "$T/repo/desktop/build/helper"
cp "$T/repo/scripts/macos-folder-helper.py" "$T/repo/scripts/local_agent_core.py" "$T/repo/desktop/build/helper/"
rm -rf "$T/repo/desktop/build/frontend-dist"
cp -R "$T/repo/frontend/dist" "$T/repo/desktop/build/frontend-dist"
cp "$T/repo/frontend/public/icon-512.png" "$T/repo/desktop/build/icon.png"
WIDTH="$(sips -g pixelWidth "$T/repo/desktop/build/icon.png" 2>/dev/null | awk '/pixelWidth/{print $2}')"
if [ "${WIDTH:-0}" -lt 512 ]; then
  echo "icon.png must be at least 512px wide (got ${WIDTH:-0})"
  exit 1
fi

echo "Packaging Electron app..."
(cd "$T/repo/desktop" && npm ci && npx electron-builder --mac --arm64)

BUILT_DMG="$(ls -1 "$T/repo/desktop/dist/"*.dmg 2>/dev/null | head -1)"
if [ -z "$BUILT_DMG" ]; then
  echo "No dmg produced by electron-builder"
  exit 1
fi
echo "Running Mac app smoke test on $BUILT_DMG..."
node "$ROOT/scripts/smoke-mac-app.mjs" "$BUILT_DMG"

mkdir -p "$ROOT/desktop/dist"
rm -f "$ROOT/desktop/dist"/*.dmg
cp "$T/repo/desktop/dist/"*.dmg "$ROOT/desktop/dist/"
DMG="$(ls -1 "$ROOT/desktop/dist/"*.dmg | head -1)"
echo ""
echo "Built: $DMG"
echo "sha256: $(shasum -a 256 "$DMG" | awk '{print $1}')"
echo "commit: $COMMIT"