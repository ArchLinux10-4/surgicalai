import { execFile as execFileCb, spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { promisify } from 'node:util'
import {
  BOOT_FAILED,
  BOOT_OK,
  PENDING_UPDATE,
  PREVIOUS_APP_DIR,
  clearBootMarkers,
  ROLLED_BACK,
} from './bootMarkers.mjs'

const execFile = promisify(execFileCb)

export const INSTALL_DEST = '/Applications/SurgicalAI.app'

const DOWNLOAD_URL = /^https:\/\/github\.com\/ArchLinux10-4\/surgicalai\/releases\/download\/mac-v\d+\.\d+\.\d+\/SurgicalAI-\d+\.\d+\.\d+-arm64\.dmg$/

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
  enforceDest = true,
}) {
  if (!/^\d+$/.test(String(pid))) throw new Error('Bad process id.')
  if (enforceDest && dest !== INSTALL_DEST) {
    throw new Error('Refusing to replace any app except /Applications/SurgicalAI.app.')
  }
  if (!String(src).endsWith('/SurgicalAI.app')) {
    throw new Error('Staged app is not SurgicalAI.app.')
  }
  const prev = path.join(stateDir, PREVIOUS_APP_DIR, 'SurgicalAI.app')
  const bootOk = path.join(stateDir, BOOT_OK)
  const bootFailed = path.join(stateDir, BOOT_FAILED)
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
pending=${shellQuote(pending)}
rolledBack=${shellQuote(rolledBack)}
log="$HOME/Library/Logs/SurgicalAI/update.log"
mkdir -p "$(dirname "$log")"
exec >>"$log" 2>&1
echo "swap start $(date) to=$to"

pid_max="\${SAI_PID_WAIT:-30}"
for _ in $(seq 1 "$pid_max"); do
  if ! kill -0 "$pid" 2>/dev/null; then
    break
  fi
  sleep 0.5
done
sleep 1

if [[ ! -d "$src" ]]; then
  osascript -e 'display dialog "The update could not be found after restart." buttons {"OK"} with title "SurgicalAI"'
  exit 1
fi

prevDir="$(dirname "$prev")"
rm -rf "$prevDir"
mkdir -p "$prevDir"
if ! mv "$dest" "$prev"; then
  osascript -e 'display dialog "Could not back up the current app." buttons {"OK"} with title "SurgicalAI"'
  exit 1
fi

rollback_copy_fail() {
  rm -rf "$dest"
  if mv "$prev" "$dest"; then
    open "$dest"
  fi
  osascript -e 'display dialog "SurgicalAI could not be replaced in Applications." buttons {"OK"} with title "SurgicalAI"'
  exit 1
}

if ! ditto "$src" "$dest"; then
  rollback_copy_fail
fi
xattr -dr com.apple.quarantine "$dest" || true
rm -f "$bootOk" "$bootFailed"
echo "{\\"from\\":\\"\\",\\"to\\":\\"$to\\"}" > "$pending"
open "$dest"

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
    open "$dest"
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
    exit 0
  fi
  if [[ -f "$bootFailed" ]]; then
    rollback_update "boot-failed"
  fi
  if ! pgrep -f "$dest/Contents/MacOS/" >/dev/null 2>&1; then
    if boot_ok_matches; then
      echo "boot-ok after process exit $(date)"
      exit 0
    fi
    echo "process ended without a marker, keeping new app and previous-app $(date)"
    exit 0
  fi
  sleep "$poll"
done

if pgrep -f "$dest/Contents/MacOS/" >/dev/null 2>&1; then
  rollback_update "hang"
fi
echo "watch ended $(date)"
exit 0
`
}

export function swapScript(params) {
  return swapScriptBody({ ...params, enforceDest: true })
}

/** Test harness: custom dest, short timings via env (SAI_WATCH_SECONDS, SAI_PID_WAIT, SAI_POLL_INTERVAL). */
export function swapScriptForTest(params) {
  return swapScriptBody({ ...params, enforceDest: false })
}

export async function downloadToFile(url, dest, fetchImpl = globalThis.fetch) {
  assertDownloadUrl(url)
  const res = await fetchImpl(url, {
    redirect: 'follow',
    headers: { 'User-Agent': 'SurgicalAI', Accept: 'application/octet-stream' },
  })
  if (!res.ok || !res.body) throw new Error(`Download failed (HTTP ${res.status}).`)
  await pipeline(Readable.fromWeb(res.body), fs.createWriteStream(dest))
}

export async function installMacUpdate(
  { url, version, fromVersion, stateDir, quit, onStatus } = {},
  deps = {},
) {
  const run = deps.execFile || execFile
  const fetchImpl = deps.fetchImpl || globalThis.fetch
  const spawnImpl = deps.spawn || spawn
  const status = onStatus || (() => {})
  assertDownloadUrl(url)
  const work = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'surgicalai-update-'))
  const dmg = path.join(work, 'update.dmg')
  const staged = path.join(work, 'SurgicalAI.app')
  status('downloading')
  await downloadToFile(url, dmg, fetchImpl)
  status('installing')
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
    await run('ditto', [appSrc, staged])
  } finally {
    if (mounted) {
      try {
        await run('hdiutil', ['detach', mounted, '-force'])
      } catch {
        /* staged */
      }
    }
  }
  const dir = String(stateDir || '')
  if (dir) {
    try {
      clearBootMarkers(dir)
    } catch { /* */ }
  }
  const script = path.join(work, 'swap.sh')
  await fs.promises.writeFile(
    script,
    swapScript({
      pid: process.pid,
      dest: INSTALL_DEST,
      src: staged,
      stateDir: dir || path.join(os.homedir(), '.surgicalai-placeholder'),
      to: version || '',
    }),
    { mode: 0o755 },
  )
  const child = spawnImpl('bash', [script], {
    detached: true,
    stdio: 'ignore',
    env: { ...process.env },
  })
  child.unref()
  if (quit) quit()
}