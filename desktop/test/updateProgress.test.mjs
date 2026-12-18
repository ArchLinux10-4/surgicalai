import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {
  ACTIVE_PHASES,
  FINAL_PHASES,
  HELPER_FLAG,
  SLOW_AFTER_MS,
  STEPS,
  formatBytes,
  helperArgs,
  helperReadyPath,
  parseHelperArgs,
  readProgress,
  renderScript,
  stepOf,
  viewFor,
  waitForHelperReady,
  writeProgress,
} from '../src/updateProgress.mjs'

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'sai-progress-'))

test('progress survives a write and read without leaving temp files behind', () => {
  const dir = tmp()
  const file = path.join(dir, 'progress.json')
  assert.equal(writeProgress(file, {
    phase: 'downloading', percent: 43, received: 226_000_000, total: 524_000_000, to: '0.1.116', pid: 4242,
  }), true)
  const state = readProgress(file)
  assert.equal(state.phase, 'downloading')
  assert.equal(state.percent, 43)
  assert.equal(state.received, 226_000_000)
  assert.equal(state.total, 524_000_000)
  assert.equal(state.to, '0.1.116')
  assert.equal(state.pid, 4242)
  assert.deepEqual(fs.readdirSync(dir), ['progress.json'])
  fs.rmSync(dir, { recursive: true, force: true })
})

test('writing progress never throws, even into a missing folder', () => {
  assert.equal(writeProgress('/definitely/not/a/folder/progress.json', { phase: 'closing' }), false)
  assert.equal(writeProgress('', { phase: 'closing' }), false)
})

test('reading progress ignores anything unexpected', () => {
  const dir = tmp()
  const file = path.join(dir, 'progress.json')
  assert.equal(readProgress(file), null) // missing
  fs.writeFileSync(file, '{not json')
  assert.equal(readProgress(file), null)
  fs.writeFileSync(file, JSON.stringify({ v: 2, phase: 'closing' }))
  assert.equal(readProgress(file), null) // other protocol
  fs.writeFileSync(file, JSON.stringify({ v: 1, phase: 'format-disk' }))
  assert.equal(readProgress(file), null) // unknown phase
  fs.writeFileSync(file, JSON.stringify({ v: 1, phase: 'constructor' }))
  assert.equal(readProgress(file), null) // not an inherited property either
  fs.rmSync(dir, { recursive: true, force: true })
})

test('reading progress sanitises every field', () => {
  const dir = tmp()
  const file = path.join(dir, 'progress.json')
  fs.writeFileSync(file, JSON.stringify({
    v: 1, phase: 'downloading', percent: 150, received: -5, total: 'lots',
    to: '1.2.3"><script>', reason: 'has spaces', pid: -1, at: 'now',
  }))
  const state = readProgress(file)
  assert.equal(state.percent, 100)
  assert.equal(state.received, null)
  assert.equal(state.total, null)
  assert.equal(state.to, '')
  assert.equal(state.reason, '')
  assert.equal(state.pid, 0)
  assert.equal(state.at, 0)
  fs.writeFileSync(file, JSON.stringify({ v: 1, phase: 'preparing', percent: -20 }))
  assert.equal(readProgress(file).percent, 0)
  fs.writeFileSync(file, JSON.stringify({ v: 1, phase: 'preparing', percent: null }))
  assert.equal(readProgress(file).percent, null)
  fs.rmSync(dir, { recursive: true, force: true })
})

test('every active phase maps to a step, in install order', () => {
  const order = ['downloading', 'preparing', 'closing', 'installing', 'restarting', 'starting']
  assert.deepEqual([...ACTIVE_PHASES], order)
  const steps = order.map((phase) => stepOf(phase))
  assert.deepEqual(steps, [0, 1, 2, 3, 4, 4])
  assert.equal(stepOf('done'), null)
  assert.equal(stepOf('constructor'), null)
  for (const phase of order) {
    const view = viewFor({ phase })
    assert.equal(view.tone, 'work')
    assert.ok(view.title.length > 0, phase)
    assert.ok(view.detail.length > 0, phase)
    assert.equal(view.final, false)
    assert.ok(view.step >= 0 && view.step < STEPS.length)
  }
})

test('a download shows how much has arrived', () => {
  const view = viewFor({ phase: 'downloading', percent: 43, received: 226_000_000, total: 524_000_000, to: '0.1.116' })
  assert.equal(view.title, 'Downloading update')
  assert.equal(view.detail, '226 MB of 524 MB')
  assert.equal(view.percent, 43)
  assert.equal(view.subtitle, 'Updating to version 0.1.116')
  // With no known size it stays honest rather than inventing a percentage.
  const unknown = viewFor({ phase: 'downloading', percent: null, received: 5_000_000, total: null })
  assert.equal(unknown.percent, null)
  assert.match(unknown.detail, /starts when the download finishes/)
})

test('the window admits when a step is taking a while', () => {
  assert.equal(viewFor({ phase: 'installing' }, { stalledMs: SLOW_AFTER_MS - 1 }).hint, '')
  assert.match(viewFor({ phase: 'installing' }, { stalledMs: SLOW_AFTER_MS }).hint, /Still working/)
  assert.equal(viewFor({ phase: 'done' }, { stalledMs: 999_999 }).hint, '')
})

test('no progress yet reads as preparing', () => {
  const view = viewFor(null)
  assert.equal(view.phase, 'preparing')
  assert.equal(view.title, 'Preparing update')
  assert.equal(viewFor({ phase: 'constructor' }).phase, 'preparing')
})

test('final states', () => {
  const done = viewFor({ phase: 'done', to: '0.1.116' })
  assert.deepEqual([done.tone, done.step, done.percent, done.actions], ['ok', STEPS.length, 100, false])
  const failed = viewFor({ phase: 'failed', reason: 'install' }, { lastStep: 3 })
  assert.equal(failed.tone, 'error')
  assert.equal(failed.step, 3)
  assert.equal(failed.actions, true)
  assert.match(failed.detail, /could not be replaced in Applications/)
  // A made-up or inherited reason falls back to the generic text, never to garbage.
  assert.match(viewFor({ phase: 'failed', reason: 'constructor' }).detail, /previous version was kept/)
  assert.match(viewFor({ phase: 'failed', reason: 'stalled' }).detail, /stopped unexpectedly/)
  assert.equal(viewFor({ phase: 'failed' }, { lastStep: 99 }).step, STEPS.length - 1)
  const back = viewFor({ phase: 'rolled-back' }, { lastStep: 4 })
  assert.deepEqual([back.tone, back.step, back.actions], ['error', 4, true])
  assert.equal(viewFor({ phase: 'cancelled' }).title, '')
  for (const phase of FINAL_PHASES) assert.equal(viewFor({ phase }).final, true)
})

// A tiny DOM: just enough to run the script the main process injects into the page.
function fakeDocument() {
  const els = new Map()
  const make = () => ({
    dataset: {}, style: {}, attrs: {}, hidden: false, textContent: '',
    setAttribute(k, v) { this.attrs[k] = String(v) },
    removeAttribute(k) { delete this.attrs[k] },
  })
  for (const id of ['subtitle', 'stage-title', 'stage-detail', 'bar', 'fill', 'pct', 'hint', 'actions']) els.set(id, make())
  const items = STEPS.map(() => {
    const li = make()
    const dot = make()
    li.querySelector = () => dot
    li.dot = dot
    return li
  })
  return {
    body: make(),
    items,
    getElementById: (id) => els.get(id),
    querySelectorAll: (selector) => (selector === '#steps li' ? items : []),
    els,
  }
}

function run(view) {
  const document = fakeDocument()
  // eslint-disable-next-line no-new-func
  new Function('document', `return ${renderScript(view)}`)(document)
  return document
}

test('the injected script paints a view into the page', () => {
  const doc = run(viewFor({ phase: 'closing', to: '0.1.116' }, { stalledMs: SLOW_AFTER_MS }))
  assert.equal(doc.els.get('stage-title').textContent, 'Closing SurgicalAI')
  assert.equal(doc.els.get('subtitle').textContent, 'Updating to version 0.1.116')
  assert.equal(doc.els.get('bar').dataset.mode, 'indeterminate')
  assert.equal(doc.els.get('bar').attrs['aria-valuenow'], undefined)
  assert.match(doc.els.get('hint').textContent, /Still working/)
  assert.deepEqual(doc.items.map((li) => li.dataset.state), ['done', 'done', 'current', 'todo', 'todo'])
  assert.equal(doc.items[2].attrs['aria-current'], 'step')
  assert.equal(doc.items[0].attrs['aria-current'], undefined)
  assert.equal(doc.items[0].dot.textContent, '\u2713')
  assert.equal(doc.items[3].dot.textContent, '4')
  assert.equal(doc.els.get('actions').hidden, true)
  assert.equal(doc.body.dataset.tone, 'work')
})

test('the injected script shows percentages, errors and buttons', () => {
  const doc = run(viewFor({ phase: 'downloading', percent: 62, received: 1, total: 2 }))
  assert.equal(doc.els.get('bar').dataset.mode, 'determinate')
  assert.equal(doc.els.get('bar').attrs['aria-valuenow'], '62')
  assert.equal(doc.els.get('fill').style.width, '62%')
  assert.equal(doc.els.get('pct').textContent, '62%')
  const failed = run(viewFor({ phase: 'failed', reason: 'backup' }, { lastStep: 3 }))
  assert.deepEqual(failed.items.map((li) => li.dataset.state), ['done', 'done', 'done', 'error', 'todo'])
  assert.equal(failed.items[3].dot.textContent, '!')
  assert.equal(failed.els.get('actions').hidden, false)
  assert.equal(failed.body.dataset.tone, 'error')
})

test('text from outside can only reach the page as text', () => {
  const hostile = '"</script><img src=x onerror=alert(1)>'
  const view = { ...viewFor({ phase: 'closing' }), title: hostile, detail: hostile, subtitle: hostile }
  const doc = run(view)
  assert.equal(doc.els.get('stage-title').textContent, hostile)
  assert.equal(doc.els.get('stage-detail').textContent, hostile)
})

test('the page lists exactly the steps the view model counts', () => {
  const html = fs.readFileSync(new URL('../src/updateStatus.html', import.meta.url), 'utf8')
  const labels = [...html.matchAll(/<li data-state="[a-z]+"><span class="dot"[^>]*>\d<\/span>([^<]+)<\/li>/g)].map((m) => m[1])
  assert.deepEqual(labels, STEPS.map((s) => s.label))
  for (const id of ['subtitle', 'stage-title', 'stage-detail', 'bar', 'fill', 'pct', 'hint', 'steps', 'actions', 'open', 'close']) {
    assert.match(html, new RegExp(`id="${id}"`), `page is missing #${id}`)
  }
  // The page must stay script-free: the policy forbids it and the main process drives it.
  assert.doesNotMatch(html, /<script/i)
})

test('the update window command line round trips', () => {
  const args = helperArgs({
    progressFile: '/tmp/work/progress.json', stateDir: '/Users/me/state', version: '0.1.116', position: { x: 300.4, y: -20 },
  })
  assert.equal(args[0], HELPER_FLAG)
  const parsed = parseHelperArgs(['/path/to/app', '--user-data-dir=x', ...args])
  assert.deepEqual(parsed, {
    progressFile: '/tmp/work/progress.json', stateDir: '/Users/me/state', version: '0.1.116', position: { x: 300, y: -20 },
  })
  // Chromium treats some bare flags specially (--version prints and exits).
  assert.ok(args.every((a) => a !== '--version' && !a.startsWith('--version=')))
})

test('an ordinary launch or a bad command line is not an update window', () => {
  assert.equal(parseHelperArgs(['app', '--user-data-dir=x']), null)
  assert.equal(parseHelperArgs([HELPER_FLAG]), null)
  assert.equal(parseHelperArgs([HELPER_FLAG, '--sai-progress=relative/progress.json']), null)
  assert.equal(parseHelperArgs(undefined), null)
  const lenient = parseHelperArgs([HELPER_FLAG, '--sai-progress=/tmp/p.json', '--sai-to=1.2.3;rm', '--sai-pos=a,b', '--sai-state=rel'])
  assert.deepEqual(lenient, { progressFile: '/tmp/p.json', stateDir: '', version: '', position: null })
})

test('the app waits for the update window, but only so long', async () => {
  const file = '/tmp/work/progress.json'
  assert.equal(helperReadyPath(file), '/tmp/work/helper-ready.json')
  let polls = 0
  assert.equal(await waitForHelperReady(file, {
    timeoutMs: 1000, intervalMs: 100, sleep: async () => {}, exists: () => ++polls >= 4,
  }), true)
  assert.equal(polls, 4)
  assert.equal(await waitForHelperReady(file, {
    timeoutMs: 300, intervalMs: 100, sleep: async () => {}, exists: () => false,
  }), false)
})

test('byte formatting', () => {
  assert.equal(formatBytes(524_000_000), '524 MB')
  assert.equal(formatBytes(1_460_000_000), '1.5 GB')
  assert.equal(formatBytes(2_500_000), '2.5 MB')
  assert.equal(formatBytes(40_000), '40 KB')
  assert.equal(formatBytes(-1), '')
  assert.equal(formatBytes('nope'), '')
})
