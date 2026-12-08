import assert from 'node:assert/strict'
import test from 'node:test'
import { createUpdateScheduler } from '../src/updateScheduler.mjs'

test('runs initial check after delay then defers Later versions', async () => {
  const calls = []
  const timers = []
  const setTimer = (fn, ms) => {
    const id = timers.length
    timers.push({ fn, ms })
    return id
  }
  const scheduler = createUpdateScheduler({
    check: async () => { calls.push('check') },
    setTimer,
    clearTimer: () => {},
    initialDelayMs: 100,
    intervalMs: 99999,
  })
  scheduler.start()
  assert.equal(calls.length, 0)
  timers[0].fn()
  assert.equal(calls.length, 1)
  scheduler.noteLater('0.2.0')
  assert.ok(scheduler.shouldDefer('0.2.0'))
})