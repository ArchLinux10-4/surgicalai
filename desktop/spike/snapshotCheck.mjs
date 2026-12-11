/**
 * Runs backend/services/browser_agent/snapshot.js in a real Electron page
 * (run: cd desktop && npx electron spike/snapshotCheck.mjs). Mirrors test_browser_agent_snapshot.py
 * for machines without Playwright.
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { app, BrowserWindow, WebContentsView } from 'electron'

const here = path.dirname(fileURLToPath(import.meta.url))
const script = fs
  .readFileSync(path.join(here, '../../backend/services/browser_agent/snapshot.js'), 'utf8')
  .trimEnd()
const call = (method, arg = {}) => `(${script})(${JSON.stringify(method)}, ${JSON.stringify(arg)})`

const HTML = `<!doctype html><title>Fixture</title><body>
<h1>Shop</h1>
<button id="b" onclick="window.hit=1">Buy now</button>
<label for="n">Name</label><input id="n">
<input id="p" type="password" value="secret">
<select id="s"><option value="a">Alpha</option><option value="b">Beta</option></select>
<a href="/next">Next page</a>
<div id="host"></div>
<script>
const r = document.getElementById('host').attachShadow({mode: 'open'});
r.innerHTML = '<button id="sb">Shadow</button>';
</script></body>`

let failed = 0
const check = (name, ok, detail = '') => {
  if (!ok) failed += 1
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? `: ${detail}` : ''}`)
}

app.whenReady().then(async () => {
  const win = new BrowserWindow({ width: 900, height: 700, show: false })
  const view = new WebContentsView({ webPreferences: { sandbox: true, contextIsolation: true } })
  view.setBounds({ x: 0, y: 0, width: 800, height: 600 })
  win.contentView.addChildView(view)
  await view.webContents.loadURL('data:text/html,' + encodeURIComponent(HTML))
  const dbg = view.webContents.debugger
  dbg.attach('1.3')
  const run = async (method, arg) => {
    const r = await dbg.sendCommand('Runtime.evaluate', {
      expression: call(method, arg), returnByValue: true, awaitPromise: true,
    })
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || 'eval failed')
    return r.result.value
  }
  try {
    const snap = await run('snapshot', {})
    const text = snap.lines.join('\n')
    console.log(text)
    check('roles and names', /button "Buy now"/.test(text) && /link "Next page"/.test(text) && /textbox "Name"/.test(text))
    check('shadow DOM', /Shadow/.test(text))
    check('password hidden', !/secret/.test(text) && /value="\(hidden\)"/.test(text))
    check('stable refs', JSON.stringify((await run('snapshot', {})).lines) === JSON.stringify(snap.lines))
    const ref = snap.lines.find((l) => l.includes('Buy now')).split('ref=')[1].split(']')[0]
    const spot = await run('resolve', { ref })
    check('resolve returns a point', spot.ok && spot.x > 0 && spot.password === false)
    const selRef = snap.lines.find((l) => l.includes('combobox')).split('ref=')[1].split(']')[0]
    check('select option', (await run('choose', { ref: selRef, value: 'Beta' })).ok)
    check('select value changed', (await dbg.sendCommand('Runtime.evaluate', { expression: "document.getElementById('s').value", returnByValue: true })).result.value === 'b')
    check('NO_OPTION', (await run('choose', { ref: selRef, value: 'zzz' })).error === 'NO_OPTION')
    check('STALE_REF', (await run('resolve', { ref: 'e999' })).error === 'STALE_REF')
    check('BAD_METHOD', (await run('bogus', {})).error === 'BAD_METHOD')
    const pw = snap.lines.find((l) => l.includes('password')).split('ref=')[1].split(']')[0]
    check('password flagged', (await run('resolve', { ref: pw })).password === true)
    check('dom strips password value', !/secret/.test((await run('dom', { ref: pw })).html))
    check('info', (await run('info')).app === false)
    const LONG = '<!doctype html><title>Long</title><body>' +
      Array.from({ length: 1000 }, (_, i) => `<p><a href="/i${i}">Item ${i}</a></p>`).join('') + '</body>'
    await view.webContents.loadURL('data:text/html,' + encodeURIComponent(LONG))
    const scrollTo = (y) => dbg.sendCommand('Runtime.evaluate', { expression: `window.scrollTo(0, ${y})` })
    const top = await run('snapshot', {})
    check('long page: first 400 from the top', top.lines.length === 400 && top.lines[0].includes('"Item 0"')
      && top.above === 0 && top.below === 600 && top.truncated === true)
    await run('scroll', { direction: 'down', amount: 10 })
    const mid = await run('snapshot', {})
    check('long page: list starts at the scroll position', mid.above > 0 && mid.lines[0].includes(`"Item ${mid.above}"`),
      `above=${mid.above} first=${mid.lines[0]}`)
    check('long page: counts add up', mid.above + mid.lines.length + mid.below === 1000)
    await scrollTo('document.documentElement.scrollHeight')
    const end = await run('snapshot', {})
    check('long page: bottom reaches the last item', end.below === 0 && end.lines.at(-1).includes('"Item 999"'))
    await scrollTo(0)
    check('long page: back at the top is unchanged', JSON.stringify((await run('snapshot', {})).lines) === JSON.stringify(top.lines))
    const small = await run('snapshot', { maxChars: 500 })
    check('long page: character budget', small.lines.join('\n').length <= 500 && small.below > 0)
  } catch (err) {
    check('script ran', false, String(err))
  }
  console.log(failed ? `\n${failed} failed` : '\nall passed')
  app.exit(failed ? 1 : 0)
})
