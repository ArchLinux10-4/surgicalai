// The browser the offline models drive. It has its own session that can reach this
// computer and nothing else, and it never shares cookies with the user's Browser tab.

import { createAgentCommands } from './agentCommands.mjs'

export const AGENT_PARTITION = 'surgical-agent-local' // no "persist:", so nothing is kept
// The Mac helper, the backend and Ollama run outside every sandbox.
export const SERVICE_PORTS = [18765, 47321, 11434]
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const DEFAULT_PORTS = { 'http:': 80, 'https:': 443, 'ws:': 80, 'wss:': 443 }
const CONSOLE_MAX = 200

export function isLocalAgentUrl(url, blockedPorts = SERVICE_PORTS) {
  if (url === 'about:blank') return true
  let u
  try {
    u = new URL(url)
  } catch {
    return false
  }
  if (u.protocol === 'data:' || u.protocol === 'blob:') return true
  if (!(u.protocol in DEFAULT_PORTS)) return false
  const port = Number(u.port) || DEFAULT_PORTS[u.protocol]
  return LOCAL_HOSTS.has(u.hostname) && !blockedPorts.includes(port)
}

/** Anything that is not this computer goes to a proxy that does not exist. */
export const PROXY_CONFIG = {
  proxyRules: 'socks5://127.0.0.1:9',
  // <-loopback> drops Chromium's built-in bypass list, which also covers link-local.
  proxyBypassRules: '<-loopback>;localhost;127.0.0.1;[::1]',
}

export async function lockDownSession(ses, blocked) {
  await ses.setProxy(PROXY_CONFIG)
  ses.webRequest.onBeforeRequest((details, done) => {
    done({ cancel: !isLocalAgentUrl(details.url, blocked()) })
  })
  ses.setPermissionRequestHandler((_wc, _permission, done) => done(false))
  ses.setPermissionCheckHandler(() => false)
  ses.on('will-download', (event) => event.preventDefault())
}

export class AgentBrowser {
  constructor({ BrowserWindow, session, blockedPorts = [] }) {
    this.BrowserWindow = BrowserWindow
    this.session = session
    this.blocked = new Set([...SERVICE_PORTS, ...blockedPorts.filter(Boolean)])
    this.window = null
    this.ready = null
    this.log = []
    this.commands = createAgentCommands(this)
    this.active = 0
  }

  get tabs() {
    return this.window ? [{ view: { webContents: this.window.webContents } }] : []
  }

  note(kind, text) {
    this.log.push({ kind, text: String(text).slice(0, 500), ts: Date.now() / 1000 })
    if (this.log.length > CONSOLE_MAX) this.log.shift()
  }

  async ensure() {
    if (this.window && !this.window.isDestroyed()) return this.ready
    const ses = this.session.fromPartition(AGENT_PARTITION)
    await lockDownSession(ses, () => [...this.blocked])
    ses.webRequest.onErrorOccurred((d) => this.note('requestfailed', `${d.error} ${d.url}`))
    const win = new this.BrowserWindow({
      title: 'SurgicalAI agent browser (this computer only)',
      width: 1280,
      height: 800,
      show: false,
      webPreferences: {
        session: ses,
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        webSecurity: true,
        backgroundThrottling: false,
      },
    })
    this.window = win
    this.log = []
    win.on('closed', () => {
      if (this.window === win) this.window = null
    })
    const wc = win.webContents
    wc.setWebRTCIPHandlingPolicy('disable_non_proxied_udp')
    wc.setWindowOpenHandler(() => ({ action: 'deny' }))
    const guard = (event, url) => {
      if (!isLocalAgentUrl(url, [...this.blocked])) {
        event.preventDefault()
        this.note('blocked', url)
      }
    }
    wc.on('will-navigate', guard)
    wc.on('will-redirect', guard)
    wc.on('will-frame-navigate', (event) => guard(event, event.url))
    wc.on('page-title-updated', (event) => event.preventDefault())
    wc.on('console-message', (event) => this.note(event.level || 'log', event.message))
    this.ready = (async () => {
      await wc.loadURL('about:blank')
      wc.debugger.attach('1.3')
    })()
    return this.ready
  }

  async load(url) {
    if (!isLocalAgentUrl(url, [...this.blocked])) {
      throw new Error('BLOCKED: the offline browser only opens pages on this computer.')
    }
    await this.ensure()
    this.window.showInactive()
    // A page that fails to load is shown to the model through status and console.
    await this.window.webContents.loadURL(url).catch((err) => this.note('loadfailed', err.message))
  }

  status() {
    const wc = this.window?.webContents
    return {
      url: wc ? wc.getURL() : '',
      title: wc ? wc.getTitle() : '',
      loading: wc ? wc.isLoading() : false,
      console: this.log,
    }
  }

  async run({ op, blocked_ports: extra = [], ...args } = {}) {
    for (const port of extra) if (Number(port)) this.blocked.add(Number(port))
    await this.ensure()
    const wc = this.window.webContents
    let out = {}
    if (op === 'navigate') await this.load(String(args.url || ''))
    else if (op === 'back') wc.navigationHistory.goBack()
    else if (op === 'forward') wc.navigationHistory.goForward()
    else if (op === 'reload') wc.reload()
    else if (op === 'eval') out = await this.commands.get('agentEval')(args)
    else if (op === 'input') out = await this.commands.get('agentInput')(args)
    else if (op === 'capture') {
      const image = await wc.capturePage()
      const width = Math.min(Number(args.css_width) || 1280, 1280)
      out = { data: image.resize({ width }).toJPEG(70).toString('base64') }
    } else if (op !== 'status') throw new Error(`Unknown agent browser op: ${op}`)
    return { ...out, status: this.status() }
  }

  destroy() {
    if (this.window && !this.window.isDestroyed()) this.window.destroy()
    this.window = null
  }
}
