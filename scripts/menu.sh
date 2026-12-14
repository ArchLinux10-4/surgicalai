#!/usr/bin/env bash
# Interactive deploy menu for SurgicalAI. Bash 3.2+ on macOS.
set -u

ROOT=""
STATUS_MODE=0
USE_COLOR=0
LOCK_DIR=""
TICKER_PID=""
CHILD_PGID=""
INTERRUPTED=0
RUN_LOG=""
CURRENT_STEP=""
RUN_LABEL=""
RUN_START=0
DOCKER_RUN_START=0

# State (refreshed before menu draw)
ST_BRANCH=""
ST_DIRTY=0
ST_AHEAD=0
ST_BEHIND=0
ST_SYNC_MSG=""
ST_FETCH_OK=0
ST_ORIGIN_MAIN=0
ST_VERSION=""
ST_RELEASE_STATE="unknown"
ST_HIGHEST_MAC=""
ST_VERSION_OK=1

DECIDE_ALLOW=0
DECIDE_REASON=""

C_RST=$'\033[0m'
C_DIM=$'\033[2m'
C_BOLD=$'\033[1m'
C_RED=$'\033[31m'
C_GRN=$'\033[32m'

resolve_root() {
  local _src="${BASH_SOURCE[0]}"
  while [ -L "$_src" ]; do
    local _dir
    _dir="$(cd -P "$(dirname "$_src")" && pwd)"
    _src="$(readlink "$_src")"
    case "$_src" in
      /*) ;;
      *) _src="$_dir/$_src" ;;
    esac
  done
  ROOT="$(cd -P "$(dirname "$_src")/.." && pwd)"
  cd "$ROOT" || exit 1
}

is_tty() {
  [ -t 0 ] && [ -t 1 ]
}

color_setup() {
  if is_tty; then
    USE_COLOR=1
  else
    USE_COLOR=0
    C_RST= C_DIM= C_BOLD= C_RED= C_GRN=
  fi
}

dim() {
  if [ "$USE_COLOR" -eq 1 ]; then printf '%b%s%b' "$C_DIM" "$1" "$C_RST"; else printf '%s' "$1"; fi
}

bold() {
  if [ "$USE_COLOR" -eq 1 ]; then printf '%b%s%b' "$C_BOLD" "$1" "$C_RST"; else printf '%s' "$1"; fi
}

red() {
  if [ "$USE_COLOR" -eq 1 ]; then printf '%b%s%b' "$C_RED" "$1" "$C_RST"; else printf '%s' "$1"; fi
}

confirm_yes() {
  local prompt="$1"
  local ans
  printf '%s' "$prompt"
  read -r ans || return 1
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]')"
  [ "$ans" = "yes" ]
}

on_main_branch() {
  [ "$ST_BRANCH" = "main" ]
}

git_dirty_count() {
  git status --porcelain 2>/dev/null | wc -l | tr -d ' '
}

do_fetch() {
  ST_FETCH_OK=0
  if git fetch origin main 2>/dev/null; then
    ST_FETCH_OK=1
  fi
}

load_git_counts() {
  ST_AHEAD=0
  ST_BEHIND=0
  ST_ORIGIN_MAIN=0
  if ! git rev-parse --verify origin/main >/dev/null 2>&1; then
    return
  fi
  ST_ORIGIN_MAIN=1
  local counts
  counts="$(git rev-list --left-right --count HEAD...origin/main 2>/dev/null || echo "0	0")"
  ST_AHEAD="$(printf '%s' "$counts" | awk '{print $1}')"
  ST_BEHIND="$(printf '%s' "$counts" | awk '{print $2}')"
}

sync_message() {
  if [ "$ST_FETCH_OK" -eq 0 ]; then
    ST_SYNC_MSG="GitHub could not be reached"
    return
  fi
  if [ "$ST_ORIGIN_MAIN" -eq 0 ]; then
    ST_SYNC_MSG="origin/main is missing"
    return
  fi
  if [ "$ST_AHEAD" -gt 0 ] && [ "$ST_BEHIND" -gt 0 ]; then
    ST_SYNC_MSG="This machine and GitHub have split (${ST_AHEAD} ahead, ${ST_BEHIND} behind)"
    return
  fi
  if [ "$ST_BEHIND" -gt 0 ]; then
    ST_SYNC_MSG="GitHub is ${ST_BEHIND} commit(s) ahead"
    return
  fi
  if [ "$ST_AHEAD" -gt 0 ]; then
    ST_SYNC_MSG="This machine is ${ST_AHEAD} commit(s) ahead of GitHub"
    return
  fi
  ST_SYNC_MSG="In sync with GitHub"
}

load_version() {
  ST_VERSION=""
  if [ -f "$ROOT/desktop/package.json" ]; then
    ST_VERSION="$(node -p "require('./desktop/package.json').version" 2>/dev/null || true)"
  fi
}

gh_highest_mac_version() {
  if [ "${MENU_SKIP_GH:-}" = "1" ]; then
    ST_HIGHEST_MAC=""
    ST_RELEASE_STATE="unknown"
    ST_VERSION_OK=1
    return
  fi
  ST_HIGHEST_MAC=""
  ST_RELEASE_STATE="unknown"
  if ! command -v gh >/dev/null 2>&1; then
    return
  fi
  local json
  json="$(gh release list --limit 100 --json tagName 2>/dev/null || true)"
  if [ -z "$json" ]; then
    return
  fi
  ST_HIGHEST_MAC="$(printf '%s' "$json" | node -e '
const tags = JSON.parse(require("fs").readFileSync(0,"utf8"))
  .map((r) => r.tagName)
  .filter((t) => /^mac-v\d+\.\d+\.\d+$/.test(t))
  .map((t) => t.slice(5));
tags.sort((a,b) => {
  const pa = a.split(".").map(Number), pb = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) return pa[i] - pb[i];
  }
  return 0;
});
console.log(tags.length ? tags[tags.length - 1] : "");
' 2>/dev/null || true)"
  if [ -n "$ST_VERSION" ]; then
    if gh release view "mac-v${ST_VERSION}" >/dev/null 2>&1; then
      ST_RELEASE_STATE="published"
    else
      ST_RELEASE_STATE="not_published"
    fi
    if [ -n "$ST_HIGHEST_MAC" ]; then
      ST_VERSION_OK="$(node -e "
const v='${ST_VERSION}', h='${ST_HIGHEST_MAC}';
const pa=v.split('.').map(Number), pb=h.split('.').map(Number);
let ok=0;
for (let i=0;i<3;i++){if(pa[i]>pb[i]){ok=1;break;}if(pa[i]<pb[i]){ok=0;break;}}
if(pa[0]===pb[0]&&pa[1]===pb[1]&&pa[2]===pb[2])ok=0;
process.stdout.write(ok?'1':'0');
" 2>/dev/null || echo 1)"
    else
      ST_VERSION_OK=1
    fi
  fi
}

refresh_state() {
  ST_BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  ST_DIRTY="$(git_dirty_count)"
  do_fetch
  load_git_counts
  sync_message
  load_version
  gh_highest_mac_version
}

blocked_git_main() {
  if ! on_main_branch; then
    DECIDE_ALLOW=0
    DECIDE_REASON="Switch to main first (now on ${ST_BRANCH})."
    return 0
  fi
  if [ "$ST_DIRTY" -gt 0 ]; then
    DECIDE_ALLOW=0
    DECIDE_REASON="Commit or stash ${ST_DIRTY} uncommitted file(s) first."
    return 0
  fi
  if [ "$ST_FETCH_OK" -eq 0 ]; then
    DECIDE_ALLOW=0
    DECIDE_REASON="GitHub could not be reached. Try again when you are online."
    return 0
  fi
  if [ "$ST_ORIGIN_MAIN" -eq 0 ]; then
    DECIDE_ALLOW=0
    DECIDE_REASON="origin/main is missing. Check your git remote."
    return 0
  fi
  if [ "$ST_AHEAD" -gt 0 ] && [ "$ST_BEHIND" -gt 0 ]; then
    DECIDE_ALLOW=0
    DECIDE_REASON="Histories have split. Reconcile locally before pulling."
    return 0
  fi
  return 1
}

decide() {
  local action="$1"
  DECIDE_ALLOW=1
  DECIDE_REASON=""

  case "$action" in
    pull|pull_docker|pull_publish|publish)
      if blocked_git_main; then return; fi
      ;;
  esac

  case "$action" in
    publish|pull_publish)
      if [ "$action" = "publish" ] && [ "$ST_BEHIND" -gt 0 ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="GitHub is newer. Use pull-then-publish instead."
        return
      fi
      if [ "$ST_AHEAD" -gt 0 ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Push local commits to GitHub first (this machine is ${ST_AHEAD} ahead)."
        return
      fi
      if [ -z "$ST_VERSION" ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="desktop/package.json has no version."
        return
      fi
      if [ "$ST_RELEASE_STATE" = "published" ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="mac-v${ST_VERSION} is already on GitHub. Bump desktop/package.json and merge first."
        return
      fi
      if [ "$ST_VERSION_OK" = "0" ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Version ${ST_VERSION} is not above the latest mac-v release (${ST_HIGHEST_MAC}). Bump desktop/package.json first."
        return
      fi
      if [ "$(uname -m)" != "arm64" ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Apple Silicon (arm64) required for the Mac app."
        return
      fi
      if ! node -e "const [a,b]=process.version.slice(1).split('.').map(Number); process.exit(a>22||(a===22&&b>=12)?0:1)" 2>/dev/null; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Node 22.12+ required (found $(node -v 2>/dev/null || echo missing))."
        return
      fi
      if [ "${MENU_SKIP_GH:-}" != "1" ]; then
        if ! gh auth status >/dev/null 2>&1; then
          DECIDE_ALLOW=0
          DECIDE_REASON="Run gh auth login first."
          return
        fi
      fi
      if lock_is_active; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Another Docker or Mac publish is already running."
        return
      fi
      ;;
  esac

  case "$action" in
    docker|pull_docker)
      local docker_bin
      docker_bin="$(find_docker)"
      if [ -z "$docker_bin" ]; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Install Docker Desktop first."
        return
      fi
      if lock_is_active; then
        DECIDE_ALLOW=0
        DECIDE_REASON="Another Docker or Mac publish is already running."
        return
      fi
      ;;
  esac

  if [ "$action" = "desktop" ]; then
    local port="${SURGICALAI_PORT:-8000}"
    if ! curl -fsS "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
      DECIDE_ALLOW=0
      DECIDE_REASON="Nothing on port ${port}. Start Docker or ./start.sh first."
      return
    fi
  fi
}

find_docker() {
  local d
  if command -v docker >/dev/null 2>&1; then
    command -v docker
    return
  fi
  for d in "$HOME/.docker/bin/docker" \
    "/Applications/Docker.app/Contents/Resources/bin/docker" \
    /usr/local/bin/docker; do
    if [ -x "$d" ]; then
      printf '%s' "$d"
      return
    fi
  done
  printf ''
}

preflight_docker_path() {
  local bin
  bin="$(find_docker)"
  if [ -n "$bin" ]; then
    export PATH="$(dirname "$bin"):$PATH"
  fi
}

lock_path() {
  printf '%s' "${TMPDIR:-/tmp}/surgicalai-menu.lock"
}

lock_is_active() {
  local lp
  lp="$(lock_path)"
  if [ ! -d "$lp" ]; then
    return 1
  fi
  local pid
  pid="$(cat "$lp/pid" 2>/dev/null || true)"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  rm -rf "$lp"
  return 1
}

lock_acquire() {
  local lp
  lp="$(lock_path)"
  if mkdir "$lp" 2>/dev/null; then
    echo "$$" >"$lp/pid"
    LOCK_DIR="$lp"
    return 0
  fi
  if lock_is_active; then
    return 1
  fi
  rm -rf "$lp"
  mkdir "$lp" && echo "$$" >"$lp/pid" && LOCK_DIR="$lp"
}

lock_release() {
  if [ -n "$LOCK_DIR" ] && [ -d "$LOCK_DIR" ]; then
    rm -rf "$LOCK_DIR"
  fi
  LOCK_DIR=""
}

kill_ticker() {
  if [ -n "$TICKER_PID" ] && kill -0 "$TICKER_PID" 2>/dev/null; then
    kill "$TICKER_PID" 2>/dev/null || true
    wait "$TICKER_PID" 2>/dev/null || true
  fi
  TICKER_PID=""
}

kill_child_group() {
  if [ -n "$CHILD_PGID" ] && [ "$CHILD_PGID" -gt 0 ] 2>/dev/null; then
    kill -INT "-$CHILD_PGID" 2>/dev/null || true
    sleep 0.5
    kill -TERM "-$CHILD_PGID" 2>/dev/null || true
  fi
  CHILD_PGID=""
}

cleanup_run() {
  kill_ticker
  kill_child_group
  lock_release
}

on_int() {
  INTERRUPTED=1
  kill_ticker
  if [ -n "$CHILD_PGID" ] && kill -0 "$CHILD_PGID" 2>/dev/null; then
    kill -INT "$CHILD_PGID" 2>/dev/null || true
  fi
  printf '\n'
}

port_listener_pids() {
  local port="$1"
  lsof -Pi ":${port}" -sTCP:LISTEN -t 2>/dev/null | tr '\n' ' '
}

print_header() {
  local save_msg branch_msg ver_msg
  if [ "$ST_DIRTY" -eq 0 ]; then
    save_msg="Saved"
  else
    save_msg="Uncommitted edits (${ST_DIRTY} file(s))"
  fi
  branch_msg="Branch: ${ST_BRANCH}"
  if ! on_main_branch; then
    branch_msg="${branch_msg} (pull and publish need main)"
  fi
  ver_msg="App version: ${ST_VERSION:-unknown}"
  case "$ST_RELEASE_STATE" in
    published) ver_msg="${ver_msg} (mac-v${ST_VERSION} already on GitHub)" ;;
    not_published) ver_msg="${ver_msg} (not published yet)" ;;
    *) ver_msg="${ver_msg} (release status unknown)" ;;
  esac
  echo ""
  bold "SurgicalAI deploy menu"
  echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  echo "  $(bold "$ST_SYNC_MSG")"
  echo "  $save_msg"
  echo "  $branch_msg"
  echo "  $ver_msg"
  echo ""
}

action_title() {
  case "$1" in
    pull) printf '%s' "Pull latest main" ;;
    pull_docker) printf '%s' "Pull main, then rebuild Docker" ;;
    docker) printf '%s' "Rebuild Docker from this folder" ;;
    pull_publish) printf '%s' "Pull main, then build and publish Mac app" ;;
    publish) printf '%s' "Build and publish Mac app (this checkout)" ;;
    install) printf '%s' "First-time setup (install.sh)" ;;
    start) printf '%s' "Start app (start.sh)" ;;
    dev) printf '%s' "Dev mode (start-dev.sh)" ;;
    desktop) printf '%s' "Desktop window (desktop.sh)" ;;
    *) printf '%s' "$1" ;;
  esac
}

print_menu() {
  local n=1
  local actions="pull pull_docker docker pull_publish publish install start dev desktop"
  local a
  print_header
  echo "$(bold "Choose:")"
  for a in $actions; do
    decide "$a"
    if [ "$DECIDE_ALLOW" -eq 1 ]; then
      printf '  %s) %s\n' "$n" "$(action_title "$a")"
    else
      printf '  %s) %s\n' "$n" "$(dim "$(action_title "$a") — $DECIDE_REASON")"
    fi
    n=$((n + 1))
  done
  echo "  q) Quit"
  echo ""
  echo "Enter a number, or q to quit."
}

action_by_num() {
  case "$1" in
    1) printf '%s' "pull" ;;
    2) printf '%s' "pull_docker" ;;
    3) printf '%s' "docker" ;;
    4) printf '%s' "pull_publish" ;;
    5) printf '%s' "publish" ;;
    6) printf '%s' "install" ;;
    7) printf '%s' "start" ;;
    8) printf '%s' "dev" ;;
    9) printf '%s' "desktop" ;;
    *) printf '' ;;
  esac
}

print_status_mode() {
  refresh_state
  echo "sync: $ST_SYNC_MSG"
  echo "branch: $ST_BRANCH"
  echo "dirty: $ST_DIRTY"
  echo "version: $ST_VERSION"
  echo "release: $ST_RELEASE_STATE"
  echo "highest_mac: ${ST_HIGHEST_MAC:-none}"
  local actions="pull pull_docker docker pull_publish publish install start dev desktop"
  local a
  for a in $actions; do
    decide "$a"
    if [ "$DECIDE_ALLOW" -eq 1 ]; then
      echo "choice_${a}: allow"
    else
      echo "choice_${a}: refuse $DECIDE_REASON"
    fi
  done
}

ticker_loop() {
  while [ -z "${MENU_TICKER_STOP:-}" ]; do
    sleep 2
    local now elapsed last
    now=$(date +%s)
    elapsed=$((now - RUN_START))
    if [ -f "$RUN_LOG" ]; then
      last="$(tail -n 1 "$RUN_LOG" 2>/dev/null || true)"
      if [ -n "$last" ]; then
        update_step_from_line "$last"
      fi
    fi
    printf '[%s] %s (%ds)\n' "$(action_title "$RUN_LABEL")" "$CURRENT_STEP" "$elapsed" >&2
  done
}

start_ticker() {
  MENU_TICKER_STOP=
  ticker_loop &
  TICKER_PID=$!
}

stop_ticker() {
  MENU_TICKER_STOP=1
  kill_ticker
}

update_step_from_line() {
  local line="$1"
  case "$RUN_LABEL" in
    pull)
      case "$line" in
        *Fetching*|*fetch*) CURRENT_STEP="Fetch GitHub" ;;
        *Fast-forward*|*Updating*|*"Already up to date"*) CURRENT_STEP="Fast-forward main" ;;
      esac
      ;;
    docker|pull_docker)
      case "$line" in
        *Saved\ a\ copy*) CURRENT_STEP="Save database copy" ;;
        *Restoring\ the\ copy*) CURRENT_STEP="Restore backup" ;;
        *Container\ did\ not\ become\ healthy*) CURRENT_STEP="Health check failed" ;;
        *Kept\ *) CURRENT_STEP="Compare saved data" ;;
        *SurgicalAI:\ http*) CURRENT_STEP="Done" ;;
        *Building*|*built*|*compose*) CURRENT_STEP="Build Docker image" ;;
      esac
      if [ -z "$CURRENT_STEP" ] || [ "$CURRENT_STEP" = "Starting" ]; then
        CURRENT_STEP="Build Docker image"
      fi
      ;;
    publish|pull_publish)
      case "$line" in
        *Building\ *frontend*) CURRENT_STEP="Build frontend" ;;
        *Fetching\ Python*) CURRENT_STEP="Fetch Python" ;;
        *Fetching\ Ollama*) CURRENT_STEP="Fetch Ollama" ;;
        *Packaging\ Electron*) CURRENT_STEP="Package app" ;;
        *Running\ Mac\ app\ smoke*) CURRENT_STEP="Smoke test" ;;
        *Smoke\ OK*) CURRENT_STEP="Smoke test passed" ;;
        *Smoke\ FAILED*) CURRENT_STEP="Smoke test failed" ;;
        *Publishing\ mac-v*) CURRENT_STEP="Create GitHub release" ;;
        *Published:*) CURRENT_STEP="Done" ;;
        *Building\ [0-9]*) CURRENT_STEP="Mac build" ;;
      esac
      ;;
  esac
}

docker_new_container_after() {
  local cid created
  cid="$(docker compose ps -q surgicalai 2>/dev/null | head -1)"
  [ -n "$cid" ] || return 1
  created="$(docker inspect -f '{{.Created}}' "$cid" 2>/dev/null || true)"
  [ -n "$created" ] || return 1
  local cts
  cts=$(date -j -f "%Y-%m-%dT%H:%M:%S" "${created%%.*}" "+%s" 2>/dev/null || \
    date -d "${created%%.*}" "+%s" 2>/dev/null || echo 0)
  [ "$cts" -ge "$DOCKER_RUN_START" ]
}

run_tracked() {
  RUN_LABEL="$1"
  shift
  RUN_START=$(date +%s)
  DOCKER_RUN_START="$RUN_START"
  CURRENT_STEP="Starting"
  RUN_LOG="$(mktemp "${TMPDIR:-/tmp}/surgicalai-menu.XXXXXX")"
  INTERRUPTED=0
  trap on_int INT

  if [ "$RUN_LABEL" = "docker" ] || [ "$RUN_LABEL" = "pull_docker" ]; then
    lock_acquire || { echo "Another long task is running."; return 1; }
    preflight_docker_path
  fi
  if [ "$RUN_LABEL" = "publish" ] || [ "$RUN_LABEL" = "pull_publish" ]; then
    lock_acquire || { echo "Another long task is running."; return 1; }
  fi

  start_ticker
  set -o pipefail
  "$@" 2>&1 | tee "$RUN_LOG"
  local ec=${PIPESTATUS[0]}
  set +o pipefail
  stop_ticker
  trap - INT

  if [ "$INTERRUPTED" -eq 1 ]; then
    lock_release
    return 130
  fi

  if [ "$ec" -ne 0 ]; then
    echo ""
    red "Task failed (exit $ec). Last lines:"
    tail -n 30 "$RUN_LOG" 2>/dev/null || true
    echo "Full log: $RUN_LOG"
    if [ "$RUN_LABEL" = "publish" ] || [ "$RUN_LABEL" = "pull_publish" ]; then
      if [ "${MENU_SKIP_GH:-}" != "1" ] && [ -n "$ST_VERSION" ]; then
        if gh release view "mac-v${ST_VERSION}" >/dev/null 2>&1; then
          echo "Note: mac-v${ST_VERSION} exists on GitHub. The release may be live even though a later step failed."
          gh release view "mac-v${ST_VERSION}" --json url -q .url 2>/dev/null || true
        fi
      fi
    fi
    lock_release
    return "$ec"
  fi
  lock_release
  return 0
}

run_direct() {
  local poll_health="$1"
  shift
  INTERRUPTED=0
  trap on_int INT
  "$@" &
  local pid=$!
  if [ "$poll_health" = "1" ]; then
  (
    local port="${SURGICALAI_PORT:-8000}"
    for _ in $(seq 1 120); do
      if curl -fsS "http://127.0.0.1:${port}/api/health" >/dev/null 2>&1; then
        echo "Backend ready at http://127.0.0.1:${port}"
        break
      fi
      sleep 1
    done
  ) &
  fi
  wait "$pid"
  local ec=$?
  trap - INT
  return "$ec"
}

do_pull_only() {
  local before after
  before="$(git rev-parse HEAD)"
  run_tracked pull git pull --ff-only origin main || return 1
  after="$(git rev-parse HEAD)"
  if [ "$before" = "$after" ]; then
    echo "Already up to date at $(git rev-parse --short HEAD)."
  else
    echo "Now at $(git rev-parse --short HEAD)."
    if git diff --name-only "$before" "$after" 2>/dev/null | grep -qE '^(backend/requirements\.txt|frontend/package(-lock)?\.json)$'; then
      echo "Dependencies changed. Consider menu option: First-time setup."
    fi
  fi
}

do_pull_flow() {
  decide pull
  if [ "$DECIDE_ALLOW" -eq 0 ]; then
    echo "$DECIDE_REASON"
    return 1
  fi
  if ! confirm_yes "Pull latest main from GitHub? (yes/no): "; then
    echo "Cancelled."
    return 0
  fi
  do_pull_only
}

publish_notes_prompt() {
  local notes
  while true; do
    printf 'Release notes (required, users see them in Help → Check for Updates): '
    read -r notes || { echo "No release notes given."; return 1; }
    notes="$(printf '%s' "$notes" | sed -E 's/^[[:space:]]+//; s/[[:space:]]+$//')"
    if [ -z "$notes" ]; then
      echo "Release notes cannot be empty."
      continue
    fi
    if printf '%s' "$notes" | grep -Eq '^Mac release [0-9]+\.[0-9]+\.[0-9]+\.?$'; then
      echo "Say what changed, not just the version."
      continue
    fi
    break
  done
  PUBLISH_NOTES="$notes"
}

do_publish_script() {
  local pub_action="${1:-publish}"
  publish_notes_prompt || return 1
  refresh_state
  decide "$pub_action"
  if [ "$DECIDE_ALLOW" -eq 0 ]; then
    echo "$DECIDE_REASON"
    return 1
  fi
  local head_short ver
  head_short="$(git rev-parse --short HEAD)"
  ver="$ST_VERSION"
  if ! confirm_yes "Build and publish mac-v${ver} at commit ${head_short}? Notes: ${PUBLISH_NOTES} (yes/no): "; then
    echo "Cancelled."
    return 0
  fi
  run_tracked "$pub_action" ./scripts/publish-mac-release.sh "$PUBLISH_NOTES"
}

handle_choice() {
  local action="$1"
  decide "$action"
  if [ "$DECIDE_ALLOW" -eq 0 ]; then
    echo "$DECIDE_REASON"
    return 0
  fi

  case "$action" in
    pull)
      do_pull_flow
      ;;
    pull_docker)
      do_pull_flow || return 0
      refresh_state
      decide pull_docker
      if [ "$DECIDE_ALLOW" -eq 0 ]; then echo "$DECIDE_REASON"; return 0; fi
      if ! confirm_yes "Rebuild Docker from $(git rev-parse --short HEAD)? (yes/no): "; then
        echo "Cancelled."
        return 0
      fi
      run_tracked pull_docker ./docker-rebuild-local.sh
      ;;
    docker)
      local branch_note=""
      branch_note="Branch ${ST_BRANCH}."
      if [ "$ST_DIRTY" -gt 0 ]; then
        branch_note="${branch_note} Uncommitted edits will be included in the image."
      fi
      if ! confirm_yes "Rebuild Docker from this folder? ${branch_note} (yes/no): "; then
        echo "Cancelled."
        return 0
      fi
      run_tracked docker ./docker-rebuild-local.sh
      ;;
    pull_publish)
      do_pull_flow || return 0
      refresh_state
      decide pull_publish
      if [ "$DECIDE_ALLOW" -eq 0 ]; then echo "$DECIDE_REASON"; return 0; fi
      do_publish_script pull_publish
      ;;
    publish)
      do_publish_script publish
      ;;
    install)
      run_direct 0 ./install.sh
      ;;
    start)
      local pids
      pids="$(port_listener_pids 8000)"
      if [ -n "$pids" ]; then
        echo "Port 8000 is in use (pid(s): $pids). start.sh will stop it."
        if ! confirm_yes "Continue? (yes/no): "; then
          echo "Cancelled."
          return 0
        fi
      fi
      run_direct 1 bash ./start.sh
      ;;
    dev)
      local p8000 p5173
      p8000="$(port_listener_pids 8000)"
      p5173="$(port_listener_pids 5173)"
      if [ -n "$p8000" ] || [ -n "$p5173" ]; then
        echo "Ports in use: 8000=${p8000:-free} 5173=${p5173:-free}. start-dev.sh will kill them."
        if ! confirm_yes "Continue? (yes/no): "; then
          echo "Cancelled."
          return 0
        fi
      fi
      run_direct 1 bash ./start-dev.sh
      ;;
    desktop)
      run_direct 0 ./desktop.sh
      ;;
  esac
}

main() {
  resolve_root
  color_setup

  for arg in "$@"; do
    if [ "$arg" = "--status" ]; then
      STATUS_MODE=1
    fi
  done

  if [ "$STATUS_MODE" -eq 1 ]; then
    print_status_mode
    exit 0
  fi

  if ! is_tty; then
    echo "This menu needs an interactive terminal. Use --status for machine-readable state."
    exit 1
  fi

  trap cleanup_run EXIT

  while true; do
    refresh_state
    print_menu
  local choice
  read -r choice || exit 0
  choice="$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ -z "$choice" ]; then
    continue
  fi
  if [ "$choice" = "q" ]; then
    echo "Bye."
    exit 0
  fi
  case "$choice" in
    [1-9])
      local act
      act="$(action_by_num "$choice")"
      if [ -z "$act" ]; then
        continue
      fi
      echo ""
      handle_choice "$act" || true
      echo ""
      printf 'Press Enter to return to the menu...'
      read -r _ || true
      ;;
    *)
      continue
      ;;
  esac
  done
}

main "$@"
exit $?