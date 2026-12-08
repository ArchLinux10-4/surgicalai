import { dialog, shell, app, BrowserWindow } from 'electron'
import { installMacUpdate } from './macUpdateInstall.mjs'
import { latestMacRelease } from './pure.mjs'
import { openUpdateStatusWindow } from './updateStatusWindow.mjs'

const DEFAULT_FEED = 'https://api.github.com/repos/ArchLinux10-4/surgicalai/releases?per_page=30'

export async function checkForUpdates({ manual = false } = {}) {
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
    }
    return
  }
  const current = app.getVersion()
  const hit = latestMacRelease(releases, current)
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
  const { response } = await dialog.showMessageBox({
    type: 'info',
    title: 'Update available',
    message: `SurgicalAI ${hit.version} is available.`,
    detail: `${hit.notes || 'See the release notes on GitHub.'}\n\nSurgicalAI will install it into Applications and reopen. Your chats, settings, and saved keys are kept.`,
    buttons: ['Install and restart', 'Later'],
    defaultId: 0,
    cancelId: 1,
  })
  if (response !== 0) return
  if (!hit.url) {
    if (hit.page) shell.openExternal(hit.page)
    return
  }
  const status = openUpdateStatusWindow(BrowserWindow)
  try {
    await installMacUpdate({
      url: hit.url,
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