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
  let detail = `${hit.notes || 'See the release notes on GitHub.'}\n\nSurgicalAI will install it into Applications and reopen. Your chats, settings, and saved keys are kept.`
  if (manual && skipped.includes(hit.version)) {
    detail = `This version was skipped earlier after a failed update.\n\n${detail}`
  }
  const { response } = await dialog.showMessageBox({
    type: 'info',
    title: 'Update available',
    message: `SurgicalAI ${hit.version} is available.`,
    detail,
    buttons: ['Install and restart', 'Later'],
    defaultId: 0,
    cancelId: 1,
  })
  if (response !== 0) {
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