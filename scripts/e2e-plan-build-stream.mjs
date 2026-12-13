#!/usr/bin/env node
/**
 * Does the plan Build show live code while the model is still writing it?
 *
 * Boots the PACKAGED Mac app from a dmg (fresh profile) with its model calls
 * pointed at a local fake that streams slowly (scripts/e2e_plan_stream.py
 * --serve-fake). Seeds a one-step plan, opens it in the Plan view, presses
 * Build, and samples the real DOM while the step is being written.
 *
 * Usage: node scripts/e2e-plan-build-stream.mjs <dmg> [--model gpt-6.2-sol] [--openai-only] [--view plan|chat]
 * Env: E2E_SHOTS=<dir> to keep screenshots.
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

const args = process.argv.slice(2)
const dmgPath = args.find((a) => a.endsWith('.dmg'))
const model = args.includes('--model') ? args[args.indexOf('--model') + 1] : 'gpt-6.2-sol'
const openaiOnly = args.includes('--openai-only')
const viewMode = args.includes('--view') ? args[args.indexOf('--view') + 1] : 'plan'
const shots = process.env.E2E_SHOTS || ''

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.listen(0, '127.0.0.1', () => { const { port } = srv.address(); srv.close(() => resolve(port)) })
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

async function waitFor(desc, fn, { timeoutMs = 30_000, everyMs = 250 } = {}) {
  const deadline = Date.now() + timeoutMs
  let last
  while (Date.now() < deadline) {
    try { const v = await fn(); if (v) return v; last = v } catch (e) { last = e }
    await sleep(everyMs)
  }
  throw new Error(`Timed out waiting for: ${desc}${last instanceof Error ? ` (${last.message})` : ''}`)
}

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
  constructor(ws) { this.ws = ws }
  send(method, params = {}) {
    const id = Math.floor(Math.random() * 1e9)
    return new Promise((resolve, reject) => {
      const onMessage = (event) => {
        const msg = JSON.parse(String(event?.data ?? event))
        if (msg.id === id) {
          this.ws.removeEventListener('message', onMessage)
          if (msg.error) reject(new Error(`${method}: ${JSON.stringify(msg.error)}`)); else resolve(msg.result)
        }
      }
      this.ws.addEventListener('message', onMessage)
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }
  async eval(expression) {
    const out = await this.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (out.exceptionDetails) throw new Error(`eval failed: ${out.exceptionDetails.exception?.description || out.exceptionDetails.text}`)
    return out.result?.value
  }
  async shot(file) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' })
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, Buffer.from(data, 'base64'))
  }
  clickText(text, { tag = '*', exact = true, titlePrefix = '' } = {}) {
    return this.eval(`(() => {
      const want = ${JSON.stringify(text)}; const exact = ${exact}; const tp = ${JSON.stringify(titlePrefix)};
      const els = [...document.querySelectorAll(${JSON.stringify(tag)})].filter((el) => {
        const t = (el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (tp) { if (!(el.getAttribute('title') || '').startsWith(tp)) return false }
        else if (!(exact ? t === want : t.includes(want))) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      });
      if (!els.length) return false;
      els.sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
      els[0].click(); return true;
    })()`)
  }
  bodyText() { return this.eval('document.body.innerText') }
}

async function attachDmg(dmg) {
  const { stdout } = await execFile('hdiutil', ['attach', '-nobrowse', '-readonly', dmg], { encoding: 'utf8' })
  const line = stdout.split('\n').find((l) => l.includes('/Volumes/'))
  const mount = line?.slice(line.indexOf('/Volumes/')).trim()
  const { stdout: found } = await execFile('find', [mount, '-maxdepth', '3', '-name', 'SurgicalAI.app', '-type', 'd'], { encoding: 'utf8' })
  const app = found.split('\n').map((s) => s.trim()).find(Boolean)
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-planstream-app-'))
  await execFile('ditto', [app, path.join(stage, 'SurgicalAI.app')])
  return { mount, stage, appPath: path.join(stage, 'SurgicalAI.app') }
}

const FILE_V1 = 'def run():\n    return 1\n'
const LIVE_MARKERS = ['value += 1', 'total = value', '"new_code"']

async function main() {
  if (!dmgPath || !fs.existsSync(dmgPath)) { console.error('Usage: node scripts/e2e-plan-build-stream.mjs <dmg>'); process.exit(2) }
  const py = path.join(repoRoot, 'backend/.venv/bin/python')
  let mount = '', stage = '', userData = '', app = null, fake = null, ws = null
  try {
    const fakePort = await freePort()
    fake = spawn(py, [path.join(here, 'e2e_plan_stream.py'), '--serve-fake', String(fakePort), '--delay', '0.12', '--chunk', '4'], { stdio: 'ignore' })
    await waitFor('fake model server', async () => (await fetch(`http://127.0.0.1:${fakePort}/v1/models`)).ok, { timeoutMs: 30_000 })
    const fakeUrl = `http://127.0.0.1:${fakePort}`

    const attached = await attachDmg(dmgPath)
    mount = attached.mount; stage = attached.stage
    const appPort = await freePort(); const debugPort = await freePort()
    userData = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-planstream-data-'))
    app = spawn(path.join(attached.appPath, 'Contents/MacOS/SurgicalAI'),
      [`--user-data-dir=${userData}`, `--remote-debugging-port=${debugPort}`], {
        env: {
          ...process.env, SURGICALAI_SMOKE: '1', SURGICALAI_SMOKE_USER_DATA: userData, SURGICALAI_PORT: String(appPort),
          ANTHROPIC_BASE_URL: fakeUrl, OPENAI_BASE_URL: `${fakeUrl}/v1`,
        }, stdio: 'ignore',
      })
    const base = `http://127.0.0.1:${appPort}`
    await waitFor('backend health', async () => (await fetch(`${base}/api/health`)).ok, { timeoutMs: 180_000, everyMs: 500 })

    const username = `plan_${Date.now()}`
    const auth = await httpJson(`${base}/api/auth/setup`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password: 'planpass88', email: 'p@test.local' }),
    })
    const H = { 'Content-Type': 'application/json', Authorization: `Bearer ${auth.access_token}` }
    const api = (method, route, body) => httpJson(`${base}/api${route}`, { method, headers: H, body: body ? JSON.stringify(body) : undefined })
    await api('POST', '/settings/verify-key', { key: 'sk-test-openai' })
    if (!openaiOnly) await api('POST', '/settings/verify-anthropic-key', { key: 'sk-ant-test' })
    await api('POST', '/settings', { architect_model: model, surgeon_model: model })
    const session = await api('POST', '/chat/sessions', { title: 'Plan stream chat', model })
    await api('POST', `/chat/${session.id}/files`, { filename: 'a.py', content: FILE_V1, language: 'python', origin: 'uploaded' })

    const runId = crypto.randomUUID()
    const seed = [
      'import json, uuid',
      'from database import get_db_ctx',
      // A real plan comes out of a conversation, so the chat is not empty.
      'with get_db_ctx() as conn:',
      `    conn.execute("INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)", (str(uuid.uuid4()), ${JSON.stringify(session.id)}, "user", "Make run return 2"))`,
      `    conn.execute("INSERT INTO chat_messages (id, session_id, role, content) VALUES (?, ?, ?, ?)", (str(uuid.uuid4()), ${JSON.stringify(session.id)}, "assistant", "I wrote a plan for that."))`,
      '    conn.commit()',
      'from services.plan_artifact import upsert_session_plan',
      'from services.task_planner import create_tasks',
      `plan = upsert_session_plan(${JSON.stringify(session.id)}, "# Bump run\\n\\nMake run return 2 using a local variable.\\n", ${JSON.stringify(auth.user.id)})`,
      `create_tasks(${JSON.stringify(session.id)}, ${JSON.stringify(runId)}, [{"title": "bump run", "detail": "make run return 2 using a local", "filename": "a.py", "symbol": "run", "source": "plan", "kind": "code"}])`,
      'print(json.dumps({"plan_id": plan["id"]}))',
    ].join('\n')
    const { stdout } = await execFile(py, ['-c', seed], {
      cwd: path.join(repoRoot, 'backend'),
      env: { ...process.env, SURGICALAI_STATE_DIR: path.join(userData, '.surgicalai') },
    })
    const planId = JSON.parse(stdout.trim().split('\n').pop()).plan_id

    const target = await waitFor('CDP page target', async () => {
      const list = await cdpJson(debugPort, '/json/list')
      return list.find((t) => t.type === 'page' && String(t.url || '').includes('127.0.0.1'))
    }, { timeoutMs: 60_000 })
    ws = new WebSocket(target.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, { once: true }); ws.addEventListener('error', reject, { once: true }) })
    const cdp = new Cdp(ws)
    await cdp.send('Runtime.enable'); await cdp.send('Page.enable')
    await cdp.eval(`localStorage.setItem(${JSON.stringify(`surgicalai-auth-${username}`)}, ${JSON.stringify(JSON.stringify({ token: auth.access_token, user: auth.user }))});
      localStorage.setItem(${JSON.stringify(`surgicalai.planTabs.v1:${auth.user.id}`)}, ${JSON.stringify(JSON.stringify({ ids: [planId], activeId: null }))});
      location.reload(); 0`)

    const log = (m) => console.log(m)
    log(`app ${dmgPath}\nmodel=${model} ${openaiOnly ? '(OpenAI key only)' : '(OpenAI + Anthropic keys)'}\n`)

    await waitFor('chat composer', () => cdp.eval(`!!document.querySelector('[data-testid="chat-composer"]')`), { timeoutMs: 90_000 })
    let lastToggle = 0
    await waitFor('session in sidebar', async () => {
      if (await cdp.clickText('Plan stream chat')) return true
      if (Date.now() - lastToggle > 2500) {
        lastToggle = Date.now()
        await cdp.eval(`document.querySelector('[title="Chats"]')?.click(); 0`)
      }
      return false
    }, { timeoutMs: 30_000 }).catch(async (e) => { if (shots) await cdp.shot(path.join(shots, 'sidebar-fail.png')); throw e })
    await sleep(800)
    await waitFor('plan tab', () => cdp.clickText('', { tag: 'button', titlePrefix: 'Bump run' }), { timeoutMs: 20_000 })
    await waitFor('Build button in the plan view', async () => /(^|\n)Build(\n|$)/.test(await cdp.bodyText()), { timeoutMs: 20_000 })
    const view = await cdp.eval(`document.body.innerText.includes('Document') ? 'stacked' : 'split'`)
    log(`Plan view open (${view}). Pressing Build.`)
    if (shots) await cdp.shot(path.join(shots, '1-plan-ready.png'))

    // Tee the build SSE inside the page so we can see what the UI actually received, and when.
    await cdp.eval(`(() => {
      window.__sse = []; const orig = window.fetch.bind(window); const t0 = performance.now();
      window.fetch = async (...a) => {
        const res = await orig(...a);
        const url = String((a[0] && a[0].url) || a[0]);
        if (url.includes('/chat/plans/implement')) {
          const reader = res.clone().body.getReader(); const dec = new TextDecoder(); let buf = '';
          (async () => {
            while (true) {
              const { done, value } = await reader.read(); if (done) break;
              buf += dec.decode(value, { stream: true });
              const parts = buf.split('\\n'); buf = parts.pop();
              for (const line of parts) {
                if (!line.startsWith('data: ')) continue;
                try { const c = JSON.parse(line.slice(6)); window.__sse.push({ t: Math.round(performance.now() - t0), type: c.type, op: c.op }) } catch {}
              }
            }
          })();
        }
        return res;
      };
      return 1;
    })()`)
    const t0 = Date.now()
    assert(await cdp.clickText('Build', { tag: 'button' }), 'could not click Build')

    // Sample the DOM while the (slow) model writes the edit.
    const sample = () => cdp.eval(`(() => {
      const t = document.body.innerText;
      const markers = ${JSON.stringify(LIVE_MARKERS)};
      return {
        liveCode: markers.some((m) => t.includes(m)),
        buildCards: document.querySelectorAll('.bld').length,
        working: /Working|Thinking|Editing|Writing/.test(t),
        built: /Built \\d+ of \\d+/.test(t),
        head: t.slice(0, 0),
      };
    })()`)
    const timeline = []
    let sawBuilt = false
    if (viewMode === 'chat') { await cdp.clickText('Chat', { tag: 'button' }); await sleep(300) }
    let shotTaken = false
    while (Date.now() - t0 < 90_000 && !sawBuilt) {
      const s = await sample()
      const at = (Date.now() - t0) / 1000
      timeline.push({ at, ...s })
      if (s.built) sawBuilt = true
      if (!shotTaken && s.liveCode) { shotTaken = true; if (shots) await cdp.shot(path.join(shots, `live-${viewMode}.png`)) }
      if (!shotTaken && at > 5 && shots) { shotTaken = true; await cdp.shot(path.join(shots, `mid-${viewMode}.png`)) }
      await sleep(120)
    }
    const liveRows = timeline.filter((r) => r.liveCode)
    const firstLive = liveRows.length ? liveRows[0].at.toFixed(1) : 'never'
    const maxCards = Math.max(...timeline.map((r) => r.buildCards))
    log(`[${viewMode} view] live code visible while building: ${liveRows.length > 0} (first at ${firstLive}s, ${liveRows.length}/${timeline.length} samples), live cards seen: ${maxCards}`)
    const sse = await cdp.eval('window.__sse || []')
    const counts = {}
    for (const e of sse) { const k = e.type === 'edit_live' ? `edit_live:${e.op}` : e.type; counts[k] = (counts[k] || 0) + 1 }
    const deltas = sse.filter((e) => e.type === 'edit_live' && e.op === 'delta')
    log(`SSE the UI received: ${JSON.stringify(counts)}`)
    if (deltas.length) log(`edit_live deltas arrived between ${deltas[0].t}ms and ${deltas[deltas.length - 1].t}ms after the build started`)
    process.exitCode = liveRows.length > 0 ? 0 : 1
    log(`build finished in the UI: ${sawBuilt}`)
  } finally {
    try { ws?.close() } catch { /* */ }
    for (const p of [app, fake]) { if (p?.pid) { try { process.kill(p.pid, 'SIGTERM') } catch { /* */ } } }
    await sleep(1500)
    for (const p of [app, fake]) { if (p?.pid) { try { process.kill(p.pid, 'SIGKILL') } catch { /* */ } } }
    if (!process.env.E2E_KEEP) {
      if (userData) fs.rmSync(userData, { recursive: true, force: true })
      if (stage) fs.rmSync(stage, { recursive: true, force: true })
    }
    if (mount) { try { await execFile('hdiutil', ['detach', mount, '-force']) } catch { /* */ } }
  }
}

function assert(cond, msg) { if (!cond) throw new Error(msg) }

main().catch((err) => { console.error('E2E crashed:', err?.stack || err); process.exit(1) })
