import { execFile as execFileCb, spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { promisify } from 'node:util'
import {
  APP_VISIBLE,
  BOOT_FAILED,
  BOOT_OK,
  PENDING_UPDATE,
  PREVIOUS_APP_DIR,
  clearBootMarkers,
  ROLLED_BACK,
} from './bootMarkers.mjs'
import { appendUpdateLog } from './updateLog.mjs'
import {
  PROGRESS_FILE,
  helperArgs,
  waitForHelperReady,
  writeProgress,
} from './updateProgress.mjs'

const execFile = promisify(execFileCb)

export const INSTALL_DEST = '/Applications/SurgicalAI.app'

const DOWNLOAD_URL = /^https:\/\/github\.com\/ArchLinux10-4\/surgicalai\/releases\/download\/mac-v\d+\.\d+\.\d+\/SurgicalAI-\d+\.\d+\.\d+-arm64\.dmg$/

/**
 * How long the app waits for the update window to appear before quitting
 * anyway. The in-app window keeps showing progress meanwhile, and on a fast
 * Mac the update window is up in about 2 seconds.
 */
const HELPER_READY_MS = 12_000
const POLL_STAGE_MS = 700
// Exactly what mkdtemp makes (six random characters), so nothing else is ever touched.
const WORK_PREFIXES = /^surgicalai-update(?:r-ui)?-[A-Za-z0-9]{6}$/

/** Parts of the app the update window never uses. Everything else is cloned. */
export const HELPER_SKIP_RESOURCES = new Set(['python', 'backend', 'frontend', 'Ollama.app', 'helper', 'bin'])

export function assertDownloadUrl(url) {
  if (!DOWNLOAD_URL.test(String(url || ''))) {
    throw new Error('Refusing to download an update from an unexpected address.')
  }
}

export function shellQuote(value) {
  return `'${String(value).replace(/'/g, `'\\''`)}'`
}

export function mountPointFromHdiutil(output) {
  const lines = String(output || '').split(/\r?\n/)
  for (const line of lines) {
    const idx = line.indexOf('/Volumes/')
    if (idx === -1) continue
    const point = line.slice(idx).trim()
    if (point.startsWith('/Volumes/')) return point
  }
  return ''
}

function swapScriptBody({
  pid,
  dest,
  src,
  stateDir,
  to,
  progressFile = '',
  enforceDest = true,
}) {
  if (!/^\d+$/.test(String(pid))) throw new Error('Bad process id.')
  if (enforceDest && dest !== INSTALL_DEST) {
    throw new Error('Refusing to replace any app except /Applications/SurgicalAI.app.')
  }
  if (!String(src).endsWith('/SurgicalAI.app')) {
    throw new Error('Staged app is not SurgicalAI.app.')
  }
  if (progressFile && (!path.isAbsolute(progressFile) || /[\r\n]/.test(progressFile))) {
    throw new Error('Bad progress file.')
  }
  const prev = path.join(stateDir, PREVIOUS_APP_DIR, 'SurgicalAI.app')
  const bootOk = path.join(stateDir, BOOT_OK)
  const bootFailed = path.join(stateDir, BOOT_FAILED)
  const appVisible = path.join(stateDir, APP_VISIBLE)
  const pending = path.join(stateDir, PENDING_UPDATE)
  const rolledBack = path.join(stateDir, ROLLED_BACK)
  return `#!/bin/bash
set -u
pid=${shellQuote(String(pid))}
dest=${shellQuote(dest)}
src=${shellQuote(src)}
stateDir=${shellQuote(stateDir)}
to=${shellQuote(String(to || ''))}
prev=${shellQuote(prev)}
bootOk=${shellQuote(bootOk)}
bootFailed=${shellQuote(bootFailed)}
appVisible=${shellQuote(appVisible)}
pending=${shellQuote(pending)}
rolledBack=${shellQuote(rolledBack)}
progressFile=${shellQuote(progressFile || '')}
log="$HOME/Library/Logs/SurgicalAI/update.log"
mkdir -p "$(dirname "$log")"
exec >>"$log" 2>&1
echo "swap start $(date) to=$to"

# Tell the update window where we are. Best effort: the update never waits on it.
to_json="$(printf '%s' "$to" | tr -cd '0-9.')"
progress() {
  [[ -n "$progressFile" ]] || return 0
  printf '{"v":1,"phase":"%s","reason":"%s","to":"%s","pid":%s,"at":%s000}\\n' \\
    "$1" "\${2:-}" "$to_json" "$$" "$(date +%s)" >"$progressFile.sh" 2>/dev/null \\
    && mv -f "$progressFile.sh" "$progressFile" 2>/dev/null
  return 0
}

progress closing
pid_max="\${SAI_PID_WAIT:-30}"
for _ in $(seq 1 "$pid_max"); do
  if ! kill -0 "$pid" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
sleep 1

if [[ ! -d "$src" ]]; then
  progress failed missing-update
  osascript -e 'display dialog "The update could not be found after restart." buttons {"OK"} with title "SurgicalAI"'
  exit 1
fi

progress installing
prevDir="$(dirname "$prev")"
rm -rf "$prevDir"
mkdir -p "$prevDir"
if ! mv "$dest" "$prev"; then
  progress failed backup
  osascript -e 'display dialog "Could not back up the current app." buttons {"OK"} with title "SurgicalAI"'
  exit 1
fi

rollback_copy_fail() {
  progress failed install
  rm -rf "$dest"
  if mv "$prev" "$dest"; then
    open "$dest"
  fi
  osascript -e 'display dialog "SurgicalAI could not be replaced in Applications." buttons {"OK"} with title "SurgicalAI"'
  exit 1
}

same_volume() {
  local a b
  a="$(stat -f %d "$1" 2>/dev/null)" || return 1
  b="$(stat -f %d "$2" 2>/dev/null)" || return 1
  [[ -n "$a" && "$a" == "$b" ]]
}

# The new app was unpacked before SurgicalAI quit. On the same volume as
# Applications a rename is instant and atomic however slow the disk is.
# Anywhere else, copy it.
install_new_app() {
  if [[ -z "\${SAI_FORCE_COPY:-}" ]] && same_volume "$src" "$(dirname "$dest")"; then
    if mv "$src" "$dest"; then
      echo "installed by rename $(date)"
      return 0
    fi
    echo "rename failed, copying $(date)"
  fi
  ditto "$src" "$dest"
}

if ! install_new_app; then
  rollback_copy_fail
fi
xattr -d com.apple.quarantine "$dest" 2>/dev/null || true
rm -f "$bootOk" "$bootFailed" "$appVisible"
echo "{\\"from\\":\\"\\",\\"to\\":\\"$to\\"}" > "$pending"
progress restarting
open "$dest"
progress starting

watch_secs="\${SAI_WATCH_SECONDS:-180}"
poll="\${SAI_POLL_INTERVAL:-1}"
deadline=$(( $(date +%s) + watch_secs ))

rollback_update() {
  local reason="$1"
  echo "rollback: $reason $(date)"
  pkill -f "$dest/Contents" 2>/dev/null || true
  sleep 1
  rm -rf "$dest"
  if mv "$prev" "$dest"; then
    rm -f "$pending"
    printf '%s\\n' "{\\"version\\":\\"$to\\",\\"reason\\":\\"$reason\\"}" > "$rolledBack"
    progress rolled-back
    open "$dest"
  else
    progress failed install
  fi
  exit 0
}

boot_ok_matches() {
  [[ -f "$bootOk" ]] || return 1
  grep -q "\\"$to\\"" "$bootOk" 2>/dev/null
}

while [[ $(date +%s) -lt $deadline ]]; do
  if boot_ok_matches; then
    echo "boot-ok seen $(date)"
    progress done
    exit 0
  fi
  if [[ -f "$bootFailed" ]]; then
    rollback_update "boot-failed"
  fi
  if ! pgrep -f "$dest/Contents/MacOS/" >/dev/null 2>&1; then
    if boot_ok_matches; then
      echo "boot-ok after process exit $(date)"
      progress done
      exit 0
    fi
    echo "process ended without a marker, keeping new app and previous-app $(date)"
    progress done
    exit 0
  fi
  sleep "$poll"
done

if pgrep -f "$dest/Contents/MacOS/" >/dev/null 2>&1; then
  rollback_update "hang"
fi
echo "watch ended $(date)"
progress done
exit 0
`
}

export function swapScript(params) {
  return swapScriptBody({ ...params, enforceDest: true })
}

/** Test harness: custom dest, short timings via env (SAI_WATCH_SECONDS, SAI_PID_WAIT, SAI_POLL_INTERVAL, SAI_FORCE_COPY). */
export function swapScriptForTest(params) {
  return swapScriptBody({ ...params, enforceDest: false })
}

/**
 * Download to a file. `onProgress(received, total)` fires a few times a second;
 * `total` is 0 when the server did not say how big the file is.
 */
export async function downloadToFile(url, dest, fetchImpl = globalThis.fetch, onProgress) {
  assertDownloadUrl(url)
  const res = await fetchImpl(url, {
    redirect: 'follow',
    headers: { 'User-Agent': 'SurgicalAI', Accept: 'application/octet-stream' },
  })
  if (!res.ok || !res.body) throw new Error(`Download failed (HTTP ${res.status}).`)
  const total = Number(res.headers?.get?.('content-length')) || 0
  let received = 0
  let lastAt = 0
  const tell = () => {
    try { onProgress?.(received, total) } catch { /* display only */ }
  }
  const counter = new Transform({
    transform(chunk, _encoding, done) {
      received += chunk.length
      const now = Date.now()
      if (now - lastAt >= 200) {
        lastAt = now
        tell()
      }
      done(null, chunk)
    },
  })
  await pipeline(Readable.fromWeb(res.body), counter, fs.createWriteStream(dest))
  tell()
}

const downloadInfo = (received, total) => ({
  received,
  total: total || null,
  percent: total ? Math.min(100, Math.floor((received * 100) / total)) : null,
})

/** The .app bundle a running executable lives in, or '' when it is not packaged. */
export function appBundleOf(execPath) {
  const match = /^(.*\.app)\/Contents\/MacOS\/[^/]+$/.exec(String(execPath || ''))
  return match ? match[1] : ''
}

async function cloneInto(run, sources, dir) {
  if (!sources.length) return
  try {
    await run('cp', ['-cRp', ...sources, dir]) // APFS clone: no data is copied
  } catch {
    await run('cp', ['-Rp', ...sources, dir])
  }
}

/**
 * A private copy of just the runtime the update window needs: Electron, our
 * sources and the icon. The multi-gigabyte Python, backend and Ollama stay
 * behind, so this takes a fraction of a second instead of seconds.
 */
export async function buildHelperBundle({ appBundle, dest, run = execFile }) {
  const contents = path.join(appBundle, 'Contents')
  const resources = path.join(contents, 'Resources')
  const out = path.join(dest, 'Contents')
  await fs.promises.mkdir(path.join(out, 'Resources'), { recursive: true })
  const top = (await fs.promises.readdir(contents))
    .filter((name) => name !== 'Resources')
    .map((name) => path.join(contents, name))
  const inner = (await fs.promises.readdir(resources))
    .filter((name) => !HELPER_SKIP_RESOURCES.has(name))
    .map((name) => path.join(resources, name))
  await cloneInto(run, top, out)
  await cloneInto(run, inner, path.join(out, 'Resources'))
  try {
    await run('xattr', ['-dr', 'com.apple.quarantine', dest])
  } catch { /* only matters when the original carried the flag */ }
}

/**
 * Start the update window as its own process so it survives the app quitting.
 * Best effort: any problem returns null and the update goes ahead without it.
 */
export async function startUpdaterHelper({
  work,
  progressFile,
  stateDir,
  version,
  position,
  appBundle,
  execName,
  run,
  spawnImpl,
  env = process.env,
  log = appendUpdateLog,
}) {
  if (!appBundle || !execName) return null
  try {
    const bundle = path.join(work, 'Updater.app')
    await buildHelperBundle({ appBundle, dest: bundle, run })
    const exe = path.join(bundle, 'Contents/MacOS', execName)
    await fs.promises.access(exe, fs.constants.X_OK)
    const childEnv = { ...env }
    delete childEnv.ELECTRON_RUN_AS_NODE
    const child = spawnImpl(exe, helperArgs({ progressFile, stateDir, version, position }), {
      detached: true,
      stdio: 'ignore',
      env: childEnv,
    })
    child.on?.('error', (err) => log(`updater window could not start: ${String(err?.message || err)}`))
    child.unref?.()
    return {
      pid: child.pid,
      ready: (timeoutMs = HELPER_READY_MS) => waitForHelperReady(progressFile, { timeoutMs }),
      kill() {
        try {
          if (child.pid) process.kill(child.pid, 'SIGTERM')
        } catch { /* already gone */ }
      },
    }
  } catch (err) {
    log(`updater window unavailable: ${String(err?.message || err)}`)
    return null
  }
}

async function sizeKb(run, target) {
  try {
    const { stdout } = await run('du', ['-sk', target], { encoding: 'utf8' })
    return Number.parseInt(String(stdout || '').trim().split(/\s+/)[0], 10) || 0
  } catch {
    return 0
  }
}

/** Mount the dmg and copy the app out, reporting how much of it has been copied. */
async function stageApp({ dmg, staged, run, report, pollMs = POLL_STAGE_MS }) {
  let mounted = ''
  try {
    const attached = await run('hdiutil', ['attach', '-nobrowse', '-readonly', dmg], {
      encoding: 'utf8',
      maxBuffer: 2 * 1024 * 1024,
    })
    mounted = mountPointFromHdiutil(`${attached.stdout || ''}\n${attached.stderr || ''}`)
    if (!mounted) throw new Error('Could not mount the update.')
    const found = await run('find', [mounted, '-maxdepth', '3', '-name', 'SurgicalAI.app', '-type', 'd'], {
      encoding: 'utf8',
      maxBuffer: 2 * 1024 * 1024,
    })
    const appSrc = String(found.stdout || '').split('\n').map((line) => line.trim()).find(Boolean)
    if (!appSrc || !appSrc.endsWith('/SurgicalAI.app')) {
      throw new Error('The disk image does not contain SurgicalAI.app.')
    }
    const totalKb = await sizeKb(run, appSrc)
    const copying = run('ditto', [appSrc, staged])
    let timer
    if (totalKb > 0) {
      let busy = false
      let last = -1
      timer = setInterval(async () => {
        if (busy) return
        busy = true
        try {
          const kb = await sizeKb(run, staged)
          const percent = Math.min(99, Math.floor((kb * 100) / totalKb))
          if (kb > 0 && percent !== last) {
            last = percent
            report('preparing', { percent })
          }
        } finally {
          busy = false
        }
      }, pollMs)
    }
    try {
      await copying
    } finally {
      clearInterval(timer)
    }
  } finally {
    if (mounted) {
      try {
        await run('hdiutil', ['detach', mounted, '-force'])
      } catch {
        /* staged */
      }
    }
  }
}

async function clearQuarantine(app, run) {
  try {
    await run('xattr', ['-p', 'com.apple.quarantine', app]) // fails when the flag is absent
  } catch {
    return
  }
  try {
    await run('xattr', ['-dr', 'com.apple.quarantine', app])
  } catch { /* the swap script clears the top level too */ }
}

/**
 * Download and unpack an update, then hand over to the swap script. Everything
 * slow happens here, while the app and its progress window are still on screen.
 * `onStatus(phase, { percent, received, total })` mirrors what the separate
 * update window shows.
 */
export async function installMacUpdate(
  { url, version, fromVersion, stateDir, quit, onStatus, getPosition } = {},
  deps = {},
) {
  const run = deps.execFile || execFile
  const fetchImpl = deps.fetchImpl || globalThis.fetch
  const spawnImpl = deps.spawn || spawn
  const log = deps.log || appendUpdateLog
  const status = onStatus || (() => {})
  assertDownloadUrl(url)
  const dir = String(stateDir || '')
  const to = /^\d+\.\d+\.\d+$/.test(String(version || '')) ? String(version) : ''
  const work = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'surgicalai-update-'))
  const dmg = path.join(work, 'update.dmg')
  const staged = path.join(work, 'SurgicalAI.app')
  const progressFile = path.join(work, PROGRESS_FILE)
  const report = (phase, info = {}) => {
    try { status(phase, info) } catch { /* display only */ }
    writeProgress(progressFile, { phase, to, pid: process.pid, ...info })
  }
  const execPath = deps.execPath ?? process.execPath
  const appBundle = deps.appBundle ?? appBundleOf(execPath)
  let helper = null
  try {
    if (dir) {
      try {
        clearBootMarkers(dir)
      } catch { /* */ }
    }
    report('downloading', { percent: 0 })
    await downloadToFile(url, dmg, fetchImpl, (received, total) => {
      report('downloading', downloadInfo(received, total))
    })
    report('preparing', { percent: null })
    await stageApp({ dmg, staged, run, report, pollMs: deps.pollMs })
    await fs.promises.rm(dmg, { force: true }) // free the download before the swap
    await clearQuarantine(staged, run)
    const script = path.join(work, 'swap.sh')
    await fs.promises.writeFile(
      script,
      swapScript({
        pid: process.pid,
        dest: INSTALL_DEST,
        src: staged,
        stateDir: dir || path.join(os.homedir(), '.surgicalai-placeholder'),
        to,
        progressFile,
      }),
      { mode: 0o755 },
    )
    // Everything slow is done. The part that used to be blank is next: the app
    // quits and the files are swapped. Put the update window on screen first,
    // right over this one, and only quit once it is up. It never blocks the
    // update: any trouble just means no separate window, as before.
    report('preparing', { percent: 100 })
    try {
      helper = await (deps.startHelper || startUpdaterHelper)({
        work,
        progressFile,
        stateDir: dir,
        version: to,
        position: getPosition?.() ?? null,
        appBundle,
        execName: path.basename(execPath),
        run,
        spawnImpl,
        env: deps.env,
        log,
      })
    } catch { /* carry on without it */ }
    if (helper) {
      const up = await helper.ready(HELPER_READY_MS)
      log(`update ${fromVersion || '?'} -> ${to || '?'}: updater window ${up ? 'ready' : 'not ready, continuing'}`)
    }
    report('closing')
    const child = spawnImpl('bash', [script], {
      detached: true,
      stdio: 'ignore',
      env: { ...process.env },
    })
    child.unref()
    if (quit) quit()
  } catch (err) {
    // The app shows its own error. Tell the update window to go away and tidy up.
    writeProgress(progressFile, { phase: 'cancelled', to, pid: process.pid })
    if (helper) {
      await new Promise((resolve) => setTimeout(resolve, 600))
      helper.kill()
    }
    await fs.promises.rm(work, { recursive: true, force: true }).catch(() => {})
    throw err
  }
}

/** Remove leftovers of finished or abandoned updates. Called on a normal launch. */
export async function pruneUpdateWork(root = os.tmpdir(), { maxAgeMs = 60 * 60 * 1000, now = Date.now() } = {}) {
  let names = []
  try {
    names = await fs.promises.readdir(root)
  } catch {
    return 0
  }
  let removed = 0
  for (const name of names) {
    if (!WORK_PREFIXES.test(name)) continue
    const full = path.join(root, name)
    try {
      const stat = await fs.promises.stat(full)
      if (!stat.isDirectory() || now - stat.mtimeMs < maxAgeMs) continue
      await fs.promises.rm(full, { recursive: true, force: true })
      removed += 1
    } catch { /* in use or already gone */ }
  }
  return removed
}
