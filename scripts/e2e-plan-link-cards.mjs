#!/usr/bin/env node
/**
 * Does a plans lookup show an "Open plan" card that opens the plan?
 *
 * Boots the PACKAGED Mac app from a dmg (fresh profile) with its model calls
 * pointed at the fake in scripts/e2e_plan_stream.py (plans-lookup scenario: the
 * fake asks for the plans tool once, then answers in words with NO link). In
 * each mode it types "find my billing plan", waits for the card under the
 * reply, clicks Open plan, checks the plan document is on screen, then reloads
 * and checks the card is still there.
 *
 * Usage: node scripts/e2e-plan-link-cards.mjs <dmg> [--model gpt-6.2-sol] [--modes edit,ask,plan,agent]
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
const argOf = (flag, fallback) => (args.includes(flag) ? args[args.indexOf(flag) + 1] : fallback)
const model = argOf('--model', 'gpt-6.2-sol')
const modes = argOf('--modes', 'edit,ask').split(',').filter(Boolean)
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
  clickText(text, { tag = '*', exact = true } = {}) {
    return this.eval(`(() => {
      const want = ${JSON.stringify(text)}; const exact = ${exact};
      const els = [...document.querySelectorAll(${JSON.stringify(tag)})].filter((el) => {
        const t = (el.textContent || '').trim().replace(/\\s+/g, ' ');
        if (!(exact ? t === want : t.includes(want))) return false;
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
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-plancards-app-'))
  await execFile('ditto', [app, path.join(stage, 'SurgicalAI.app')])
  return { mount, stage, appPath: path.join(stage, 'SurgicalAI.app') }
}

function assert(cond, msg) { if (!cond) throw new Error(msg) }

async function main() {
  if (!dmgPath || !fs.existsSync(dmgPath)) { console.error('Usage: node scripts/e2e-plan-link-cards.mjs <dmg>'); process.exit(2) }
  const py = path.join(repoRoot, 'backend/.venv/bin/python')
  let mount = '', stage = '', userData = '', app = null, fake = null, ws = null
  const results = []
  try {
    const fakePort = await freePort()
    fake = spawn(py, [path.join(here, 'e2e_plan_stream.py'), '--serve-fake', String(fakePort), '--delay', '0.02', '--chunk', '8'], { stdio: 'ignore' })
    await waitFor('fake model server', async () => (await fetch(`http://127.0.0.1:${fakePort}/v1/models`)).ok, { timeoutMs: 30_000 })
    const fakeUrl = `http://127.0.0.1:${fakePort}`

    const attached = await attachDmg(dmgPath)
    mount = attached.mount; stage = attached.stage
    const appPort = await freePort(); const debugPort = await freePort()
    userData = fs.mkdtempSync(path.join(os.tmpdir(), 'sai-plancards-data-'))
    app = spawn(path.join(attached.appPath, 'Contents/MacOS/SurgicalAI'),
      [`--user-data-dir=${userData}`, `--remote-debugging-port=${debugPort}`], {
        env: {
          ...process.env, SURGICALAI_SMOKE: '1', SURGICALAI_SMOKE_USER_DATA: userData, SURGICALAI_PORT: String(appPort),
          ANTHROPIC_BASE_URL: fakeUrl, OPENAI_BASE_URL: `${fakeUrl}/v1`,
        }, stdio: 'ignore',
      })
    const base = `http://127.0.0.1:${appPort}`
    await waitFor('backend health', async () => (await fetch(`${base}/api/health`)).ok, { timeoutMs: 180_000, everyMs: 500 })

    const username = `cards_${Date.now()}`
    const auth = await httpJson(`${base}/api/auth/setup`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password: 'cardspass88', email: 'c@test.local' }),
    })
    const H = { 'Content-Type': 'application/json', Authorization: `Bearer ${auth.access_token}` }
    const api = (method, route, body) => httpJson(`${base}/api${route}`, { method, headers: H, body: body ? JSON.stringify(body) : undefined })
    await api('POST', '/settings/verify-key', { key: 'sk-test-openai' })
    await api('POST', '/settings/verify-anthropic-key', { key: 'sk-ant-test' })
    await api('POST', '/settings', { architect_model: model, surgeon_model: model })

    // One saved plan owned by this user, in its own chat.
    const seed = [
      'import json, uuid',
      'from database import get_db_ctx',
      'from services.plan_artifact import upsert_session_plan',
      'sid = str(uuid.uuid4())',
      'with get_db_ctx() as conn:',
      `    conn.execute("INSERT INTO chat_sessions (id, title, user_id) VALUES (?, ?, ?)", (sid, "Billing work", ${JSON.stringify(auth.user.id)}))`,
      '    conn.commit()',
      `plan = upsert_session_plan(sid, "# Billing retries\\n\\n- retry failed webhooks with backoff\\n", ${JSON.stringify(auth.user.id)})`,
      'print(json.dumps({"plan_id": plan["id"]}))',
    ].join('\n')
    const { stdout } = await execFile(py, ['-c', seed], {
      cwd: path.join(repoRoot, 'backend'),
      env: { ...process.env, SURGICALAI_STATE_DIR: path.join(userData, '.surgicalai') },
    })
    const planId = JSON.parse(stdout.trim().split('\n').pop()).plan_id
    // The plan's own chat must show a title, so use the real title the app derives.
    const planDoc = await api('GET', `/chat/plans/${planId}`)
    const planTitle = planDoc.title

    const target = await waitFor('CDP page target', async () => {
      const list = await cdpJson(debugPort, '/json/list')
      return list.find((t) => t.type === 'page' && String(t.url || '').includes('127.0.0.1'))
    }, { timeoutMs: 60_000 })
    ws = new WebSocket(target.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, { once: true }); ws.addEventListener('error', reject, { once: true }) })
    const cdp = new Cdp(ws)
    await cdp.send('Runtime.enable'); await cdp.send('Page.enable')
    const authKey = `surgicalai-auth-${username}`
    const login = async (mode) => {
      await cdp.eval(`localStorage.setItem(${JSON.stringify(authKey)}, ${JSON.stringify(JSON.stringify({ token: auth.access_token, user: auth.user }))});
        localStorage.setItem('sai_chat_mode', ${JSON.stringify(mode)});
        localStorage.removeItem(${JSON.stringify(`surgicalai.planTabs.v1:${auth.user.id}`)});
        location.reload(); 0`)
      await sleep(1500)
      await waitFor('chat composer', () => cdp.eval(`!!document.querySelector('[data-testid="chat-composer"]')`), { timeoutMs: 90_000 })
      // Settings load after the composer shows; sending before they load uses the wrong model.
      await waitFor('settings loaded', () => cdp.eval(`!document.body.innerText.includes('No API keys configured') && document.body.innerText.includes(${JSON.stringify(model)})`), { timeoutMs: 30_000, everyMs: 200 })
    }
    const openChat = async (title) => {
      let lastToggle = 0
      await waitFor(`chat "${title}" in sidebar`, async () => {
        if (await cdp.clickText(title)) return true
        if (Date.now() - lastToggle > 2500) {
          lastToggle = Date.now()
          await cdp.eval(`document.querySelector('[title="Chats"]')?.click(); 0`)
        }
        return false
      }, { timeoutMs: 30_000 })
      await sleep(600)
    }

    console.log(`app ${dmgPath}\nmodel=${model} modes=${modes.join(',')}\n`)

    for (const mode of modes) {
      const title = `Lookup ${mode}`
      const label = `${model} / ${mode}`
      const problems = []
      try {
        await api('POST', '/chat/sessions', { title, model })
        await login(mode)
        await openChat(title)
        await cdp.eval(`(() => {
          const ta = document.querySelector('[data-testid="chat-composer"]');
          const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
          set.call(ta, 'find my billing plan'); ta.dispatchEvent(new Event('input', { bubbles: true })); ta.focus(); return 1;
        })()`)
        await sleep(200)
        const sent = await cdp.eval(`(() => { const b = document.querySelector('button[title="Send message"]'); if (!b || b.disabled) return 0; b.click(); return 1; })()`)
        if (!sent) throw new Error('Send button missing or disabled')

        const cardInfo = () => cdp.eval(`(() => {
          const wrap = document.querySelector('[data-testid="plan-link-cards"]');
          if (!wrap) return null;
          return { cards: wrap.querySelectorAll('[data-testid="plan-link-card"]').length, text: wrap.innerText };
        })()`)
        const found = await waitFor('Open plan card under the reply', cardInfo, { timeoutMs: 60_000, everyMs: 300 })
        if (found.cards !== 1 || !found.text.includes(planTitle)) problems.push(`card text: ${JSON.stringify(found)}`)
        const body = await cdp.bodyText()
        if (/#plan\//.test(body)) problems.push('raw #plan/ text visible')
        if (shots) await cdp.shot(path.join(shots, `cards-${mode}.png`))

        // Reload: the saved message must bring the card back.
        await cdp.eval('location.reload(); 0')
        await sleep(1500)
        await waitFor('chat composer after reload', () => cdp.eval(`!!document.querySelector('[data-testid="chat-composer"]')`), { timeoutMs: 90_000 })
        await openChat('find my billing plan') // the app renames the chat after the first message
        const again = await waitFor('card after reload', cardInfo, { timeoutMs: 30_000 }).catch(() => null)
        if (!again) problems.push('card gone after reload')

        // Click it: the plan document must open.
        assert(await cdp.eval(`(() => { const b = document.querySelector('[data-testid="open-plan-button"]'); if (!b) return false; b.click(); return true })()`), 'no Open plan button')
        const opened = await waitFor('plan document on screen', async () => /retry failed webhooks/.test(await cdp.bodyText()), { timeoutMs: 20_000 }).catch(() => false)
        if (!opened) problems.push('plan document did not open')
        if (shots) await cdp.shot(path.join(shots, `opened-${mode}.png`))
      } catch (err) {
        problems.push(String(err?.message || err))
        if (shots) { try { await new Cdp(ws).shot(path.join(shots, `fail-${mode}.png`)) } catch { /* */ } }
      }
      results.push({ label, problems })
      console.log(`${problems.length ? 'FAIL' : 'PASS'} ${label}${problems.length ? ` :: ${problems.join('; ')}` : ''}`)
    }
    const failed = results.filter((r) => r.problems.length)
    console.log(`RESULT: ${failed.length ? `FAILED: ${failed.map((r) => r.label).join(', ')}` : 'ALL PASS'}`)
    process.exitCode = failed.length ? 1 : 0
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

main().catch((err) => { console.error('E2E crashed:', err?.stack || err); process.exit(1) })
