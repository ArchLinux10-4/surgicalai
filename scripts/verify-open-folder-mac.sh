#!/usr/bin/env bash
# Run via bash from a checkout. Test only committed code in a disposable clone.
# Requires an Apple Silicon Mac, Node >=22.12 and the usual Mac build tools.
set -euo pipefail
if [[ $(uname -s) != Darwin || $(uname -m) != arm64 ]]; then
  echo 'Verification requires a native Apple Silicon Mac.' >&2
  exit 1
fi
root=$(cd -P "$(dirname "$0")/.." && pwd)
head=$(git -C "$root" rev-parse --verify HEAD)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/sai-verify.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
scratch=$(cd -P "$scratch" && pwd)
echo "Candidate: $head  tree: $(git -C "$root" rev-parse HEAD^{tree})"
sw_vers
device=$(df -P "$scratch" | awk 'NR == 2 {print $1}')
mount | awk -v device="$device" '$1 == device && /\(apfs[,)]/ { print; matchfs=1 } END { exit !matchfs }' || {
  echo 'Cannot confirm APFS on the test volume.' >&2; exit 1;
}
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE DATABASE_URL PYTHONPATH PYTHONHOME
git clone -q --local --no-hardlinks --no-checkout "$root" "$scratch/source"
cd "$scratch/source"
git -c advice.detachedHead=false checkout --detach -q "$head"
test "$(git rev-parse HEAD)" = "$head"
test -z "$(git status --porcelain)"
export TMPDIR="$scratch/tmp/" SURGICALAI_BUILD_CACHE="$scratch/cache"
export SURGICALAI_SMOKE_OPEN_FOLDER=1 CSC_IDENTITY_AUTO_DISCOVERY=false
mkdir -p "$TMPDIR"
# Local-only build. The DMG, smoke profile and clean build cache are disposable.
bash scripts/build-mac-app.sh | tee "$scratch/build.log"
grep -Fq 'PASS: macOS ACL and extended attribute after both exchanges' "$scratch/build.log"
grep -Fq 'Smoke OK: authenticated chat UI stable' "$scratch/build.log"
# Use the cached copy of the actual pinned ARM runtime and its production deps.
# Add pytest outside it. No modifications to the app or the developer's Python.
py=("$SURGICALAI_BUILD_CACHE"/python-env/*/payload/bin/python3)
test "${#py[@]}" -eq 1 && test -x "${py[0]}" || exit 1
"${py[0]}" -c 'import sys,platform; assert sys.platform == "darwin" and platform.machine() == "arm64"; print(sys.version)'
# Only fixed, trusted input is used for startup diagnostics. Do not expose
# stderr from project code or relax the worker sandbox to make a test pass.
"${py[0]}" -I -B -S - <<'PY'
import json, os, pathlib, subprocess, sys, tempfile
worker = pathlib.Path('backend/services/behavior_worker.py').resolve(strict=True)
data = json.dumps(['def identity(x: str) -> str:\n    return x\n', 'identity', ['control'], False, False]).encode()
with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as result:
    for label, dest in [('file', result), ('pipe', subprocess.PIPE)]:
        p = subprocess.run([sys.executable, '-I', '-B', '-S', str(worker)], cwd=cwd,
                           env={}, input=data, stdout=dest, stderr=subprocess.PIPE, timeout=8)
        result.seek(0)
        value = p.stdout if label == 'pipe' else result.read()
        print('Fixed isolation probe:', label, 'exit:', p.returncode,
              'correct:', value == b'[["control"]]', 'diagnostic:', p.stderr[-1200:].decode(errors='replace'))
PY
# The app build installs locked dependencies in a separate disposable clone.
# Reuse that exact compiler in the verification checkout, never a global shim.
ts=("$SURGICALAI_BUILD_CACHE"/frontend-nm/*/payload/typescript)
test "${#ts[@]}" -eq 1 && test -s "${ts[0]}/lib/typescript.js" || exit 1
mkdir -p frontend/node_modules
ln -s "${ts[0]}" frontend/node_modules/typescript
"${py[0]}" -m pip install --disable-pip-version-check --only-binary=:all: --target "$scratch/tools" 'pytest>=8,<10' 'pytest-asyncio>=0.23,<2'
cd backend
mkdir -p "$scratch/home"
HOME="$scratch/home" SURGICALAI_STATE_DIR="$scratch/home/state" PYTHONPATH=".:tests:$scratch/tools" \
  "${py[0]}" -m pytest -q -rs --disable-warnings tests/test_folder_reconciliation.py tests/test_folder_refresh.py
echo "PASS: native Open Folder verification $head"
# Exercise the same Git binaries, filesystem and packaged Python dependencies.
# These fixtures use temporary local repos and simulated GitHub responses only.
HOME="$scratch/home" SURGICALAI_STATE_DIR="$scratch/release-state" PYTHONPATH=".:tests:$scratch/tools" \
  "${py[0]}" -m pytest -q -rs --disable-warnings tests/test_release_candidate.py \
    tests/test_release_review.py tests/test_release_recovery.py
echo "PASS: native release recovery verification $head"
# Run opt-in isolation and real supervisor fixtures with the packaged runtime.
# These use local temporary projects and scripted responses, never a model API.
HOME="$scratch/home" SURGICALAI_STATE_DIR="$scratch/behavior-state" PYTHONPATH=".:tests:$scratch/tools" \
  "${py[0]}" -m pytest -q -rs --tb=short --disable-warnings tests/test_behavior_gate.py \
    tests/test_build_sequence.py tests/test_build_journal.py tests/test_build_receipts.py
echo "PASS: native Build regression verification $head"
