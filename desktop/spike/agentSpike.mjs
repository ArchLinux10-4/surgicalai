/**
 * Agent-input capability spike (run: cd desktop && npx electron spike/agentSpike.mjs).
 * Checks the CDP calls the use_browser tool relies on, including with the view hidden.
 */
import { app, BrowserWindow, WebContentsView } from 'electron'

const results = []
const mark = (name, ok, detail = '') => {
  results.push({ name, ok })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? `: ${detail}` : ''}`)
}
const delay = (ms) => new Promise((r) => setTimeout(r, ms))
const PAGE = 'data:text/html,' + encodeURIComponent(`<!doctype html><body>
<button id="b" style="position:absolute;left:40px;top:40px;width:120px;height:40px"
  onclick="window.hits=(window.hits||0)+1">Go</button>
<input id="i" style="position:absolute;left:40px;top:120px;width:200px;height:30px">
<script>window.keys=[];addEventListener('keydown',e=>window.keys.push(e.key))</script></body>`)

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 900, height: 700, show: false })
  const view = new WebContentsView({
    webPreferences: { sandbox: true, contextIsolation: true, session: win.webContents.session },
  })
  view.setBounds({ x: 0, y: 0, width: 800, height: 600 })
  win.contentView.addChildView(view)
  view.setVisible(true)
  const wc = view.webContents
  await wc.loadURL(PAGE)
  const dbg = wc.debugger
  dbg.attach('1.3')
  const evalJs = async (expression) => {
    const r = await dbg.sendCommand('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    return r.result?.value
  }
  const click = async (x, y) => {
    await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y })
    await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 })
    await dbg.sendCommand('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 })
    await delay(150)
  }
  const check = async (name, fn) => {
    try {
      const [ok, detail] = await fn()
      mark(name, ok, detail)
    } catch (err) {
      mark(name, false, String(err))
    }
  }

  await check('A1_eval_iife_awaits', async () => {
    const v = await evalJs('(async () => ({ t: document.readyState }))()')
    return [!!v && typeof v.t === 'string', JSON.stringify(v)]
  })
  await check('A2_click_visible', async () => {
    await click(100, 60)
    return [(await evalJs('window.hits')) === 1, '']
  })
  view.setVisible(false)
  await check('A3_click_hidden', async () => {
    await click(100, 60)
    return [(await evalJs('window.hits')) === 2, '']
  })
  await check('A4_type_hidden', async () => {
    await click(100, 135)
    await dbg.sendCommand('Input.insertText', { text: 'hi' })
    await delay(150)
    const v = await evalJs(`document.getElementById('i').value`)
    return [v === 'hi', `value=${v} hasFocus=${await evalJs('document.hasFocus()')}`]
  })
  await check('A5_key_enter', async () => {
    const base = { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 }
    await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyDown', text: '\r', ...base })
    await dbg.sendCommand('Input.dispatchKeyEvent', { type: 'keyUp', ...base })
    await delay(150)
    return [(await evalJs('window.keys')).includes('Enter'), '']
  })
  await check('A6_response_status', async () => {
    await wc.loadURL('https://example.com')
    await delay(1500)
    const v = await evalJs(`performance.getEntriesByType('navigation')[0]?.responseStatus`)
    return [typeof v === 'number', `status=${v}`]
  })
  console.log(results.every((r) => r.ok) ? '\nall passed' : '\nsome failed')
  app.exit(0)
})
