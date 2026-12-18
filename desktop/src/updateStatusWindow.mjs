import { fileURLToPath } from 'node:url'
import { isActivePhase, renderScript, viewFor } from './updateProgress.mjs'

const page = fileURLToPath(new URL('./updateStatus.html', import.meta.url))

export const UPDATE_WINDOW = Object.freeze({ width: 540, height: 452 })

/**
 * Window options shared by the in-app window and the separate update window,
 * so one can sit exactly on top of the other without anyone noticing a swap.
 */
export function updateWindowOptions({ position = null, closable = true } = {}) {
  return {
    width: UPDATE_WINDOW.width,
    height: UPDATE_WINDOW.height,
    useContentSize: true,
    ...(position && Number.isFinite(position.x) && Number.isFinite(position.y)
      ? { x: Math.round(position.x), y: Math.round(position.y) }
      : {}),
    title: 'Surgical AI — Software Update',
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    closable,
    backgroundColor: '#151e29',
    webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true },
  }
}

/**
 * The update page in a window. `render(view)` always shows the newest view:
 * a page still loading skips straight to the latest state instead of replaying
 * every step it missed.
 */
export function createUpdatePage(BrowserWindow, options = {}) {
  const win = new BrowserWindow(updateWindowOptions(options))
  const report = (err) => {
    if (!win.isDestroyed()) console.warn('Could not display the update status.', err)
  }
  let loaded = false
  let latest = null
  const flush = () => {
    if (!loaded || !latest || win.isDestroyed()) return
    const view = latest
    latest = null
    // Only locally built display copy gets dispatched to the renderer.
    return win.webContents.executeJavaScript(renderScript(view)).catch(report)
  }
  const ready = win.loadFile(page).then(() => true, (err) => {
    report(err)
    return false
  })
  ready.then((ok) => {
    loaded = ok
    flush()
  })
  return {
    win,
    ready,
    render(view) {
      latest = view
      flush()
    },
    close() {
      if (!win.isDestroyed()) win.close()
    },
  }
}

const progressOnly = (info = {}) => ({
  percent: info.percent,
  received: info.received,
  total: info.total,
})

/** The window inside the app, shown while the app itself downloads and unpacks. */
export function openUpdateStatusWindow(BrowserWindow, { to = '' } = {}) {
  const view = createUpdatePage(BrowserWindow, { closable: true })
  return {
    set(phase, info) {
      if (!isActivePhase(phase)) return
      view.render(viewFor({ phase, to, ...progressOnly(info) }))
    },
    position() {
      try {
        const [x, y] = view.win.getPosition()
        return { x, y }
      } catch {
        return null
      }
    },
    close: view.close,
  }
}
