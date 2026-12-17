import { fileURLToPath } from 'node:url'

const page = fileURLToPath(new URL('./updatePrompt.html', import.meta.url))
let active

// Runs in the isolated local page. Release text is never interpreted as HTML.
function showNotes({ version, notes, skipped, download }) {
  const get = id => document.getElementById(id)
  document.querySelector('h1').textContent = `SurgicalAI ${version} is available.`
  get('warning').hidden = !skipped
  get('notes').textContent = notes || 'See the release notes on GitHub.'
  if (!download) {
    get('install').textContent = 'View release'
    get('detail').textContent = 'Open the release on GitHub for download options.'
  }
  window.updateDecision = new Promise(resolve => {
    get('later').onclick = () => resolve(false)
    get('install').onclick = () => resolve(true)
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') resolve(false)
    })
  })
  get('notes').focus()
}

export async function promptForUpdate(BrowserWindow, dialog, hit, skipped) {
  if (active) { active.focus(); return null }
  let win
  try {
    win = active = new BrowserWindow({
      width: 560, height: 500, minWidth: 380, minHeight: 360,
      useContentSize: true, show: false, backgroundColor: '#151e29',
      webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false },
    })
    const closed = new Promise(resolve => win.once('closed', () => resolve(false)))
    const failed = new Promise((_, reject) => win.webContents.once('render-process-gone', () => reject(new Error('Update prompt renderer exited'))))
    const display = async () => {
      await win.loadFile(page)
      const data = { version: hit.version, notes: hit.notes, skipped, download: !!hit.url }
      await win.webContents.executeJavaScript(`(${showNotes})(${JSON.stringify(data)})`)
      win.show()
      return win.webContents.executeJavaScript('window.updateDecision')
    }
    return (await Promise.race([closed, failed, display()])) === true
  } catch {
    if (win?.isDestroyed()) return false
    win?.hide()
    const { response } = await dialog.showMessageBox({
      type: 'info', message: `SurgicalAI ${hit.version} is available.`,
      detail: (skipped ? 'This version was skipped earlier after a failed update.\n' : '') + 'Release notes could not be displayed. See the release on GitHub.',
      buttons: [hit.url ? 'Install and restart' : 'View release', 'Later'], defaultId: 1, cancelId: 1,
    })
    return response === 0
  } finally {
    if (win && !win.isDestroyed()) win.destroy()
    active = undefined
  }
}
