// Runs in real Electron: npx electron test/browserDevice.electron.mjs
// Drives the app's own TabManager: a 1280 x 800 page shown at half size in a 640 x 400 view.
import { app, BrowserWindow, nativeImage } from 'electron'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { createAgentCommands } from '../src/agentCommands.mjs'
import { TabManager } from '../src/tabs.mjs'

const userData = mkdtempSync(path.join(os.tmpdir(), 'surgical-device-'))
app.setPath('userData', userData)

const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms))
const HALF = { x: 0, y: 0, width: 640, height: 400, device: { width: 1280, height: 800, scale: 0.5 } }

// The red box sits at page (800, 400), so at half size it is on screen at (400, 200).
const page = `<!doctype html><title>device</title><body style="margin:0;background:#fff">
<button id="b" style="position:absolute;left:800px;top:400px;width:200px;height:100px;border:0;background:#f00"></button>
<script>
  window.loadWidth = innerWidth
  window.hits = []
  document.addEventListener('click', (e) => window.hits.push([e.target.id, e.clientX, e.clientY]))
</script>`

async function main() {
  const server = http.createServer((req, res) => { res.setHeader('content-type', 'text/html'); res.end(page) })
  await new Promise((ok) => server.listen(0, '127.0.0.1', ok))
  const { port } = server.address()

  const win = new BrowserWindow({ width: 700, height: 500 })
  const tabs = new TabManager(win, { sendEvent() {} })
  const commands = createAgentCommands(tabs)
  // What main.mjs does with each bounds message.
  const show = (rect) => { tabs.setDevice(rect.device); tabs.setBounds(rect) }
  const js = (code) => tabs.activeTab().view.webContents.executeJavaScript(code)
  const state = () => js('[window.loadWidth, innerWidth, innerHeight]')
  const load = async (url) => { tabs.navigate(url); await sleep(1500) }

  // The size is chosen before anything has loaded.
  show(HALF)
  tabs.setBrowserUser(1)
  tabs.setVisible(true)
  app.focus({ steal: true })
  for (const host of ['127.0.0.1', 'localhost', '127.0.0.1']) {
    await load(`http://${host}:${port}/`)
    assert.deepEqual(await state(), [1280, 1280, 800], `the size holds from the first load on ${host}`)
  }
  await load(`http://127.0.0.1:${port}/again`)
  assert.deepEqual(await state(), [1280, 1280, 800], 'and across a same-site navigation')

  const wc = tabs.activeTab().view.webContents
  wc.focus()
  for (const type of ['mouseDown', 'mouseUp']) wc.sendInputEvent({ type, x: 450, y: 225, button: 'left', clickCount: 1 })
  await sleep(400)
  assert.deepEqual(await js('window.hits.splice(0)'), [['b', 900, 450]], 'a normal click lands')
  await commands.get('agentInput')({ kind: 'click', x: 900, y: 450 })
  await sleep(400)
  assert.deepEqual(await js('window.hits.splice(0)'), [['b', 900, 450]], 'an agent click lands')

  // The element picker passes page coordinates.
  const picked = await tabs.capture({ rect: { x: 800, y: 400, width: 200, height: 100 }, format: 'png' })
  const crop = nativeImage.createFromBuffer(Buffer.from(picked.data, 'base64'))
  const { width, height } = crop.getSize()
  const bgra = crop.toBitmap()
  for (const [fx, fy] of [[0.1, 0.1], [0.5, 0.5], [0.9, 0.9]]) {
    const i = (Math.floor(height * fy) * width + Math.floor(width * fx)) * 4
    assert.ok(bgra[i + 2] > 200 && bgra[i] < 60 && bgra[i + 1] < 60, `the crop is the red box at ${fx},${fy}`)
  }
  const whole = await tabs.capture({ css_scale: true })
  assert.deepEqual(nativeImage.createFromBuffer(Buffer.from(whole.data, 'base64')).getSize(), { width: 1280, height: 800 })

  // A tab opened later gets the size too.
  tabs.newTab(`http://localhost:${port}/`)
  await sleep(1500)
  assert.deepEqual(await state(), [1280, 1280, 800], 'a new tab')

  // Resizing the panel changes the scale, not the page size.
  show({ x: 0, y: 0, width: 512, height: 320, device: { width: 1280, height: 800, scale: 0.4 } })
  await sleep(600)
  assert.deepEqual((await state()).slice(1), [1280, 800], 'after a panel resize')
  await commands.get('agentInput')({ kind: 'click', x: 900, y: 450 })
  await sleep(400)
  assert.deepEqual(await js('window.hits.splice(0)'), [['b', 900, 450]], 'an agent click after a resize')

  // Responsive: the page follows the view again, in every tab, and stays that way.
  show({ x: 0, y: 0, width: 640, height: 400, device: null })
  await sleep(600)
  assert.deepEqual((await state()).slice(1), [640, 400])
  await load(`http://127.0.0.1:${port}/`)
  assert.deepEqual(await state(), [640, 640, 400])
  await tabs.switchTab(0)
  await sleep(600)
  assert.deepEqual((await state()).slice(1), [640, 400])

  tabs.destroyAllTabs()
  server.close()
  win.destroy()
}

app.whenReady().then(main).then(
  () => { console.log('PASS browser tab sizes'); return 0 },
  (err) => { console.error('FAIL', err); return 1 },
).then((code) => { rmSync(userData, { recursive: true, force: true }); app.exit(code) })
app.on('window-all-closed', () => {})
