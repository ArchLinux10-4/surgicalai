import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createStatusPoller } from './statusPoller.ts'
import { chipPollDelayMs } from './projectPreview.ts'

type St = { state: string }

/** Fake clock + fake backend so the poller runs deterministically. */
function harness(initial: string) {
  let backend = initial
  const seen: string[] = []
  const timers = new Map<number, { fn: () => void; ms: number }>()
  let nextId = 1
  let fetches = 0
  const poller = createStatusPoller<St>({
    fetchStatus: async () => { fetches += 1; return { state: backend } },
    onStatus: (_id, s) => { seen.push(s.state) },
    delayMs: (s) => chipPollDelayMs(s.state),
    setTimer: (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id },
    clearTimer: (h) => { timers.delete(h as number) },
  })
  const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve() }
  const fire = async () => {
    const [id, t] = [...timers.entries()][0] ?? []
    if (id == null) throw new Error('no timer scheduled')
    timers.delete(id)
    t.fn()
    await flush()
  }
  return {
    poller, seen, timers, flush, fire,
    setBackend: (s: string) => { backend = s },
    get fetches() { return fetches },
  }
}

test('idle status stops polling (no timer)', async () => {
  const h = harness('idle')
  h.poller.watch('s1')
  await h.flush()
  assert.deepEqual(h.seen, ['idle'])
  assert.equal(h.timers.size, 0)
})

test('REGRESSION: after a start, poke resumes polling and reaches running', async () => {
  const h = harness('idle')
  h.poller.watch('s1')
  await h.flush()
  assert.equal(h.timers.size, 0)

  // The user clicks Run: backend is now installing. Without a poke nothing polls.
  h.setBackend('installing')
  h.poller.poke('s1')
  await h.flush()
  assert.deepEqual(h.seen, ['idle', 'installing'])
  assert.equal(h.timers.size, 1)
  assert.equal([...h.timers.values()][0].ms, 2000)

  h.setBackend('running')
  await h.fire()
  assert.equal(h.seen[h.seen.length - 1], 'running')
  assert.equal([...h.timers.values()][0].ms, 5000)

  // Stop: poke once, then it goes quiet again.
  h.setBackend('stopped')
  h.poller.poke('s1')
  await h.flush()
  assert.equal(h.seen[h.seen.length - 1], 'stopped')
  assert.equal(h.timers.size, 0)
})

test('poke does not create a second polling chain', async () => {
  const h = harness('installing')
  h.poller.watch('s1')
  await h.flush()
  h.poller.poke('s1')
  h.poller.poke('s1')
  await h.flush()
  assert.equal(h.timers.size, 1)
})

test('poke for a session nobody watches is a no-op', async () => {
  const h = harness('installing')
  h.poller.poke('s1')
  await h.flush()
  assert.equal(h.fetches, 0)
  const release = h.poller.watch('s1')
  await h.flush()
  release()
  const before = h.fetches
  h.poller.poke('s1')
  await h.flush()
  assert.equal(h.fetches, before)
  assert.equal(h.timers.size, 0)
})

test('releasing the last watcher cancels the pending poll', async () => {
  const h = harness('running')
  const release = h.poller.watch('s1')
  await h.flush()
  assert.equal(h.timers.size, 1)
  release()
  assert.equal(h.timers.size, 0)
})

test('fetch errors retry slowly instead of dying', async () => {
  let fail = true
  const timers: number[] = []
  const seen: string[] = []
  const poller = createStatusPoller<St>({
    fetchStatus: async () => { if (fail) throw new Error('boom'); return { state: 'running' } },
    onStatus: (_i, s) => seen.push(s.state),
    delayMs: () => 5000,
    errorDelayMs: 777,
    setTimer: (_fn, ms) => { timers.push(ms); return 1 },
    clearTimer: () => {},
  })
  poller.watch('s1')
  for (let i = 0; i < 5; i++) await Promise.resolve()
  assert.deepEqual(timers, [777])
  fail = false
  assert.deepEqual(seen, [])
})
