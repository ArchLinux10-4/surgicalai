import assert from 'node:assert/strict'
import test from 'node:test'
import { createProgressMonitor } from '../src/updaterHelper.mjs'

// Drives the monitor with a fake clock and fake progress file.
function harness({ visible = () => false, alive = () => true, stallMs = 15_000, giveUpMs = 30_000 } = {}) {
  let t = 1_000_000
  let state = null
  const views = []
  const finished = []
  const monitor = createProgressMonitor({
    readState: () => state,
    visible,
    alive,
    now: () => t,
    onView: (view) => views.push(view),
    onFinish: (kind) => finished.push(kind),
    stallMs,
    giveUpMs,
  })
  return {
    monitor,
    views,
    finished,
    set(next) { state = next === null ? null : { percent: null, received: null, total: null, to: '0.1.116', reason: '', pid: 111, at: t, ...next } },
    advance(ms) { t += ms },
    tick(next) {
      if (next !== undefined) this.set(next)
      monitor.tick()
    },
  }
}

test('before the first write the window says it is preparing', () => {
  const h = harness()
  h.tick(null)
  assert.equal(h.views.length, 1)
  assert.equal(h.views[0].phase, 'preparing')
  assert.deepEqual(h.finished, [])
})

test('with no progress file at all it eventually goes away instead of hanging', () => {
  const h = harness({ giveUpMs: 30_000 })
  h.tick(null)
  h.advance(31_000)
  h.tick(null)
  assert.deepEqual(h.finished, ['cancelled'])
})

test('it follows an update from download to a finished install', () => {
  const h = harness()
  h.tick({ phase: 'downloading', percent: 10, received: 10, total: 100 })
  h.advance(300)
  h.tick({ phase: 'downloading', percent: 55, received: 55, total: 100, at: 1 })
  h.tick({ phase: 'preparing' , at: 2 })
  h.tick({ phase: 'closing', pid: 222, at: 3 })
  h.tick({ phase: 'installing', at: 4 })
  h.tick({ phase: 'restarting', at: 5 })
  h.tick({ phase: 'starting', at: 6 })
  assert.deepEqual(h.views.map((v) => v.phase), ['downloading', 'downloading', 'preparing', 'closing', 'installing', 'restarting', 'starting'])
  assert.deepEqual(h.views.map((v) => v.step), [0, 0, 1, 2, 3, 4, 4])
  assert.deepEqual(h.finished, [])
  h.tick({ phase: 'done', at: 7 })
  assert.deepEqual(h.finished, ['done'])
  assert.equal(h.views.at(-1).phase, 'done')
})

test('an unchanged state does not repaint', () => {
  const h = harness()
  h.tick({ phase: 'installing' })
  h.tick()
  h.tick()
  assert.equal(h.views.length, 1)
})

test('it steps aside as soon as the new app is on screen', () => {
  const seen = []
  const h = harness({ visible: (to) => { seen.push(to); return true } })
  h.tick({ phase: 'starting', to: '0.1.116' })
  assert.deepEqual(h.finished, ['visible'])
  assert.deepEqual(seen, ['0.1.116'])
  assert.equal(h.views.length, 0) // no flash of a finished state, the app itself takes over
})

test('a leftover marker cannot close the window before the swap has happened', () => {
  const h = harness({ visible: () => true })
  for (const phase of ['downloading', 'preparing', 'closing', 'installing']) {
    h.tick({ phase, at: Math.random() })
  }
  assert.deepEqual(h.finished, [])
})

test('a failed install keeps the window and marks the step that failed', () => {
  const h = harness()
  h.tick({ phase: 'installing' })
  h.tick({ phase: 'failed', reason: 'install', at: 9 })
  assert.deepEqual(h.finished, ['failed'])
  const last = h.views.at(-1)
  assert.deepEqual([last.tone, last.step, last.actions], ['error', 3, true])
  assert.match(last.detail, /could not be replaced/)
})

test('a rolled-back update is reported as such', () => {
  const h = harness()
  h.tick({ phase: 'starting' })
  h.tick({ phase: 'rolled-back', at: 9 })
  assert.deepEqual(h.finished, ['rolled-back'])
  assert.equal(h.views.at(-1).step, 4)
})

test('the app cancelling its own install closes the window quietly', () => {
  const h = harness()
  h.tick({ phase: 'downloading' })
  h.tick({ phase: 'cancelled', at: 9 })
  assert.deepEqual(h.finished, ['cancelled'])
  assert.equal(h.views.at(-1).phase, 'downloading')
})

test('a quiet step eventually says it is still working', () => {
  const h = harness()
  h.tick({ phase: 'closing' })
  assert.equal(h.views.at(-1).hint, '')
  h.advance(21_000)
  h.tick()
  assert.match(h.views.at(-1).hint, /Still working/)
  // Fresh news clears it again.
  h.tick({ phase: 'installing', at: 5 })
  assert.equal(h.views.at(-1).hint, '')
})

test('if the app quits during the download that is a cancel, not an error', () => {
  const h = harness({ alive: () => false })
  h.tick({ phase: 'downloading', percent: 30 })
  h.advance(16_000)
  h.tick()
  assert.deepEqual(h.finished, ['cancelled'])
})

test('if the swap script dies mid-install the window says so instead of hanging', () => {
  const h = harness({ alive: () => false })
  h.tick({ phase: 'installing' })
  h.advance(16_000)
  h.tick()
  assert.deepEqual(h.finished, ['failed'])
  const last = h.views.at(-1)
  assert.equal(last.tone, 'error')
  assert.match(last.detail, /stopped unexpectedly/)
  assert.equal(last.step, 3)
})

test('a quiet but living writer is never declared dead', () => {
  const h = harness({ alive: () => true })
  h.tick({ phase: 'installing' })
  h.advance(120_000)
  h.tick()
  assert.deepEqual(h.finished, [])
})

test('the handover between the app and the script is not mistaken for a stall', () => {
  // The app's last write names its own pid, which is gone once it quits. The
  // script rewrites the file within moments; inside the grace period that is fine.
  const h = harness({ alive: () => false })
  h.tick({ phase: 'closing', pid: 111 })
  h.advance(5_000)
  h.tick()
  assert.deepEqual(h.finished, [])
  h.tick({ phase: 'closing', pid: 222, at: 2 })
  h.advance(5_000)
  h.tick()
  assert.deepEqual(h.finished, [])
})

test('after it has finished it ignores everything', () => {
  const h = harness()
  h.tick({ phase: 'cancelled' })
  const count = h.views.length
  h.tick({ phase: 'installing', at: 9 })
  assert.equal(h.views.length, count)
  assert.deepEqual(h.finished, ['cancelled'])
  assert.equal(h.monitor.finished, true)
})
