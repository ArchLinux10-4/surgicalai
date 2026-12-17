import { promptForUpdate } from './updatePrompt.mjs'
import { dialog, shell, app, BrowserWindow } from 'electron'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { readSkippedVersions } from './bootMarkers.mjs'
import { installMacUpdate } from './macUpdateInstall.mjs'
import { latestMacRelease } from './pure.mjs'
import { openUpdateStatusWindow } from './updateStatusWindow.mjs'

const DEFAULT_FEED = 'https://api.github.com/repos/ArchLinux10-4/surgicalai/releases?per_page=30'

function appendUpdateLog(line) {
  try {
    const log = path.join(os.homedir(), 'Library/Logs/SurgicalAI/update.log')
    fs.mkdirSync(path.dirname(log), { recursive: true })
    fs.appendFileSync(log, `${line}\n`, 'utf8')
  } catch { /* */ }
}

export async function checkForUpdates({
  manual = false,
  getStateDir,
  shouldDefer,
  onLater,
  onInstallStart,
} = {}) {
  const feed = process.env.SURGICALAI_UPDATE_FEED_URL || DEFAULT_FEED
  let releases
  try {
    const res = await fetch(feed, {
      headers: {
        'User-Agent': 'SurgicalAI',
        Accept: 'application/vnd.github+json',
      },
      signal: AbortSignal.timeout(8000),
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    releases = await res.json()
  } catch (err) {
    if (manual) {
      dialog.showMessageBox({
        type: 'warning',
        message: 'Could not check for updates.',
        detail: String(err?.message || err),
      })
    } else {
      appendUpdateLog(`automatic check failed: ${String(err?.message || err)}`)
    }
    return
  }
  const current = app.getVersion()
  const stateDir = typeof getStateDir === 'function' ? getStateDir() : ''
  const skipped = stateDir ? readSkippedVersions(stateDir) : []
  const hit = latestMacRelease(releases, current, { skipVersions: manual ? [] : skipped })
  if (!hit) {
    if (manual) {
      dialog.showMessageBox({
        type: 'info',
        message: 'SurgicalAI is up to date.',
        detail: `You are on version ${current}.`,
      })
    }
    return
  }
  if (!manual && shouldDefer?.(hit.version)) return
  const install = await promptForUpdate(BrowserWindow, dialog, hit, manual && skipped.includes(hit.version))
  if (install === null) return // Another check already has a prompt open.
  if (!install) {
    onLater?.(hit.version)
    return
  }
  if (!hit.url) {
    if (hit.page) shell.openExternal(hit.page)
    return
  }
  const status = openUpdateStatusWindow(BrowserWindow)
  onInstallStart?.()
  try {
    await installMacUpdate({
      url: hit.url,
      version: hit.version,
      fromVersion: current,
      stateDir,
      onStatus: status.set,
      quit: () => app.quit(),
    })
  } catch (err) {
    status.close()
    dialog.showMessageBox({
      type: 'error',
      message: 'Could not install the update.',
      detail: String(err?.message || err),
    })
  }
}