#!/usr/bin/env node
/**
 * Boot-smoke the packaged Mac app from a dmg (authenticated chat UI).
 * Usage: node scripts/smoke-mac-app.mjs path/to/SurgicalAI-x.y.z-arm64.dmg
 */
import { execFile as execFileCb, spawn } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { promisify } from 'node:util'

const execFile = promisify(execFileCb)

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address()
      srv.close(() => resolve(port))
    })
    srv.on('error', reject)
  })
}

async function httpJson(url, opts = {}) {
  const res = await fetch(url, opts)
  const text = await res.text()
  let body
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = text
  }
  if (!res.ok) throw new Error(`${opts.method || 'GET'} ${url} → ${res.status}: ${text}`)
  return body
}

async function waitHealth(base, timeoutMs = 180_000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      await httpJson(`${base}/api/health`)
      return
    } catch {
      await new Promise((r) => setTimeout(r, 500))
    }
  }
  throw new Error('Backend health timed out')
}

function wsPayload(event) {
  return event?.data ?? event
}

function cdpSend(ws, method, params = {}) {
  const id = Math.floor(Math.random() * 1e9)
  return new Promise((resolve, reject) => {
    const onMessage = (event) => {
      const msg = JSON.parse(String(wsPayload(event)))
      if (msg.id === id) {
        ws.removeEventListener('message', onMessage)
        if (msg.error) reject(new Error(JSON.stringify(msg.error)))
        else resolve(msg.result)
      }
    }
    ws.addEventListener('message', onMessage)
    ws.send(JSON.stringify({ id, method, params }))
  })
}

async function attachDmg(dmgPath) {
  const { stdout } = await execFile('hdiutil', ['attach', '-nobrowse', '-readonly', dmgPath], {
    encoding: 'utf8',
  })
  const line = stdout.split('\n').find((l) => l.includes('/Volumes/'))
  const mount = line?.slice(line.indexOf('/Volumes/')).trim()
  if (!mount) throw new Error('Could not mount dmg')
  const { stdout: findOut } = await execFile('find', [mount, '-maxdepth', '3', '-name', 'SurgicalAI.app', '-type', 'd'], {
    encoding: 'utf8',
  })
  const appOnVolume = findOut.split('\n').map((s) => s.trim()).find(Boolean)
  if (!appOnVolume) throw new Error('SurgicalAI.app not in dmg')
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-smoke-app-'))
  await execFile('ditto', [appOnVolume, path.join(stage, 'SurgicalAI.app')])
  return { mount, stage, appPath: path.join(stage, 'SurgicalAI.app') }
}

async function detach(mount) {
  if (!mount) return
  try {
    await execFile('hdiutil', ['detach', mount, '-force'])
  } catch { /* */ }
}

const alive = (pid) => {
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return err?.code === 'EPERM'
  }
}

async function waitForExit(pid, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (!alive(pid)) return true
    await new Promise((r) => setTimeout(r, 250))
  }
  return !alive(pid)
}

/**
 * Updates show their progress in a second, private launch of the app (see
 * desktop/src/updaterHelper.mjs). If it cannot start, users just see a blank
 * gap during an update, so prove here that the packaged build can do it:
 * build the minimal copy from the packaged app, show the window, and see it
 * step aside once the new app reports that its own window is up.
 */
async function smokeUpdateWindow(appPath) {
  const { startUpdaterHelper } = await import('../desktop/src/macUpdateInstall.mjs')
  const { writeProgress } = await import('../desktop/src/updateProgress.mjs')
  const { recordAppVisible } = await import('../desktop/src/bootMarkers.mjs')
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-smoke-updater-'))
  const home = path.join(root, 'home')
  const stateDir = path.join(root, 'state')
  const progressFile = path.join(root, 'progress.json')
  const to = '0.0.1'
  fs.mkdirSync(path.join(home, 'Library/Logs/SurgicalAI'), { recursive: true })
  fs.mkdirSync(stateDir)
  writeProgress(progressFile, { phase: 'installing', to, pid: process.pid })
  let helper
  try {
    helper = await startUpdaterHelper({
      work: root,
      progressFile,
      stateDir,
      version: to,
      position: null,
      appBundle: appPath,
      execName: 'SurgicalAI',
      run: execFile,
      spawnImpl: spawn,
      env: { ...process.env, HOME: home },
      log: (line) => console.warn(`  update window: ${line}`),
    })
    if (!helper) throw new Error('The update window could not be built from the packaged app')
    const bundle = path.join(root, 'Updater.app')
    if (fs.existsSync(path.join(bundle, 'Contents/Resources/python'))) {
      throw new Error('The update window copy should not include the bundled Python')
    }
    if (!(await helper.ready(30_000))) throw new Error('The update window did not appear from the packaged app')
    writeProgress(progressFile, { phase: 'starting', to, pid: process.pid })
    await new Promise((r) => setTimeout(r, 800))
    recordAppVisible(stateDir, to)
    if (!(await waitForExit(helper.pid, 15_000))) {
      throw new Error('The update window did not close once the new app was on screen')
    }
    const log = fs.readFileSync(path.join(home, 'Library/Logs/SurgicalAI/update.log'), 'utf8')
    if (!/updater window finished: visible/.test(log)) throw new Error(`Unexpected update window log:\n${log}`)
    console.log('Smoke OK: update window starts from the packaged app and closes when the new app appears')
  } finally {
    helper?.kill()
    fs.rmSync(root, { recursive: true, force: true })
  }
}

async function killTree(proc) {
  if (!proc?.pid) return
  try {
    process.kill(proc.pid, 'SIGTERM')
  } catch { /* */ }
  await new Promise((r) => setTimeout(r, 2000))
  try {
    process.kill(proc.pid, 'SIGKILL')
  } catch { /* */ }
}

async function main() {
  const dmgPath = process.argv[2]
  if (!dmgPath || !fs.existsSync(dmgPath)) {
    console.error('Usage: node scripts/smoke-mac-app.mjs <dmg>')
    process.exit(2)
  }

  let mount = ''
  let stage = ''
  let userData = ''
  let proc
  let ws

  try {
    const attached = await attachDmg(dmgPath)
    mount = attached.mount
    stage = attached.stage
    const binary = path.join(attached.appPath, 'Contents/MacOS/SurgicalAI')
    const bundledRg = path.join(attached.appPath, 'Contents/Resources/bin/rg')
    try {
      fs.accessSync(bundledRg, fs.constants.X_OK)
    } catch {
      throw new Error(`Bundled ripgrep missing or not executable: ${bundledRg}`)
    }
    const appPort = await freePort()
    const debugPort = await freePort()
    userData = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-smoke-data-'))

    proc = spawn(binary, [
      `--user-data-dir=${userData}`,
      `--remote-debugging-port=${debugPort}`,
    ], {
      env: {
        ...process.env,
        SURGICALAI_SMOKE: '1',
        SURGICALAI_SMOKE_USER_DATA: userData,
        SURGICALAI_PORT: String(appPort),
      },
      stdio: 'ignore',
      detached: false,
    })

    const base = `http://127.0.0.1:${appPort}`
    await waitHealth(base)

    const setupGate = await httpJson(`${base}/api/auth/setup-required`)
    if (!setupGate?.setup_required) {
      throw new Error(
        'Smoke expected a fresh database (setup_required=true). '
        + 'The app may be using your real userData instead of the temp profile.',
      )
    }

    const username = `smoke_${Date.now()}`
    const password = 'smokepass8'
    const auth = await httpJson(`${base}/api/auth/setup`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, email: 'smoke@test.local' }),
    })

    const versionRes = await new Promise((resolve, reject) => {
      http.get(`http://127.0.0.1:${debugPort}/json/version`, (res) => {
        let data = ''
        res.on('data', (c) => { data += c })
        res.on('end', () => {
          try { resolve(JSON.parse(data)) } catch (e) { reject(e) }
        })
      }).on('error', reject)
    })
    const list = await new Promise((resolve, reject) => {
      http.get(`http://127.0.0.1:${debugPort}/json/list`, (res) => {
        let data = ''
        res.on('data', (c) => { data += c })
        res.on('end', () => {
          try { resolve(JSON.parse(data)) } catch (e) { reject(e) }
        })
      }).on('error', reject)
    })
    const page = list.find((t) => t.type === 'page' && String(t.url || '').includes('127.0.0.1'))
    if (!page?.webSocketDebuggerUrl) throw new Error('No CDP page target')

    ws = new WebSocket(page.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true })
      ws.addEventListener('error', reject, { once: true })
    })
    await cdpSend(ws, 'Runtime.enable')
    await cdpSend(ws, 'Page.enable')

    const storageKey = `surgicalai-auth-${username}`
    const storageValue = JSON.stringify({ token: auth.access_token, user: auth.user })
    await cdpSend(ws, 'Runtime.evaluate', {
      expression: `localStorage.setItem(${JSON.stringify(storageKey)}, ${JSON.stringify(storageValue)}); location.reload();`,
      awaitPromise: false,
    })

    const deadline = Date.now() + 90_000
    let composerSeen = false
    const exceptions = []

    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(String(wsPayload(event)))
      if (msg.method === 'Runtime.exceptionThrown') {
        const desc = msg.params?.exceptionDetails?.text
          || msg.params?.exceptionDetails?.exception?.description
          || JSON.stringify(msg.params)
        exceptions.push(desc)
      }
    })

    while (Date.now() < deadline && !composerSeen) {
      const { result } = await cdpSend(ws, 'Runtime.evaluate', {
        expression: `!!document.querySelector('[data-testid="chat-composer"]')`,
        returnByValue: true,
      })
      if (result?.value) composerSeen = true
      else await new Promise((r) => setTimeout(r, 500))
    }
    if (!composerSeen) throw new Error('chat-composer not found')

    const observeUntil = Date.now() + 12_000
    while (Date.now() < observeUntil) {
      if (exceptions.length) {
        throw new Error(`Runtime exception: ${exceptions[0]}`)
      }
      const { result } = await cdpSend(ws, 'Runtime.evaluate', {
        expression: `(function(){
          if (document.querySelector('[data-testid="app-crashed"]')) return 'crashed';
          const root = document.querySelector('#root');
          if (root && !root.textContent.trim()) return 'empty-root';
          return 'ok';
        })()`,
        returnByValue: true,
      })
      const state = result?.value
      if (state === 'crashed') throw new Error('app-crashed visible')
      if (state === 'empty-root') throw new Error('#root is empty')
      await new Promise((r) => setTimeout(r, 1000))
    }

    if (exceptions.length) throw new Error(`Runtime exception: ${exceptions[0]}`)

    if (process.env.SURGICALAI_SMOKE_OPEN_FOLDER === '1') {
      if (process.platform !== 'darwin' || process.arch !== 'arm64') throw new Error('Native Apple Silicon required')
      const { smokeOpenFolder } = await import('./smoke-open-folder.mjs')
      await smokeOpenFolder(base, auth.access_token)
      if (exceptions.length) throw new Error(`Runtime exception: ${exceptions[0]}`)
    }
    console.log(`Smoke OK: authenticated chat UI stable (${dmgPath})`)
    console.log(`CDP: ${versionRes.Browser || 'electron'}`)
    await smokeUpdateWindow(attached.appPath)
  } finally {
    try { ws?.close() } catch { /* */ }
    await killTree(proc)
    if (userData) fs.rmSync(userData, { recursive: true, force: true })
    if (stage) fs.rmSync(stage, { recursive: true, force: true })
    await detach(mount)
  }
}

main().catch((err) => {
  console.error('Smoke FAILED:', err?.message || err)
  process.exit(1)
})