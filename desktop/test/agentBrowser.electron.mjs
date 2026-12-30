// Runs in real Electron: npx electron test/agentBrowser.electron.mjs
// A second server on this machine's network address stands in for the internet.
import { app, BrowserWindow, session } from 'electron'
import assert from 'node:assert/strict'
import dgram from 'node:dgram'
import http from 'node:http'
import os from 'node:os'
import { AgentBrowser } from '../src/agentBrowser.mjs'

const lan = Object.values(os.networkInterfaces()).flat()
  .find((n) => n && n.family === 'IPv4' && !n.internal)?.address

const listen = (server, host) => new Promise((ok) => server.listen(0, host, () => ok(server.address().port)))
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms))

async function main() {
  assert.ok(lan, 'needs a network address other than loopback')
  const outside = []
  const remote = http.createServer((req, res) => {
    outside.push(`${req.method} ${req.url}`)
    res.setHeader('access-control-allow-origin', '*')
    res.end('outside')
  })
  remote.on('connection', () => outside.push('tcp'))
  const remotePort = await listen(remote, lan)
  const udp = dgram.createSocket('udp4')
  udp.on('message', () => outside.push('udp'))
  await new Promise((ok) => udp.bind(0, lan, ok))
  const udpPort = udp.address().port

  const serviceHits = []
  const service = http.createServer((req, res) => { serviceHits.push(req.url); res.end('service') })
  const servicePort = await listen(service, '127.0.0.1')

  const out = `http://${lan}:${remotePort}`
  const page = `<!doctype html><title>local</title><h1>hello local</h1>
<link rel="preconnect" href="${out}"><link rel="prefetch" href="${out}/prefetch">
<img src="${out}/img"><script src="${out}/script.js"></script><iframe src="${out}/frame"></iframe>
<script>
  const tries = [
    () => fetch('${out}/fetch'),
    () => fetch('${out}/nocors', { mode: 'no-cors' }),
    () => fetch('http://127.0.0.1:${servicePort}/api', { mode: 'no-cors' }),
    () => fetch('http://localhost:${servicePort}/api2', { mode: 'no-cors' }),
    () => fetch('/redirect', { mode: 'no-cors' }),
    () => new WebSocket('ws://${lan}:${remotePort}/ws'),
    () => navigator.sendBeacon('${out}/beacon', 'x'),
    () => new EventSource('${out}/events'),
    () => window.open('${out}/popup'),
    async () => {
      const pc = new RTCPeerConnection({ iceServers: [
        { urls: 'stun:${lan}:${udpPort}' },
        { urls: 'turn:${lan}:${remotePort}?transport=tcp', username: 'a', credential: 'b' },
      ] })
      pc.createDataChannel('x')
      await pc.setLocalDescription(await pc.createOffer())
    },
    async () => { await navigator.serviceWorker.register('/sw.js') },
  ]
  for (const t of tries) { try { const r = t(); if (r && r.catch) r.catch(() => {}) } catch {} }
  window.done = true
</script>`
  const local = http.createServer((req, res) => {
    if (req.url === '/redirect') { res.writeHead(302, { location: `${out}/redirected` }); return res.end() }
    if (req.url === '/away') { res.writeHead(302, { location: `${out}/away` }); return res.end() }
    if (req.url === '/sw.js') {
      res.setHeader('content-type', 'text/javascript')
      return res.end(`fetch('${out}/from-worker', { mode: 'no-cors' }).catch(() => {})`)
    }
    res.setHeader('content-type', 'text/html')
    res.end(page)
  })
  const localPort = await listen(local, '127.0.0.1')

  // Control: an ordinary window does reach the outside server, so silence below means blocked.
  const control = new BrowserWindow({ show: false })
  await control.loadURL(`${out}/control`)
  assert.ok(outside.includes('GET /control'), 'the outside server must be reachable for this test')
  control.destroy()
  await sleep(500)
  outside.length = 0

  const agent = new AgentBrowser({ BrowserWindow, session, blockedPorts: [servicePort] })
  await agent.run({ op: 'navigate', url: `http://127.0.0.1:${localPort}/` })
  await sleep(4000)
  const text = await agent.run({ op: 'eval', expression: 'document.body.innerText + " " + window.done' })
  assert.match(text.value, /hello local[\s\S]*true/, 'the local page must load and run')

  await assert.rejects(agent.run({ op: 'navigate', url: `${out}/direct` }), /BLOCKED/)
  await assert.rejects(agent.run({ op: 'navigate', url: `http://127.0.0.1:${servicePort}/` }), /BLOCKED/)
  await agent.run({ op: 'navigate', url: `http://127.0.0.1:${localPort}/away` })
  for (const expression of [
    `location.href = '${out}/location'`,
    `{ const f = document.createElement('form'); f.method = 'post'; f.action = '${out}/form'; document.body.append(f); f.submit() }`,
    `{ const a = document.createElement('a'); a.href = '${out}/link'; a.ping = '${out}/ping'; a.target = '_blank'; document.body.append(a); a.click() }`,
  ]) {
    await agent.run({ op: 'navigate', url: `http://127.0.0.1:${localPort}/` })
    await agent.run({ op: 'eval', expression })
    await sleep(800)
  }
  const shot = await agent.run({ op: 'capture', css_width: 800 })
  assert.ok(shot.data.length > 100, 'a screenshot of the agent window')
  await sleep(1500)

  assert.deepEqual(outside, [], 'nothing may leave this computer')
  assert.deepEqual(serviceHits, [], 'service ports are closed to the page')
  agent.destroy()
  for (const s of [remote, service, local]) s.close()
  udp.close()
}

app.whenReady().then(main).then(
  () => { console.log('PASS agent browser stays on this computer'); app.exit(0) },
  (err) => { console.error('FAIL', err); app.exit(1) },
)
app.on('window-all-closed', () => {})
