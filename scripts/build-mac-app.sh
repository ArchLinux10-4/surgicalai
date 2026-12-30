#!/usr/bin/env bash
# Build the Mac app dmg and smoke-test it.
#
#   ./scripts/build-mac-app.sh                 local build from the working tree
#   ./scripts/build-mac-app.sh --release       clean tree on origin/main only
#   ./scripts/build-mac-app.sh --fresh         ignore the build cache, rebuild everything
#   ./scripts/build-mac-app.sh --clean-cache   delete the build cache and exit
#
# The build runs in a temp copy of the repo (never in your live tree). Slow, rarely
# changing inputs are cached by content under ~/Library/Caches/SurgicalAI-build
# (override with SURGICALAI_BUILD_CACHE). A cache entry is only used when its key,
# a hash of exactly what produced it, matches, so a changed input always rebuilds:
#
#   downloads      Python / Ollama / ripgrep archives, by pinned sha256 (re-verified on use)
#   python-env     the bundled Python with pip deps: python-pin.json + requirements.txt
#                  (requirements use >=, so entries also expire after
#                  SURGICALAI_DEPS_TTL_DAYS, default 7, to pick up dependency updates)
#   ollama-app     the unzipped Ollama.app, by pinned sha256
#   frontend-dist  the built frontend: every file under frontend/ + node version + VITE_* env
#   node-modules   frontend/ and desktop/ installs: package.json + lockfile + node + arch
#
# Always re-run, never cached: copying the backend, electron-builder packaging and signing,
# and the dmg smoke test. A summary of cache hits and per-stage time prints at the end.
set -euo pipefail
_src="${BASH_SOURCE[0]}"
while [ -L "$_src" ]; do
  _dir="$(cd -P "$(dirname "$_src")" && pwd)"
  _src="$(readlink "$_src")"
  case "$_src" in /*) ;; *) _src="$_dir/$_src" ;; esac
done
ROOT="$(cd -P "$(dirname "$_src")/.." && pwd)"

CACHE="${SURGICALAI_BUILD_CACHE:-$HOME/Library/Caches/SurgicalAI-build}"
DEPS_TTL_DAYS="${SURGICALAI_DEPS_TTL_DAYS:-7}"
RELEASE=0
FRESH=0
for arg in "$@"; do
  case "$arg" in
    --release) RELEASE=1 ;;
    --fresh) FRESH=1 ;;
    --clean-cache) rm -rf "$CACHE"; echo "Removed $CACHE"; exit 0 ;;
    -h|--help) sed -n '2,24p' "$_src" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)"; exit 2 ;;
  esac
done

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
TIMES="$T/.times"
REPORT="$T/.report"
: > "$TIMES"
: > "$REPORT"

STAGE_NAME=""
STAGE_T0=0
stage_end() {
  if [ -n "$STAGE_NAME" ]; then
    printf '%5ss  %s\n' "$(( $(date +%s) - STAGE_T0 ))" "$STAGE_NAME" >> "$TIMES"
    STAGE_NAME=""
  fi
}
stage() {
  stage_end
  STAGE_NAME="$1"
  STAGE_T0="$(date +%s)"
  echo "==> $1"
}
note() { printf '  %-14s %s\n' "$1" "$2" >> "$REPORT"; }

cleanup() {
  stage_end
  echo ""
  echo "Build time by stage:"
  cat "$TIMES"
  echo "Cache ($CACHE):"
  cat "$REPORT"
  rm -rf "$T"
}
trap cleanup EXIT

# ── cache helpers ───────────────────────────────────────────────────────────

hash_stdin() { shasum -a 256 | cut -c1-20; }
pin() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$1" "$2"; }

# Copy a tree with APFS clones (instant, no extra disk) and fall back to a plain copy.
clone_tree() {
  rm -rf "$2"
  mkdir -p "$(dirname "$2")"
  cp -cRp "$1" "$2" 2>/dev/null || { rm -rf "$2"; cp -Rp "$1" "$2"; }
}

# cache_hit KIND KEY [MAX_AGE_DAYS]
cache_hit() {
  [ "$FRESH" -eq 0 ] || return 1
  local entry="$CACHE/$1/$2"
  [ -f "$entry/.ok" ] && [ -d "$entry/payload" ] || return 1
  if [ -n "${3:-}" ] && [ -n "$(find "$entry/.ok" -mtime "+$3" 2>/dev/null)" ]; then
    return 1
  fi
  return 0
}

# cache_restore KIND KEY DEST
cache_restore() {
  clone_tree "$CACHE/$1/$2/payload" "$3"
  touch "$CACHE/$1/$2"
}

# cache_put KIND KEY SRC. Written to a temp dir and moved in, so a build that is
# interrupted or running at the same time never leaves a half-written entry.
cache_put() {
  local kind="$1" key="$2" src="$3"
  local dest="$CACHE/$kind/$key" tmp="$CACHE/$kind/.tmp.$key.$$"
  mkdir -p "$CACHE/$kind"
  rm -rf "$tmp"
  mkdir "$tmp"
  if clone_tree "$src" "$tmp/payload"; then
    : > "$tmp/.ok"
    rm -rf "$dest"
    mv "$tmp" "$dest"
  else
    rm -rf "$tmp"
    echo "Could not write the $kind cache entry (continuing without it)."
    return 0
  fi
  # Keep the two most recently used entries per kind, drop leftovers from killed builds.
  ls -1t "$CACHE/$kind" 2>/dev/null | tail -n +3 | while IFS= read -r old; do rm -rf "$CACHE/$kind/$old"; done
  find "$CACHE/$kind" -maxdepth 1 -name '.tmp.*' -mtime +1 -exec rm -rf {} + 2>/dev/null || true
}

# fetch_pinned URL SHA256 -> sets FETCHED to the verified file in the download cache
FETCHED=""
fetch_pinned() {
  local url="$1" sha="$2" f="$CACHE/downloads/$2"
  mkdir -p "$CACHE/downloads"
  if [ "$FRESH" -eq 0 ] && [ -f "$f" ] && [ "$(shasum -a 256 "$f" | awk '{print $1}')" = "$sha" ]; then
    touch "$f"
    note "download hit" "$(basename "$url")"
  else
    rm -f "$f" "$f.part"
    echo "Downloading $(basename "$url")..."
    curl -fsSL --retry 3 "$url" -o "$f.part"
    if [ "$(shasum -a 256 "$f.part" | awk '{print $1}')" != "$sha" ]; then
      rm -f "$f.part"
      echo "Checksum mismatch for $url"
      exit 1
    fi
    mv "$f.part" "$f"
    note "download MISS" "$(basename "$url")"
    ls -1t "$CACHE/downloads" 2>/dev/null | tail -n +7 | while IFS= read -r old; do rm -f "$CACHE/downloads/$old"; done
  fi
  FETCHED="$f"
}

# install_node_modules DIR KIND. Same result as `npm ci`, skipped when the lockfile is unchanged.
install_node_modules() {
  local dir="$1" kind="$2" key
  key="$( { node -v; uname -m; cat "$dir/package.json" "$dir/package-lock.json"; } | hash_stdin )"
  if cache_hit "$kind" "$key"; then
    cache_restore "$kind" "$key" "$dir/node_modules"
    note "$kind hit" "$key"
  else
    (cd "$dir" && npm ci --prefer-offline --no-audit --no-fund)
    cache_put "$kind" "$key" "$dir/node_modules"
    note "$kind MISS" "$key (npm ci)"
  fi
}

# ── build ───────────────────────────────────────────────────────────────────

stage "Copy sources"
mkdir -p "$T/repo"
cd "$ROOT"
git ls-files -co --exclude-standard -z | rsync -a --from0 --files-from=- ./ "$T/repo/"
BUILD="$T/repo/desktop/build"
mkdir -p "$BUILD"

stage "Frontend"
FE_KEY="$( { node -v; env | grep '^VITE_' | sort || true; cd "$T/repo" && find frontend -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256; } | hash_stdin )"
# Package the pinned TypeScript compiler even on a frontend dist hit.
install_node_modules "$T/repo/frontend" frontend-nm
if cache_hit frontend-dist "$FE_KEY"; then
  cache_restore frontend-dist "$FE_KEY" "$T/repo/frontend/dist"
  note "frontend hit" "$FE_KEY (no vite build)"
else
  (cd "$T/repo/frontend" && npm run build)
  cache_put frontend-dist "$FE_KEY" "$T/repo/frontend/dist"
  note "frontend MISS" "$FE_KEY"
fi

stage "Python runtime and dependencies"
PIN="$T/repo/desktop/python-pin.json"
grep -vi '^pytest' "$T/repo/backend/requirements.txt" > "$BUILD/req.txt"
PY_KEY="$( { cat "$PIN" "$BUILD/req.txt"; uname -m; } | hash_stdin )"
if cache_hit python-env "$PY_KEY" "$DEPS_TTL_DAYS"; then
  cache_restore python-env "$PY_KEY" "$BUILD/python"
  note "python hit" "$PY_KEY (expires after ${DEPS_TTL_DAYS}d)"
else
  PY_ARCHIVE="$(pin "$PIN" archive)"
  PY_TAG="$(pin "$PIN" releaseTag)"
  PY_SHA="$(pin "$PIN" sha256)"
  fetch_pinned "https://github.com/astral-sh/python-build-standalone/releases/download/${PY_TAG}/${PY_ARCHIVE}" "$PY_SHA"
  tar xzf "$FETCHED" -C "$BUILD"
  mkdir -p "$CACHE/pip-wheels"
  "$BUILD/python/bin/python3" -m pip install --only-binary=:all: --cache-dir "$CACHE/pip-wheels" -r "$BUILD/req.txt"
  cache_put python-env "$PY_KEY" "$BUILD/python"
  note "python MISS" "$PY_KEY"
fi

stage "Ollama and ripgrep"
OPIN="$T/repo/desktop/ollama-pin.json"
OLLAMA_SHA="$(pin "$OPIN" sha256)"
if cache_hit ollama-app "$OLLAMA_SHA"; then
  cache_restore ollama-app "$OLLAMA_SHA" "$BUILD/Ollama.app"
  note "ollama hit" "$OLLAMA_SHA"
else
  fetch_pinned "$(pin "$OPIN" url)" "$OLLAMA_SHA"
  rm -rf "$BUILD/Ollama.app"
  unzip -q "$FETCHED" -d "$BUILD"
  test -d "$BUILD/Ollama.app"
  cache_put ollama-app "$OLLAMA_SHA" "$BUILD/Ollama.app"
  note "ollama MISS" "$OLLAMA_SHA"
fi
test -d "$BUILD/Ollama.app"

RPIN="$T/repo/desktop/ripgrep-pin.json"
RG_MEMBER="$(pin "$RPIN" binary)"
fetch_pinned "$(pin "$RPIN" url)" "$(pin "$RPIN" sha256)"
rm -rf "$BUILD/bin"
mkdir -p "$BUILD/bin"
tar xzf "$FETCHED" -C "$BUILD" "$RG_MEMBER"
mv "$BUILD/$RG_MEMBER" "$BUILD/bin/rg"
chmod +x "$BUILD/bin/rg"
test -x "$BUILD/bin/rg"

stage "Assemble app resources"
rsync -a --exclude tests --exclude __pycache__ --exclude .venv --exclude '.env*' --exclude '*.db' \
  "$T/repo/backend/" "$BUILD/backend/"
TS="$T/repo/frontend/node_modules/typescript"
mkdir -p "$BUILD/backend/vendor/typescript/lib"
cp "$TS/lib/typescript.js" "$TS/lib/"lib*.d.ts "$BUILD/backend/vendor/typescript/lib/"
cp "$TS/LICENSE.txt" "$TS/ThirdPartyNoticeText.txt" "$BUILD/backend/vendor/typescript/"
test -s "$BUILD/backend/vendor/typescript/lib/typescript.js"
rm -rf "$BUILD/helper"
mkdir -p "$BUILD/helper"
cp "$T/repo/scripts/macos-folder-helper.py" "$T/repo/scripts/local_agent_core.py" "$T/repo/scripts/sandbox_profile.py" "$BUILD/helper/"
rm -rf "$BUILD/frontend-dist"
cp -R "$T/repo/frontend/dist" "$BUILD/frontend-dist"
cp "$T/repo/frontend/public/icon-512.png" "$BUILD/icon.png"
WIDTH="$(sips -g pixelWidth "$BUILD/icon.png" 2>/dev/null | awk '/pixelWidth/{print $2}')"
if [ "${WIDTH:-0}" -lt 512 ]; then
  echo "icon.png must be at least 512px wide (got ${WIDTH:-0})"
  exit 1
fi

stage "Package and sign (electron-builder)"
install_node_modules "$T/repo/desktop" desktop-nm
(cd "$T/repo/desktop" && npx electron-builder --mac --arm64)

BUILT_DMG="$(ls -1 "$T/repo/desktop/dist/"*.dmg 2>/dev/null | head -1)"
if [ -z "$BUILT_DMG" ]; then
  echo "No dmg produced by electron-builder"
  exit 1
fi

stage "Smoke test"
echo "Running Mac app smoke test on $BUILT_DMG..."
node "$ROOT/scripts/smoke-mac-app.mjs" "$BUILT_DMG"

stage "Copy dmg"
mkdir -p "$ROOT/desktop/dist"
rm -f "$ROOT/desktop/dist"/*.dmg
cp "$T/repo/desktop/dist/"*.dmg "$ROOT/desktop/dist/"
DMG="$(ls -1 "$ROOT/desktop/dist/"*.dmg | head -1)"
stage_end
echo ""
echo "Built: $DMG"
echo "sha256: $(shasum -a 256 "$DMG" | awk '{print $1}')"
echo "commit: $COMMIT"
