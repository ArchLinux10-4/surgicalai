import { promptForUpdate } from './updatePrompt.mjs'
import { dialog, shell, app, BrowserWindow } from 'electron'
import { readSkippedVersions } from './bootMarkers.mjs'
import { installMacUpdate } from './macUpdateInstall.mjs'
import { latestMacRelease } from './pure.mjs'
import { appendUpdateLog } from './updateLog.mjs'
import { openUpdateStatusWindow } from './updateStatusWindow.mjs'

const DEFAULT_FEED = 'https://api.github.com/repos/ArchLinux10-4/surgicalai/releases?per_page=30'

// An install can run for minutes. Without this a second check could prompt again
// and start a second download while the first is still going.
let installing = false

export async function checkForUpdates({
  manual = false,
  getStateDir,
  shouldDefer,
  onLater,
  onInstallStart,
} = {}) {
  if (installing) {
    if (manual) {
      dialog.showMessageBox({
        type: 'info',
        message: 'An update is already being installed.',
        detail: 'SurgicalAI will restart when it finishes.',
      })
    }
    return
  }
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
  if (installing) return // Another check won the race while the prompt was open.
  installing = true
  const status = openUpdateStatusWindow(BrowserWindow, { to: hit.version })
  onInstallStart?.()
  try {
    await installMacUpdate({
      url: hit.url,
      version: hit.version,
      fromVersion: current,
      stateDir,
      onStatus: status.set,
      getPosition: status.position,
      quit: () => app.quit(),
    })
  } catch (err) {
    installing = false
    status.close()
    dialog.showMessageBox({
      type: 'error',
      message: 'Could not install the update.',
      detail: String(err?.message || err),
    })
  }
}
