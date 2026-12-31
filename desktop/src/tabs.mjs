import { WebContentsView, nativeImage, session } from 'electron'
import {
  buildTabsPayload,
  captureCssWidth,
  clampBounds,
  cleanUserAgent,
  cookieRemovalUrl,
  cookiesForHost,
  deviceParams,
  emulationParams,
  hardRefreshScope,
  isAllowedUrl,
  normalizeRect,
  partitionNameForUser,
  pickExpression,
  scaleRect,
  shouldAllowAuthPopup,
  shouldShowFirstTab,
  userAgentForUrl,
} from './pure.mjs'
import { attachCdp, captureView, evaluateOn, injectScripts } from './cdp.mjs'

const FAV_SIZE = 16

export class TabManager {
  constructor(win, bridge, appName = '', { onBrowserSession } = {}) {
    this.win = win
    this.bridge = bridge
    this.appName = appName
    this.onBrowserSession = onBrowserSession
    this.tabs = []
    this.active = 0
    this.bounds = null
    this.visible = false
    this.zoom = 1
    this.device = null
    this.pickOn = false
    this.pickScript = ''
    this.nudgeTimer = null
    this.browserUserId = null
    this.browserSession = null
    this.nativeUa = null
    this.cleanedUa = null
  }

  setBrowserUser(userId) {
    const next = userId == null || userId === '' ? null : String(userId)
    if (next === this.browserUserId) return
    this.destroyAllTabs()
    this.browserUserId = next
    this.browserSession = null
    if (!next) {
      this.emitTabs()
      return
    }
    const name = partitionNameForUser(next)
    if (!name) throw new Error('Invalid browser user id')
    const sess = session.fromPartition(name)
    if (!this.nativeUa) {
      this.nativeUa = sess.getUserAgent()
      this.cleanedUa = cleanUserAgent(this.nativeUa, this.appName)
    }
    sess.setUserAgent(this.cleanedUa)
    this.onBrowserSession?.(sess)
    this.browserSession = sess
    this.createTab('about:blank')
    this.pushState()
  }

  destroyAllTabs() {
    for (const tab of this.tabs) {
      try {
        this.win.contentView.removeChildView(tab.view)
      } catch { /* already gone */ }
      try {
        tab.view.webContents.destroy()
      } catch { /* already gone */ }
    }
    this.tabs = []
    this.active = 0
  }

  applyUa(wc, url) {
    if (!wc || !this.nativeUa || !this.cleanedUa) return
    wc.setUserAgent(userAgentForUrl(url, this.nativeUa, this.cleanedUa))
  }

  loadTabUrl(tab, url) {
    if (!tab) return
    this.applyUa(tab.view.webContents, url)
    tab.view.webContents.loadURL(url)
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
      await evaluateOn(tab, pickExpression(on))
    } catch { /* ignore */ }
  }

  ensureActiveTab() {
    if (!this.browserSession) return null
    if (!this.tabs.length) this.createTab('about:blank')
    return this.activeTab()
  }

  pushState() {
    if (!this.browserSession) {
      this.emitTabs()
      return
    }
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
    if (!this.browserSession) {
      throw new Error('Browser session not ready')
    }
    const view = new WebContentsView({
      webPreferences: {
        session: this.browserSession,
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
      faviconData: '',
      loading: false,
      canGoBack: false,
      canGoForward: false,
      cursor: 'auto',
      cdpReady: null,
      loadedOnce: false,
    }
    this.win.contentView.addChildView(view)
    this.wireTab(tab)
    this.tabs.push(tab)
    if (this.tabs.length === 1) this.active = 0
    tab.cdpReady = attachCdp(tab, {
      pickScript: this.pickScript,
      onPick: (p) => this.bridge.sendEvent('pick', { p }),
      onPickState: (on) => {
        this.pickOn = !!on
        this.bridge.sendEvent('pick_state', { on: !!on })
      },
      onConsole: (entry) => this.bridge.sendEvent('console', { entry }),
    })
    tab.cdpReady.then(() => injectScripts(tab, this.pickScript, this)).catch(() => {})
    if (this.device) this.applyDevice(tab)
    if (url && url !== 'about:blank') {
      if (isAllowedUrl(url)) this.loadTabUrl(tab, url)
      else this.loadTabUrl(tab, this.errorPage('Navigation blocked', `Blocked URL: ${url}`))
    } else {
      this.applyUa(view.webContents, 'about:blank')
    }
    this.emitTabs()
    return tab
  }

  tabIndex(tab) {
    return this.tabs.indexOf(tab)
  }

  emitStateForTab(tab, kind, body) {
    const i = this.tabIndex(tab)
    if (i < 0) return
    this.emitState(kind, { ...body, tab: i })
  }

  wireAuthPopup(wc, initialUrl) {
    this.applyUa(wc, initialUrl)
    wc.on('will-navigate', (e, target) => {
      if (!isAllowedUrl(target)) {
        e.preventDefault()
        return
      }
      this.applyUa(wc, target)
    })
    wc.on('will-redirect', (e, target) => {
      if (!isAllowedUrl(target)) {
        e.preventDefault()
        return
      }
      this.applyUa(wc, target)
    })
  }

  wireTab(tab) {
    const wc = tab.view.webContents
    wc.setWindowOpenHandler(({ url }) => {
      if (shouldAllowAuthPopup(url) && this.browserSession) {
        return {
          action: 'allow',
          overrideBrowserWindowOptions: {
            width: 520,
            height: 720,
            webPreferences: {
              session: this.browserSession,
              sandbox: true,
              javascript: true,
              nodeIntegration: false,
              contextIsolation: true,
              webSecurity: true,
            },
          },
        }
      }
      if (isAllowedUrl(url)) {
        this.newTab(url)
        return { action: 'deny' }
      }
      return { action: 'deny' }
    })
    wc.on('did-create-window', (child, details) => {
      this.wireAuthPopup(child.webContents, details.url || '')
    })
    wc.on('will-navigate', (e, target) => {
      if (!isAllowedUrl(target)) {
        e.preventDefault()
        return
      }
      this.applyUa(wc, target)
    })
    wc.on('will-redirect', (e, target) => {
      if (!isAllowedUrl(target)) {
        e.preventDefault()
        return
      }
      this.applyUa(wc, target)
    })
    wc.on('page-title-updated', (_e, title) => {
      tab.title = title
      this.emitStateForTab(tab, 'title', { title })
    })
    wc.on('page-favicon-updated', (_e, favicons) => {
      const url = favicons?.[0] || ''
      tab.favicon = url
      this.fetchFavicon(wc.session, url).then((data) => {
        tab.faviconData = data
        this.emitStateForTab(tab, 'favicon', { favicon: data })
      }).catch(() => {})
    })
    wc.on('did-start-loading', () => {
      tab.loading = true
      this.emitStateForTab(tab, 'loading', { loading: true })
    })
    wc.on('did-stop-loading', () => {
      tab.loading = false
      tab.canGoBack = wc.canGoBack()
      tab.canGoForward = wc.canGoForward()
      this.emitStateForTab(tab, 'loading', { loading: false })
      this.emitStateForTab(tab, 'nav', { canGoBack: tab.canGoBack, canGoForward: tab.canGoForward })
    })
    // Chromium can drop an override sent before a tab's first page, and ignores an identical
    // repeat, so it is cleared and sent again until that first page has arrived.
    wc.on('did-start-navigation', (details) => {
      if (!tab.loadedOnce && this.device && details.isMainFrame) this.applyDevice(tab, true)
    })
    wc.on('did-navigate', (_e, url) => {
      if (!tab.loadedOnce) {
        tab.loadedOnce = true
        if (this.device) this.applyDevice(tab, true)
      }
      if (url.startsWith('data:')) return
      tab.url = url
      this.applyUa(wc, url)
      this.emitStateForTab(tab, 'url', { url })
    })
    wc.on('did-navigate-in-page', (_e, url) => {
      if (url.startsWith('data:')) return
      tab.url = url
      this.applyUa(wc, url)
      this.emitStateForTab(tab, 'url', { url })
    })
    wc.on('cursor-changed', (_e, cursor) => {
      tab.cursor = cursor || 'auto'
      if (this.tabIndex(tab) === this.active) this.emitState('cursor', { cursor: tab.cursor, tab: this.active })
    })
    wc.on('dom-ready', () => {
      injectScripts(tab, this.pickScript, this).catch(() => {})
    })
    wc.on('did-fail-load', (_e, code, desc, _v, failedUrl) => {
      if (code === -3) return
      this.loadTabUrl(tab, this.errorPage(desc || 'Load failed', failedUrl))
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

  async fetchFavicon(sess, url) {
    if (!url) return ''
    const bytes = await sess.fetch(url).then((r) => (r.ok ? r.arrayBuffer() : null))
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
      this.loadTabUrl(tab, this.errorPage('Navigation blocked', url))
      return
    }
    this.loadTabUrl(tab, url)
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

  /** Clear the HTTP cache plus this site's cookies and service workers, then reload ignoring cache.
   * Only the current site is touched; the rest of the browser profile stays signed in. */
  async hardReload() {
    const tab = this.activeTab()
    const sess = this.browserSession
    if (!tab || !sess) return { host: '', cookies: 0 }
    const scope = hardRefreshScope(tab.url)
    let cookies = 0
    await sess.clearCache()
    if (scope) {
      const mine = cookiesForHost(await sess.cookies.get({}), scope.host)
      for (const cookie of mine) {
        try {
          await sess.cookies.remove(cookieRemovalUrl(cookie), cookie.name)
          cookies += 1
        } catch { /* keep clearing the rest */ }
      }
      await sess.clearStorageData({ origin: scope.origin, storages: ['serviceworkers', 'cachestorage'] })
    }
    tab.view.webContents.reloadIgnoringCache()
    return { host: scope?.host || '', cookies }
  }

  stop() {
    this.activeTab()?.view.webContents.stop()
  }

  newTab(url) {
    if (!this.browserSession) return null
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
    this.bridge.sendEvent('tabs', {
      tabs: buildTabsPayload(this.tabs, this.active),
      active: this.active,
    })
  }

  nudge() {
    const b = this.bounds
    if (!b || b.height < 3) return
    clearTimeout(this.nudgeTimer)
    for (const t of this.tabs) t.view.setBounds({ ...b, height: b.height - 1 })
    this.nudgeTimer = setTimeout(() => {
      this.nudgeTimer = null
      if (this.bounds) for (const t of this.tabs) t.view.setBounds(this.bounds)
    }, 150)
  }

  setVisible(on) {
    const was = this.visible
    this.visible = !!on
    for (const t of this.tabs) t.view.setVisible(false)
    const tab = this.activeTab()
    if (this.visible && tab) {
      tab.view.setVisible(true)
      if (!was) this.nudge()
    }
  }

  setBounds(rect) {
    const next = clampBounds(rect)
    if (!next) return
    this.bounds = next
    clearTimeout(this.nudgeTimer)
    this.nudgeTimer = null
    for (const t of this.tabs) t.view.setBounds(next)
  }

  setDevice(raw) {
    const next = deviceParams(raw)
    if (JSON.stringify(next) === JSON.stringify(this.device)) return
    this.device = next
    for (const tab of this.tabs) this.applyDevice(tab)
  }

  applyDevice(tab, again = false) {
    const dbg = tab.view.webContents.debugger
    if (!dbg.isAttached()) return
    if (again) dbg.sendCommand('Emulation.clearDeviceMetricsOverride').catch(() => {})
    const sent = this.device
      ? dbg.sendCommand('Emulation.setDeviceMetricsOverride', emulationParams(this.device))
      : dbg.sendCommand('Emulation.clearDeviceMetricsOverride')
    sent.catch((err) => console.warn('[browser] size override failed:', err?.message || err))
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
    let rect = normalizeRect(args.rect, Number(args.pad) || 0)
    // With a size override the caller still speaks page coordinates; the view is scaled.
    if (this.device) rect = scaleRect(rect, this.device.scale)
    const bounds = this.device ? { width: this.device.width } : tab.view.getBounds()
    return captureView(tab, {
      rect,
      format: args.format || 'jpeg',
      quality: args.quality ?? 80,
      cssWidth: captureCssWidth(args, bounds),
    }).then((data) => ({ data }))
  }
}
