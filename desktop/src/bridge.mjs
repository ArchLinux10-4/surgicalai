import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import crypto from 'node:crypto'
import WebSocket from 'ws'
import { nextBackoff } from './pure.mjs'

const tokenPath = () => process.env.SURGICALAI_BRIDGE_TOKEN_FILE
  || path.join(os.homedir(), '.surgicalai', 'browser-bridge-token')

function readOrCreateToken() {
  const TOKEN_PATH = tokenPath()
  try {
    const existing = fs.readFileSync(TOKEN_PATH, 'utf8').trim()
    if (existing) return existing
  } catch { /* new */ }
  fs.mkdirSync(path.dirname(TOKEN_PATH), { recursive: true })
  const token = crypto.randomBytes(32).toString('hex')
  fs.writeFileSync(TOKEN_PATH, token, { mode: 0o600 })
  return token
}

export class BridgeClient {
  constructor(backendUrl, handlers) {
    this.backendUrl = backendUrl.replace(/\/$/, '')
    this.handlers = handlers
    this.token = readOrCreateToken()
    this.ws = null
    this.seq = 0
    this.pending = new Map()
    this.backoff = 500
    this.stopped = false
  }

  start() {
    this.stopped = false
    this.connect()
  }

  stop() {
    this.stopped = true
    this.ws?.close()
    this.ws = null
  }

  connect() {
    if (this.stopped) return
    const url = `${this.backendUrl.replace(/^http/, 'ws')}/api/browser/bridge`
    const ws = new WebSocket(url, {
      headers: { Authorization: `Bearer ${this.token}` },
    })
    this.ws = ws
    ws.on('open', () => {
      this.backoff = 500
      this.handlers.onOpen?.()
    })
    ws.on('message', (data) => {
      let msg
      try { msg = JSON.parse(String(data)) } catch { return }
      if (msg.cmd != null && msg.id != null) {
        void this.handlers.onCommand?.(msg)
        return
      }
      if (msg.id != null) {
        const fut = this.pending.get(msg.id)
        if (fut) {
          this.pending.delete(msg.id)
          fut(msg)
        }
      }
    })
    ws.on('close', () => {
      for (const [, resolve] of this.pending) resolve({ ok: false, error: 'disconnected' })
      this.pending.clear()
      if (!this.stopped) {
        setTimeout(() => this.connect(), this.backoff)
        this.backoff = nextBackoff(this.backoff)
      }
    })
    ws.on('error', () => { /* close fires */ })
  }

  send(obj) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return
    this.ws.send(JSON.stringify(obj))
  }

  call(cmd, args = {}, timeoutMs = 10000) {
    return new Promise((resolve, reject) => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
        reject(new Error('Bridge not connected'))
        return
      }
      const id = ++this.seq
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(`Timeout: ${cmd}`))
      }, timeoutMs)
      this.pending.set(id, (msg) => {
        clearTimeout(timer)
        if (msg.ok) resolve(msg.result ?? {})
        else reject(new Error(msg.error || `Failed: ${cmd}`))
      })
      this.send({ id, cmd, args })
    })
  }

  event(name, payload = {}) {
    this.send({ event: name, ...payload })
  }

  sendEvent(name, payload = {}) {
    this.event(name, payload)
  }
}