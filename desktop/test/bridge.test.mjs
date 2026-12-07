import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { WebSocketServer } from 'ws'

test('bridge client authorizes and correlates replies', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'surgicalai-bridge-'))
  const tokenPath = path.join(home, '.surgicalai', 'browser-bridge-token')
  fs.mkdirSync(path.dirname(tokenPath), { recursive: true })
  fs.writeFileSync(tokenPath, 'test-token', { mode: 0o600 })
  const prevHome = process.env.HOME
  process.env.HOME = home

  const { BridgeClient } = await import('../src/bridge.mjs')
  const server = new WebSocketServer({ port: 0 })
  const port = server.address().port
  let sawAuth = false
  let opened = false
  server.on('connection', (ws, req) => {
    assert.match(req.headers.authorization || '', /test-token/)
    sawAuth = true
    ws.on('message', (raw) => {
      const msg = JSON.parse(String(raw))
      if (msg.cmd) ws.send(JSON.stringify({ id: msg.id, ok: true, result: { echo: msg.cmd } }))
    })
  })

  const client = new BridgeClient(`http://127.0.0.1:${port}`, {
    onOpen: () => { opened = true },
  })
  client.start()
  await new Promise((r) => setTimeout(r, 300))
  const res = await client.call('ping', {})
  assert.equal(sawAuth, true)
  assert.equal(opened, true)
  assert.equal(res.echo, 'ping')
  client.stop()
  await new Promise((r) => server.close(r))
  process.env.HOME = prevHome
})