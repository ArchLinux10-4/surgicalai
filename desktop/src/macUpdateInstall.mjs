import { execFile as execFileCb, spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import { promisify } from 'node:util'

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

export function swapScript({ pid, dest, src }) {
  if (!/^\d+$/.test(String(pid))) throw new Error('Bad process id.')
  if (dest !== INSTALL_DEST) {
    throw new Error('Refusing to replace any app except /Applications/SurgicalAI.app.')
  }
  if (!String(src).endsWith('/SurgicalAI.app')) {
    throw new Error('Staged app is not SurgicalAI.app.')
  }
  return `#!/bin/bash
set -u
pid=${shellQuote(String(pid))}
dest=${shellQuote(dest)}
src=${shellQuote(src)}
log="$HOME/Library/Logs/SurgicalAI/update.log"
mkdir -p "$(dirname "$log")"
exec >>"$log" 2>&1
echo "swap start $(date)"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30; do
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
rm -rf "$dest"
if ! ditto "$src" "$dest"; then
  osascript -e 'display dialog "SurgicalAI could not be replaced in Applications." buttons {"OK"} with title "SurgicalAI"'
  exit 1
fi
xattr -dr com.apple.quarantine "$dest" || true
open "$dest"
echo "swap done $(date)"
`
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

export async function installMacUpdate({ url, version, quit, onStatus } = {}, deps = {}) {
  const run = deps.execFile || execFile
  const fetchImpl = deps.fetchImpl || globalThis.fetch
  const spawnImpl = deps.spawn || spawn
  const status = onStatus || (() => {})
  assertDownloadUrl(url)
  const work = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'surgicalai-update-'))
  const dmg = path.join(work, 'update.dmg')
  const staged = path.join(work, 'SurgicalAI.app')
  status(`Downloading SurgicalAI ${version}…`)
  await downloadToFile(url, dmg, fetchImpl)
  status('Installing…')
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
        /* the image is already staged */
      }
    }
  }
  const script = path.join(work, 'swap.sh')
  await fs.promises.writeFile(
    script,
    swapScript({ pid: process.pid, dest: INSTALL_DEST, src: staged }),
    { mode: 0o755 },
  )
  const child = spawnImpl('bash', [script], { detached: true, stdio: 'ignore' })
  child.unref()
  if (quit) quit()
}
