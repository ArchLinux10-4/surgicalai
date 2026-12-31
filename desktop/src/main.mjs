import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { execFileSync } from 'node:child_process'
import {
  app,
  BrowserWindow,
  Menu,
  shell,
  ipcMain,
  dialog,
  session,
  systemPreferences,
} from 'electron'
import { BridgeClient } from './bridge.mjs'
import { reapAgentProcesses } from './processReaper.mjs'
import { TabManager } from './tabs.mjs'
import { AgentBrowser } from './agentBrowser.mjs'
import { createCommandHandler } from './commands.mjs'
import { isAllowedUrl, resolveMicAccess, splashPage } from './pure.mjs'
import { INTRO_MIN_HOLD_MS } from './splashIntro.mjs'
import {
  PORT,
  pruneBackups,
  shouldClearWebCache,
  snapshotDb,
  versionDecision,
  skipTimedUpdateCheck,
  bundledOllamaPattern,
} from './serverCore.mjs'
import {
  appendLogLine,
  forceKill,
  killStale,
  startBackend,
  stopBackend,
  waitForHealth,
} from './server.mjs'
import { startHelper, stopHelper } from './helper.mjs'
import {
  PENDING_UPDATE,
  addSkippedVersion,
  clearRolledBack,
  readRolledBack,
  recordAppVisible,
  recordBootFailed,
  recordBootOk,
} from './bootMarkers.mjs'
import { createUpdateScheduler } from './updateScheduler.mjs'
import { checkForUpdates } from './updates.mjs'
import { installDownloadPolicy } from './downloads.mjs'
import { pruneUpdateWork } from './macUpdateInstall.mjs'
import { parseHelperArgs } from './updateProgress.mjs'
import { helperUserDataDir, runUpdaterHelper } from './updaterHelper.mjs'

// An update in progress relaunches this app as a bare progress window (see
// updaterHelper.mjs). It must not touch the real profile or take the
// single-instance lock, so it is told apart from a normal launch right here.
const UPDATER_HELPER = parseHelperArgs(process.argv)
if (UPDATER_HELPER) app.setPath('userData', helperUserDataDir())

// Before ready: smoke runs must not touch the real ~/Library/Application Support profile.
if (!UPDATER_HELPER && process.env.SURGICALAI_SMOKE === '1' && process.env.SURGICALAI_SMOKE_USER_DATA) {
  app.setPath('userData', process.env.SURGICALAI_SMOKE_USER_DATA)
}

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const PACKAGED = app.isPackaged && !process.env.SURGICALAI_URL

function smokeModeActive() {
  if (process.env.SURGICALAI_SMOKE !== '1') return false
  try {
    return app.getPath('userData').startsWith(os.tmpdir())
  } catch {
    return false
  }
}
const UI_URL = process.env.SURGICALAI_URL || (PACKAGED ? `http://127.0.0.1:${PORT}` : 'http://127.0.0.1:8000')
const BACKEND = process.env.SURGICALAI_BACKEND || UI_URL

let win
let tabs
let bridge
let loadUi = () => {}
let logFile = ''
let stateDir = ''
let backendHealthy = false
let backendFailed = false
let updateScheduler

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

let introShownAt = 0

function showDataPage(title, body, { busy = false } = {}) {
  if (busy && !introShownAt) introShownAt = Date.now()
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
  win.webContents.on('render-process-gone', (_e, details) => {
    if (PACKAGED && stateDir) {
      recordBootFailed(stateDir, app.getVersion(), details?.reason || 'render-process-gone')
    }
  })
  win.webContents.on('did-fail-load', (_e, code, _desc, _url, isMainFrame) => {
    if (!isMainFrame || code === -3) return
    if (PACKAGED) {
      if (backendHealthy && stateDir) {
        recordBootFailed(stateDir, app.getVersion(), `did-fail-load:${code}`)
      }
      showDataPage(
        'SurgicalAI could not load',
        `The built-in server may have stopped. Details: ${logFile || 'see Logs'}\n\nHelp → Check for Updates can install a fixed version.`,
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
  tabs = new TabManager(win, bridge, app.getName(), {
    onBrowserSession: (sess) => installDownloadPolicy(sess, () => win?.webContents, { dialog }),
  })
  const agentBrowser = new AgentBrowser({
    BrowserWindow, session, blockedPorts: [Number(new URL(BACKEND).port)],
  })
  // A second open window would keep the app running after the main one closes.
  win.on('closed', () => agentBrowser.destroy())
  const handler = createCommandHandler(tabs, agentBrowser)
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
    tabs.setDevice(rect.device)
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

  ipcMain.on('app:bootOk', (event) => {
    if (!gateSender(event)) return
    recordBootOk(stateDir, app.getVersion())
  })
  ipcMain.on('app:bootFailed', (event, message) => {
    if (!gateSender(event)) return
    recordBootFailed(stateDir, app.getVersion(), message)
  })
  ipcMain.handle('app:checkForUpdates', async (event) => {
    if (!gateSender(event)) return
    await checkForUpdates({ manual: true, getStateDir: () => stateDir })
  })

  ipcMain.handle('voice:ensureMicAccess', async (event) => {
    if (!gateSender(event)) return 'denied'
    if (process.platform !== 'darwin') return 'granted'
    const status = systemPreferences.getMediaAccessStatus('microphone')
    if (status === 'not-determined') {
      const askedGranted = await systemPreferences.askForMediaAccess('microphone')
      return resolveMicAccess(process.platform, status, askedGranted)
    }
    return resolveMicAccess(process.platform, status, undefined)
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
        click: () => checkForUpdates({ manual: true, getStateDir: () => stateDir }),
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

  if (!smokeModeActive() && !app.isInApplicationsFolder()) {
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
  const rolled = !smokeModeActive() && readRolledBack(stateDir)
  if (rolled?.version) {
    const logHint = path.join(os.homedir(), 'Library/Logs/SurgicalAI/update.log')
    await dialog.showMessageBox({
      type: 'warning',
      message: `Update ${rolled.version} did not start and was undone.`,
      detail: `You are on SurgicalAI ${app.getVersion()}.\n\nDetails: ${logHint}`,
      buttons: ['OK'],
    })
    addSkippedVersion(stateDir, rolled.version)
    clearRolledBack(stateDir)
  }
  logFile = path.join(app.getPath('logs'), 'backend.log')
  const bridgeTokenFile = path.join(stateDir, 'browser-bridge-token')
  process.env.SURGICALAI_BRIDGE_TOKEN_FILE = bridgeTokenFile

  createWindow({ deferLoad: true })
  if (!smokeModeActive()) {
    updateScheduler = createUpdateScheduler({
      skip: () => skipTimedUpdateCheck(stateDir, backendFailed),
      check: async () => {
        await checkForUpdates({
          manual: false,
          getStateDir: () => stateDir,
          shouldDefer: (v) => updateScheduler?.shouldDefer(v),
          onLater: (v) => updateScheduler?.noteLater(v),
          onInstallStart: () => updateScheduler?.setInstalling(true),
        })
      },
    })
    updateScheduler.start()
  }
  // First launch after an update: tell the update window this app is now on
  // screen, so it can step aside. Registered before the splash loads.
  if (fs.existsSync(path.join(stateDir, PENDING_UPDATE))) {
    win.webContents.once('did-finish-load', () => {
      try {
        recordAppVisible(stateDir, app.getVersion())
      } catch { /* the update window also closes once boot finishes */ }
    })
  }
  showDataPage(
    'Starting SurgicalAI',
    `Version ${app.getVersion()}. The built-in server is starting.`,
    { busy: true },
  )

  const stale = await killStale(stateDir)
  if (!stale.ok) {
    backendFailed = true
    updateScheduler?.runNow()
    showDataPage(
      'Port in use',
      `${stale.error}\n\nHelp → Check for Updates can install a fixed version.`,
    )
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
    recordBootFailed(stateDir, current, String(err?.message || err))
    backendFailed = true
    updateScheduler?.runNow()
    showDataPage(
      'SurgicalAI could not start',
      `${String(err?.message || err)}\n\nLog: ${logFile}\n\nHelp → Check for Updates can install a fixed version.`,
    )
    return
  }
  backendHealthy = true

  // The agent's command tool needs the Mac helper. Smoke runs must not bind its port.
  if (!smokeModeActive()) {
    const helper = await startHelper({ resourcesPath })
    if (helper.error) {
      await appendLogLine(logFile, `mac helper not started: ${helper.error}`)
    }
  }

  if (shouldClearWebCache({ current, last })) {
    try {
      await session.defaultSession.clearCache()
    } catch (err) {
      await appendLogLine(logFile, `web cache clear failed: ${String(err?.message || err)}`)
    }
  }

  // Let the startup intro finish before the app UI replaces it.
  const held = Date.now() - introShownAt
  if (introShownAt && !smokeModeActive() && held < INTRO_MIN_HOLD_MS) {
    await new Promise((resolve) => setTimeout(resolve, INTRO_MIN_HOLD_MS - held))
  }
  loadUi()
  // Old update downloads and update-window profiles; never in the way of startup.
  pruneUpdateWork().catch(() => {})
}

/** The backend stops its own Ollama; this covers a backend that was force-killed. */
function stopBundledOllama() {
  if (!PACKAGED) return
  try {
    execFileSync('/usr/bin/pkill', ['-f', bundledOllamaPattern(process.resourcesPath)], { stdio: 'ignore' })
  } catch {
    /* nothing was running */
  }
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
  stopHelper()
  stopBundledOllama()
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
  stopBundledOllama()
})

app.whenReady().then(() => {
  if (UPDATER_HELPER) return runUpdaterHelper({ app, BrowserWindow, Menu, shell }, UPDATER_HELPER)
  return PACKAGED ? bootPackaged() : createWindow()
})
app.on('window-all-closed', () => {
  bridge?.stop()
  app.quit()
})