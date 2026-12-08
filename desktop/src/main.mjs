import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  app,
  BrowserWindow,
  Menu,
  shell,
  ipcMain,
  dialog,
  session,
} from 'electron'
import { BridgeClient } from './bridge.mjs'
import { reapAgentProcesses } from './processReaper.mjs'
import { TabManager } from './tabs.mjs'
import { createCommandHandler } from './commands.mjs'
import { isAllowedUrl, splashPage } from './pure.mjs'
import {
  PORT,
  pruneBackups,
  shouldClearWebCache,
  snapshotDb,
  versionDecision,
} from './serverCore.mjs'
import {
  appendLogLine,
  forceKill,
  killStale,
  startBackend,
  stopBackend,
  waitForHealth,
} from './server.mjs'
import { checkForUpdates } from './updates.mjs'
import { installDownloadPolicy } from './downloads.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const PACKAGED = app.isPackaged && !process.env.SURGICALAI_URL
const UI_URL = process.env.SURGICALAI_URL || (PACKAGED ? `http://127.0.0.1:${PORT}` : 'http://127.0.0.1:8000')
const BACKEND = process.env.SURGICALAI_BACKEND || UI_URL

let win
let tabs
let bridge
let loadUi = () => {}
let logFile = ''
let stateDir = ''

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

ipcMain.on('app:isPackaged', (event) => {
  event.returnValue = event.sender === win?.webContents ? PACKAGED : false
})

function showDataPage(title, body, { busy = false } = {}) {
  const html = splashPage(title, body, { busy })
  win?.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`)
}

function createWindow({ deferLoad = false } = {}) {
  win = new BrowserWindow({
    title: 'SurgicalAI',
    backgroundColor: '#0d1117',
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
  loadUi = load
  win.webContents.on('did-fail-load', (_e, code, _desc, _url, isMainFrame) => {
    if (!isMainFrame || code === -3) return
    if (PACKAGED) {
      showDataPage(
        'SurgicalAI could not load',
        `The built-in server may have stopped. Details: ${logFile || 'see Logs'}`,
      )
      return
    }
    win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(splashPage(
      'SurgicalAI is not running',
      `Start Docker on ${UI_URL}`,
    ))}`)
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
  installDownloadPolicy(win.webContents.session, () => win?.webContents, { dialog })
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
    {
      role: 'help',
      submenu: [{
        label: 'Check for Updates...',
        enabled: PACKAGED,
        click: () => checkForUpdates({ manual: true }),
      }],
    },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
  if (!deferLoad) load()
}

function readLastVersion(dir) {
  try {
    return fs.readFileSync(path.join(dir, 'last-version'), 'utf8').trim()
  } catch {
    return ''
  }
}

async function bootPackaged() {
  const gotLock = app.requestSingleInstanceLock()
  if (!gotLock) {
    app.quit()
    return
  }
  app.on('second-instance', () => {
    if (win) {
      if (win.isMinimized()) win.restore()
      win.focus()
    }
  })

  if (!app.isInApplicationsFolder()) {
    const { response } = await dialog.showMessageBox({
      type: 'question',
      buttons: ['Move to Applications', 'Not now'],
      defaultId: 0,
      cancelId: 1,
      message: 'Move SurgicalAI to Applications?',
      detail: 'The app works best when it lives in your Applications folder.',
    })
    if (response === 0) {
      try {
        if (app.moveToApplicationsFolder()) return
      } catch (err) {
        dialog.showErrorBox('Could not move to Applications', String(err?.message || err))
      }
    }
  }

  stateDir = path.join(app.getPath('userData'), '.surgicalai')
  fs.mkdirSync(stateDir, { recursive: true })
  logFile = path.join(app.getPath('logs'), 'backend.log')
  const bridgeTokenFile = path.join(stateDir, 'browser-bridge-token')
  process.env.SURGICALAI_BRIDGE_TOKEN_FILE = bridgeTokenFile

  createWindow({ deferLoad: true })
  showDataPage(
    'Starting SurgicalAI',
    `Version ${app.getVersion()}. The built-in server is starting.`,
    { busy: true },
  )

  const stale = await killStale(stateDir)
  if (!stale.ok) {
    showDataPage('Port in use', stale.error)
    return
  }

  const current = app.getVersion()
  const last = readLastVersion(stateDir)
  const dbPath = path.join(stateDir, 'surgicalai.db')
  const dbExists = fs.existsSync(dbPath)
  const snapshotExists = fs.existsSync(path.join(stateDir, 'backups', `pre-${current}`))
  const decision = versionDecision({ current, last, dbExists, snapshotExists })

  if (decision === 'downgrade') {
    const backups = path.join(stateDir, 'backups')
    const { response } = await dialog.showMessageBox({
      type: 'warning',
      message: `This data was last used by SurgicalAI ${last}.`,
      detail: 'Install that version or newer. Nothing was changed.',
      buttons: ['Quit', 'Open Backups Folder'],
      defaultId: 0,
      cancelId: 0,
    })
    if (response === 1) shell.openPath(backups)
    app.quit()
    return
  }
  if (decision === 'snapshot') {
    const snap = snapshotDb(stateDir, current)
    if (!snap.ok) {
      await appendLogLine(logFile, `snapshot failed: ${snap.error || 'unknown'}`)
    } else {
      pruneBackups(stateDir, 5)
    }
  }

  const resourcesPath = process.resourcesPath
  let proc
  try {
    proc = startBackend({ resourcesPath, stateDir, logFile, bridgeTokenFile })
    await waitForHealth(proc)
  } catch (err) {
    showDataPage('SurgicalAI could not start', `${String(err?.message || err)}\n\nLog: ${logFile}`)
    return
  }

  if (shouldClearWebCache({ current, last })) {
    try {
      await session.defaultSession.clearCache()
    } catch (err) {
      await appendLogLine(logFile, `web cache clear failed: ${String(err?.message || err)}`)
    }
  }

  fs.writeFileSync(path.join(stateDir, 'last-version'), current, 'utf8')
  loadUi()
  setTimeout(() => checkForUpdates({ manual: false }), 5000)
}

app.on('before-quit', () => {
  if (PACKAGED && stateDir) {
    try {
      reapAgentProcesses(stateDir)
    } catch {
      /* best effort */
    }
  }
  stopBackend()
})
app.on('will-quit', () => {
  if (PACKAGED && stateDir) {
    try {
      reapAgentProcesses(stateDir)
    } catch {
      /* best effort */
    }
  }
  forceKill()
})

app.whenReady().then(() => (PACKAGED ? bootPackaged() : createWindow()))
app.on('window-all-closed', () => {
  bridge?.stop()
  app.quit()
})