#!/usr/bin/env bash
# Compare backend + root pytest results against frozen known-failure lists.
# Exit non-zero if any new failure appears or the pass count drops.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND="$ROOT/backend"
DATA="$BACKEND/tests/data"
PY="$BACKEND/.venv/bin/python"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

run_suite() {
  local label="$1"
  local out="$2"
  shift 2
  (cd "$BACKEND" && "$PY" -m pytest -p no:cacheprovider -q --no-header -p no:warnings --tb=no -rfE "$@" >"$out" 2>&1) || true
}

extract_failed() {
  # Print failed/error nodeids, stripping leading ../ for root tests.
  # rg exits 1 when nothing matches (a clean run); pipefail must not treat that as an error.
  { rg "^(FAILED|ERROR) " "$1" || true; } | sed -E 's/^(FAILED|ERROR) //; s|^\.\./||; s/ - .*//' | sort -u
}

extract_passed() {
  # "1866 passed," or "187 passed in"
  rg -o '[0-9]+ passed' "$1" | head -1 | awk '{print $1}'
}

run_suite backend "$TMP/backend.txt" tests
run_suite root "$TMP/root.txt" ../tests --ignore=../tests/test_test_exec_gate_pr85.py

extract_failed "$TMP/backend.txt" >"$TMP/fail_backend.txt"
extract_failed "$TMP/root.txt" >"$TMP/fail_root.txt"
PASS_B="$(extract_passed "$TMP/backend.txt" || echo 0)"
PASS_R="$(extract_passed "$TMP/root.txt" || echo 0)"
EXPECT_B="$(awk -F= '/PASS_BACKEND/{print $2}' "$DATA/gate_pass_counts.txt")"
EXPECT_R="$(awk -F= '/PASS_ROOT/{print $2}' "$DATA/gate_pass_counts.txt")"

NEW_B="$(comm -13 "$DATA/known_failures_backend.txt" "$TMP/fail_backend.txt" || true)"
NEW_R="$(comm -13 "$DATA/known_failures_root.txt" "$TMP/fail_root.txt" || true)"
FAIL_B="$(wc -l <"$TMP/fail_backend.txt" | tr -d ' ')"
FAIL_R="$(wc -l <"$TMP/fail_root.txt" | tr -d ' ')"

if [[ "${1:-}" == "--update-baseline" ]]; then
  # Rewrite the frozen lists and pass floors from THIS run. It prints every
  # failure it adds or drops so the change is reviewed, not absorbed:
  # read `git diff backend/tests/data` before committing. Run it on a clean
  # checkout of the branch whose failures you accept.
  for name in backend root; do
    old="$DATA/known_failures_${name}.txt"
    new="$TMP/fail_${name}.txt"
    echo "known_failures_${name}.txt: +$(comm -13 "$old" "$new" | wc -l | tr -d ' ') added, -$(comm -23 "$old" "$new" | wc -l | tr -d ' ') removed"
    comm -13 "$old" "$new" | sed 's/^/  + /'
    comm -23 "$old" "$new" | sed 's/^/  - /'
    cp "$new" "$old"
  done
  printf 'PASS_BACKEND=%s\nPASS_ROOT=%s\n' "$PASS_B" "$PASS_R" >"$DATA/gate_pass_counts.txt"
  echo "baseline updated: backend ${PASS_B} passed / ${FAIL_B} failed; root ${PASS_R} passed / ${FAIL_R} failed"
  exit 0
fi

ok=1
if [[ -n "$NEW_B" ]]; then
  echo "NEW backend failures:"
  echo "$NEW_B"
  ok=0
fi
if [[ -n "$NEW_R" ]]; then
  echo "NEW root failures:"
  echo "$NEW_R"
  ok=0
fi
if [[ "${PASS_B:-0}" -lt "${EXPECT_B:-0}" ]]; then
  echo "backend pass count dropped: $PASS_B < $EXPECT_B"
  ok=0
fi
if [[ "${PASS_R:-0}" -lt "${EXPECT_R:-0}" ]]; then
  echo "root pass count dropped: $PASS_R < $EXPECT_R"
  ok=0
fi

echo "gate: backend ${PASS_B} passed / ${FAIL_B} failed; root ${PASS_R} passed / ${FAIL_R} failed; expect >= ${EXPECT_B}/${EXPECT_R}"
if [[ "$ok" -eq 1 ]]; then
  echo "gate: OK"
  exit 0
fi
echo "gate: FAIL"
exit 1
