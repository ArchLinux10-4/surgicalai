import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  app,
  BrowserWindow,
  Menu,
  shell,
  ipcMain,
} from 'electron'
import { BridgeClient } from './bridge.mjs'
import { TabManager } from './tabs.mjs'
import { createCommandHandler } from './commands.mjs'
import { isAllowedUrl } from './pure.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const UI_URL = process.env.SURGICALAI_URL || 'http://127.0.0.1:8000'
const BACKEND = process.env.SURGICALAI_BACKEND || UI_URL

let win
let tabs
let bridge

function uiOrigin() {
  return new URL(UI_URL).origin
}

function gateSender(event) {
  if (!win || event.sender !== win.webContents) return false
  try {
    return event.senderFrame?.url?.startsWith(uiOrigin())
  } catch {
    return false
  }
}

function createWindow() {
  win = new BrowserWindow({
    width: 1440,
    height: 900,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  })
  const load = () => win.loadURL(UI_URL)
  win.webContents.on('did-fail-load', (_e, code, _desc, _url, isMainFrame) => {
    if (!isMainFrame || code === -3) return
    const html = '<body style="font:16px sans-serif;padding:24px"><h1>SurgicalAI is not running</h1>'
      + `<p>Start Docker on ${UI_URL}</p></body>`
    win.loadURL(`data:text/html,${encodeURIComponent(html)}`)
    setTimeout(load, 2000)
  })
  win.webContents.on('will-navigate', (e, url) => {
    if (new URL(url).origin !== uiOrigin()) {
      e.preventDefault()
      shell.openExternal(url)
    }
  })
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedUrl(url)) shell.openExternal(url)
    return { action: 'deny' }
  })

  bridge = new BridgeClient(BACKEND, {
    onOpen: () => tabs?.pushState(),
  })
  tabs = new TabManager(win, bridge, app.getName())
  const handler = createCommandHandler(tabs)
  bridge.handlers.onCommand = async (msg) => {
    try {
      const result = await handler(msg.cmd, msg.args || {})
      bridge.send({ id: msg.id, ok: true, result })
    } catch (err) {
      bridge.send({ id: msg.id, ok: false, error: String(err?.message || err) })
    }
  }
  bridge.start()

  ipcMain.on('browser:bounds', (event, rect) => {
    if (!gateSender(event) || !rect) return
    tabs.setBounds(rect)
  })
  ipcMain.on('browser:visible', (event, on) => {
    if (!gateSender(event)) return
    tabs.setVisible(!!on)
  })
  ipcMain.on('browser:focus', (event) => {
    if (!gateSender(event)) return
    tabs.focus()
  })
  ipcMain.handle('browser:capture', async (event) => {
    if (!gateSender(event)) return ''
    const data = await tabs.capture({ format: 'jpeg', quality: 90 })
    return data?.data ? `data:image/jpeg;base64,${data.data}` : ''
  })

  const sendShortcut = (name) => {
    win?.webContents.focus()
    win?.webContents.send('shortcut', name)
  }
  const inBrowser = () => tabs?.visible

  const template = [
    ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : []),
    { role: 'editMenu' },
    {
      label: 'View',
      submenu: [
        {
          label: 'Open Location',
          accelerator: 'CmdOrCtrl+L',
          click: () => sendShortcut('focusAddress'),
        },
        {
          label: 'Reload Page',
          accelerator: 'CmdOrCtrl+R',
          click: () => {
            if (inBrowser()) tabs.reload()
            else win.webContents.reload()
          },
        },
        {
          label: 'Hard Reload',
          accelerator: 'CmdOrCtrl+Shift+R',
          click: () => {
            if (inBrowser()) tabs.reload(true)
            else win.webContents.reloadIgnoringCache()
          },
        },
        {
          label: 'Back',
          accelerator: 'CmdOrCtrl+[',
          click: () => { if (inBrowser()) tabs.back() },
        },
        {
          label: 'Forward',
          accelerator: 'CmdOrCtrl+]',
          click: () => { if (inBrowser()) tabs.forward() },
        },
        { type: 'separator' },
        { role: 'toggleDevTools' },
      ],
    },
    { role: 'windowMenu' },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
  load()
}

app.whenReady().then(createWindow)
app.on('window-all-closed', () => {
  bridge?.stop()
  app.quit()
})