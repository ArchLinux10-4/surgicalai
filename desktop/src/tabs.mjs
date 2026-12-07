import { WebContentsView, nativeImage } from 'electron'
import { isAllowedUrl, cleanUserAgent, shouldShowFirstTab } from './pure.mjs'
import { attachCdp, captureView, evaluateOn, injectScripts } from './cdp.mjs'

const FAV_SIZE = 16

export class TabManager {
  constructor(win, bridge, appName = '') {
    this.win = win
    this.bridge = bridge
    this.appName = appName
    this.tabs = []
    this.active = 0
    this.bounds = null
    this.visible = false
    this.zoom = 1
    this.pickOn = false
    this.pickScript = ''
    const sess = win.webContents.session
    sess.setUserAgent(cleanUserAgent(sess.getUserAgent(), appName))
    sess.on('will-download', (_e, item) => item.cancel())
  }

  configure({ pick_script: pickScript } = {}) {
    if (pickScript) this.pickScript = pickScript
    for (const tab of this.tabs) {
      injectScripts(tab, this.pickScript, this).catch(() => {})
    }
  }

  activeTab() {
    return this.tabs[this.active] || null
  }

  ensureBounds(bounds) {
    if (bounds) {
      this.bounds = bounds
      for (const tab of this.tabs) {
        tab.view.setBounds(bounds)
      }
    }
  }

  async applyPick(tab, on) {
    if (!tab) return
    try {
      await tab.cdpReady
      await evaluateOn(tab, `window.__surgicalPickState(${on ? 'true' : 'false'})`)
    } catch { /* ignore */ }
  }

  ensureActiveTab() {
    if (!this.tabs.length) this.createTab('about:blank')
    return this.activeTab()
  }

  pushState() {
    if (!this.tabs.length) this.createTab('about:blank')
    const tab = this.activeTab()
    if (!tab) return
    this.emitTabs()
    this.emitState('url', { url: tab.url, tab: this.active })
    this.emitState('title', { title: tab.title, tab: this.active })
    this.emitState('loading', { loading: tab.loading, tab: this.active })
    this.emitState('nav', {
      canGoBack: tab.canGoBack,
      canGoForward: tab.canGoForward,
      tab: this.active,
    })
  }

  focus() {
    this.activeTab()?.view.webContents.focus()
  }

  createTab(url = 'about:blank') {
    const view = new WebContentsView({
      webPreferences: {
        session: this.win.webContents.session,
        sandbox: true,
        javascript: true,
        nodeIntegration: false,
        contextIsolation: true,
        webSecurity: true,
      },
    })
    view.webContents.setZoomFactor(this.zoom)
    const tabCount = this.tabs.length
    if (this.bounds) view.setBounds(this.bounds)
    view.setVisible(shouldShowFirstTab(this.visible, tabCount))

    const tab = {
      view,
      url: url || 'about:blank',
      title: '',
      favicon: '',
      loading: false,
      canGoBack: false,
      canGoForward: false,
      cursor: 'auto',
      cdpReady: null,
    }
    this.win.contentView.addChildView(view)
    this.wireTab(tab, this.tabs.length)
    this.tabs.push(tab)
    if (this.tabs.length === 1) this.active = 0
    tab.cdpReady = attachCdp(tab, {
      pickScript: this.pickScript,
      onPick: (p) => this.bridge.sendEvent('pick', { p }),
      onPickState: (on) => this.bridge.sendEvent('pick_state', { on }),
      onConsole: (entry) => this.bridge.sendEvent('console', { entry }),
    })
    tab.cdpReady.then(() => injectScripts(tab, this.pickScript, this)).catch(() => {})
    if (url && url !== 'about:blank') {
      if (isAllowedUrl(url)) view.webContents.loadURL(url)
      else view.webContents.loadURL(this.errorPage('Navigation blocked', `Blocked URL: ${url}`))
    }
    return tab
  }

  wireTab(tab, index) {
    const wc = tab.view.webContents
    wc.setWindowOpenHandler(({ url }) => {
      if (isAllowedUrl(url)) {
        this.newTab(url)
        return { action: 'deny' }
      }
      return { action: 'deny' }
    })
    wc.on('will-navigate', (e, target) => {
      if (!isAllowedUrl(target)) e.preventDefault()
    })
    wc.on('will-redirect', (e, target) => {
      if (!isAllowedUrl(target)) e.preventDefault()
    })
    wc.on('page-title-updated', (_e, title) => {
      tab.title = title
      this.emitState('title', { title, tab: index })
    })
    wc.on('page-favicon-updated', (_e, favicons) => {
      const url = favicons?.[0] || ''
      tab.favicon = url
      this.fetchFavicon(wc.session, url).then((data) => {
        this.emitState('favicon', { favicon: data, tab: index })
      }).catch(() => {})
    })
    wc.on('did-start-loading', () => {
      tab.loading = true
      this.emitState('loading', { loading: true, tab: index })
    })
    wc.on('did-stop-loading', () => {
      tab.loading = false
      tab.canGoBack = wc.canGoBack()
      tab.canGoForward = wc.canGoForward()
      this.emitState('loading', { loading: false, tab: index })
      this.emitState('nav', { canGoBack: tab.canGoBack, canGoForward: tab.canGoForward, tab: index })
    })
    wc.on('did-navigate', (_e, url) => {
      tab.url = url
      this.emitState('url', { url, tab: index })
    })
    wc.on('did-navigate-in-page', (_e, url) => {
      tab.url = url
      this.emitState('url', { url, tab: index })
    })
    wc.on('cursor-changed', (_e, cursor) => {
      tab.cursor = cursor || 'auto'
      if (index === this.active) this.emitState('cursor', { cursor: tab.cursor })
    })
    wc.on('dom-ready', () => {
      injectScripts(tab, this.pickScript, this).catch(() => {})
    })
    wc.on('did-fail-load', (_e, code, desc, _v, failedUrl) => {
      if (code === -3) return
      wc.loadURL(this.errorPage(desc || 'Load failed', failedUrl))
    })
  }

  errorPage(title, detail) {
    const t = encodeURIComponent(String(title || 'Error'))
    const d = encodeURIComponent(String(detail || ''))
    return `data:text/html;charset=utf-8,${encodeURIComponent(
      `<!doctype html><meta charset=utf-8><title>${decodeURIComponent(t)}</title>`
      + `<body style="font:14px system-ui;padding:2rem;color:#eee;background:#111">`
      + `<h1>${decodeURIComponent(t)}</h1><p>${decodeURIComponent(d)}</p></body>`,
    )}`
  }

  async fetchFavicon(session, url) {
    if (!url) return ''
    const bytes = await session.fetch(url).then((r) => (r.ok ? r.arrayBuffer() : null))
    if (!bytes) return ''
    const img = nativeImage.createFromBuffer(Buffer.from(bytes))
    const sized = img.resize({ width: FAV_SIZE, height: FAV_SIZE })
    return sized.toDataURL()
  }

  emitState(kind, body) {
    this.bridge.sendEvent('state', { kind, ...body })
  }

  navigate(url) {
    const tab = this.ensureActiveTab()
    if (!tab) return
    if (!isAllowedUrl(url)) {
      tab.view.webContents.loadURL(this.errorPage('Navigation blocked', url))
      return
    }
    tab.view.webContents.loadURL(url)
  }

  back() {
    const tab = this.activeTab()
    if (tab?.view.webContents.canGoBack()) tab.view.webContents.goBack()
  }

  forward() {
    const tab = this.activeTab()
    if (tab?.view.webContents.canGoForward()) tab.view.webContents.goForward()
  }

  reload(hard = false) {
    const tab = this.activeTab()
    if (!tab) return
    if (hard) tab.view.webContents.reloadIgnoringCache()
    else tab.view.webContents.reload()
  }

  stop() {
    this.activeTab()?.view.webContents.stop()
  }

  newTab(url) {
    const tab = this.createTab(url || 'about:blank')
    this.switchTab(this.tabs.length - 1)
    return tab
  }

  async switchTab(index) {
    if (index < 0 || index >= this.tabs.length) return
    const old = this.activeTab()
    for (const t of this.tabs) t.view.setVisible(false)
    this.active = index
    const next = this.activeTab()
    if (this.visible && next) next.view.setVisible(true)
    if (old && old !== next) await this.applyPick(old, false)
    if (next && this.pickOn) await this.applyPick(next, true)
    this.emitTabs()
  }

  closeTab(index) {
    if (this.tabs.length <= 1) return
    const tab = this.tabs[index]
    this.win.contentView.removeChildView(tab.view)
    tab.view.webContents.destroy()
    this.tabs.splice(index, 1)
    if (this.active >= this.tabs.length) this.active = this.tabs.length - 1
    if (this.active < 0) this.active = 0
    this.switchTab(this.active).catch(() => {})
    this.emitTabs()
  }

  emitTabs() {
    const list = this.tabs.map((t, i) => ({
      index: i,
      url: t.url,
      title: t.title || t.url,
      active: i === this.active,
    }))
    this.bridge.sendEvent('tabs', { tabs: list, active: this.active })
  }

  setVisible(on) {
    this.visible = !!on
    for (const t of this.tabs) t.view.setVisible(false)
    const tab = this.activeTab()
    if (this.visible && tab) tab.view.setVisible(true)
  }

  setBounds(rect) {
    this.bounds = rect
    for (const t of this.tabs) t.view.setBounds(rect)
  }

  setZoom(zoom) {
    this.zoom = zoom || 1
    for (const t of this.tabs) t.view.webContents.setZoomFactor(this.zoom)
  }

  async setPick(on) {
    this.pickOn = !!on
    await this.applyPick(this.activeTab(), this.pickOn)
    this.bridge.sendEvent('pick_state', { on: this.pickOn })
  }

  evaluate(expression, tabIndex) {
    const tab = this.tabs[tabIndex ?? this.active]
    if (!tab) return null
    return evaluateOn(tab, expression)
  }

  capture(args) {
    const tab = this.tabs[args.tab ?? this.active]
    if (!tab) return { data: '' }
    const rect = args.rect || undefined
    return captureView(tab, {
      rect,
      format: args.format || 'jpeg',
      quality: args.quality ?? 80,
      cssWidth: args.css_width,
    }).then((data) => ({ data }))
  }
}