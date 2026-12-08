export const SHIM = `
window.__surgicalPick = (p) => window.__surgicalBridge(JSON.stringify({ k: 'pick', p }));
window.__surgicalPickState = (on) => window.__surgicalBridge(JSON.stringify({ k: 'state', on: !!on }));
window.__surgicalHover = () => {};
`

const SETUP_MS = 3000

export function attachCdp(tab, { pickScript, onPick, onPickState, onConsole }) {
  const wc = tab.view.webContents
  const dbg = wc.debugger
  if (dbg.isAttached()) return tab.cdpReady
  dbg.attach('1.3')
  const requests = new Map()

  dbg.on('message', async (_event, method, params) => {
    if (method === 'Runtime.bindingCalled') {
      try {
        const payload = JSON.parse(params.payload || '{}')
        if (payload.k === 'pick') onPick?.(payload.p)
        if (payload.k === 'state') onPickState?.(!!payload.on)
      } catch { /* ignore */ }
      return
    }
    if (method === 'Runtime.consoleAPICalled') {
      onConsole?.(consoleFromCdp(params))
      return
    }
    if (method === 'Runtime.exceptionThrown') {
      onConsole?.({
        kind: 'pageerror',
        text: String(params.exceptionDetails?.text || params.message || '').slice(0, 500),
      })
      return
    }
    if (method === 'Network.requestWillBeSent') {
      requests.set(params.requestId, params.request)
      if (requests.size > 500) {
        const first = requests.keys().next().value
        requests.delete(first)
      }
      return
    }
    if (method === 'Network.loadingFailed') {
      const req = requests.get(params.requestId)
      if (params.type === 'Document' && params.errorText?.includes('ERR_ABORTED')) return
      if (params.cancelled) return
      onConsole?.({
        kind: 'requestfailed',
        text: `${req?.method || 'GET'} ${req?.url || ''} ${params.errorText || ''}`.trim().slice(0, 500),
        url: req?.url,
      })
      return
    }
    if (method === 'Network.responseReceived') {
      const status = params.response?.status
      if (status >= 400) {
        onConsole?.({
          kind: 'response4xx5xx',
          text: `${status} ${params.response?.url || ''}`.slice(0, 500),
          url: params.response?.url,
        })
      }
    }
  })

  const script = SHIM + (pickScript || '')
  const setup = Promise.allSettled([
    dbg.sendCommand('Runtime.enable'),
    dbg.sendCommand('Network.enable'),
    dbg.sendCommand('Page.enable'),
    dbg.sendCommand('Runtime.addBinding', { name: '__surgicalBridge' }),
    dbg.sendCommand('Page.addScriptToEvaluateOnNewDocument', { source: script }),
  ])
  tab.cdpReady = Promise.race([
    setup,
    new Promise((resolve) => setTimeout(resolve, SETUP_MS)),
  ])
  return tab.cdpReady
}

function consoleFromCdp(params) {
  const args = (params.args || []).map((a) => a.value ?? a.description ?? '').join(' ')
  let kind = params.type || 'log'
  if (kind === 'warning') kind = 'warn'
  if (!['log', 'warn', 'error'].includes(kind)) kind = 'log'
  return {
    kind,
    text: String(args).slice(0, 500),
    url: params.stackTrace?.callFrames?.[0]?.url || null,
    line: params.stackTrace?.callFrames?.[0]?.lineNumber ?? null,
  }
}

export async function injectScripts(tab, pickScript, manager) {
  await tab.cdpReady
  const script = SHIM + (pickScript || '')
  try {
    await tab.view.webContents.executeJavaScript(script, true)
  } catch { /* ignore */ }
  if (manager.pickOn && tab === manager.activeTab()) {
    await manager.applyPick(tab, true)
  }
}

export async function evaluateOn(tab, expression) {
  const dbg = tab.view.webContents.debugger
  const res = await dbg.sendCommand('Runtime.evaluate', {
    expression,
    returnByValue: true,
  })
  return res.result?.value
}

export async function captureView(tab, { rect, format = 'jpeg', quality = 80, cssWidth } = {}) {
  const wc = tab.view.webContents
  const visible = tab.view.getVisible()
  if (!visible) {
    tab.view.setVisible(true)
    tab.view.setVisible(false)
  }
  const opts = { stayHidden: true, stayAwake: true }
  let image
  for (let i = 0; i < 5; i++) {
    try {
      image = await wc.capturePage(rect, opts)
      break
    } catch (err) {
      if (String(err?.message || err).includes('UnknownVizError')) {
        await new Promise((r) => setTimeout(r, 16))
        continue
      }
      throw err
    }
  }
  if (!image) throw new Error('capture failed')
  if (cssWidth && cssWidth > 0 && image.getSize().width !== cssWidth) {
    image = image.resize({ width: cssWidth })
  }
  const buf = format === 'png' ? image.toPNG() : image.toJPEG(quality)
  return buf.toString('base64')
}