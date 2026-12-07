import { dialog, shell, app } from 'electron'
import { latestMacRelease } from './pure.mjs'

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
    detail: `${hit.notes || 'See the release notes on GitHub.'}\n\nYour chats, settings and saved keys are kept.`,
    buttons: ['Download', 'Later'],
    defaultId: 0,
    cancelId: 1,
  })
  if (response !== 0) return
  const target = hit.url || hit.page
  if (target) shell.openExternal(target)
  dialog.showMessageBox({
    type: 'info',
    message: 'Download the update',
    detail: 'Quit SurgicalAI, open the downloaded file, and drag SurgicalAI onto Applications (choose Replace).',
  })
}