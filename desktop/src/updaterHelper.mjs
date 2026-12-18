/**
 * The update window that outlives the app.
 *
 * While an update installs, the app has to quit and a script swaps the files,
 * so nothing the app owns can stay on screen. This is a second, private launch
 * of the same runtime (see HELPER_FLAG) that does nothing but watch a progress
 * file and show where the update is. It stays until the new app's window is up.
 *
 * It never writes install state. If it crashes, the update carries on without it.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { isAppVisible } from './bootMarkers.mjs'
import { appendUpdateLog } from './updateLog.mjs'
import {
  helperReadyPath,
  readProgress,
  stepOf,
  viewFor,
} from './updateProgress.mjs'
import { createUpdatePage } from './updateStatusWindow.mjs'

const POLL_MS = 250
const STALL_MS = 15_000
const GIVE_UP_WITHOUT_FILE_MS = 30_000
const DONE_HOLD_MS = 700
const ROLLED_BACK_HOLD_MS = 8_000
const INSTALLED_APP = '/Applications/SurgicalAI.app'
const USER_DATA_PREFIX = 'surgicalai-updater-ui-'

const isAlive = (pid) => {
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return err?.code === 'EPERM'
  }
}

/** A throwaway profile, so this launch never touches the real app's data. */
export function helperUserDataDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), USER_DATA_PREFIX))
}

/**
 * Turns progress-file reads into views and a single "finished" decision.
 * Pure: time, file reads and process checks are all passed in.
 */
export function createProgressMonitor({
  readState,
  visible = () => false,
  alive = isAlive,
  now = Date.now,
  onView,
  onFinish,
  stallMs = STALL_MS,
  giveUpMs = GIVE_UP_WITHOUT_FILE_MS,
}) {
  const startedAt = now()
  let finished = false
  let lastKey = ''
  let lastChange = startedAt
  let lastStep = 0
  let lastViewKey = ''

  const emit = (view) => {
    const key = JSON.stringify(view)
    if (key === lastViewKey) return
    lastViewKey = key
    onView(view)
  }
  const finish = (kind, view) => {
    finished = true
    if (view) emit(view)
    onFinish(kind)
  }

  return {
    get finished() { return finished },
    tick() {
      if (finished) return
      const t = now()
      const state = readState()
      if (!state) {
        if (t - startedAt > giveUpMs) return finish('cancelled')
        return emit(viewFor(null))
      }
      const key = `${state.phase}|${state.percent}|${state.received}|${state.pid}|${state.at}`
      if (key !== lastKey) {
        lastKey = key
        lastChange = t
      }
      const step = stepOf(state.phase)
      if (step !== null) lastStep = step

      if (state.phase === 'cancelled') return finish('cancelled')
      // The new app's window is on screen: it takes over from here.
      if (['restarting', 'starting', 'done'].includes(state.phase) && visible(state.to)) {
        return finish('visible')
      }
      if (state.phase === 'done') return finish('done', viewFor(state))
      if (state.phase === 'failed' || state.phase === 'rolled-back') {
        return finish(state.phase, viewFor(state, { lastStep }))
      }

      const quiet = t - lastChange
      if (quiet > stallMs && state.pid && !alive(state.pid)) {
        // Quitting the app mid-download is the user's choice, not an error.
        if (state.phase === 'downloading' || state.phase === 'preparing') return finish('cancelled')
        return finish('failed', viewFor({ phase: 'failed', reason: 'stalled', to: state.to }, { lastStep }))
      }
      emit(viewFor(state, { stalledMs: quiet }))
    },
  }
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

/** Electron side: the window, the poll loop and the final buttons. */
export async function runUpdaterHelper(electron, opts, deps = {}) {
  const { app, BrowserWindow, Menu, shell } = electron
  const log = deps.log || appendUpdateLog
  log(`updater window start pid=${process.pid} progress=${opts.progressFile}`)

  const userData = app.getPath('userData')
  app.once('will-quit', () => {
    // Only ever remove the throwaway profile this launch made for itself.
    if (path.basename(userData).startsWith(USER_DATA_PREFIX)) {
      try { fs.rmSync(userData, { recursive: true, force: true }) } catch { /* */ }
    }
  })

  Menu.setApplicationMenu(Menu.buildFromTemplate([{ role: 'appMenu' }]))
  const page = createUpdatePage(BrowserWindow, { position: opts.position, closable: false })
  const { win } = page
  let timer
  let quitting = false
  const quit = (why) => {
    if (quitting) return
    quitting = true
    clearInterval(timer)
    log(`updater window closing: ${why}`)
    // A window that users cannot close also refuses app.quit() on macOS.
    if (!win.isDestroyed()) win.setClosable(true)
    app.quit()
    // Never leave a stray progress window behind, whatever quit runs into.
    setTimeout(() => app.exit(0), 2500).unref?.()
  }

  const monitor = createProgressMonitor({
    readState: () => readProgress(opts.progressFile),
    visible: (to) => !!opts.stateDir && isAppVisible(opts.stateDir, to || opts.version),
    onView: (view) => {
      page.render(view)
      // The new app is about to claim the Dock icon; do not show two.
      if (view.phase === 'restarting') app.dock?.hide()
    },
    onFinish: (kind) => {
      log(`updater window finished: ${kind}`)
      if (kind === 'done') setTimeout(() => quit('done'), DONE_HOLD_MS)
      else if (kind === 'failed' || kind === 'rolled-back') showFailure(kind)
      else quit(kind)
    },
  })

  async function showFailure(kind) {
    clearInterval(timer)
    app.dock?.show()
    if (!win.isDestroyed()) {
      win.setClosable(true)
      win.show()
    }
    try {
      const choice = await Promise.race([
        win.webContents.executeJavaScript(`new Promise((resolve) => {
          document.getElementById('open').onclick = () => resolve('open');
          document.getElementById('close').onclick = () => resolve('close');
        })`),
        kind === 'rolled-back' ? sleep(ROLLED_BACK_HOLD_MS).then(() => 'close') : new Promise(() => {}),
      ])
      if (choice === 'open') await shell.openPath(INSTALLED_APP)
    } catch { /* window already gone */ }
    quit(kind)
  }

  await page.ready
  if (!win.isDestroyed()) {
    win.show()
    win.focus()
    app.focus?.({ steal: true })
  }
  monitor.tick()
  await sleep(60)
  try {
    fs.writeFileSync(helperReadyPath(opts.progressFile), JSON.stringify({ pid: process.pid, at: Date.now() }))
  } catch { /* the app just stops waiting for us */ }
  log('updater window ready')
  if (monitor.finished || quitting) return
  timer = setInterval(() => monitor.tick(), POLL_MS)
}
