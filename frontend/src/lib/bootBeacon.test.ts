import assert from 'node:assert/strict'
import test from 'node:test'
import { createBootBeacon } from './bootBeacon.ts'

test('reports once after delay', () => {
  let reported = 0
  const timers: { fn: () => void; ms: number }[] = []
  const beacon = createBootBeacon({
    delayMs: 8000,
    report: () => { reported += 1 },
    setTimer: (fn, ms) => {
      timers.push({ fn, ms })
      return timers.length as unknown as ReturnType<typeof setTimeout>
    },
    clearTimer: () => {},
  })
  beacon.start()
  assert.equal(reported, 0)
  timers[0].fn()
  assert.equal(reported, 1)
  timers[0].fn()
  assert.equal(reported, 1)
})

test('does not report when cancelled', () => {
  let reported = 0
  let cleared = false
  const timers: { fn: () => void }[] = []
  const beacon = createBootBeacon({
    delayMs: 100,
    report: () => { reported += 1 },
    setTimer: (fn) => {
      timers.push({ fn })
      return 1 as unknown as ReturnType<typeof setTimeout>
    },
    clearTimer: () => { cleared = true },
  })
  beacon.start()
  beacon.cancel()
  assert.ok(cleared)
  timers[0]?.fn()
  assert.equal(reported, 0)
})