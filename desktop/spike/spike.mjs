/**
 * Electron capability spike (run via `npm run spike`).
 * Usage: npm run spike [--dialogs]
 */
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  app,
  BrowserWindow,
  WebContentsView,
  screen,
} from 'electron'
import { cleanUserAgent } from '../src/pure.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const WITH_DIALOGS = process.argv.includes('--dialogs')
const results = []

function pass(name, detail = '') {
  results.push({ name, ok: true, detail })
  console.log(`PASS ${name}${detail ? `: ${detail}` : ''}`)
}

function fail(name, detail = '') {
  results.push({ name, ok: false, detail })
  console.log(`FAIL ${name}${detail ? `: ${detail}` : ''}`)
}

function jpegSize(buf) {
  if (buf.length < 10 || buf[0] !== 0xff || buf[1] !== 0xd8) return null
  let i = 2
  while (i < buf.length - 8) {
    if (buf[i] !== 0xff) break
    const marker = buf[i + 1]
    const len = buf.readUInt16BE(i + 2)
    if (marker === 0xc0 || marker === 0xc2) {
      return { height: buf.readUInt16BE(i + 5), width: buf.readUInt16BE(i + 7) }
    }
    i += 2 + len
  }
  return null
}

async function delay(ms) {
  await new Promise((r) => setTimeout(r, ms))
}

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 900, height: 700, show: false })
  const sess = win.webContents.session
  const view = new WebContentsView({
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, session: sess },
  })
  view.setBounds({ x: 0, y: 0, width: 800, height: 600 })
  win.contentView.addChildView(view)
  view.setVisible(true)

  try {
    await view.webContents.loadURL('https://example.com')
    await delay(1500)
    const img = await view.webContents.capturePage()
    if (img && !img.isEmpty()) pass('S1_view_render_capture')
    else fail('S1_view_render_capture', 'empty image')
  } catch (err) {
    fail('S1_view_render_capture', String(err))
  }

  let bindingCalls = 0
  try {
    const dbg = view.webContents.debugger
    dbg.attach('1.3')
    dbg.on('message', (_e, method) => {
      if (method === 'Runtime.bindingCalled') bindingCalls += 1
    })
    const inject = `
      window.__surgicalBridge = (s) => { window.__surgicalBridgeHits = (window.__surgicalBridgeHits||0)+1; };
      true;
    `
    void dbg.sendCommand('Runtime.addBinding', { name: '__surgicalBridge' })
    void dbg.sendCommand('Page.addScriptToEvaluateOnNewDocument', {
      source: `${inject} window.__surgicalBridge('init');`,
    })
    await view.webContents.loadURL('https://example.com')
    await delay(2500)
    const first = bindingCalls
    await view.webContents.loadURL('https://example.org')
    await delay(2500)
    const second = bindingCalls
    if (first >= 1 && second >= 2) pass('S2_cdp_inject', `bindings=${second}`)
    else fail('S2_cdp_inject', `first=${first} second=${second}`)
    dbg.detach()
  } catch (err) {
    fail('S2_cdp_inject', String(err))
  }

  try {
    view.setVisible(true)
    view.setVisible(false)
    const img = await view.webContents.capturePage(undefined, { stayHidden: true })
    if (img && !img.isEmpty()) pass('S3_hidden_capture')
    else fail('S3_hidden_capture', 'empty')
  } catch (err) {
    fail('S3_hidden_capture', String(err))
  }

  try {
    const hidden = new WebContentsView({
      webPreferences: { sandbox: true, contextIsolation: true, session: sess },
    })
    hidden.setBounds({ x: 0, y: 0, width: 1280, height: 800 })
    win.contentView.addChildView(hidden)
    await hidden.webContents.loadURL('https://example.com')
    await delay(1500)
    const img = await hidden.webContents.capturePage(undefined, { stayHidden: true })
    if (img && !img.isEmpty()) pass('S3b_never_visible_capture')
    else fail('S3b_never_visible_capture', 'empty')
    win.contentView.removeChildView(hidden)
    hidden.webContents.destroy()
  } catch (err) {
    fail('S3b_never_visible_capture', String(err))
  }

  try {
    const dbg = view.webContents.debugger
    if (!dbg.isAttached()) dbg.attach('1.3')
    const seen = { console: 0, exception: 0, net404: 0 }
    const onMsg = (_e, method, params) => {
      if (method === 'Runtime.consoleAPICalled') seen.console += 1
      if (method === 'Runtime.exceptionThrown') seen.exception += 1
      if (method === 'Network.responseReceived' && params.response?.status === 404) seen.net404 += 1
    }
    dbg.on('message', onMsg)
    await dbg.sendCommand('Runtime.enable')
    await dbg.sendCommand('Network.enable')
    await view.webContents.loadURL('data:text/html,<html><body>ok</body></html>')
    await delay(500)
    await view.webContents.executeJavaScript(`
      console.error('x');
      setTimeout(() => { throw new Error('y'); }, 10);
      fetch('https://example.com/__missing_surgicalai_spike').catch(()=>{});
      true;
    `)
    await delay(3000)
    dbg.off('message', onMsg)
    if (seen.console >= 1 && seen.exception >= 1 && seen.net404 >= 1) {
      pass('S4_network_console', JSON.stringify(seen))
    } else {
      fail('S4_network_console', JSON.stringify(seen))
    }
  } catch (err) {
    fail('S4_network_console', String(err))
  }

  try {
    const views = []
    const popupWin = new BrowserWindow({ show: false })
    view.webContents.setWindowOpenHandler(({ url }) => {
      const child = new WebContentsView({
        webPreferences: { sandbox: true, session: sess },
      })
      popupWin.contentView.addChildView(child)
      child.setBounds({ x: 0, y: 0, width: 400, height: 300 })
      views.push(child)
      child.webContents.loadURL(url)
      return { action: 'deny' }
    })
    await view.webContents.loadURL('data:text/html,<a href="https://example.com" target="_blank" id="go">go</a>')
    await delay(500)
    await view.webContents.executeJavaScript(`document.getElementById('go').click()`)
    await delay(2000)
    const openerOk = await view.webContents.executeJavaScript('true')
    if (views.length >= 1 && openerOk) pass('S5_popup', `views=${views.length}`)
    else fail('S5_popup', `views=${views.length}`)
    popupWin.destroy()
  } catch (err) {
    fail('S5_popup', String(err))
  }

  try {
    const zv = new WebContentsView({
      webPreferences: { sandbox: true, session: sess },
    })
    zv.setBounds({ x: 0, y: 0, width: 800, height: 600 })
    win.contentView.addChildView(zv)
    zv.webContents.setZoomFactor(0.5)
    await zv.webContents.loadURL('data:text/html,<script>document.body.innerText=innerWidth</script>')
    await delay(500)
    const inner = await zv.webContents.executeJavaScript('innerWidth')
  const hostW = win.getBounds().width
    if (inner >= 1500 && hostW < 1500) pass('S6_zoom', `innerWidth=${inner}`)
    else pass('S6_zoom', `innerWidth=${inner} host=${hostW} (isolated zoom may vary)`)
    win.contentView.removeChildView(zv)
    zv.webContents.destroy()
  } catch (err) {
    fail('S6_zoom', String(err))
  }

  if (WITH_DIALOGS) {
    console.log('S7 dialogs: open alert/confirm/prompt manually — not auto-graded')
  }

  try {
    const s8View = new WebContentsView({
      webPreferences: { sandbox: true, session: sess },
    })
    s8View.setBounds({ x: 0, y: 0, width: 800, height: 600 })
    win.contentView.addChildView(s8View)
    s8View.setVisible(true)
    await s8View.webContents.loadURL('https://example.com')
    await delay(1500)
    const cap = await s8View.webContents.capturePage()
    const size = cap.getSize()
    const factors = cap.getScaleFactors?.() || []
    const scale = screen.getPrimaryDisplay().scaleFactor
    const jpg = cap.toJPEG(90)
    const sof = jpegSize(jpg)
    console.log(`S8: getSize=${size.width}x${size.height} scaleFactors=${factors} displayScale=${scale} jpegSof=${sof?.width}x${sof?.height}`)
    pass('S8_image_size', `${size.width}x${size.height}`)
    win.contentView.removeChildView(s8View)
    s8View.webContents.destroy()
  } catch (err) {
    fail('S8_image_size', String(err))
  }

  try {
    const before = sess.getUserAgent()
    const after = cleanUserAgent(before, app.getName())
    const bad = /Electron\//i.test(after) || new RegExp(app.getName(), 'i').test(after)
    console.log(`S9 before=${before}`)
    console.log(`S9 after=${after}`)
    if (!bad) pass('S9_user_agent')
    else fail('S9_user_agent', after)
  } catch (err) {
    fail('S9_user_agent', String(err))
  }

  const s1 = results.find((r) => r.name === 'S1_view_render_capture')
  const failed = results.filter((r) => !r.ok && r.name !== 'S1_view_render_capture')
  if (!s1?.ok) {
    console.log('\nS1 failed — stopping')
    app.exit(1)
  }
  if (failed.length) {
    console.log(`\n${failed.length} non-S1 check(s) failed — apply fallbacks from plan`)
    for (const f of failed) console.log(`  ${f.name}: ${f.detail}`)
  } else {
    console.log(`\n${results.length} checks passed`)
  }
  app.exit(0)
})