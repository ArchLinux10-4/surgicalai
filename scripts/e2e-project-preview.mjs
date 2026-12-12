#!/usr/bin/env node
/**
 * Production-path end-to-end test for "Project preview" (local dev server).
 *
 * Boots the PACKAGED Mac app from a dmg (same as scripts/smoke-mac-app.mjs:
 * bundled Python backend + bundled frontend + Electron), against a throwaway
 * profile, then drives the real UI over CDP with a REAL Vite + React project
 * and REAL `npm install` / `npm run dev` (needs network for the npm registry).
 *
 * Flow it proves:
 *   open folder -> chat with a file card -> Preview -> Run dev server
 *   -> install confirm dialog -> installing -> starting -> running (NO reload)
 *   -> Browser tab handed the URL -> real HTTP serves the app
 *   -> agent edit stays unsaved (preview stale, UI says so)
 *   -> Save to folder -> dev server serves the fresh file
 *   -> Stop -> port closed
 *   -> quit app while running -> no orphan dev server
 *
 * Usage:
 *   node scripts/e2e-project-preview.mjs [path/to/SurgicalAI-x.y.z-arm64.dmg]
 * Env:
 *   E2E_KEEP=1        keep temp dirs and leave the failure screenshot path in the output
 *   E2E_SHOTS=<dir>   write a screenshot after every step
 */
import { execFile as execFileCb, spawn } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const execFile = promisify(execFileCb)
const here = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.resolve(here, '..')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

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
  try { body = text ? JSON.parse(text) : null } catch { body = text }
  if (!res.ok) throw new Error(`${opts.method || 'GET'} ${url} -> ${res.status}: ${text.slice(0, 300)}`)
  return body
}

async function waitFor(desc, fn, { timeoutMs = 30_000, everyMs = 300 } = {}) {
  const deadline = Date.now() + timeoutMs
  let last
  while (Date.now() < deadline) {
    try {
      const v = await fn()
      if (v) return v
      last = v
    } catch (e) { last = e }
    await sleep(everyMs)
  }
  throw new Error(`Timed out (${Math.round(timeoutMs / 1000)}s) waiting for: ${desc}${last instanceof Error ? ` (${last.message})` : ''}`)
}

async function portOpen(port) {
  for (const host of ['127.0.0.1', '::1']) {
    const open = await new Promise((resolve) => {
      const s = net.connect({ port, host })
      s.once('connect', () => { s.destroy(); resolve(true) })
      s.once('error', () => resolve(false))
      s.setTimeout(800, () => { s.destroy(); resolve(false) })
    })
    if (open) return true
  }
  return false
}

// ── packaged app ────────────────────────────────────────────────────────────

async function attachDmg(dmgPath) {
  const { stdout } = await execFile('hdiutil', ['attach', '-nobrowse', '-readonly', dmgPath], { encoding: 'utf8' })
  const line = stdout.split('\n').find((l) => l.includes('/Volumes/'))
  const mount = line?.slice(line.indexOf('/Volumes/')).trim()
  if (!mount) throw new Error('Could not mount dmg')
  const { stdout: findOut } = await execFile('find', [mount, '-maxdepth', '3', '-name', 'SurgicalAI.app', '-type', 'd'], { encoding: 'utf8' })
  const appOnVolume = findOut.split('\n').map((s) => s.trim()).find(Boolean)
  if (!appOnVolume) throw new Error('SurgicalAI.app not in dmg')
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-e2e-app-'))
  await execFile('ditto', [appOnVolume, path.join(stage, 'SurgicalAI.app')])
  return { mount, stage, appPath: path.join(stage, 'SurgicalAI.app') }
}

async function detach(mount) {
  if (!mount) return
  try { await execFile('hdiutil', ['detach', mount, '-force']) } catch { /* */ }
}

// ── CDP ─────────────────────────────────────────────────────────────────────

function cdpJson(debugPort, route) {
  return new Promise((resolve, reject) => {
    http.get(`http://127.0.0.1:${debugPort}${route}`, (res) => {
      let data = ''
      res.on('data', (c) => { data += c })
      res.on('end', () => { try { resolve(JSON.parse(data)) } catch (e) { reject(e) } })
    }).on('error', reject)
  })
}

class Cdp {
  constructor(ws) {
    this.ws = ws
    this.exceptions = []
    this.dialogs = []
    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(String(event?.data ?? event))
      if (msg.method === 'Runtime.exceptionThrown') {
        this.exceptions.push(
          msg.params?.exceptionDetails?.exception?.description
          || msg.params?.exceptionDetails?.text
          || JSON.stringify(msg.params),
        )
      }
      if (msg.method === 'Page.javascriptDialogOpening') {
        this.dialogs.push({ type: msg.params.type, message: msg.params.message })
        this.send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {})
      }
    })
  }

  send(method, params = {}) {
    const id = Math.floor(Math.random() * 1e9)
    return new Promise((resolve, reject) => {
      const onMessage = (event) => {
        const msg = JSON.parse(String(event?.data ?? event))
        if (msg.id === id) {
          this.ws.removeEventListener('message', onMessage)
          if (msg.error) reject(new Error(`${method}: ${JSON.stringify(msg.error)}`))
          else resolve(msg.result)
        }
      }
      this.ws.addEventListener('message', onMessage)
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }

  async eval(expression) {
    const out = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (out.exceptionDetails) {
      throw new Error(`eval failed: ${out.exceptionDetails.exception?.description || out.exceptionDetails.text}`)
    }
    return out.result?.value
  }

  async shot(file) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' })
    fs.writeFileSync(file, Buffer.from(data, 'base64'))
  }

  /** Click the smallest visible element whose own text matches. Returns true if clicked. */
  clickText(text, { scope = 'document', tag = '*', exact = true } = {}) {
    return this.eval(`(() => {
      const root = ${scope === 'document' ? 'document' : `document.querySelector(${JSON.stringify(scope)})`};
      if (!root) return false;
      const want = ${JSON.stringify(text)};
      const exact = ${exact};
      const els = [...root.querySelectorAll(${JSON.stringify(tag)})].filter((el) => {
        const t = (el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (!(exact ? t === want : t.includes(want))) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      });
      if (!els.length) return false;
      els.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
      els[0].click();
      return true;
    })()`)
  }

  bodyText() {
    return this.eval(`document.body.innerText`)
  }
}

// ── fixture: a real Vite + React project ────────────────────────────────────

const APP_V1 = `export default function App() {
  return <h1 id="marker">E2E_HELLO_V1</h1>
}
`
const APP_V2 = APP_V1.replace('E2E_HELLO_V1', 'E2E_HELLO_V2')

function writeFixture(dir) {
  fs.mkdirSync(path.join(dir, 'src'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'package.json'), JSON.stringify({
    name: 'e2e-vite-app',
    private: true,
    version: '0.0.0',
    type: 'module',
    scripts: { dev: 'vite', build: 'vite build' },
    dependencies: { react: '^18.3.1', 'react-dom': '^18.3.1' },
    devDependencies: { '@vitejs/plugin-react': '^4.3.4', vite: '^5.4.11' },
  }, null, 2))
  fs.writeFileSync(path.join(dir, 'vite.config.js'),
    `import { defineConfig } from 'vite'\nimport react from '@vitejs/plugin-react'\nexport default defineConfig({ plugins: [react()] })\n`)
  fs.writeFileSync(path.join(dir, 'index.html'),
    `<!doctype html>\n<html><head><meta charset="UTF-8" /><title>e2e</title></head>\n<body><div id="root"></div><script type="module" src="/src/main.jsx"></script></body></html>\n`)
  fs.writeFileSync(path.join(dir, 'src', 'main.jsx'),
    `import React from 'react'\nimport { createRoot } from 'react-dom/client'\nimport App from './App.jsx'\ncreateRoot(document.getElementById('root')).render(<App />)\n`)
  fs.writeFileSync(path.join(dir, 'src', 'App.jsx'), APP_V1)
}

// ── test runner ─────────────────────────────────────────────────────────────

const results = []
let currentShotDir = ''
let cdp = null

async function step(name, fn) {
  const t0 = Date.now()
  try {
    const detail = await fn()
    results.push({ name, ok: true, ms: Date.now() - t0, detail })
    console.log(`  PASS  ${name} (${((Date.now() - t0) / 1000).toFixed(1)}s)${detail ? ` - ${detail}` : ''}`)
    if (process.env.E2E_SHOTS && cdp) {
      fs.mkdirSync(process.env.E2E_SHOTS, { recursive: true })
      await cdp.shot(path.join(process.env.E2E_SHOTS, `${String(results.length).padStart(2, '0')}-${name.replace(/\W+/g, '-')}.png`)).catch(() => {})
    }
    return true
  } catch (err) {
    results.push({ name, ok: false, ms: Date.now() - t0, detail: err.message })
    console.log(`  FAIL  ${name} (${((Date.now() - t0) / 1000).toFixed(1)}s)\n        ${err.message}`)
    if (cdp) {
      const shot = path.join(currentShotDir || os.tmpdir(), `fail-${results.length}.png`)
      await cdp.shot(shot).then(() => console.log(`        screenshot: ${shot}`)).catch(() => {})
    }
    return false
  }
}

async function uiShowsRunning(url) {
  const port = new URL(url).port
  return cdp.eval(`(() => {
    const t = document.body.innerText;
    const inputs = [...document.querySelectorAll('input')].map((i) => i.value);
    return t.includes('Dev server running') || t.includes(${JSON.stringify(url.replace(/\/$/, ''))})
      || inputs.some((v) => v.includes(':' + ${JSON.stringify(port)}));
  })()`)
}

async function showChat() {
  await cdp.eval(`(() => {
    const b = [...document.querySelectorAll('button')].find((x) => (x.textContent || '').trim() === 'Chat' && x.getBoundingClientRect().width > 0);
    b?.click(); return 0;
  })()`)
  await sleep(500)
}

/** The composer chip popover is the always-available control surface (works from any tab). */
async function openChipPopover() {
  const open = await cdp.eval(`[...document.querySelectorAll('button')].some((b) => (b.textContent || '').trim() === 'Reload' && b.getBoundingClientRect().width > 0)`)
  if (!open) {
    assert(await cdp.eval(`(() => { const c = document.querySelector('[title="Dev server on this Mac"]'); if (!c) return false; c.click(); return true })()`), 'dev server chip is not visible')
    await sleep(300)
  }
}

/** The card's Preview toggle resets whenever the Chat tab remounts. */
async function openCardPreview() {
  if (/Run dev server/.test(await cdp.bodyText())) return
  assert(await cdp.clickText('Preview', { tag: 'button', exact: false }), 'no Preview button on the file card')
  await waitFor('Run dev server button', async () => /Run dev server/.test(await cdp.bodyText()), { timeoutMs: 20_000 })
}

/** Text of the app page inside the in-app Browser (its own CDP target). */
async function browserPageMarker(debugPort, port) {
  const targets = await cdpJson(debugPort, '/json/list')
  const target = targets.find((t) => String(t.url || '').includes(`:${port}`) && t.webSocketDebuggerUrl)
  if (!target) return null
  const sock = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolve, reject) => {
    sock.addEventListener('open', resolve, { once: true })
    sock.addEventListener('error', reject, { once: true })
  })
  try {
    const page = new Cdp(sock)
    await page.send('Runtime.enable')
    return await page.eval(`document.getElementById('marker')?.textContent || ''`)
  } finally {
    try { sock.close() } catch { /* */ }
  }
}

function assert(cond, msg) {
  if (!cond) throw new Error(msg)
}

async function main() {
  let dmgPath = process.argv[2]
  if (!dmgPath) {
    const dist = path.join(repoRoot, 'desktop/dist')
    const dmgs = fs.existsSync(dist) ? fs.readdirSync(dist).filter((f) => f.endsWith('-arm64.dmg')).sort() : []
    if (dmgs.length) dmgPath = path.join(dist, dmgs[dmgs.length - 1])
  }
  if (!dmgPath || !fs.existsSync(dmgPath)) {
    console.error('Usage: node scripts/e2e-project-preview.mjs <dmg>')
    process.exit(2)
  }
  console.log(`Project preview E2E against ${dmgPath}`)
  console.log(`node ${process.version}, npm ${(await execFile('npm', ['-v'])).stdout.trim()}`)

  let mount = ''
  let stage = ''
  let userData = ''
  let projectDir = ''
  let proc = null
  let ws = null
  let devPort = 0
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-e2e-'))
  currentShotDir = process.env.E2E_SHOTS || '/tmp/sai-e2e-fail'
  fs.mkdirSync(currentShotDir, { recursive: true })

  try {
    // Real project on disk (outside the repo, outside the app).
    projectDir = fs.realpathSync(fs.mkdtempSync(path.join(tmpRoot, 'vite-proj-')))
    writeFixture(projectDir)

    const attached = await attachDmg(dmgPath)
    mount = attached.mount
    stage = attached.stage
    const binary = path.join(attached.appPath, 'Contents/MacOS/SurgicalAI')
    const appPort = await freePort()
    const debugPort = await freePort()
    userData = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-e2e-data-'))

    proc = spawn(binary, [`--user-data-dir=${userData}`, `--remote-debugging-port=${debugPort}`], {
      env: {
        ...process.env,
        SURGICALAI_SMOKE: '1',
        SURGICALAI_SMOKE_USER_DATA: userData,
        SURGICALAI_PORT: String(appPort),
      },
      stdio: 'ignore',
    })
    const base = `http://127.0.0.1:${appPort}`

    await waitFor('backend health', () => httpJson(`${base}/api/health`).then(() => true), { timeoutMs: 180_000, everyMs: 500 })
    const gate = await httpJson(`${base}/api/auth/setup-required`)
    assert(gate?.setup_required, 'expected a fresh profile (setup_required=true)')

    const username = `e2e_${Date.now()}`
    const auth = await httpJson(`${base}/api/auth/setup`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password: 'e2epass88', email: 'e2e@test.local' }),
    })
    const H = { 'Content-Type': 'application/json', Authorization: `Bearer ${auth.access_token}` }
    const api = (method, route, body) => httpJson(`${base}/api${route}`, { method, headers: H, body: body ? JSON.stringify(body) : undefined })

    const targets = await waitFor('CDP page target', async () => {
      const list = await cdpJson(debugPort, '/json/list')
      return list.find((t) => t.type === 'page' && String(t.url || '').includes('127.0.0.1'))
    }, { timeoutMs: 60_000 })
    ws = new WebSocket(targets.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      ws.addEventListener('open', resolve, { once: true })
      ws.addEventListener('error', reject, { once: true })
    })
    cdp = new Cdp(ws)
    await cdp.send('Runtime.enable')
    await cdp.send('Page.enable')

    // ── arrange: folder + chat + staged file + a file card in the chat ──────
    const arranged = await (async () => {
      const repo = await api('POST', '/repositories/open', { path: projectDir })
      const session = await api('POST', '/chat/sessions', { title: 'E2E preview chat', repository_id: repo.id })
      const staged = await api('POST', `/repositories/${repo.id}/stage`, { session_id: session.id, path: 'src/App.jsx' })
      return { repo, session, staged }
    })()
    const { session, staged } = arranged
    const sessionId = session.id
    const fileId = staged.id || staged.file_id
    assert(fileId, `stage did not return a file id: ${JSON.stringify(staged)}`)

    // Seed the chat history the way a finished agent turn is stored.
    const dbDir = path.join(userData, '.surgicalai')
    const dbFile = fs.readdirSync(dbDir).find((f) => f.endsWith('.db'))
    assert(dbFile, `no sqlite db in ${dbDir}`)
    const { DatabaseSync } = await import('node:sqlite')
    const db = new DatabaseSync(path.join(dbDir, dbFile))
    db.exec('PRAGMA busy_timeout = 8000')
    const card = {
      intent: 'create',
      summary: 'Created src/App.jsx',
      reasoning: '',
      risks: [],
      changes_by_file: {},
      new_files: [{ filename: 'src/App.jsx', content: APP_V1, language: 'jsx', summary: '' }],
    }
    db.prepare('INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)')
      .run(`m-${Date.now()}-u`, sessionId, 'user', 'make the app')
    db.prepare('INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)')
      .run(`m-${Date.now()}-a`, sessionId, 'assistant', `__SURGICAL_RESULT__:${JSON.stringify(card)}`)
    db.close()

    const storageKey = `surgicalai-auth-${username}`
    const storageValue = JSON.stringify({ token: auth.access_token, user: auth.user })
    await cdp.eval(`localStorage.setItem(${JSON.stringify(storageKey)}, ${JSON.stringify(storageValue)}); location.reload(); 0`)

    console.log('\nSteps:')

    const ok1 = await step('app boots and the seeded chat opens', async () => {
      await waitFor('chat composer', () => cdp.eval(`!!document.querySelector('[data-testid="chat-composer"]')`), { timeoutMs: 90_000 })
      // Open the chat list only if it is collapsed ("Expand sidebar" exists only then).
      await cdp.eval(`document.querySelector('[title="Expand sidebar"]')?.click(); 0`)
      await sleep(600)
      await cdp.eval(`(() => { const t = document.querySelector('[title="Chats"]'); if (t && !document.body.innerText.includes('E2E preview chat')) t.click(); return 0 })()`)
      await waitFor('session in sidebar', () => cdp.clickText('E2E preview chat'), { timeoutMs: 30_000 })
      await waitFor('file card in chat', async () => (await cdp.bodyText()).includes('src/App.jsx'), { timeoutMs: 20_000 })
      const width = await cdp.eval('window.innerWidth')
      assert(width > 768, `window too narrow for desktop layout (${width}px)`)
      return `window ${width}px`
    })

    const ok2 = ok1 && await step('Preview shows the dev-server strip (idle) with the real command', async () => {
      await waitFor('Preview button', () => cdp.clickText('Preview', { tag: 'button', exact: false }), { timeoutMs: 20_000 })
      await waitFor('Run dev server button', async () => (await cdp.bodyText()).includes('Run dev server'), { timeoutMs: 30_000 })
      const text = await cdp.bodyText()
      assert(/npm run dev/.test(text), 'strip does not show "npm run dev"')
      return 'strip visible'
    })

    let url = ''
    const ok3 = ok2 && await step('Run dev server asks to confirm npm install (no node_modules yet)', async () => {
      assert(await cdp.clickText('Run dev server', { tag: 'button' }), 'could not click Run dev server')
      await waitFor('install confirm dialog', () => cdp.dialogs.length > 0, { timeoutMs: 15_000 })
      const msg = cdp.dialogs[0].message
      assert(/npm install/.test(msg), `dialog was: ${msg}`)
      assert(msg.includes(path.basename(projectDir)), `dialog does not name the project folder: ${msg}`)
      return msg
    })

    const ok4 = ok3 && await step('UI shows installing / starting, WITHOUT any reload or remount', async () => {
      await cdp.eval('window.__e2eNoReload = true; 0')
      await waitFor('installing/starting text in the UI', async () => /Installing|Starting/i.test(await cdp.bodyText()), { timeoutMs: 20_000 })
    })

    const ok5 = ok4 && await step('real npm install + vite dev reaches RUNNING in the UI by itself (polling works)', async () => {
      // Poll the backend truth and the UI side by side; they must agree within a few seconds.
      let apiRunningAt = 0
      let status = null
      await waitFor('backend reports running', async () => {
        status = await api('GET', `/preview/project/status?session_id=${sessionId}`).catch(() => null)
        if (status?.state === 'failed') throw new Error(`dev server failed: ${status.message} :: ${(status.log_tail || '').slice(-600)}`)
        if (status?.state === 'running') { apiRunningAt = Date.now(); return true }
        return false
      }, { timeoutMs: 240_000, everyMs: 1000 })
      url = status.url
      assert(/^http:\/\/(localhost|127\.0\.0\.1):\d+/.test(url), `bad url: ${url}`)
      devPort = Number(new URL(url).port)

      await waitFor('UI shows the dev server as running', () => uiShowsRunning(url), { timeoutMs: 20_000, everyMs: 500 })
      const lagMs = Date.now() - apiRunningAt
      const stillSame = await cdp.eval('window.__e2eNoReload === true')
      assert(stillSame, 'page reloaded during the run')
      return `${url} (UI caught up ${Math.round(lagMs / 1000)}s after backend)`
    })

    const ok5b = ok5 && await step('no false "Dependencies changed" hint right after a fresh install', async () => {
      await sleep(7000) // at least one more status poll
      const text = await cdp.bodyText()
      assert(!/Dependencies changed|Config changed|Reinstall and restart/i.test(text), 'restart hint shown on a fresh run')
      const status = await api('GET', `/preview/project/status?session_id=${sessionId}`)
      assert(status.restart_hint == null, `backend restart_hint=${status.restart_hint}`)
    })

    const ok6 = ok5b && await step('the dev server really serves the app (HTTP)', async () => {
      const html = await (await fetch(url)).text()
      assert(html.includes('/@vite/client'), 'index.html is not served by vite')
      const mod = await (await fetch(new URL('/src/App.jsx', url))).text()
      assert(mod.includes('E2E_HELLO_V1'), 'App module does not contain V1 marker')
      return 'V1 served'
    })

    ok6 && await step('Browser tab was handed the URL', async () => {
      await waitFor('Browser surface shows the dev URL', async () => {
        const v = await cdp.eval(`(() => {
          const inputs = [...document.querySelectorAll('input')].map((i) => i.value);
          return inputs.some((v) => v.includes(${JSON.stringify(`:${devPort}`)})) || document.body.innerText.includes(${JSON.stringify(`:${devPort}`)} + '/');
        })()`)
        return v
      }, { timeoutMs: 20_000 })
      const shown = await waitFor('Browser page renders the React app', async () => (await browserPageMarker(debugPort, devPort)) === 'E2E_HELLO_V1', { timeoutMs: 20_000, everyMs: 1000 })
      assert(shown, 'in-app Browser did not render the app')
      return 'in-app Browser rendered E2E_HELLO_V1'
    })

    const ok8 = ok6 && await step('agent edit stays staged: chip warns unsaved, server still serves V1', async () => {
      await showChat()
      await api('PUT', `/chat/${sessionId}/files/${fileId}`, { content: APP_V2 })
      await waitFor('chip shows the unsaved warning + Save button', async () => {
        await openChipPopover()
        return /Save \d+ to folder/.test(await cdp.bodyText())
      }, { timeoutMs: 25_000, everyMs: 1000 })
      const onDisk = fs.readFileSync(path.join(projectDir, 'src/App.jsx'), 'utf8')
      assert(onDisk.includes('E2E_HELLO_V1'), 'disk changed before Save')
      const mod = await (await fetch(new URL('/src/App.jsx', url))).text()
      assert(mod.includes('E2E_HELLO_V1'), 'dev server is not serving what is on disk')
      return 'honest: preview is stale until saved'
    })

    const ok9 = ok8 && await step('Save to folder -> dev server serves the FRESH file', async () => {
      assert(await cdp.clickText('Save 1 to folder', { tag: 'button', exact: false }), 'could not click Save to folder')
      await waitFor('disk updated', () => fs.readFileSync(path.join(projectDir, 'src/App.jsx'), 'utf8').includes('E2E_HELLO_V2'), { timeoutMs: 15_000 })
      await waitFor('vite serves V2', async () => (await (await fetch(new URL('/src/App.jsx', url))).text()).includes('E2E_HELLO_V2'), { timeoutMs: 15_000 })
      await waitFor('in-app Browser reloaded to the fresh app (Reload after apply)', async () => (await browserPageMarker(debugPort, devPort)) === 'E2E_HELLO_V2', { timeoutMs: 20_000, everyMs: 1000 })
      await waitFor('unsaved warning cleared', async () => {
        await openChipPopover()
        return !/Save \d+ to folder/.test(await cdp.bodyText())
      }, { timeoutMs: 15_000, everyMs: 1000 })
    })

    const ok10 = ok9 && await step('Stop kills the dev server and the UI returns to idle', async () => {
      await openChipPopover()
      assert(await cdp.clickText('Stop', { tag: 'button' }), 'no Stop button visible')
      await waitFor('port closed', async () => !(await portOpen(devPort)), { timeoutMs: 15_000 })
      await waitFor('chip gone (no job)', async () => !(await cdp.eval(`!!document.querySelector('[title="Dev server on this Mac"]')`)), { timeoutMs: 15_000 })
      await openCardPreview()
      await waitFor('strip offers Run dev server again', async () => /Dev server stopped|Run dev server/.test(await cdp.bodyText()), { timeoutMs: 15_000 })
    })

    // Second run: no install this time, then QUIT THE APP while it runs.
    const ok11 = ok10 && await step('second run skips install (node_modules present) and runs', async () => {
      const before = cdp.dialogs.length
      await showChat()
      await openCardPreview()
      assert(await cdp.clickText('Run dev server', { tag: 'button' }), 'could not click Run dev server')
      await waitFor('running again', async () => {
        const s = await api('GET', `/preview/project/status?session_id=${sessionId}`)
        if (s.state === 'failed') throw new Error(`failed: ${s.message}`)
        if (s.state === 'running') { url = s.url; devPort = Number(new URL(s.url).port); return true }
        return false
      }, { timeoutMs: 60_000, everyMs: 500 })
      assert(cdp.dialogs.length === before, 'asked to confirm install again although node_modules exists')
      await waitFor('UI shows the dev server as running', () => uiShowsRunning(url), { timeoutMs: 20_000 })
      assert(await portOpen(devPort), 'port not open')
      return url
    })

    ok11 && await step('quitting the app while running leaves NO orphan dev server', async () => {
      assert(await portOpen(devPort), 'dev server not up before quit')
      try { ws.close() } catch { /* */ }
      ws = null
      cdp = null
      proc.kill('SIGTERM')
      await waitFor('dev port closed after app quit', async () => !(await portOpen(devPort)), { timeoutMs: 20_000, everyMs: 500 })
      const { stdout } = await execFile('/bin/sh', ['-c', `pgrep -fl "${projectDir}" || true`])
      assert(!stdout.trim(), `leftover processes:\n${stdout}`)
    })

    if (cdp?.exceptions.length) {
      results.push({ name: 'no uncaught renderer exceptions', ok: false, detail: cdp.exceptions[0] })
      console.log(`  FAIL  no uncaught renderer exceptions\n        ${cdp.exceptions[0]}`)
    }
  } catch (err) {
    results.push({ name: 'harness', ok: false, detail: err.stack || err.message })
    console.log(`  FAIL  harness: ${err.stack || err.message}`)
  } finally {
    try { ws?.close() } catch { /* */ }
    if (proc?.pid) {
      try { process.kill(proc.pid, 'SIGTERM') } catch { /* */ }
      await sleep(1500)
      try { process.kill(proc.pid, 'SIGKILL') } catch { /* */ }
    }
    if (devPort && (await portOpen(devPort))) {
      console.log(`  WARN  dev port ${devPort} still open after teardown; killing`)
      try { await execFile('/bin/sh', ['-c', `lsof -ti tcp:${devPort} | xargs kill -9 2>/dev/null || true`]) } catch { /* */ }
    }
    if (!process.env.E2E_KEEP) {
      if (userData) fs.rmSync(userData, { recursive: true, force: true })
      if (stage) fs.rmSync(stage, { recursive: true, force: true })
      fs.rmSync(tmpRoot, { recursive: true, force: true })
    } else {
      console.log(`\nKept: ${tmpRoot}`)
    }
    await detach(mount)
  }

  const failed = results.filter((r) => !r.ok)
  console.log(`\n${results.length - failed.length}/${results.length} passed`)
  if (failed.length) {
    console.log('E2E FAILED')
    process.exit(1)
  }
  console.log('E2E OK')
}

main().catch((err) => {
  console.error('E2E crashed:', err?.stack || err)
  process.exit(1)
})
